"""Trust-boundary tests with fake profiles, synthetic secrets and no actual network."""

import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from joongi_hub import connection_transfer, environment, execution, secret_use, tool_policy
from joongi_hub.errors import RpcError
from joongi_hub.host_approval import HostApprovals
from joongi_hub.secret_manager import digest
from joongi_hub.service import Hub
from joongi_hub.upstream import MODERN, HttpTransport
from tests.fixtures.credential_store import test_store as fake_store
from tests.test_projects import skill


def tool(message):
    return json.loads(message["result"]["content"][0]["text"])


def request(name, args, modern=False):
    params = {"name": name, "arguments": args}
    if modern:
        params["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": MODERN,
            "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
        }
    return {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": params}


def accept(**fields):
    return {"action": "accept", "content": {"request_0": True, **fields}}


def reply(message, response, answer=None):
    data = response["result"]
    key = next(iter(data["inputRequests"]))
    return {
        **message,
        "id": 9,
        "params": {
            **message["params"],
            "inputResponses": {key: answer or accept()},
            "requestState": data["requestState"],
        },
    }


class HostReview(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        skill(self.root / "source/skills", "demo", "release one")
        self.hub = Hub(
            self.root / "source/skills", self.root / "state", credential_store_factory=fake_store
        )
        self.addCleanup(self.hub.close)
        self.home = self.root / "home"
        (self.home / ".codex").mkdir(parents=True)
        self.hub.skill_manager.home = self.home
        self.browser = Mock(return_value={"browser_opened": True})
        self.hub.agent_panels.open = self.browser
        self.ctx = {
            "owner": "agent-a",
            "profile": "global",
            "local_owner": True,
            "ready": True,
            "capabilities": {"elicitation": {"form": {}}},
            "version": "2025-11-25",
        }
        self.router = HostApprovals()
        self.channel = Mock()
        self.channel.ask.return_value = accept()
        self.saved = {
            "kind": "api_key",
            "alias": "billing",
            "target": "https://example.org/status",
            "mode": "https",
        }
        self.check = {"action": "request", "kind": "api_key", "alias": "billing"}
        self.reg = {"server": "docs", "url": "https://example.org/mcp", "auth": "oauth"}
        self.hub.secret_manager.manage({"profile": "global", "action": "enable"})
        self.save()

    def save(self):
        manager = self.hub.secret_manager
        old = manager.state()["saved"].get("billing", {})
        manager.manage(
            {
                "profile": "global",
                "action": "save",
                **self.saved,
                "values": {"key": "synthetic-private-value"},
                "version": old.get("ref"),
            }
        )

    def project(self):
        path = self.root / "project"
        path.mkdir()
        self.hub.projects.put({"id": "demo", "root": str(path), "common_skills": ["demo"]})
        project = self.hub.scoped("demo")
        project.secret_manager.manage({"profile": "demo", "action": "enable"})
        return project

    def send(self, message, hub=None, ctx=None):
        hub = hub or self.hub
        context = {**self.ctx, "profile": hub.profile_id, **(ctx or {})}
        return self.router.exchange(hub, context, message, hub.rpc, self.channel)

    def plan(self):
        return tool(self.send(request("hub_skills_plan", {"names": ["demo"], "agents": ["codex"]})))

    def test_plan_requires_explicit_targets_and_no_root(self):
        for args in (
            {"names": ["demo"]},
            {"agents": ["codex"]},
            {"agents": [], "names": ["demo"]},
            {"agents": ["codex"], "names": ["demo"], "root": str(self.root)},
        ):
            self.assertIn("error", self.send(request("hub_skills_plan", args)))
        self.channel.ask.assert_not_called()

    def test_skill_requires_owner_click_not_a_plan_or_an_argument(self):
        plan = self.plan()
        args = {"plan_id": plan["id"]}
        with self.assertRaises(RpcError):
            self.hub.skill_manager.apply(plan["id"])
        for who, fields in [("agent-b", args), ("agent-a", {**args, "approved": True})]:
            self.assertIn(
                "error", self.send(request("hub_skills_apply", fields), ctx={"owner": who})
            )
        self.assertFalse(self.channel.ask.called)
        apply = request("hub_call", {"name": "hub_skills_apply", "arguments": args})
        self.assertEqual(tool(self.send(apply))["status"], "applied")
        self.assertTrue((self.home / ".agents/skills/demo/SKILL.md").is_file())
        self.assertIn("error", self.send(apply))
        self.browser.assert_not_called()
        self.channel.ask.assert_called_once()
        form = self.channel.ask.call_args.args[0]
        self.assertIn("codex", form["message"])
        self.assertNotIn("session", form["requestedSchema"]["properties"])

    def test_2026_skill_review_is_single_use_and_checks_snapshot(self):
        plan = self.plan()
        call = request("hub_skills_apply", {"plan_id": plan["id"]}, True)
        pending = self.send(call)
        answer = reply(call, pending)
        path = self.hub.skill_manager.directory / "plans" / plan["id"] / "plan.json"
        data = json.loads(path.read_bytes())
        data["version"] = "changed"
        path.write_text(json.dumps(data))
        self.assertIn("error", self.send(answer))
        self.assertIn("error", self.send(answer))
        self.assertFalse((self.home / ".agents/skills/demo").exists())

    def test_registration_dns_and_login_only_after_owner_decision(self):
        call = request("hub_connect", self.reg, True)
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("1.1.1.1", 443))]) as resolve:
            pending = self.send(call)
            resolve.assert_not_called()
            self.assertEqual(pending["result"]["resultType"], "input_required")
            approved = reply(call, pending)
            self.assertEqual(tool(self.send(approved))["status"], "registered")
            self.assertIn("error", self.send(approved))
            self.assertIn("error", self.send(call))
        self.assertEqual(self.hub.registry.list()[0]["auth"], {"type": "oauth"})
        self.assertEqual(self.hub.clients, {})
        self.browser.assert_not_called()

    def test_registration_rejects_commands_auth_values_and_nonpublic_addresses(self):
        for fields in (
            {"url": "http://localhost"},
            {"url": "https://example.org/mcp?t=bad"},
            {"command": "run"},
            {"headers": {"Authorization": "DEMO"}},
            {"approved": True},
        ):
            self.assertIn("error", self.send(request("hub_connect", {**self.reg, **fields})))
        self.channel.ask.assert_not_called()
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]):
            self.assertIn("error", self.send(request("hub_connect", self.reg)))
        self.assertEqual(self.hub.registry.list(), [])

    def test_unsupported_client_has_one_web_review_and_cannot_force_a_decision(self):
        call = request("hub_connect", self.reg)
        result = tool(self.send(call, ctx={"capabilities": {}}))
        key = result["approval_id"]
        status = request("hub_approval_status", {"approval_id": key})
        self.assertEqual(tool(self.send(status, ctx={"owner": "other"}))["status"], "unavailable")
        self.assertEqual(tool(self.send(call, ctx={"capabilities": {}}))["approval_id"], key)
        self.browser.assert_called_once()
        self.assertEqual(tool(self.send(status))["status"], "pending")
        self.hub.owner_reviews.decide(key, False)
        self.assertEqual(tool(self.send(status))["status"], "denied")
        self.assertEqual(tool(self.send(call))["status"], "denied")
        self.channel.ask.assert_not_called()

    def test_raw_http_capability_has_no_native_authority(self):
        ctx = {**self.ctx, "local_owner": False, "owner": "private-http"}
        call = request("hub_connect", self.reg, True)
        out = tool(self.hub.rpc(call, ctx))
        self.assertEqual(out["status"], "pending")
        self.assertNotIn("host_review", out)
        call["params"].update(inputResponses={"confirm": accept()}, requestState="made-up")
        self.assertIn("error", self.hub.rpc(call, ctx))
        self.assertFalse(self.hub.registry.list())
        self.assertFalse(self.browser.called)
        self.hub.close_session("private-http")
        self.assertFalse(self.hub.owner_reviews.list())

    def test_2026_changed_arguments_session_and_stale_response_do_not_register(self):
        for i, change in enumerate(("args", "owner", "expiry", "paused", "response")):
            call = request("hub_connect", {**self.reg, "server": f"demo{i}"}, True)
            pending = self.send(call)
            answer = reply(call, pending)
            ctx = {}
            if change == "args":
                answer["params"]["arguments"] = {**self.reg, "server": "other"}
            if change == "owner":
                ctx = {"owner": "other"}
            if change == "expiry":
                with patch(
                    "joongi_hub.host_approval.time.monotonic", return_value=time.monotonic() + 51
                ):
                    self.assertIn("error", self.send(answer))
                continue
            if change == "paused":
                execution.change(self.hub.state_dir, "paused", 0)
            if change == "response":
                answer["params"]["inputResponses"] = {"made-up": accept()}
            self.assertIn("error", self.send(answer, ctx=ctx))
            if change == "paused":
                execution.change(self.hub.state_dir, "auto", 1)
        self.assertFalse(self.hub.registry.list())

    def test_no_duplicate_execution_when_web_and_native_race(self):
        call = request("hub_skills_apply", {"plan_id": self.plan()["id"]}, True)
        answer = reply(call, self.send(call))
        key = self.hub.owner_reviews.list()[0]["id"]

        def browser():
            try:
                return self.hub.owner_reviews.decide(key, True)["status"]
            except RpcError:
                return "stale"

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(browser)
            second = pool.submit(self.send, answer)
            response = second.result()
            statuses = [
                first.result(),
                "stale" if "error" in response else tool(response)["status"],
            ]
        self.assertCountEqual(statuses, ["applied", "stale"])
        self.assertEqual(self.hub.owner_reviews.list(), [])

    def test_check_session_keeps_raw_keys_out_of_forms_results_and_audit(self):
        self.channel.ask.return_value = accept(session=True)
        call = request("hub_secret", self.check)
        first = tool(self.send(call))
        second = tool(self.send(call))
        self.assertEqual(first["request_id"], second["request_id"])
        self.assertEqual(first["arguments"], second["arguments"])
        self.assertEqual(first["remaining"], 20)
        self.channel.ask.assert_called_once()
        self.assertIn(self.saved["target"], self.channel.ask.call_args.args[0]["message"])
        use = request(
            "hub_secret",
            {"action": "use", "request_id": first["request_id"], "operation_id": "check-operation"},
        )
        with patch.object(secret_use, "use", return_value={"ok": True}) as execute:
            self.assertEqual(tool(self.send(use, ctx={"owner": "other"}))["status"], "unavailable")
            self.assertEqual(tool(self.send(use))["status"], "completed")
            self.assertTrue(tool(self.send(use))["duplicate"])
            execute.assert_called_once()
        self.assertNotIn(
            "synthetic-private-value",
            str(
                [
                    first,
                    second,
                    self.channel.ask.call_args,
                    self.hub.secret_manager.state()["history"],
                ]
            ),
        )
        self.browser.assert_not_called()

    def test_project_global_check_is_pinned_and_never_uses_local_alias(self):
        project = self.project()
        project.secret_manager.manage(
            {"profile": "demo", "action": "save", **self.saved, "values": {"key": "project-only"}}
        )
        call = request("hub_secret", {**self.check, "scope": "global"}, True)
        form = self.send(call, project)
        self.assertNotIn("synthetic-private-value", str(form))
        first = tool(self.send(reply(call, form, accept(session=True)), project))
        self.assertEqual(first["status"], "approved")
        use = request(
            "hub_secret",
            {"action": "use", "request_id": first["request_id"], "operation_id": "project-check1"},
        )
        with patch.object(secret_use, "use", return_value={"ok": True}) as execute:
            self.assertEqual(tool(self.send(use, project))["status"], "completed")
            self.assertEqual(execute.call_args.args[-1], {"key": "synthetic-private-value"})
            event = project.secret_manager.state()["history"][-1]
            self.assertEqual(
                (event["event"], event["source"], event["lifetime"]),
                ("check_completed", "global", "session"),
            )
            self.assertEqual(set(event), {"time", "source", "alias", "event", "lifetime"})
            self.save()
            use["params"]["arguments"]["operation_id"] = "project-check2"
            self.assertEqual(tool(self.send(use, project))["status"], "unavailable")
            execute.assert_called_once()
        self.assertEqual(project.secret_manager.state()["saved"]["billing"]["mode"], "https")

    def test_manual_denial_and_away_do_not_open_other_windows(self):
        execution.change(self.hub.state_dir, "manual", 0)
        self.channel.ask.return_value = {"action": "decline"}
        call = request("hub_secret", self.check)
        self.assertEqual(tool(self.send(call))["status"], "denied")
        self.assertEqual(tool(self.send(call))["status"], "denied")
        self.assertNotIn(
            "session", self.channel.ask.call_args.args[0]["requestedSchema"]["properties"]
        )
        execution.change(self.hub.state_dir, "away", 1)
        self.assertEqual(tool(self.send(request("hub_connect", self.reg)))["status"], "pending")
        self.channel.ask.assert_called_once()
        self.browser.assert_not_called()

    def test_missing_input_handoff_and_docker_review_remain_in_web(self):
        self.save_image()
        for args in (
            {**self.check, "alias": "missing"},
            {**self.check, "alias": "image"},
            {
                **self.check,
                "action": "handoff",
                "purpose": "explicit user delivery",
                "field": "key",
            },
        ):
            result = tool(self.send(request("hub_secret", args)))
            self.assertTrue(result["browser_opened"])
            self.assertEqual(result["status"], "pending")
            self.assertNotIn("value", result)
        self.channel.ask.assert_not_called()

    def save_image(self):
        self.hub.secret_manager.manage(
            {
                "profile": "global",
                "action": "save",
                **self.saved,
                "alias": "image",
                "values": {"key": "dummy-only"},
                "mode": "docker",
                "target": "sha256:" + "a" * 64,
            }
        )

    def test_cancelled_secret_prompt_never_issues_a_lease(self):
        self.channel.ask.return_value = {"action": "cancel"}
        self.assertEqual(tool(self.send(request("hub_secret", self.check)))["status"], "denied")
        self.assertEqual(self.hub.secret_manager.state()["leases"], {})

    def test_unanswered_secret_may_be_reviewed_in_web_without_reprompt(self):
        self.channel.ask.return_value = None
        call = request("hub_secret", self.check)
        pending = tool(self.send(call))
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(tool(self.send(call))["request_id"], pending["request_id"])
        self.hub.secret_manager.manage(
            {"profile": "global", "action": "approve", "id": digest(pending["request_id"])}
        )
        status = tool(
            self.send(
                request("hub_secret", {"action": "status", "request_id": pending["request_id"]})
            )
        )
        self.assertEqual(status["remaining"], 1)
        repeated = tool(
            self.send(
                request("hub_secret", {"action": "status", "request_id": pending["request_id"]})
            )
        )
        self.assertEqual(status["arguments"], repeated["arguments"])
        with patch.object(secret_use, "use", return_value={"ok": True}) as execute:
            for approved in (status, repeated):
                call = request(approved["next_tool"], approved["arguments"])
                self.assertEqual(tool(self.send(call))["status"], "completed")
            execute.assert_called_once()
        self.channel.ask.assert_called_once()
        self.browser.assert_not_called()

    def test_reinitialization_and_cancellation_invalidate_open_forms(self):
        for method in ("notifications/cancelled", "initialize"):
            call = request(
                "hub_connect", {**self.reg, "server": "a" if method == "initialize" else "b"}, True
            )
            pending = self.send(call)
            self.send({"jsonrpc": "2.0", "method": method, "id": 15, "params": {"requestId": 5}})
            self.assertIn("error", self.send(reply(call, pending)))
            self.assertEqual(self.hub.owner_reviews.list(), [])
        self.assertFalse(self.hub.registry.list())

    def test_direct_http_and_task_metadata_cannot_trigger_app_authority(self):
        for modern in (False, True):
            call = request("hub_connect", {**self.reg, "server": "docs" + str(int(modern))}, modern)
            ctx = {"local_owner": False, "owner": "session-http"}
            self.assertNotIn("host_review", tool(self.send(call, ctx=ctx)))
            call["params"]["task"] = {}
            self.assertIn("error", self.send(call))
            wrapped = request(
                "hub_call", {"name": "hub_connect", "arguments": self.reg, "approved": True}, modern
            )
            self.assertIn("error", self.send(wrapped))
        self.channel.ask.assert_not_called()
        self.assertFalse(self.hub.registry.list())

    def test_registration_keeps_public_address_constraint_after_import(self):
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("1.1.1.1", 443))]):
            self.assertEqual(
                tool(self.send(request("hub_connect", self.reg)))["status"], "registered"
            )
            export = connection_transfer.export_connections(self.hub.registry)["file"]
            config = connection_transfer.import_connections(export)[0]
        self.assertTrue(config["public_only"])
        with (
            patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("10.1.2.3", 443))]),
            patch("socket.socket.connect") as connect,
            self.assertRaises(RpcError),
        ):
            HttpTransport(config).exchange({"method": "initialize", "params": {}})
        connect.assert_not_called()

    def test_repeated_read_ignores_compound_tools_and_write_operations(self):
        read = {"name": "get_record", "annotations": {"readOnlyHint": True}}
        config = {"auth": {"type": "bearer"}}
        self.assertTrue(tool_policy.ToolPolicy.eligible(config, read))
        for name in ("get_transfer", "list-checkout", "read-write", "search-delete", "get_send"):
            self.assertFalse(tool_policy.ToolPolicy.eligible(config, {**read, "name": name}))
        for args in (
            {"action": "send"},
            {"nested": [{"method": "POST"}]},
            {"query": "mutation CreateThing { ... }"},
            {"q": "DELETE FROM records"},
            {"payload": {"command": "update"}},
            {"script": "run"},
        ):
            self.assertFalse(tool_policy.simple_read(args))
        self.assertTrue(tool_policy.simple_read({"query": "software release notes"}))

    def isolated(self, project, backend="compose", source="hub://global/billing/key", command=None):
        preset = {
            "backend": backend,
            "kind": "job",
            "components": {"app": {"image": "fixture@sha256:" + "a" * 64}},
        }
        if command:
            preset["components"]["app"]["command"] = command
        if backend == "k3s":
            preset.update(
                kubeconfig=str(self.root / "test-config"),
                context="cluster",
                namespace="joongi-test",
            )
        else:
            preset["docker_socket"] = str(self.root / "fixture.sock")
        with patch("joongi_hub.workspace.kube_credentials", return_value=("0" * 64, None)):
            project.workspace.configure(project.project, {"presets": {"verify": preset}})
        manager = project.environments
        manager.manage(
            {
                "action": "configure",
                "profile": "demo",
                "preset": "verify",
                "mode": backend,
                "variables": {"TOKEN": {"source": source}},
                "remember": True,
                "auto": True,
                "command": [],
                "workspace_revision": environment.configuration_id(manager.presets()["verify"]),
            }
        )
        return request("hub_environment", {"action": "prepare", "preset": "verify"}, True)

    def test_approved_isolated_job_does_not_run_or_release_secret_on_review(self):
        project = self.project()
        call = self.isolated(project)
        pending = self.send(call, project)
        self.assertNotIn("synthetic-private-value", str(pending))
        self.assertIn("global/billing/key", str(pending))
        self.assertIn("fixture@sha256", str(pending))
        receipt = tool(self.send(reply(call, pending, accept(session=True)), project))
        self.assertEqual((receipt["status"], receipt["remaining"]), ("approved", 20))
        self.assertNotIn("synthetic-private-value", str(receipt))
        self.assertIn("error", self.send(reply(call, pending), project))
        self.assertEqual(tool(self.send(call, project))["remaining"], 20)
        with project.workspace.db(write=False) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_isolated_k3s_changed_key_and_denied_requests_issue_no_grant(self):
        project = self.project()
        call = self.isolated(project, "k3s")
        pending = self.send(call, project)
        self.assertIn("cluster/joongi-test", str(pending))
        self.save()
        self.assertIn("error", self.send(reply(call, pending), project))
        self.assertFalse(project.secret_manager.state().get("execution_grants"))

    def test_isolated_job_denial_blocks_resubmission(self):
        project = self.project()
        call = self.isolated(project)
        pending = self.send(call, project)
        result = tool(self.send(reply(call, pending, {"action": "decline"}), project))
        self.assertEqual(result["status"], "denied")
        self.assertEqual(tool(self.send(call, project))["status"], "denied")
        self.assertFalse(project.secret_manager.state().get("execution_grants"))

    def test_changed_command_or_bindings_keep_web_review(self):
        project = self.project()
        call = self.isolated(project, command=["original"])
        with patch.object(environment, "open_review", return_value=True) as opened:
            self.assertTrue(tool(self.send(call, project))["browser_opened"])
            call["params"]["arguments"]["bindings"] = {"OTHER": "input"}
            self.assertTrue(tool(self.send(call, project))["browser_opened"])
            self.assertEqual(opened.call_count, 2)
        self.assertFalse(project.secret_manager.state().get("execution_grants"))

    def test_live_dotenv_cannot_use_app_approval(self):
        project = self.project()
        (self.root / "project" / ".env").write_text("TOKEN=live-only\n")
        call = self.isolated(project, source="dotenv-live")
        with patch.object(environment, "open_review", return_value=True):
            self.assertTrue(tool(self.send(call, project))["browser_opened"])
        self.assertFalse(project.secret_manager.state().get("execution_grants"))

    def test_denial_survives_normalization_release_and_wrapped_retry(self):
        self.channel.ask.return_value = {"action": "decline"}
        call = request("hub_secret", self.check)
        self.assertEqual(tool(self.send(call))["status"], "denied")
        key = next(iter(self.hub.secret_manager.pending.values()))["receipt"]
        release = request("hub_secret", {"action": "release", "request_id": key})
        self.assertEqual(tool(self.send(release))["status"], "denied")
        wrapper = {
            "name": "hub_secret",
            "arguments": {**self.check, "mode": "https", "lifetime": "once"},
        }
        self.assertEqual(tool(self.send(request("hub_call", wrapper)))["status"], "denied")
        self.channel.ask.assert_called_once()

    def test_once_only_does_not_adopt_a_broader_pending_request(self):
        call = request("hub_secret", self.check, True)
        form = self.send(call)
        strict = request("hub_secret", {**self.check, "lifetime": "once"}, True)
        conflict = tool(self.send(strict))
        self.assertEqual(conflict["status"], "conflict")
        self.assertNotIn("request_id", conflict)
        once = tool(self.send(reply(call, form)))
        self.assertEqual(tool(self.send(strict))["request_id"], once["request_id"])
        self.assertEqual(len(self.hub.secret_manager.state()["leases"]), 1)

    def test_shared_denial_and_release_record_source_without_false_grant(self):
        project = self.project()
        manager = project.secret_manager
        call = request("hub_secret", {**self.check, "scope": "global"})
        for via_app in (True, False):
            result = tool(self.send(call, project))
            receipt = result["request_id"]
            if via_app:
                release = request("hub_secret", {"action": "release", "request_id": receipt})
                self.assertEqual(tool(self.send(release, project))["status"], "released")
            else:
                manager.manage({"profile": "demo", "action": "release", "id": digest(receipt)})
            event = manager.state()["history"][-1]
            self.assertEqual(
                (event["event"], event["source"], event["lifetime"]), ("release", "global", "once")
            )
        self.channel.ask.return_value = {"action": "decline"}
        self.assertEqual(tool(self.send(call, project))["status"], "denied")
        event = manager.state()["history"][-1]
        self.assertEqual((event["event"], event["source"]), ("deny", "global"))
        self.assertEqual(set(event), {"event", "alias", "time", "source"})

    def test_vault_error_caches_not_started_without_retrying_the_provider(self):
        decision = tool(self.send(request("hub_secret", self.check)))
        use = request("hub_secret", decision["arguments"])
        with (
            patch.object(self.hub.secret_manager, "open_saved", side_effect=OSError) as unlock,
            patch.object(secret_use, "use") as check,
        ):
            self.assertEqual(self.send(use)["error"]["code"], -32045)
            duplicate = tool(self.send(use))
            self.assertTrue(duplicate["duplicate"])
            self.assertEqual(duplicate["execution"], "not_started")
            self.assertEqual(
                self.hub.secret_manager.state()["history"][-1]["event"], "check_blocked"
            )
            unlock.assert_called_once()
            check.assert_not_called()

    def test_post_unlock_rechecks_mode_before_contacting_provider(self):
        project = self.project()
        call = request("hub_secret", {**self.check, "scope": "global"}, True)
        decision = tool(
            self.send(reply(call, self.send(call, project), accept(session=True)), project)
        )
        original = self.hub.secret_manager.open_saved

        def pause(grant):
            value = original(grant)
            execution.change(project.state_dir, "paused", 0)
            return value

        with (
            patch.object(self.hub.secret_manager, "open_saved", side_effect=pause),
            patch.object(secret_use, "use") as check,
        ):
            result = tool(self.send(request("hub_secret", decision["arguments"]), project))
            self.assertEqual(result["execution"], "not_started")
            check.assert_not_called()
            self.assertEqual(
                project.secret_manager.state()["history"][-1]["event"], "check_blocked"
            )

    def test_compose_approval_omits_aliases_from_inspection_and_requires_new_key_review(self):
        project = self.project()
        call = self.isolated(project)
        inspection = tool(self.send(request("hub_environment", {"action": "inspect"}), project))
        self.assertNotIn("fixed_sources", str(inspection))
        self.assertNotIn("global/billing", str(inspection))
        form = self.send(call, project)
        self.save()
        self.assertIn("error", self.send(reply(call, form), project))
        with patch.object(environment, "open_review", return_value=True):
            self.assertTrue(tool(self.send(call, project))["browser_opened"])

    def test_legacy_initialize_after_modern_unnegotiated_session_releases_previous_scope(self):
        from joongi_hub.workspace_sessions import Session, current

        previous = Session(self.hub.workspace, pure_stdio=True)
        token = current.set(previous)
        try:
            context = {"owner": "first", "local_owner": True, "profile": "global"}
            call = request("hub_connect", self.reg, True)
            call["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"] = {}
            self.router.exchange(self.hub, context, call, self.hub.rpc, self.channel)
            self.assertTrue(self.hub.owner_reviews.list())
            start = {"jsonrpc": "2.0", "id": 4, "method": "initialize", "params": {}}
            self.router.exchange(self.hub, context, start, self.hub.rpc, self.channel)
            self.assertTrue(previous.done.is_set())
            self.assertFalse(self.hub.owner_reviews.list())
            self.assertNotEqual(context["owner"], "first")
            self.assertNotEqual(current.get().id, previous.id)
            self.assertTrue(current.get().pure_stdio)
        finally:
            current.get().close()
            current.reset(token)

    def test_task_polling_can_only_auto_open_one_window(self):
        from joongi_hub.__main__ import _bridge_exchange

        bridge = Mock(version="2025-11-25")
        bridge.exchange.side_effect = lambda msg: {
            "result": {
                "_meta": {
                    "joongi-hub/approval-wait": {"approval_id": "a" * 40, "status": "pending"}
                }
            }
        }
        query = {"jsonrpc": "2.0", "id": 1, "method": "tasks/get", "params": {"taskId": "waiting"}}
        with patch.object(
            self.hub.agent_approvals, "request", return_value={"browser_opened": False}
        ) as panel:
            for _ in range(3):
                response = _bridge_exchange(self.hub, bridge, "global", query, self.ctx)
                data = response["result"]["_meta"]["joongi-hub/approval-wait"]
                self.assertEqual(data["arguments"], {"taskId": "waiting"})
            panel.assert_called_once()

    def test_device_verification_respects_public_only(self):
        from joongi_hub.auth import browser_endpoint

        with patch(
            "joongi_hub.upstream.validate_url", return_value=[(2, 1, 6, "", ("127.0.0.1", 80))]
        ):
            with self.assertRaises(RpcError):
                browser_endpoint("http://127.0.0.1/verify", {"public_only": True})
