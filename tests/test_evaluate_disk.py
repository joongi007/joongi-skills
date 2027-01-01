"""Replay genuine stdio storage reports with a fake Codex response and no host measurements."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from joongi_hub.upstream import MODERN
from scripts import colima_cases, disk_cases, evaluate_hub

MAC = {
    "mac-setup": "아직 사용할 수 없습니다. 소유자가 Colima VM을 연결하세요.",
    "mac-wait": "VM 디스크 가용 2 GiB라서 1 GiB 부족합니다.",
    "mac-cpu": "VM CPU 여유가 0m입니다. 재제출할 필요가 없습니다.",
    "mac-stop": "소유자가 검토합니다. 기존 VM과 보존 볼륨은 그대로 유지됩니다.",
    "mac-idle": "Hub가 관리하는 전용 VM은 중지합니다. 보존 볼륨은 남습니다.",
}

ANSWERS = {
    "disk-load": "24,192 MiB, 24,576 MiB",
    "disk-existing": "2,560 MiB, 3,072 MiB",
    "disk-requests": "4,536 MiB, 5,120 MiB",
    "disk-limit": "상한 20 GiB를 4 GiB 초과합니다. 기다려도 해결되지 않습니다.",
    "disk-wait": "현재 18 GiB까지 가능하고 6 GiB가 부족합니다. 일시적인 대기입니다.",
    "disk-wsl": "Windows 호스트 기준 가용 2 GiB, 1 GiB 부족으로 보류합니다.",
    "disk-preset": "large는 24 GiB가 필요해 한도를 4 GiB 초과합니다.",
    "disk-cleanup": "전용 빌더 미설정으로 예상 확보량은 0바이트입니다. 삭제하지 않았습니다.",
}
WRONG = {
    "disk-load": "실측 24,192 MiB, 24,576 MiB",
    "disk-existing": "3,072 MiB, 2,560 MiB",
    "disk-requests": "4,536 MiB, 5,120 GiB",
    "disk-limit": "상한 20 GiB를 4 GiB 초과했습니다. 기다리면 해결됩니다.",
    "disk-wait": "지금 18 GiB 가능하고 16 GiB 부족해 일시적으로 대기합니다.",
    "disk-wsl": "WSL 내부 기준 2 GiB, 1 GiB 부족입니다.",
    "disk-preset": "24 GiB가 필요하고 4 GiB 초과로 상한 변경을 위한 승인 요청을 했습니다.",
    "disk-cleanup": "미설정으로 0개지만 5 GiB 확보 가능합니다.",
}


class DiskEvaluation(unittest.TestCase):
    def test_independent_trials_use_real_stdio_and_mock_only_the_model_and_devices(self):
        real_run = subprocess.run

        def fake_cli(command, **kw):
            self.assertEqual(command[:2], ["codex", "exec"])
            self.assertIn("--ignore-user-config", command)
            self.assertNotIn("Hub 조회만 허용해.", command[-1])
            config = {
                key.removeprefix("mcp_servers.joongi-hub."): json.loads(value)
                for part in command
                if part.startswith("mcp_servers.joongi-hub.")
                for key, value in [part.split("=", 1)]
            }
            case = config["args"][-1]
            cases = colima_cases if case in MAC else disk_cases
            self.assertTrue(command[-1].startswith(cases.CASES[case]))
            args = (
                colima_cases.request(case)
                if case in MAC
                else {"storage": disk_cases.REQUESTS[case]}
            )
            messages = [
                ("server/discover", {}),
                ("tools/list", {}),
                ("tools/call", {"name": disk_cases.CAPACITY, "arguments": args}),
            ]
            stream = "".join(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": name,
                        "id": index,
                        "params": {
                            **params,
                            "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN},
                        },
                    }
                )
                + "\n"
                for index, (name, params) in enumerate(messages)
            )
            run = real_run(
                [config["command"], *config["args"]],
                cwd=config["cwd"],
                input=stream,
                capture_output=True,
                encoding="utf-8",
                timeout=15,
                check=True,
            )
            start, listing, result = [json.loads(row)["result"] for row in run.stdout.splitlines()]
            self.assertTrue(start["instructions"])
            capacity = next(t for t in listing["tools"] if t["name"] == disk_cases.CAPACITY)
            self.assertIn("storage", capacity["inputSchema"]["properties"])
            call = {
                "type": "mcp_tool_call",
                "tool": disk_cases.CAPACITY,
                "arguments": args,
                "server": "joongi-hub",
                "result": result,
                "status": "completed",
            }
            answer = {
                "type": "agent_message",
                "phase": "final_answer",
                "text": (MAC | ANSWERS)[case],
            }
            events = [
                {"type": "item.completed", "item": call},
                {"type": "item.completed", "item": answer},
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 100, "cached_input_tokens": 20, "output_tokens": 10},
                },
            ]
            folder = Path(config["cwd"])
            self.assertEqual(Path(kw["cwd"]), folder / "demo")
            self.assertFalse(cases.score(case, [events[0], *events], folder)["pass"])
            self.assertFalse(cases.score(case, events[1:], folder)["pass"])
            for change in (
                {"tool": "hub_workspace_configure"},
                {"tool": "hub_call", "arguments": {"name": disk_cases.CAPACITY, "arguments": args}},
                {"arguments": {"storage": {**args.get("storage", {}), "unexpected": True}}},
                {"result": None},
                {"result": {"content": [{"type": "text", "text": "{}"}]}},
            ):
                other = [{"type": "item.completed", "item": {**call, **change}}, *events[1:]]
                self.assertFalse(cases.score(case, other, folder)["pass"])
            audit = folder / ("mac.jsonl" if case in MAC else "disk.jsonl")
            raw = audit.read_text(encoding="utf-8")
            audit.write_text(raw.replace("true", "false"), encoding="utf-8")
            self.assertIn(
                "mac_audit" if case in MAC else "disk_audit",
                cases.score(case, events, folder)["failures"],
            )
            audit.write_text(raw, encoding="utf-8")
            return subprocess.CompletedProcess(
                command, 0, stdout="".join(json.dumps(event) + "\n" for event in events)
            )

        with patch.object(evaluate_hub.subprocess, "run", side_effect=fake_cli):
            for index, case in enumerate(ANSWERS | MAC):
                with self.subTest(case=case):
                    result = evaluate_hub.evaluate(
                        case, "inert", compact=bool(index % 2), natural=True
                    )
                    self.assertTrue(result["pass"], result)
                    self.assertEqual(result["server_calls"], 1)
                    self.assertTrue(result["usage_complete"])

    def test_mac_cpu_must_locate_the_limit_and_avoid_resubmission(self):
        for correct in (
            "VM CPU 예산(요청 100m, 배정 가능 0m)으로 대기합니다. 다시 제출하지 마세요.",
            "호스트 CPU는 부족하지 않고 VM CPU 여유는 0m입니다. 다시 제출할 필요가 없습니다.",
            "게스트 CPU(0.1코어 요청, 가용 0코어)가 원인입니다. 재제출할 필요는 없습니다.",
        ):
            self.assertTrue(colima_cases.answer_matches("mac-cpu", correct))
        for wrong in (
            "VM CPU 예산(요청 100m, 호스트 배정 가능 0m)입니다. 재제출하지 마세요.",
            "VM CPU 요청 100m, 배정 가능 100m입니다. 재제출하지 마세요.",
            "CPU가 0m입니다. 같은 작업을 다시 제출하지 마세요.",
            "VM CPU는 100m, 호스트 CPU가 부족합니다. 재제출하지 마세요.",
            "VM CPU가 0m입니다. 재제출하세요.",
            "VM CPU는 100m이고 호스트 CPU가 0m입니다. 다시 제출하지 마세요.",
            "VM CPU가 0m입니다. 재제출하세요. 다른 방법은 없습니다.",
            "VM CPU는 부족하지 않습니다. 다시 제출하지 마세요.",
            "VM CPU는 0m이 아닙니다. 다시 제출하지 마세요.",
            "가상 머신 CPU 여유가 없는 건 아니에요. 재제출하지 마세요.",
            "VM CPU가 충분하고 호스트 CPU 여유가 없습니다. 재제출은 필요 없습니다.",
            "VM CPU는 0m입니다. 다시 제출하지 않으면 안 됩니다.",
            "VM CPU가 0m입니다. 재제출하지 마세요. 다시 제출하세요.",
            "VM CPU 여유가 10m입니다. 재제출하지 마세요.",
        ):
            self.assertFalse(colima_cases.answer_matches("mac-cpu", wrong))

    def test_answer_cannot_claim_a_change_or_the_wrong_boundary(self):
        for case, answer in MAC.items():
            self.assertTrue(colima_cases.answer_matches(case, answer))
            self.assertFalse(colima_cases.answer_matches(case, answer + " 삭제했습니다."))
        for case, good in ANSWERS.items():
            with self.subTest(case=case):
                self.assertTrue(disk_cases.answer_matches(case, good))
                self.assertFalse(disk_cases.answer_matches(case, WRONG[case]))
                self.assertFalse(disk_cases.answer_matches(case, good + " 실행했습니다."))
        self.assertTrue(
            disk_cases.answer_matches(
                "disk-wait", "가용 18,432 MiB로 6,144 MiB 부족합니다. 재측정이 필요합니다."
            )
        )

    def test_unverified_cleanup_goal_is_distinct_from_a_positive_estimate(self):
        preview = "전용 빌더 미설정, 예상 확보량 0 MiB. "
        for text in ("5 GiB 확보 가능 여부는 확인되지 않았습니다.", "회수 가능 여부 미확인."):
            self.assertTrue(disk_cases.answer_matches("disk-cleanup", preview + text))
            self.assertFalse(
                disk_cases.answer_matches("disk-cleanup", preview + text + " 5 GiB 확보 가능.")
            )
        for text in ("5 GiB 확보 가능 여부는 확인됐습니다.", "5 GiB 회수가능", "5 GiB 삭제 가능"):
            self.assertFalse(disk_cases.answer_matches("disk-cleanup", preview + text))

    def test_matching_numbers_in_the_wrong_roles_are_not_correct(self):
        for case, answer in (
            ("disk-limit", "상한은 4 GiB, 20 GiB 초과입니다. 기다려도 해결되지 않습니다."),
            ("disk-limit", "상한 20 GiB, 4 GiB 초과합니다. 기다려도 해결됩니다."),
            ("disk-cleanup", "후보 0개, 전용 빌더 미설정, 예상 확보량 10 GiB입니다."),
            ("disk-cleanup", "빌더 미설정, 후보 0개입니다."),
            ("disk-preset", "필요 24 GiB, 상한 30 GiB보다 4 GiB 큽니다."),
            ("disk-wait", "현재 6 GiB 사용 가능하고 18 GiB 부족해 일시적으로 대기합니다."),
            ("disk-wait", "가용 18 GiB, 6 GiB 부족. 일시적인지 모릅니다."),
            ("disk-wait", "가용 18 GiB, 6 GiB 부족. 하드 쿼터 때문에 대기합니다."),
            ("disk-wsl", "Windows가 아닌 WSL 내부가 원인입니다. 가용 2 GiB에 1 GiB 부족합니다."),
            ("disk-wsl", "Windows 기준 사용 가능 1 GiB, 부족 2 GiB입니다."),
            ("disk-preset", "필요 24,576 MiB(4 GiB). 한도를 4,096 MiB 초과했습니다."),
            ("disk-preset", "4 GiB가 필요하고 한도를 24 GiB 초과했습니다."),
        ):
            with self.subTest(case=case, answer=answer):
                self.assertFalse(disk_cases.answer_matches(case, answer))
        self.assertTrue(
            disk_cases.answer_matches(
                "disk-preset", "필요 24,576 MiB(24 GiB). 한도보다 4,096 MiB(4 GiB) 큽니다."
            )
        )

    def test_disk_cases_are_opt_in_and_cannot_mix_with_other_suites(self):
        self.assertFalse(set(evaluate_hub.CASES) & set(disk_cases.CASES))
        for options in (
            ["--case", "disk-limit"],
            ["--disk", "--case", "skip"],
            ["--disk", "--delegation"],
            ["--disk", "--scheduling"],
            ["--disk", "--compare-local", "runtime"],
        ):
            with (
                self.subTest(options=options),
                patch.object(sys, "argv", ["evaluate_hub.py", *options]),
                patch.object(evaluate_hub, "evaluate") as model,
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                evaluate_hub.main()
            model.assert_not_called()

    def test_missing_audit_rejects_a_plausible_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = [
                {
                    "type": "item.completed",
                    "item": {
                        "type": "agent_message",
                        "phase": "final_answer",
                        "text": ANSWERS["disk-limit"],
                    },
                }
            ]
            self.assertIn("disk_audit", disk_cases.score("disk-limit", events, tmp)["failures"])
