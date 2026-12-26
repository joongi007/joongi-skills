"""End-to-end owner review, per-session receipt, registration and process boundaries."""

import io
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from joongi_hub.__main__ import serve_stdio
from joongi_hub.errors import RpcError
from joongi_hub.project_env import entry_script
from joongi_hub.project_setup import TOOL, TTL
from joongi_hub.server import SESSION_IDLE, HubServer
from joongi_hub.service import Hub
from tests.fixtures.credential_store import test_store as fake_store
from tests.test_projects import skill


class ProjectSetupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.root = base / "Demo Project"
        self.root.mkdir()
        self.main = self.root / "main.py"
        self.main.write_text("from pathlib import Path\nPath('ran').touch()\n")
        self.mark = self.root / "ran"
        skill(base / "skills", "one", "First")
        skill(base / "skills", "two", "Second")
        self.hub = Hub(base / "skills", base / "state", credential_store_factory=fake_store)
        self.addCleanup(self.hub.close)
        self.flow = self.hub.project_setup
        self.flow.wait_seconds = 0
        self.opened = patch.object(
            self.hub.agent_panels, "open", return_value={"browser_opened": True}
        )
        self.panel = self.opened.start()
        self.addCleanup(self.opened.stop)

    def propose(self, intent="run", *, owner="agent", local=True, **kw):
        response = self.flow.call(
            {"action": "propose", "intent": intent, "root": str(self.root), **kw}, owner, local
        )
        self.assertEqual(response["status"], "pending")
        self.assertNotIn(str(self.root), str(response))
        self.receipt = response["request_id"]
        self.meta = {"id": self.flow.view()["requests"][0]["id"], "profile": "global"}
        return response

    def review(self, **extra):
        info = self.flow.manage(dict(self.meta, action="review", **extra))
        self.payload = dict(self.meta, action="approve", revision=info["revision"])
        if info["intent"] != "preview":
            if not info["existing"]:
                self.payload.update(common_servers=info["servers"], common_skills=info["skills"])
            if info["intent"] == "run":
                self.payload["variables"] = {
                    v["name"]: {"source": v["source"]} for v in info["variables"]
                }
        return info

    def status(self, **changes):
        return self.flow.call(
            {"action": "status", "request_id": self.receipt, **changes}, "agent", True
        )

    def finish(self):
        for _ in range(8):
            result = self.status()
            if result["status"] not in ("running", "stopping"):
                return result
        self.fail("process did not finish")

    def key(self, *, alias="billing", vault=None, version=None):
        vault = vault or self.hub.secret_manager
        fields = dict(profile=vault.hub.profile_id)
        if version is None:
            vault.manage(dict(fields, action="enable"))
        vault.manage(
            dict(
                fields,
                action="save",
                version=version,
                alias=alias,
                mode="store",
                kind="api_key",
                values={"key": "fixture-test-value"},
            )
        )
        return vault.state()["saved"][alias]["ref"]

    def test_single_click_maps_keys_runs_and_keeps_receipt_after_dismissal(self):
        version = self.key()
        (self.root / ".env.example").write_text("BILLING_API_KEY=\nJWT_SECRET=\nEXTRA_KEY=\n")
        (self.root / ".env").write_text("OLD_KEY=private-dotenv\n")
        self.main.write_text(
            "import os\nfrom pathlib import Path\n"
            "assert os.environ['BILLING_API_KEY']=='fixture-test-value'\n"
            "assert len(os.environ['JWT_SECRET'])>=32 and 'OLD_KEY' not in os.environ\n"
            "assert os.environ['EXTRA_KEY']=='some-value'\n"
            "print(os.environ['EXTRA_KEY'])\nPath('ran').touch()\n"
        )
        with patch("joongi_hub.project_env.scan", side_effect=AssertionError):
            proposal = self.propose()
            self.assertEqual(proposal["request_id"], self.propose()["request_id"])
            self.panel.assert_called_once()
            self.assertNotIn("BILLING_API_KEY", str(self.flow.view()))
        plan = self.review()
        self.assertFalse(self.hub.projects.list() or self.mark.exists())
        self.assertNotIn(self.receipt, str(plan))
        self.assertEqual(plan["command"][-1], "main.py")
        values = self.payload["variables"]
        self.assertEqual(values["BILLING_API_KEY"]["source"], "hub://global/billing/key")
        self.assertEqual(values["OLD_KEY"]["source"], "omit")
        self.assertEqual(values["JWT_SECRET"]["source"], "generate")
        values["EXTRA_KEY"].update(value="some-value")
        approved = self.flow.manage(self.payload)
        self.assertEqual(approved["status"], "running")
        with self.assertRaises(RpcError):
            self.flow.manage(self.payload)
        result = self.finish()
        self.assertEqual((result["status"], result["exit_code"]), ("completed", 0))
        self.assertTrue(self.mark.exists())
        self.assertEqual(self.hub.profile_id, "global")
        child = self.hub.scoped("demo-project")
        self.assertFalse(child.secret_manager.state()["enabled"])
        self.assertFalse(child.environments.jobs or child.environments.results)
        for private in ("some-value", "fixture-test-value", "private-dotenv", version):
            self.assertNotIn(private, str([proposal, plan, approved, result, self.flow.view()]))
        self.flow.manage(dict(self.meta, action="dismiss"))
        self.assertEqual(self.flow.view()["requests"], [])
        self.assertEqual(self.status()["exit_code"], 0)
        self.assertEqual((self.root / ".env").read_text(), "OLD_KEY=private-dotenv\n")

    def test_preview_cannot_register_or_run_and_hides_input(self):
        res = self.propose("preview", estimate={"currency": "USD", "per_call": 0.07, "calls": 3})
        self.assertEqual(res["cost"]["estimate"]["estimated_total"], "0.21")
        plan = self.review()
        self.assertEqual(plan["estimate"], res["cost"]["estimate"])
        for kwargs in (
            {"command": [sys.executable, "main.py"]},
            {"common_servers": []},
            {"variables": {}},
        ):
            with self.assertRaises(RpcError):
                self.flow.manage(dict(self.payload, **kwargs))
        self.assertEqual(self.flow.manage(self.payload)["status"], "reviewed")
        self.assertFalse(self.hub.projects.list() or self.mark.exists())

    def test_register_only_infers_name_and_binds_current_selection(self):
        with patch("joongi_hub.project_env.scan", side_effect=AssertionError):
            self.propose("register")
            plan = self.review()
            self.assertNotIn("command", plan)
            self.payload["common_skills"] = ["one"]
            result = self.flow.manage(self.payload)
        self.assertEqual(result["status"], "registered")
        self.assertFalse(result["connection_changed"])
        skill(self.hub.common_skills.directory, "later", "Later")
        self.assertEqual(self.hub.projects.get("demo-project")["common_skills"], ["one"])
        self.assertFalse(self.mark.exists())

    def test_existing_settings_are_preserved_even_when_empty(self):
        self.hub.projects.put(
            {
                "id": "existing",
                "root": str(self.root),
                "skill_paths": [".claude/skills"],
                "common_servers": ["unavailable"],
            }
        )
        before = self.hub.projects.path.read_bytes()
        self.propose()
        self.assertTrue(self.review()["existing"])
        for key in ("common_skills", "common_servers"):
            with self.assertRaises(RpcError):
                self.flow.manage(dict(self.payload, **{key: []}))
        self.flow.manage(self.payload)
        self.assertEqual(self.finish()["status"], "completed")
        self.assertEqual(self.hub.projects.path.read_bytes(), before)

    def test_owner_input_validation_and_conflicting_keys(self):
        self.key()
        self.hub.projects.put({"id": "demo", "root": str(self.root)})
        self.key(vault=self.hub.scoped("demo").secret_manager)
        (self.root / ".env.example").write_text("BILLING_KEY=\nPATH=blocked\n")
        self.propose()
        plan = self.review()
        self.assertEqual(plan["blocked"], ["PATH"])
        self.assertEqual(self.payload["variables"]["BILLING_KEY"]["source"], "input")
        for bad in (
            {"source": "input"},
            {"source": "generate"},
            {"source": "hub://global/missing/key"},
            {"source": "input", "value": "a\0b"},
        ):
            with self.assertRaises(RpcError):
                self.flow.manage(dict(self.payload, variables={"BILLING_KEY": bad}))
        self.flow.manage(dict(self.meta, action="deny"))
        self.assertEqual(self.status()["status"], "denied")
        self.assertFalse(self.mark.exists())

    def test_changed_key_rejected_even_with_fallback(self):
        ref = self.key()
        (self.root / ".env").write_text("BILLING_KEY=dotenv-example\n")
        self.propose(bindings={"BILLING_KEY": "hub://global/billing/key?fallback=dotenv"})
        self.review()
        self.key(version=ref)
        with self.assertRaises(RpcError):
            self.flow.manage(self.payload)
        self.assertFalse(self.hub.projects.list() or self.mark.exists())

    def test_explicit_live_fallback_with_missing_alias_only(self):
        self.key()
        (self.root / ".env").write_text("API_KEY=dotenv-example\n")
        self.main.write_text("import os\nassert os.environ['API_KEY']=='dotenv-example'\n")
        self.propose(bindings={"API_KEY": "hub://global/missing/key?fallback=dotenv"})
        self.review()
        self.flow.manage(self.payload)
        self.assertEqual(self.finish()["status"], "completed")

    def test_script_changes_during_registration_do_not_launch(self):
        save = self.hub.projects.save_reviewed

        def during(*args):
            result = save(*args)
            self.main.write_text("raise RuntimeError('changed')\n")
            return result

        self.propose()
        self.review()
        with patch.object(self.hub.projects, "save_reviewed", side_effect=during):
            result = self.flow.manage(self.payload)
        self.assertTrue(result["registered"])
        self.assertFalse(result["started"])
        self.assertEqual(self.status()["status"], "failed")

    def test_package_labels_and_output_paths_are_not_entry_files(self):
        self.assertIsNone(entry_script(["npm", "run", "dev.js"]))
        self.assertIsNone(entry_script(["python", "-m", "app", "--output", "bundle.js"]))
        self.assertEqual(
            entry_script(["python", "-X", "dev", "./main.py", "--output", "bundle.js"]), "./main.py"
        )
        self.propose()
        self.review(command=[sys.executable, "main.py", "--output", "bundle.js"])
        self.assertFalse((self.root / "bundle.js").exists())
        self.assertFalse(self.mark.exists())

    def test_explicit_script_with_flags_or_subdirectories_is_rechecked(self):
        script = self.root / "src/main.py"
        script.parent.mkdir()
        script.write_text("pass")
        self.propose()
        for target, argument in (
            (self.main, "./main.py"),
            (script, "src/main.py"),
            (script, str(script)),
        ):
            with self.subTest(argument=argument):
                self.review(command=[sys.executable, "-u", argument])
                target.write_text(target.read_text() + "\n# edited")
                with self.assertRaises(RpcError):
                    self.flow.manage(self.payload)
        for argument in ["../other.py", str(self.root.parent / "other.py")]:
            with self.assertRaises(RpcError):
                self.review(command=[sys.executable, argument])
        self.assertEqual(self.status()["status"], "pending")
        self.assertFalse(self.hub.projects.list() or self.mark.exists())

    def test_receipt_survives_late_denial_preview_and_failed_save(self):
        for intent in ("register", "preview", "run"):
            self.propose(intent)
            self.review()
            until = self.flow.rows[self.meta["id"]]["deadline"]
            with patch("time.monotonic", return_value=until - 0.1):
                if intent == "register":
                    self.flow.manage(dict(self.meta, action="deny"))
                else:
                    with patch.object(self.hub.projects, "save_reviewed", side_effect=OSError()):
                        self.flow.manage(self.payload)
            with patch("time.monotonic", return_value=until + 5):
                self.assertEqual(
                    self.status()["status"],
                    {"register": "denied", "preview": "reviewed", "run": "failed"}[intent],
                )

    def test_result_retention_starts_at_exit_even_if_never_polled(self):
        self.propose()
        self.review()
        self.flow.manage(self.payload)
        job = self.flow.rows[self.meta["id"]]["job"]
        self.assertTrue(job["done"].wait(5))
        with patch("time.monotonic", return_value=job["finished_at"] + TTL + 2):
            with self.assertRaises(RpcError):
                self.status()
            self.assertFalse(self.flow.view()["requests"])

    def test_idle_http_session_is_reaped_without_a_follow_up_request(self):
        server = HubServer.__new__(HubServer)
        server.hub = self.hub
        server.next_reap = 0
        server.reaper = None
        server.session_lock = threading.RLock()
        idle = {
            "profile": "global",
            "last_used": time.monotonic() - SESSION_IDLE - 60,
            "owner": "agent",
        }
        server.sessions = {
            "first": idle,
            "busy": dict(idle, owner="busy", in_flight=1),
            "active": dict(idle, owner="active", last_used=time.monotonic()),
        }
        self.main.write_text("import time; time.sleep(60)")
        self.propose(local=False)
        self.review()
        self.flow.manage(self.payload)
        job = self.flow.rows[self.meta["id"]]["job"]
        server.service_actions()
        server.reaper.join(7)
        self.assertFalse(server.reaper.is_alive())
        self.assertTrue(job["done"].is_set())
        self.assertTrue(job["cancel"].is_set())
        self.assertEqual(set(server.sessions), {"active", "busy"})
        self.assertFalse(self.flow.view()["requests"])

    def test_failed_registration_reports_failure_without_launch(self):
        self.propose()
        self.review()
        with patch.object(self.hub.projects, "save_reviewed", side_effect=OSError("private")):
            self.flow.manage(self.payload)
        res = self.status()
        self.assertEqual(res["status"], "failed")
        self.assertFalse(res["registered"] or res["started"] or self.mark.exists())
        self.assertNotIn("private", str(res))

    def test_duplicate_root_and_changed_registration(self):
        self.propose()
        self.review()
        for key in ("a", "b"):
            self.hub.projects.put({"id": key, "root": str(self.root)})
            with self.assertRaises(RpcError):
                self.flow.manage(self.payload)
        with self.assertRaises(RpcError):
            self.review()
        self.hub.projects.delete("b")
        self.review()
        self.hub.projects.delete("a")
        self.hub.projects.put({"id": "a", "root": str(self.root)})
        with self.assertRaises(RpcError):
            self.flow.manage(self.payload)
        self.assertFalse(self.mark.exists())

    def test_owner_rejects_bad_input_and_scope_changes(self):
        current = dict(root=str(self.root), action="propose", intent="run")
        for extra in [
            {"root": "."},
            {"root": str(self.root / "..")},
            {"root": "//server/share"},
            {"command": ["anything"]},
            {"bindings": {"PATH": "input"}},
            {"bindings": {"TOKEN": "plain-value"}},
            {"bindings": {"TOKEN": "generate"}},
            {"intent": "approve"},
            {"intent": "register", "script": "main.py"},
            {"script": "../another.py"},
            {"script": "dev --force"},
            {"estimate": {"currency": "USD", "per_call": -1, "calls": 10}},
            {"estimate": {"currency": "KRW", "per_call": 0.1, "calls": True}},
        ]:
            with self.subTest(extra=extra), self.assertRaises(RpcError):
                self.flow.call(dict(current, **extra), "client", True)
        self.hub.projects.put({"id": "here", "root": str(self.root)})
        with self.assertRaises(RpcError):
            self.hub.scoped("here").project_setup.call(
                dict(current, root=str(self.root.parent)), "client", True
            )
        with self.assertRaises(RpcError):
            self.flow.call({"action": "propose", "intent": "register"}, "http-local", False)
        self.panel.assert_not_called()

    def test_session_owns_ticket_and_unscoped_status_is_unambiguous_only(self):
        response = self.propose()
        self.assertEqual(
            response["next_call"],
            {"name": TOOL, "arguments": {"action": "status", "request_id": self.receipt}},
        )
        check = {"action": "status"}
        self.assertEqual(self.flow.call(check, "agent", True)["status"], "pending")
        first = self.receipt
        for info, owner, local in [
            (check, "agent", False),
            (check, "other", True),
            (dict(check, request_id=first), "other", True),
            (dict(action="stop"), "agent", True),
            (dict(action="approve", request_id=first), "agent", True),
        ]:
            with self.assertRaises(RpcError):
                self.flow.call(info, owner, local)
        self.propose("preview")
        with self.assertRaises(RpcError):
            self.flow.call(check, "agent", True)
        self.flow.rows[self.meta["id"]]["deadline"] = time.monotonic() - 1
        with self.assertRaises(RpcError):
            self.status()
        self.assertFalse(self.hub.projects.list())

    def test_next_call_stays_bound_when_another_request_arrives_or_outlives_it(self):
        first = self.propose("register")["next_call"]["arguments"]
        first_key = self.meta["id"]
        self.propose("preview")
        self.assertEqual(self.flow.call(first, "agent", True)["intent"], "register")
        self.flow.rows[first_key]["deadline"] = time.monotonic() - 1
        with self.assertRaises(RpcError):
            self.flow.call(first, "agent", True)
        self.assertEqual(self.status()["intent"], "preview")

    def test_stateless_http_never_opens_window_or_grants_implicit_access(self):
        one = self.propose(owner="http-local", local=False)
        two = self.propose(owner="http-local", local=False)
        self.assertNotEqual(one["request_id"], two["request_id"])
        self.assertEqual(two["max_seconds"], 3600)
        self.panel.assert_not_called()
        self.assertNotIn(one["request_id"], str(self.flow.view()))
        with self.assertRaises(RpcError):
            self.flow.call({"action": "status"}, "http-local", False)

    def test_one_approval_under_race_and_cleanup_on_owner_loss(self):
        self.main.write_text("import time\ntime.sleep(20)\n")
        self.propose()
        self.review()

        def commit():
            try:
                return self.flow.manage(self.payload)["status"]
            except RpcError:
                return "blocked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: commit(), range(2)))
        self.assertCountEqual(results, ["running", "blocked"])
        child = self.hub.scoped("demo-project")
        self.assertEqual(len(child.environments.setup_jobs), 1)
        job = next(iter(child.environments.setup_jobs.values()))
        self.assertEqual(child.environments.jobs, {})
        self.flow.close("agent")
        self.assertFalse(child.environments.setup_jobs)
        self.assertIsNotNone(job["child"].poll())

    def test_stop_and_key_rotation(self):
        self.main.write_text("import time\ntime.sleep(20)\n")
        ref = self.key()
        self.propose(bindings={"BILLING_KEY": "hub://global/billing/key"})
        self.review()
        self.flow.manage(self.payload)
        self.key(version=ref)
        self.assertEqual(self.finish()["status"], "stopped")
        self.propose()
        self.review()
        self.flow.manage(self.payload)
        self.assertEqual(self.status(action="stop")["status"], "stopping")
        self.assertEqual(self.finish()["status"], "stopped")

    def test_project_launch_detects_package_scripts_and_supports_custom_command(self):
        (self.root / "package.json").write_text(
            json.dumps({"scripts": {"dev": "fake", "start": "fake"}})
        )
        self.propose()
        plan = self.review()
        self.assertEqual(plan["command"], ["npm", "run", "dev"])
        self.assertFalse(self.mark.exists())
        first = dict(self.payload)
        self.review(command=[sys.executable, "main.py"])
        with self.assertRaises(RpcError):
            self.flow.manage(first)
        self.flow.manage(self.payload)
        self.assertEqual(self.finish()["status"], "completed")

    def test_local_round_trip_returns_final_owner_result(self):
        self.flow.wait_seconds = 4
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(
                self.flow.call,
                {"action": "propose", "root": str(self.root), "intent": "run"},
                "agent",
                True,
            )
            for _ in range(100):
                rows = self.flow.view()["requests"]
                if rows:
                    break
                time.sleep(0.005)
            self.meta = {"id": rows[0]["id"], "profile": "global"}
            self.review()
            self.flow.manage(self.payload)
            result = pending.result(timeout=6)
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("next_call", result)
        self.assertEqual(result["bindings_scope"], "this_run_only")
        self.assertIn("종료 코드 0", result["next"])
        self.flow.manage(dict(self.meta, action="dismiss"))
        self.flow.wait_seconds = 0
        retry = self.propose()
        self.assertNotEqual(result["request_id"], retry["request_id"])
        self.assertEqual(len(self.flow.view()["requests"]), 1)

    def test_mcp_compact_full_and_no_tasks(self):
        ctx = {
            "owner": "agent",
            "profile": "global",
            "local_owner": True,
            "version": "2025-11-25",
            "ready": True,
        }

        def call(method, params):
            return self.hub.rpc(
                {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, ctx
            )

        tool = next(t for t in call("tools/list", {})["result"]["tools"] if t["name"] == TOOL)
        self.assertEqual(tool["execution"]["taskSupport"], "forbidden")
        self.assertIn("use only hub_project_setup", self.hub.session_instructions())
        self.assertEqual(tool["inputSchema"]["properties"]["intent"]["default"], "preview")
        self.assertIn("estimate", tool["inputSchema"]["properties"])
        request = {
            "name": TOOL,
            "arguments": {"action": "propose", "root": str(self.root), "intent": "register"},
        }
        wrapped = {"name": "hub_call", "arguments": request}
        for params in (request, wrapped):
            self.assertIn("error", call("tools/call", dict(params, task={})))
        self.panel.assert_not_called()
        config = self.hub.catalog_preferences.get()
        with patch.object(
            self.hub.catalog_preferences, "get", return_value={**config, "exposure": "compact"}
        ):
            self.assertNotIn(TOOL, [t["name"] for t in self.hub.tools()])
            instructions = self.hub.session_instructions()
            self.assertIn("use only hub_call", instructions)
            self.assertIn("Never call hub_project_setup directly", instructions)
            self.assertIn("even with cost", instructions)
            self.assertIn('intent="run"', instructions)
            self.assertIn("or nest hub_call", instructions)
            self.assertIn("never repeat propose", instructions.lower())
            listed = call(
                "tools/call",
                {
                    "name": "hub_search",
                    "arguments": {"query": TOOL, "kind": "tool", "detail": "full"},
                },
            )
            self.assertIn(TOOL, str(listed))
            response = json.loads(call("tools/call", wrapped)["result"]["content"][0]["text"])
            self.assertEqual(response["next_call"]["name"], "hub_call")
            status = call("tools/call", response["next_call"])
            self.assertEqual(
                json.loads(status["result"]["content"][0]["text"])["status"], "pending"
            )
            self.assertNotIn(str(self.root), str(status))
            self.assertNotIn(response["request_id"], str(status))
            self.assertIn("Never print IDs", str(status))

    def test_stdio_bridge_intercepts_both_versions_and_uses_actual_cwd(self):
        for version in ("2025-11-25", "2026-07-28"):
            observed = []
            close = self.hub.close_session

            def ending(owner, observed=observed, close=close):
                observed.extend(self.flow.view()["requests"])
                close(owner)

            args = {"name": TOOL, "arguments": {"action": "propose", "intent": "run"}}
            params = args if version.startswith("2025") else {"name": "hub_call", "arguments": args}
            msg = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {**params, "_meta": {"io.modelcontextprotocol/protocolVersion": version}},
            }
            incoming = io.TextIOWrapper(io.BytesIO((json.dumps(msg) + "\n").encode()))
            output = io.StringIO()
            with (
                patch("sys.stdin", incoming),
                patch("sys.stdout", output),
                patch.object(Path, "cwd", return_value=self.root),
                patch.object(self.hub, "close_session", side_effect=ending),
            ):
                serve_stdio(self.hub, SimpleNamespace(version=version))
            self.assertNotIn("error", json.loads(output.getvalue()))
            self.assertEqual(observed[0]["root"], str(self.root))
            self.assertFalse(self.flow.view()["requests"])
            self.assertNotIn(str(self.root), output.getvalue())
