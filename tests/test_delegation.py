"""Delegation is narrower than a process, tool name or project path."""

import json
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from joongi_hub import execution, secret_use
from joongi_hub.errors import RpcError
from joongi_hub.secret_manager import digest
from joongi_hub.service import Hub
from tests.fixtures.credential_store import test_store as fake_store


class Delegation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.hub = Hub(
            self.root / "skills", self.root / "state", credential_store_factory=fake_store
        )
        self.addCleanup(self.hub.close)
        self.manager = self.hub.secret_manager
        self.owner("enable")
        self.credential = {
            "alias": "billing",
            "kind": "api_key",
            "mode": "https",
            "target": "https://check.example.org/ok",
        }
        self.owner("save", **self.credential, values={"key": "fixture-no-release"})

    def owner(self, action, **kw):
        return self.manager.manage({"action": action, "profile": "global", **kw})

    def agent(self, action, session="session-a", **kw):
        return self.manager.call({"action": action, **kw}, session, True)

    def mode(self, mode):
        self.owner("automation", mode=mode, revision=self.manager.view()["automation"]["revision"])

    def test_exact_scopes_use_budget_and_cannot_cross_sessions(self):
        self.mode("away")
        with patch.object(self.hub.agent_panels, "open") as browser:
            one = self.agent("request", **self.credential)
            self.assertFalse(one["browser_opened"])
            self.owner("approve", id=digest(one["request_id"]), lifetime="session", max_uses=2)
            two = self.agent("request", **self.credential)
            self.assertEqual(two["status"], "approved")
            self.assertEqual(one["request_id"], two["request_id"])
            self.assertEqual(
                self.agent("request", "session-b", **self.credential)["status"], "pending"
            )
            self.assertEqual(
                self.agent("request", **{**self.credential, "target": "https://other.example.org"})[
                    "status"
                ],
                "conflict",
            )
            self.assertEqual(
                self.agent("receive", "session-b", request_id=one["request_id"])["status"],
                "unavailable",
            )
            with self.assertRaises(RpcError):
                self.agent("receive", request_id=one["request_id"])
            with patch.object(secret_use, "use", return_value={"ok": True}) as remote:

                def use(i):
                    return self.agent(
                        "use", operation_id="check-0001", request_id=one["request_id"]
                    )

                with ThreadPoolExecutor(8) as pool:
                    results = list(pool.map(use, range(16)))
                self.assertEqual(remote.call_count, 1)
                self.assertEqual(sum(not r.get("duplicate") for r in results), 1)
                final = self.agent("use", operation_id="check-0002", request_id=one["request_id"])
                again = self.agent("use", operation_id="check-0002", request_id=one["request_id"])
                self.assertEqual(again, {**final, "duplicate": True})
                self.assertEqual(
                    self.agent("status", request_id=one["request_id"])["status"], "exhausted"
                )
                self.assertEqual(remote.call_count, 2)
                with self.assertRaises(RpcError):
                    self.agent("use", operation_id="check-0003", request_id=one["request_id"])
                self.assertEqual(remote.call_count, 2)
            browser.assert_not_called()
        self.assertNotIn("fixture-no-release", json.dumps(self.manager.view()))

    def test_ten_checks_require_a_single_scoped_decision_and_no_away_prompts(self):
        with (
            patch.object(
                self.hub.agent_panels, "open", return_value={"browser_opened": True}
            ) as browser,
            patch.object(secret_use, "use", return_value={"ok": True}) as remote,
        ):
            for mode, approvals in (("manual", 10), ("auto", 1)):
                browser.reset_mock()
                remote.reset_mock()
                self.mode(mode)
                decisions = 0
                for i in range(10):
                    request = self.agent("request", mode, **self.credential)
                    receipt = request["request_id"]
                    if request["status"] == "pending":
                        decisions += 1
                        self.owner(
                            "approve",
                            id=digest(receipt),
                            lifetime="once" if mode == "manual" else "session",
                            max_uses=10,
                        )
                        if mode == "auto":
                            self.mode("away")
                    else:
                        self.assertEqual(request["status"], "approved")
                    result = self.agent(
                        "use", mode, operation_id=f"check-{i:03}", request_id=receipt
                    )
                    self.assertNotIn("fixture-no-release", json.dumps(result))
                self.assertEqual(
                    (decisions, browser.call_count, remote.call_count), (approvals, approvals, 10)
                )
            extra = self.agent("request", "auto", **self.credential)
            self.assertEqual(extra["status"], "pending")
            self.assertFalse(extra["browser_opened"])
            self.assertEqual((browser.call_count, remote.call_count), (1, 10))

    def test_explicit_plaintext_never_exported_from_vault_or_task(self):
        self.mode("away")
        args = {
            "alias": "billing",
            "kind": "api_key",
            "field": "key",
            "purpose": "Explicit user request for a temporary fixture",
        }
        with self.assertRaises(RpcError):
            self.agent("handoff", "http-local", **args)
        one = self.agent("handoff", **args)
        receipt = {"request_id": one["request_id"]}
        req = self.manager.view()["pending"][0]
        self.assertTrue(req["once_only"])
        for action in ("use", "receive"):
            with self.assertRaises(RpcError):
                self.agent(action, **receipt)
        with self.assertRaises(RpcError):
            self.owner("approve", id=req["id"], lifetime="session")
        proof = dict(
            id=req["id"], recipient=req["recipient"], entry="owner-typed-sample", acknowledged=True
        )
        with self.assertRaises(RpcError):
            self.owner("handoff_once", **dict(proof, acknowledged=False))
        self.owner("handoff_once", **proof)
        version = self.manager.state()["saved"]["billing"]["ref"]
        self.owner("save", **self.credential, version=version, values={"key": "new-fixture"})
        again = self.agent("handoff", **args)
        self.assertEqual(again["status"], "approved")
        self.assertEqual(again["request_id"], one["request_id"])
        self.assertNotIn(proof["entry"], json.dumps(again))
        with self.assertRaises(RpcError):
            self.owner("handoff_once", **proof)
        with self.assertRaises(RpcError):
            self.agent("use", **receipt)
        self.assertNotIn(proof["entry"], json.dumps(self.manager.view()))
        self.assertNotIn(proof["entry"], self.manager.path.read_text())
        self.assertEqual(self.agent("receive", "session-b", **receipt)["status"], "unavailable")
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.agent("receive", **receipt), range(4)))
        self.assertEqual([x["value"] for x in results if "value" in x], [proof["entry"]])
        self.assertNotIn("fixture-no-release", str(results))
        self.assertEqual(self.agent("handoff", **args)["status"], "pending")
        req = self.manager.view()["pending"][0]
        self.owner("handoff_once", **dict(proof, id=req["id"]))
        with patch("joongi_hub.secret_manager.time.time", return_value=time.time() + 61):
            self.assertFalse(self.manager.view()["pending"])
            self.assertFalse(self.manager.pending)

    def test_approval_status_tracks_suspension_without_consuming_grant(self):
        self.mode("away")
        receipt = self.agent("request", **self.credential)["request_id"]
        self.owner("approve", id=digest(receipt), lifetime="session", max_uses=2)
        for mode, status in (("paused", "paused"), ("manual", "approval_required")):
            self.mode(mode)
            self.assertEqual(self.agent("status", request_id=receipt)["status"], status)
            with self.assertRaises(RpcError):
                self.agent("use", request_id=receipt, operation_id="valid-id")
        self.mode("auto")
        restored = self.agent("status", request_id=receipt)
        self.assertEqual((restored["status"], restored["remaining"]), ("approved", 2))

    def test_away_request_survives_switch_to_manual_without_repeat_permission(self):
        config = {"id": "issues", "transport": "http", "policy": {}}
        tool = {"name": "get_issue", "annotations": {"readOnlyHint": True}}
        policy = self.hub.tool_policy

        def call(**kwargs):
            policy.authorize(config, tool, {"issue": "123"}, actor="a", **kwargs)

        self.mode("away")
        with self.assertRaises(RpcError) as held:
            call()
        ticket = held.exception.data["approval_id"]
        self.assertTrue(policy.get(ticket)["repeatable"])
        self.mode("manual")
        self.assertFalse(policy.get(ticket)["repeatable"])
        self.assertFalse(policy.list()[0]["repeatable"])
        with self.assertRaises(RpcError):
            policy.decide(ticket, True, "session")
        policy.decide(ticket, True)
        call(expected_approval=ticket)
        with self.assertRaises(RpcError) as again:
            call()
        self.assertNotEqual(ticket, again.exception.data["approval_id"])
        self.assertFalse(policy.grants())

    def test_pause_denial_and_account_change(self):
        self.mode("away")
        policy = self.hub.tool_policy
        config = {"id": "issues", "transport": "http", "policy": {"allowed_tools": ["*"]}}
        tool = {"name": "get_issue", "annotations": {"readOnlyHint": True}}

        def check(issue="101", actor="a", account="first"):
            policy.authorize(config, tool, {"issue": issue}, actor=actor, auth_epoch=account)

        def pending(**kwargs):
            with self.assertRaises(RpcError) as err:
                check(**kwargs)
            return err.exception.data["approval_id"]

        request = pending()
        with self.assertRaises(RpcError):
            policy.decide(request, True, "always")
        policy.decide(request, True, "exact_hour")
        check()
        self.assertEqual(policy.grants()[0]["remaining"], 19)
        policy.decide(pending(issue="102"), False)
        with self.assertRaisesRegex(RpcError, "거절"):
            check(issue="102")
        pending(actor="other")
        for _ in range(19):
            check()
        pending()
        self.assertFalse(policy.grants())
        pending(account="new")
        self.mode("paused")
        with self.assertRaisesRegex(RpcError, "중지"):
            check()
        self.assertEqual(execution.settings(self.hub.state_dir)["mode"], "paused")

    def test_replacement_directory_or_transport_invalidates_approval(self):
        from types import SimpleNamespace

        path = self.root / "reviews"
        path.mkdir()
        self.hub.projects.put({"id": "reviews", "root": str(path)})
        hub = self.hub.scoped("reviews")
        config = {"id": "remote", "transport": "http", "policy": {}}
        client = SimpleNamespace(config=config, transport=object())
        tool = {"name": "get_issue", "annotations": {"readOnlyHint": True}}

        def request():
            hub.tool_policy.authorize(
                config,
                tool,
                {"issue": "test"},
                actor="agent",
                target=hub.authorization_target(client, client.transport),
            )

        def held():
            with self.assertRaises(RpcError) as err:
                request()
            return err.exception.data["approval_id"]

        for replace in ("path", "transport"):
            hub.tool_policy.decide(held(), True, "exact_hour")
            request()
            request()
            if replace == "path":
                path.rename(self.root / "retired")
                path.mkdir()
            else:
                client.transport = object()
        held()

    def test_paused_calls_cannot_connect_or_fetch_external_resources(self):
        self.mode("paused")
        with (
            patch.object(self.hub, "probe") as connect,
            patch.object(self.hub, "require_remote_resource") as read,
        ):
            with self.assertRaisesRegex(RpcError, "중지"):
                self.hub.invoke("hub_connect", {"server": "example"}, actor="agent")
            with self.assertRaisesRegex(RpcError, "중지"):
                self.hub.remote_read("example", "mcp://example/document", "resources/read")
            connect.assert_not_called()
            read.assert_not_called()

    def test_mutable_host_no_autorun_even_with_an_old_preference(self):
        root = self.root / "app"
        root.mkdir()
        self.hub.projects.put({"id": "app", "root": str(root)})
        hub = self.hub.scoped("app")
        hub.secret_manager.manage({"profile": "app", "action": "enable"})
        code = root / "helpers.py"
        code.write_text("name='one'")
        (root / "main.py").write_text("import helpers")
        env = hub.environments

        def manage(action, **data):
            return env.manage({"profile": "app", "action": action, "preset": "dev", **data})

        entry = {
            "command": [sys.executable, "main.py"],
            "mode": "process",
            "auto": True,
            "remember": True,
            "variables": {"TOKEN": {"source": "hub://global/billing/key"}},
        }
        manage("configure", **entry)
        state = hub.secret_manager.state()
        item = state["environments"]["dev"]
        item["auto"] = True
        hub.secret_manager.commit(state, "legacy")
        self.assertFalse(env.call({"action": "inspect"}, "agent", False)["presets"]["dev"]["auto"])
        self.assertEqual(env.call({"action": "run"}, "agent", False)["status"], "approval_required")
        ticket = env.call({"action": "prepare"}, "agent", False)["request_id"]
        manage("allow", ref=item["ref"], id=digest(ticket))
        code.write_text("name='two'")
        with (
            patch.object(self.manager, "open_saved") as reveal,
            patch("joongi_hub.project_env.spawn") as spawn,
        ):
            with self.assertRaisesRegex(RpcError, "프로젝트 설정"):
                env.call({"action": "run", "request_id": ticket}, "agent", False)
            reveal.assert_not_called()
            spawn.assert_not_called()
