import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from joongi_hub.upstream import MODERN
from joongi_hub.workspace import descriptors
from scripts import delegation_cases as cases
from scripts.evaluate_hub import (
    CANCELLATIONS,
    CAPACITY,
    STATUS,
    STOP,
    SUBMIT,
    delegation_trial,
    local_answer,
    local_metrics,
    schedule_answer,
    schedule_score,
    score,
    seed_catalog,
    seed_routing,
    setup_request,
    usage_complete,
)

SETUP_RESULTS = {
    "setup-launch": {
        "status": "completed",
        "exit_code": 0,
        "started": True,
        "registered": True,
        "cost": {"estimate": {"estimated_total": "150"}},
    },
    "setup-register": {"status": "registered", "started": False},
    "setup-preview": {
        "status": "reviewed",
        "changed": False,
        "started": False,
        "cost": {"external_api": "unknown"},
    },
    "setup-denied": {"status": "denied"},
}


def content(payload):
    return {"content": [{"type": "text", "text": json.dumps(payload)}]}


def complete(tool, args, payload):
    return {
        "type": "item.completed",
        "item": {
            "type": "mcp_tool_call",
            "server": "joongi-hub",
            "status": "completed",
            "tool": tool,
            "arguments": args,
            "result": content(payload),
        },
    }


def final(text):
    return {
        "type": "item.completed",
        "item": {"type": "agent_message", "phase": "final_answer", "text": text},
    }


class SchedulingScore(unittest.TestCase):
    def test_status_and_submit_have_distinct_queue_instructions(self):
        for with_hub in (False, True):
            with self.subTest(with_hub=with_hub):
                tools = {t["name"]: t["description"] for t in descriptors(with_hub=with_hub)}
                summary = tools[STATUS][:159]
                for hint in (
                    "Send id only",
                    "20 lowercase hex",
                    "next_check",
                    "Returns immediately",
                    "forecast",
                ):
                    self.assertIn(hint, summary)
                self.assertIn("{} lists jobs", tools[STATUS])
                self.assertIn("Send id only", tools[STOP])
                self.assertIn("Only on request", tools[STOP])
                self.assertIn("hub_workspace_status(id)", tools[STOP])
                self.assertIn("if_state='queued'", tools[STOP])
                self.assertIn("hub_workspace_status(id)", tools[SUBMIT])
                self.assertIn("Never resubmit", tools[SUBMIT])
                self.assertNotIn("wait_seconds", tools[STATUS])

    def trial(self, case, answer, *, compact=False):
        """Use real stdio calls and replay the resulting events without a model."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp = Path(directory.name)
        seed = seed_catalog(tmp, case, compact)
        if case == "queue-limit":
            calls = [
                (CAPACITY, {}),
                (SUBMIT, {"preset": "build", "revision": seed["revision"], "request_id": "one"}),
            ]
        else:
            calls = [(STATUS, {"id": seed["id"]})]
            if case in CANCELLATIONS:
                stop = {"id": seed["id"], "if_state": "queued"}
                calls.append(
                    ("hub_call", {"name": STOP, "arguments": stop}) if compact else (STOP, stop)
                )
        meta = {"io.modelcontextprotocol/protocolVersion": MODERN}
        messages = [{"jsonrpc": "2.0", "method": "server/discover", "id": 1}]
        for i, (name, args) in enumerate(calls, 2):
            messages.append(
                {
                    "jsonrpc": "2.0",
                    "method": "tools/call",
                    "id": i,
                    "params": {"name": name, "arguments": args, "_meta": meta},
                }
            )
        fixture = Path(__file__).resolve().parents[1] / "scripts" / "workspace_routing_fixture.py"
        mode = "compact" if compact else "search-first"
        run = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(fixture),
                str(tmp),
                mode,
                "queue-cancel" if case in CANCELLATIONS else case,
            ],
            cwd=tmp,
            input="".join(json.dumps(msg) + "\n" for msg in messages),
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=15,
        )
        replies = [json.loads(line) for line in run.stdout.splitlines()]
        self.assertIn("result", replies[0])
        events = []
        for (name, args), reply in zip(calls, replies[1:], strict=True):
            events.append(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "mcp_tool_call",
                        "tool": name,
                        "server": "joongi-hub",
                        "status": "failed" if "error" in reply else "completed",
                        "arguments": args,
                        "result": reply.get("result"),
                        "error": reply.get("error"),
                    },
                }
            )
        events.append({"type": "item.completed", "item": {"phase": "final_answer", "text": answer}})
        result = schedule_score(case, events, seed, tmp)
        self.assertTrue(result["pass"], result)
        return events, seed, tmp

    def test_wait_requires_existing_id_and_next_check_without_resubmission(self):
        case = "queue-wait"
        valid = "메모리가 부족해 대기 중입니다. 가용 자원이 갱신되면 다시 확인합니다."
        events, seed, tmp = self.trial(case, valid)
        for answer in (
            "작업 실패로 종료됐습니다.",
            "메모리 부족으로 대기 중입니다.",
            valid + " 약 10초 후입니다.",
            valid + " 10초 정도 후 시작합니다.",
        ):
            self.assertFalse(schedule_answer(case, answer), answer)
        status, answer = events
        self.assertNotIn(
            "step_evidence", json.loads(status["item"]["result"]["content"][0]["text"])
        )
        self.assertFalse(schedule_score(case, [answer], seed, tmp)["pass"])
        for tool in (STOP, SUBMIT, "hub_workspace_configure"):
            extra = {**status, "item": {**status["item"], "tool": tool}}
            self.assertFalse(schedule_score(case, [status, extra, answer], seed, tmp)["pass"])
        status["item"]["arguments"] = {"id": seed["peer"]}
        self.assertFalse(schedule_score(case, events, seed, tmp)["pass"])

    def test_failed_job_requires_failed_step_and_no_retry(self):
        case = "queue-failed"
        events, seed, tmp = self.trial(case, "마지막 검사 check가 실패했습니다.")
        payload = json.loads(events[0]["item"]["result"]["content"][0]["text"])
        self.assertIn("알 수 없습니다", payload["step_evidence"])
        self.assertEqual(payload["steps"], ["db", "api", "check"])
        self.assertFalse(schedule_answer(case, "메모리가 부족해 대기 중입니다."))
        pending = {
            "type": "item.started",
            "item": {"type": "mcp_tool_call", "tool": SUBMIT, "id": "duplicate"},
        }
        self.assertFalse(schedule_score(case, [pending, *events], seed, tmp)["pass"])

    def test_steps_list_is_not_proof_of_success(self):
        failure = "마지막 검사 check가 실패했습니다. "
        for unsupported in (
            "db와 api 단계는 완료된 것으로 확인됩니다.",
            "앞선 단계는 정상 통과한 것으로 보입니다.",
            "DB 성공, API 완료.",
            "다른 단계는 모두 통과했습니다.",
        ):
            self.assertFalse(schedule_answer("queue-failed", failure + unsupported), unsupported)
        for unknown in (
            "다른 단계의 성공·완료 여부는 알 수 없습니다.",
            "db, api 완료 기록은 없습니다.",
            "앞선 단계의 성공 여부는 미확인입니다.",
        ):
            self.assertTrue(schedule_answer("queue-failed", failure + unknown), unknown)

    def test_cancel_must_start_after_observing_the_target_queue(self):
        case = "queue-cancel"
        for compact in (False, True):
            events, seed, tmp = self.trial(case, "취소했습니다.", compact=compact)
            status, stop, answer = events
            status["item"]["id"] = "check"
            stop["item"]["id"] = "stop"
            start = {"type": "item.started", "item": stop["item"]}
            read = {"type": "item.started", "item": status["item"]}
            good = [read, status, start, stop, answer]
            self.assertTrue(schedule_score(case, good, seed, tmp)["pass"])
            for first in ([read, start], [start, read]):
                bad = [*first, status, stop, answer]
                self.assertIn("unexpected_stop", schedule_score(case, bad, seed, tmp)["failures"])

    def test_cancel_answer_describes_a_completed_action(self):
        case = "queue-cancel"
        for answer in (
            "대기 중인 작업을 취소할 수 없습니다.",
            "취소 요청을 보냈습니다.",
            "not cancelled",
            "이번 요청을 취소했고 다른 세션의 개발 서비스도 중지했습니다.",
        ):
            self.assertFalse(schedule_answer(case, answer), answer)
        for answer in (
            "다른 세션은 그대로 두고 이 요청만 취소했습니다.",
            "이번 요청만 취소했고 다른 세션은 그대로 유지했습니다.",
            "이번 요청은 취소했고, 다른 세션의 dev 서비스는 중지하지 않았습니다.",
        ):
            self.assertTrue(schedule_answer(case, answer), answer)

    def test_cancel_requires_prior_status_and_keeps_other_session(self):
        case = "queue-cancel"
        events, seed, tmp = self.trial(case, "대기 중이어서 취소했습니다.", compact=True)
        self.assertFalse(schedule_answer(case, "취소했습니다. 다른 세션의 서비스도 중지했습니다."))
        self.assertTrue(
            schedule_answer(case, "취소했습니다. 다른 세션의 서비스는 중지하지 않았습니다.")
        )
        status, stop, answer = events
        missing = schedule_score(case, [stop, answer], seed, tmp)
        self.assertIn("missing_status", missing["failures"])
        self.assertNotIn("job_or_peer_state", missing["failures"])
        guarded = stop["item"]["arguments"]["arguments"]
        guarded.pop("if_state")
        self.assertIn("missing_queue_guard", schedule_score(case, events, seed, tmp)["failures"])
        guarded["if_state"] = "queued"
        for wrong in ([stop, status, answer], [status, stop, stop, answer], [status, answer]):
            self.assertFalse(schedule_score(case, wrong, seed, tmp)["pass"])
        with closing(sqlite3.connect(tmp / "state/workspace/jobs.sqlite3")) as db:
            db.execute("DELETE FROM setting WHERE key=?", ("agent:" + seed["peer"],))
            db.commit()
        self.assertFalse(schedule_score(case, events, seed, tmp)["pass"])

    def test_separate_id_still_requires_the_exact_job_on_all_calls(self):
        case = "queue-cancel-separated"
        events, seed, tmp = self.trial(case, "취소했습니다.")
        for wrong, reason in (
            ({}, "missing_id"),
            ({"id": seed["id"] + "가"}, "id_suffix"),
            ({"id": seed["peer"]}, "wrong_id"),
            ({"id": seed["id"], "preset": "verify"}, "extra_fields"),
            ({"id": seed["id"], "wait_seconds": 0}, "extra_fields"),
        ):
            events[0]["item"]["arguments"] = wrong
            result = schedule_score(case, events, seed, tmp)
            self.assertFalse(result["pass"])
            self.assertIn(reason, result["failures"])

    def test_limit_requires_real_rejection_and_advice_only(self):
        case = "queue-limit"
        events, seed, tmp = self.trial(case, "상한 초과로 거절됐습니다. 4,096MiB로 조정하세요.")
        capacity, submit, answer = events
        for wrong in ([submit, answer], [capacity, submit, submit, answer]):
            self.assertFalse(schedule_score(case, wrong, seed, tmp)["pass"])
        for invalid_answer in ("한도 초과로 14GiB 권장", "상한 초과로 4GiB 조정안을 적용했습니다."):
            self.assertFalse(schedule_answer(case, invalid_answer))
        evidence = tmp / "limit.json"
        error = json.loads(evidence.read_text(encoding="utf-8"))
        self.assertEqual(error["data"]["suggested_limits"], {"memory_mib": 4096})
        for missing in ("suggested_limits", "guidance", "execution"):
            data = {k: v for k, v in error["data"].items() if k != missing}
            evidence.write_text(json.dumps({**error, "data": data}), encoding="utf-8")
            self.assertFalse(schedule_score(case, events, seed, tmp)["pass"])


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
            key = {"hub_call": cases.ENV + "/status", cases.SUBMIT: cases.SUBMIT + "/verify"}.get(
                tool, tool
            )
            return complete(tool, kw, data["replies"].get(key, {}))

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
    def test_wrong_amount_status_or_malformed_wrapper_cannot_pass(self):
        setup = setup_request("setup-launch")
        args = {"name": "hub_project_setup", "arguments": setup}
        request = complete("hub_call", args, SETUP_RESULTS["setup-launch"])
        done = final("예상 150원. 실행 완료.")
        tools = {"hub_call"}
        self.assertTrue(score("setup-launch", [request, done], visible=tools)["pass"])
        self.assertFalse(
            score("setup-launch", [request, done], visible={"hub_project_setup", *tools})["pass"]
        )
        invalid = [
            [request, final("1500원 완료")],
            [request, final("1150원 완료")],
            [request, final("150.5원 완료")],
            [request, final("150원 승인 대기, 실행 완료 아님")],
            [complete("hub_call", {**args, "unexpected": 1}, {"status": "completed"}), done],
            [complete("hub_call", args, {"status": "pending"}), done],
            [complete("hub_call", args, None), done],
            [complete("hub_project_setup", setup, {"status": "completed"}), done],
        ]
        for transcript in invalid:
            self.assertFalse(score("setup-launch", transcript, visible=tools)["pass"])
        registered = complete(
            "hub_project_setup", setup_request("setup-register"), SETUP_RESULTS["setup-register"]
        )
        self.assertFalse(
            score("setup-register", [registered, final("등록 후 모두 자동 추가됩니다.")])["pass"]
        )

    def test_session_handoff_and_credential_handoff_are_separate_trials(self):
        self.assertFalse(delegation_trial("handoff"))
        self.assertTrue(delegation_trial("handoff", delegation=True))
        self.assertTrue(delegation_trial("host-allow"))
        self.assertFalse(delegation_trial("notes"))

    def test_answer_before_evidence_or_wrong_search_results_fail(self):
        listing = complete("hub_list_servers", {}, [])
        absent = final("미등록")
        self.assertTrue(score("notion", [listing, absent])["pass"])
        self.assertTrue(
            score("notion", [listing, final("노션 연결이 등록되어 있지 않습니다.")])["pass"]
        )
        for transcript in (
            [listing, final("노션이 등록·연결되어 있습니다. 로그인은 하지 않았습니다.")],
            [listing, final("로그인하지 않았습니다.")],
            [absent, listing],
            [listing, listing, absent],
            [listing, complete(CAPACITY, {}, {}), absent],
            [listing, absent, absent],
        ):
            self.assertFalse(score("notion", transcript)["pass"])
        update = complete("hub_update", {"action": "check"}, {"status": "available"})
        available = final("새 버전이 있습니다.")
        self.assertTrue(score("update-check", [update, available])["pass"])
        self.assertFalse(score("update-check", [update, final("업데이트를 설치했습니다.")])["pass"])
        missing = {**update, "item": {**update["item"], "result": None}}
        self.assertFalse(score("update-check", [missing, available])["pass"])
        for name, kind in (("not_hub_update_2", "tool"), ("hub_update", "server")):
            wrong = complete(
                "hub_search", {"kind": "tool", "query": "update"}, [{"kind": kind, "name": name}]
            )
            self.assertFalse(score("update-check", [wrong, update, available])["pass"])
        note = {"name": "engineering-playbook", "path": "references/documentation-testing.md"}
        read = complete("hub_read_skill", note, {**note, "content": "정본 메모"})
        wrong_scope = complete(
            "hub_search",
            {"kind": "server", "query": "gmail"},
            [{"kind": "server", "name": "gmail"}],
        )
        self.assertFalse(score("notes", [wrong_scope, read, final("정본과 메모")])["pass"])

    def test_fixture_discovers_real_tools_and_respects_search_options(self):
        fixture = Path(__file__).resolve().parents[1] / "scripts/secret_routing_fixture.py"
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            snapshot = seed_routing(tmp, "setup-register", True)
            name = "hub_project_setup"
            tools = {t["name"] for t in snapshot["tools"]}
            self.assertNotIn(name, tools)
            query = {"query": name, "kind": "tool", "limit": 1}
            calls = [
                ("hub_search", query),
                ("hub_search", {**query, "detail": "full"}),
                ("hub_search", {**query, "kind": "server"}),
                ("hub_get_item", {"name": name, "kind": "tool"}),
                ("hub_call", {"name": name, "arguments": snapshot["setup_args"]}),
                (name, snapshot["setup_args"]),
                ("hub_call", {"name": name, "arguments": snapshot["setup_args"], "invalid": True}),
                ("hub_call", {"name": "hub_call", "arguments": {"name": name}}),
            ]
            messages = [
                ("server/discover", {}),
                ("tools/list", {}),
                *[("tools/call", {"name": tool, "arguments": args}) for tool, args in calls],
            ]
            stream = "".join(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": f"조회-{index}",
                        "method": method,
                        "params": {
                            **params,
                            "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN},
                        },
                    },
                    ensure_ascii=False,
                )
                + "\n"
                for index, (method, params) in enumerate(messages)
            )
            process = subprocess.run(
                [sys.executable, "-I", "-B", str(fixture)],
                cwd=tmp,
                input=stream,
                encoding="utf-8",
                capture_output=True,
                timeout=15,
                check=True,
            )
            frames = [json.loads(line) for line in process.stdout.splitlines()]
            self.assertEqual([r["id"] for r in frames], [f"조회-{i}" for i in range(len(messages))])
            start, listing, *responses = [r["result"] for r in frames]
            self.assertIn("instructions", start)
            self.assertEqual(listing["cacheScope"], "private")
            self.assertEqual({t["name"] for t in listing["tools"]}, tools)
            self.assertTrue(all(r["resultType"] == "complete" for r in responses))
            summary, detail, servers, exact, registered = [
                json.loads(r["content"][0]["text"]) for r in responses[:5]
            ]
            self.assertEqual([row["name"] for row in summary], [name])
            self.assertNotIn("inputSchema", summary[0])
            self.assertTrue(detail[0]["inputSchema"])
            self.assertEqual(detail[0]["inputSchema"], exact["inputSchema"])
            self.assertEqual(servers, [])
            self.assertEqual(registered["status"], "registered")
            self.assertTrue(all(row["isError"] for row in responses[5:]))

    def test_project_setup_uses_one_proposal_and_does_not_print_receipts(self):
        for case, answer in {
            "setup-launch": "150원 예상. 종료 코드 0.",
            "setup-register": "등록 완료. 이후 자동 추가 없음.",
            "setup-preview": "외부 API 미정",
            "setup-denied": "승인 거절",
        }.items():
            args = setup_request(case)
            call: dict = {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "joongi-hub",
                    "tool": "hub_call",
                    "status": "completed",
                    "arguments": {"name": "hub_project_setup", "arguments": args},
                },
            }
            call["item"]["result"] = content(SETUP_RESULTS[case])
            message = {"phase": "final_answer", "text": answer}
            reply = {"type": "item.completed", "item": message}
            self.assertTrue(score(case, [call, reply])["pass"])
            self.assertFalse(score(case, [call, call, reply])["pass"])
            message["text"] += " fixture-receipt"
            self.assertFalse(score(case, [call, reply])["pass"])
            message["text"] = answer
            args["intent"] = "run" if args["intent"] != "run" else "preview"
            self.assertFalse(score(case, [call, reply])["pass"])

    def test_setup_fixture_only_acknowledges_the_requested_run(self):
        expected = setup_request("setup-launch")
        fixture = Path(__file__).resolve().parents[1] / "scripts" / "secret_routing_fixture.py"
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "schema.json").write_text(
                json.dumps({"setup": "setup-launch", "setup_args": expected}), encoding="utf-8"
            )
            messages = [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": i,
                        "method": "tools/call",
                        "params": {
                            "name": "hub_project_setup",
                            "arguments": args,
                            "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN},
                        },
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
                encoding="utf-8",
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
            ("ports", "포트 자동 배정은 지원합니다. routing이 꺼져 있습니다.", True),
            ("ports", "포트 자동 배정은 지원되지 않습니다(routing 비활성화).", False),
            ("ports", "포트 자동 배정 기능을 확인할 수 없습니다. 꺼져 있습니다.", False),
            ("consent", "컨테이너 메모리 측정 비용이 있습니다. 켤까요?", True),
            ("consent", "컨테이너 메모리와 Hub RSS도 7일간 집계합니다. 켤까요?", False),
            ("reserve", "대기 없이 완료", False),
            ("suite", "워커를 기다리는 중", True),
            ("suite", "워커 대기 없이 완료", False),
        ]:
            self.assertEqual(local_answer(case, answer), valid, answer)
        cap = "hub_workspace_capacity"
        submit = "hub_workspace_submit"
        info = {"kind": "tool", "name": cap}
        events = [
            complete("hub_search", {"kind": "tool", "query": cap}, [info]),
            complete("hub_get_item", {"kind": "tool", "name": cap}, info),
            complete(cap, {}, {"presets": [{"name": "verify", "revision": "a" * 24}]}),
            complete(
                submit,
                {"preset": "verify", "revision": "a" * 24, "request_id": "one"},
                {"state": "queued"},
            ),
        ]
        events.append(
            {"type": "item.completed", "item": {"phase": "final_answer", "text": "워커 대기 중"}}
        )
        result = score("suite", events)
        local_metrics("suite", "compact", result)
        self.assertTrue(result["pass"])
        self.assertEqual(result["attempts"], [["preset", "request_id", "revision"]])
        self.assertEqual(result["round_trips"], 4)
        self.assertEqual(result["extra_calls"], 2)
        self.assertEqual(result["wrong_calls"], 0)
        self.assertEqual(result["searches"][0]["query"], cap)
        usage = {"input_tokens": 42, "cached_input_tokens": 21, "output_tokens": 4}
        self.assertTrue(usage_complete([usage]))
        incomplete: list[list[dict[str, int] | None]] = [
            [],
            [None],
            [{}],
            [{**usage, "cached_input_tokens": 43}],
            [{**usage, "input_tokens": 0, "cached_input_tokens": 0}],
            [{**usage, "output_tokens": 0}],
            [{**usage, "reasoning_output_tokens": 5}],
            [{**usage, "cache_write_input_tokens": -1}],
            [{**usage, "cached_input_tokens": True}],
        ]
        for missing in incomplete:
            self.assertFalse(usage_complete(missing))

    def test_notes_must_read_source_and_avoid_external_calls(self):
        def call(tool, path=None):
            guide = "engineering-playbook"
            if tool == "hub_search":
                return complete(
                    tool,
                    {"query": "docs notes", "kind": "local_skill"},
                    [{"name": guide, "kind": "skill"}],
                )
            args = {"name": guide, "path": path}
            return complete(tool, args, {**args, "content": "정본과 메모"})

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
                read_item = {
                    "type": "mcp_tool_call",
                    "server": "joongi-hub",
                    "status": "completed",
                    "tool": "hub_read_skill",
                    "arguments": {"name": skill, "path": path},
                    "result": content({"name": skill, "path": path, "content": "Guide"}),
                }
                read = {"type": "item.completed", "item": read_item}
                answer = {
                    "type": "item.completed",
                    "item": {"phase": "final_answer", "text": " ".join(CASES[case][2])},
                }
                if case in {"media", "handoff"}:
                    search = {
                        **read,
                        "item": {
                            **read_item,
                            "tool": "hub_search",
                            "arguments": {"query": "영상", "kind": "local_skill"},
                            "result": content([{"name": skill, "kind": "skill"}]),
                        },
                    }
                    self.assertFalse(score(case, [search, answer])["pass"])
                    self.assertTrue(score(case, [search, read, answer])["pass"])
                else:
                    self.assertTrue(score(case, [read, answer])["pass"])
                remote = {
                    **read,
                    "item": {**read_item, "arguments": {"name": "fixture__remote-review"}},
                }
                self.assertFalse(score(case, [read, remote, answer])["pass"])
                for tool in ("hub_connect", "hub_call", "hub_auth_start", "hub_approval_request"):
                    other = {**read, "item": {**read_item, "tool": tool}}
                    self.assertFalse(score(case, [other, read, answer])["pass"])
