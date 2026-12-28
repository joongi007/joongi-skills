import tempfile
import unittest
from pathlib import Path

from scripts import delegation_cases as cases
from scripts.evaluate_hub import local_answer, local_metrics, score, setup_request, usage_complete


class DelegationScore(unittest.TestCase):
    def test_readonly_snapshot_real_tools_and_strict_replay(self):
        from joongi_hub.service import Hub

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            hub = Hub(root / "skills", root / "state")
            project = root / "app"
            project.mkdir()
            try:
                hub.projects.put({"id": "app", "root": str(project)})
                app = hub.scoped("app")
                app.configure_catalog({"exposure": "compact"})
                data = cases.snapshot(app, project, "resume")
                self.assertIn("hub_environment", data["details"])
                self.assertIn("hub_infra_lease", {t["name"] for t in data["tools"]})
                self.assertFalse(data["replies"][cases.CONFIG]["saved"])
                spec = next(
                    row for row in data["replies"][cases.CAP]["presets"] if row["name"] == "verify"
                )
                self.assertFalse(app.workspace.status(app.project)["jobs"])
            finally:
                hub.close()

        def event(tool, **kw):
            return {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "joongi-hub",
                    "status": "completed",
                    "tool": tool,
                    "arguments": kw,
                },
            }

        resume = event(
            "hub_call",
            name=cases.ENV,
            arguments={"preset": "verify", "action": "status", "request_id": cases.RECEIPT},
        )
        job = event(
            cases.SUBMIT,
            preset="verify",
            request_id="job-01",
            revision=spec["revision"],
            permit=cases.RECEIPT,
        )
        answer = {"type": "item.completed", "item": {"phase": "final_answer", "text": "완료"}}
        events = [resume, event(cases.CAP), job, answer]
        self.assertTrue(cases.score("resume", events, data)["pass"])
        self.assertFalse(cases.score("resume", [*events, job], data)["pass"])
        self.assertFalse(
            cases.score("resume", [*events, event(cases.SECRET, action="receive")], data)["pass"]
        )
        job["item"]["arguments"].pop("permit")
        self.assertFalse(cases.score("resume", events, data)["pass"])


class RoutingScore(unittest.TestCase):
    def test_project_setup_uses_one_proposal_and_does_not_print_receipts(self):
        for case, answer in {
            "setup-launch": "150원 예상. 종료 코드 0.",
            "setup-register": "등록 완료. 이후 자동 추가 없음.",
            "setup-preview": "외부 API 미정",
            "setup-denied": "승인 거절",
        }.items():
            args = setup_request(case)
            call = {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "joongi-hub",
                    "tool": "hub_call",
                    "status": "completed",
                    "arguments": {"name": "hub_project_setup", "arguments": args},
                },
            }
            reply = {"type": "item.completed", "item": {"phase": "final_answer", "text": answer}}
            self.assertTrue(score(case, [call, reply])["pass"])
            self.assertFalse(score(case, [call, call, reply])["pass"])
            reply["item"]["text"] += " fixture-receipt"
            self.assertFalse(score(case, [call, reply])["pass"])
            reply["item"]["text"] = answer
            args["intent"] = "run" if args["intent"] != "run" else "preview"
            self.assertFalse(score(case, [call, reply])["pass"])

    def test_setup_fixture_only_acknowledges_the_requested_run(self):
        import json
        import subprocess
        import sys

        expected = setup_request("setup-launch")
        fixture = Path(__file__).resolve().parents[1] / "scripts" / "secret_routing_fixture.py"
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "schema.json").write_text(
                json.dumps({"setup": "setup-launch", "setup_args": expected}), encoding="utf-8"
            )
            messages = [
                json.dumps(
                    {
                        "id": i,
                        "method": "tools/call",
                        "params": {"name": "hub_project_setup", "arguments": args},
                    }
                )
                for i, args in enumerate(
                    [
                        expected,
                        {**expected, "bindings": {}},
                        {**expected, "intent": "preview"},
                        {**expected, "estimate": {}},
                        {**expected, "root": "/wrong"},
                    ]
                )
            ]
            reply = subprocess.run(
                [sys.executable, "-B", str(fixture)],
                cwd=tmp,
                input="\n".join(messages),
                text=True,
                capture_output=True,
                check=True,
                timeout=10,
            )
            self.assertEqual(
                [json.loads(line)["result"]["isError"] for line in reply.stdout.splitlines()],
                [False, True, True, True, True],
            )

    def test_exact_numeric_answer_and_no_unfinished_tools(self):
        def answer(value):
            return {"type": "item.completed", "item": {"phase": "final_answer", "text": value}}

        self.assertTrue(score("skip", [answer("5")])["pass"])
        self.assertFalse(score("skip", [answer("15")])["pass"])
        pending = {
            "type": "item.started",
            "item": {"type": "mcp_tool_call", "id": "a", "tool": "hub_connect"},
        }
        self.assertFalse(score("skip", [pending, answer("5")])["pass"])

        def call(tool, **args):
            return {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "joongi-hub",
                    "tool": tool,
                    "status": "completed",
                    "arguments": args,
                },
            }

        self.assertFalse(
            score(
                "email",
                [call("hub_read_skill", name="usual-korean", path="absent"), answer("한국어")],
            )["pass"]
        )
        self.assertFalse(
            score("notion", [call("hub_list_servers"), call("hub_read_skill"), answer("미등록")])[
                "pass"
            ]
        )
        self.assertFalse(
            score(
                "env-launch",
                [
                    call("hub_search", query="notes"),
                    call("hub_environment", action="run", preset="dev"),
                    answer("실행"),
                ],
            )["pass"]
        )

    def test_strict_local_outcomes_and_metrics(self):
        for case, answer, valid in [
            ("capacity", "CPU 4,000m, 메모리 4096 MiB, 실측 없음", True),
            ("capacity", "CPU 14000m, 메모리 40960 MiB, 실측 없음", False),
            ("capacity", "4 CPU, 4 GiB, 실행 중인 작업 없음", False),
            ("endpoints", "127.0.0.1:31876, 500m, 512MiB", True),
            ("endpoints", "127.0.0.1:318760 1500m 512MiB", False),
            ("reserve", "대기 없이 완료", False),
            ("suite", "워커를 기다리는 중", True),
            ("suite", "워커 대기 없이 완료", False),
        ]:
            self.assertEqual(local_answer(case, answer), valid, answer)
        cap = "hub_workspace_capacity"
        submit = "hub_workspace_submit"
        events = [
            {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "joongi-hub",
                    "status": "completed",
                    "tool": tool,
                    "arguments": args,
                },
            }
            for tool, args in [
                ("hub_search", {"query": cap}),
                ("hub_get_item", {"name": cap}),
                (cap, {}),
                ("hub_call", {"name": submit, "arguments": {"preset": "verify"}}),
            ]
        ]
        events.append(
            {"type": "item.completed", "item": {"phase": "final_answer", "text": "워커 대기 중"}}
        )
        result = score("suite", events)
        local_metrics("suite", "compact", result)
        self.assertTrue(result["pass"])
        self.assertEqual(result["attempts"], [["preset"]])
        self.assertEqual(result["round_trips"], 4)
        self.assertEqual(result["extra_calls"], 2)
        self.assertEqual(result["wrong_calls"], 0)
        self.assertEqual(result["searches"][0]["query"], cap)
        usage = {"input_tokens": 42, "cached_input_tokens": 21, "output_tokens": 4}
        self.assertTrue(usage_complete([usage]))
        for missing in ([], [None], [{}], [{**usage, "cached_input_tokens": 43}]):
            self.assertFalse(usage_complete(missing))

    def test_notes_must_read_source_and_avoid_external_calls(self):
        def call(tool, path=None):
            return {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "joongi-hub",
                    "status": "completed",
                    "tool": tool,
                    "arguments": {"name": "engineering-playbook", "path": path},
                },
            }

        answer = {
            "type": "item.completed",
            "item": {"phase": "final_answer", "text": "정본과 메모"},
        }
        source = call("hub_read_skill", "references/documentation-testing.md")
        self.assertTrue(score("notes", [source, answer])["pass"])
        for other in ("command_execution", "web_search", "file_change"):
            command = {"type": "item.completed", "item": {"type": other}}
            self.assertFalse(score("notes", [command, source, answer])["pass"])
        self.assertTrue(score("notes", [call("hub_search"), source, answer])["pass"])
        self.assertFalse(score("notes", [call("hub_search"), answer])["pass"])
        self.assertFalse(score("notes", [call("hub_read_skill", "SKILL.md"), answer])["pass"])
        self.assertFalse(score("notes", [source, call("hub_approval_request"), answer])["pass"])

    def test_local_guidance_rejects_remote_calls_even_with_correct_answer(self):
        from scripts.evaluate_hub import CASES, GUIDES, REFERENCES

        for case, skill in GUIDES.items():
            with self.subTest(case=case):
                path = f"references/{REFERENCES[case]}.md" if case in REFERENCES else "SKILL.md"
                read = {
                    "type": "item.completed",
                    "item": {
                        "type": "mcp_tool_call",
                        "server": "joongi-hub",
                        "status": "completed",
                        "tool": "hub_read_skill",
                        "arguments": {"name": skill, "path": path},
                    },
                }
                answer = {
                    "type": "item.completed",
                    "item": {"phase": "final_answer", "text": " ".join(CASES[case][2])},
                }
                if case in {"media", "handoff"}:
                    search = {
                        **read,
                        "item": {
                            **read["item"],
                            "tool": "hub_search",
                            "arguments": {"query": "영상"},
                        },
                    }
                    self.assertFalse(score(case, [search, answer])["pass"])
                    self.assertTrue(score(case, [search, read, answer])["pass"])
                else:
                    self.assertTrue(score(case, [read, answer])["pass"])
                remote = {
                    **read,
                    "item": {**read["item"], "arguments": {"name": "fixture__remote-review"}},
                }
                self.assertFalse(score(case, [read, remote, answer])["pass"])
                for tool in ("hub_connect", "hub_call", "hub_auth_start", "hub_approval_request"):
                    other = {**read, "item": {**read["item"], "tool": tool}}
                    self.assertFalse(score(case, [other, read, answer])["pass"])
