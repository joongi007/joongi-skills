import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from joongi_hub import updates
from joongi_hub.errors import RpcError
from joongi_hub.service import Hub
from joongi_hub.upstream import MODERN
from scripts.install_manager import Installer, InstallError, RollbackError

REV = "a" * 40


class UpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.source = self.home / "repo"
        (self.home / ".codex").mkdir()
        skill = self.source / "skills" / "example"
        skill.mkdir(parents=True)
        self.skill = skill / "SKILL.md"
        self.skill.write_text("original")
        (self.source / "joongi_hub").mkdir()
        (self.source / "joongi_hub" / "__init__.py").write_text("")
        (self.source / "joongi_hub" / "__main__.py").write_text("")
        (self.source / "joongi_hub" / "update-policy.json").write_text("{}")
        self.dest = self.home / ".agents/skills/example/SKILL.md"
        self.inst = Installer(self.home, self.source)
        self.inst.install(["codex"])
        self.skill.write_text("new")
        self.hub = Mock()
        self.hub.agent_panels.open.return_value = {"browser_opened": True}
        self.u = updates.Updates(self.hub, self.home)
        self.latest = self.mock("latest", REV)
        self.bundle = self.mock("download_bundle", self.source)
        self.health = self.mock("health", None)
        self.peer = self.mock("windows_peer", {})

    def mock(self, method, result):
        p = patch.object(updates, method, return_value=result)
        self.addCleanup(p.stop)
        return p.start()

    def test_request_review_and_cache(self):
        self.assertEqual(self.u.call({"action": "status"})["mode"], "notify")
        self.latest.assert_not_called()
        self.u.check(daily=True)
        self.u.check(daily=True)
        self.latest.assert_called_once()
        self.assertEqual(self.u.call({"action": "request"}, True)["status"], "pending")
        self.hub.agent_panels.open.assert_called_once()
        self.bundle.assert_not_called()
        with self.assertRaises(RpcError):
            self.u.check(approval="b" * 40)
        self.assertEqual(self.u.check(approval=REV)["status"], "updated")
        self.assertEqual(self.bundle.call_args.kwargs["expected"], REV)
        self.assertEqual(self.bundle.call_args.args[0], updates.BASE)
        self.assertEqual(self.dest.read_text(), "new")
        self.assertEqual(self.u.check()["status"], "current")
        self.health.assert_called_once()

    def test_policy_cannot_be_set_by_agent(self):
        for args in [
            {"action": "apply"},
            {"action": "request", "url": "https://invalid.example"},
            {"action": "request", "mode": "auto"},
            {"action": "approve", "revision": REV},
        ]:
            with self.assertRaises(RpcError):
                self.u.call(args)
        self.u.mode("manual")
        self.u.check(daily=True)
        self.u.mode("pinned")
        self.assertEqual(self.u.call({"action": "request"})["status"], "pinned")
        self.latest.assert_not_called()

    def test_missing_registration_is_a_local_conflict_and_is_not_reinstalled(self):
        path = self.home / ".codex/config.toml"
        path.write_text('model="manual"\n')
        self.u.mode("auto")
        self.assertEqual(self.u.status()["agents"]["codex"], "local_conflict")
        self.assertEqual(self.u.check(daily=True)["status"], "partial")
        self.assertEqual(path.read_text(), 'model="manual"\n')
        self.assertEqual(self.u.status()["agents"]["codex"], "local_conflict")

    def test_replacing_a_release_or_reinstalling_clears_old_check_results(self):
        self.u.mode("auto")
        self.assertEqual(self.u.check(daily=True)["status"], "updated")
        manager = Installer(self.home, self.source)
        manager.manifest.pop("release_revision")
        manager.install(["codex"])
        self.assertEqual(self.u.status()["status"], "unchecked")
        self.assertNotIn("latest", self.u.status())
        Installer(self.home, self.source).uninstall()
        Installer(self.home, self.source).install(["codex"])
        self.assertEqual(self.u.status()["mode"], "notify")

    def test_automatic_cannot_register_agent(self):
        (self.home / ".claude").mkdir()
        self.u.mode("auto")
        self.u.call({"action": "check"})
        self.bundle.assert_not_called()
        outcome = self.u.call({"action": "request"})
        self.assertEqual(outcome["status"], "review")
        self.assertFalse((self.home / ".claude.json").exists())
        self.assertEqual(self.u.check(approval=REV)["status"], "updated")
        self.assertTrue((self.home / ".claude.json").is_file())

    def test_failed_health_rolls_back(self):
        self.health.side_effect = OSError("bad launch")
        self.u.mode("auto")
        self.assertEqual(self.u.check(daily=True)["status"], "install_failed")
        self.assertEqual(self.dest.read_text(), "original")
        self.assertNotIn("release_revision", json.loads(self.inst.manifest_path.read_bytes()))

    def test_verification_failure_and_changed_revision(self):
        self.u.check()
        self.latest.return_value = "b" * 40
        self.assertEqual(self.u.check(approval=REV)["status"], "available")
        self.bundle.assert_not_called()
        self.bundle.side_effect = InstallError("unverified")
        self.assertEqual(self.u.check(approval="b" * 40)["status"], "verify_failed")
        self.assertEqual(self.dest.read_text(), "original")

    @unittest.skipIf(os.name == "nt", "Requires symlinks")
    def test_shared_and_foreign_paths(self):
        external = self.home / "elsewhere"
        external.mkdir()
        (self.home / ".claude").symlink_to(external, target_is_directory=True)
        self.u.check()
        result = self.u.check(approval=REV)
        self.assertEqual(result["result"]["local"]["claude"], "external_path")
        self.assertEqual(self.dest.read_text(), "new")
        self.assertFalse(list(external.iterdir()))
        self.assertFalse((self.home / ".claude.json").exists())

    def test_windows_recovery_is_not_reported_as_a_normal_partial_update(self):
        self.peer.return_value = {"host": "recovery_required"}
        self.u.mode("auto")
        result = self.u.check(daily=True)
        self.assertEqual(result["status"], "recovery_required")
        self.assertEqual(result["mode"], "manual")
        self.assertEqual(result["result"]["windows"], self.peer.return_value)
        self.assertEqual(result["result"]["local"]["codex"], "updated")
        self.u.check(daily=True)
        self.peer.assert_called_once()

    def test_native_recovery_reports_only_a_status(self):
        argv = ["native", "", str(self.home), "null", str(self.source), REV, "0", "0"]
        with (
            patch.object(updates.sys, "argv", argv),
            patch.object(updates, "os") as fake_os,
            patch.object(Path, "home", return_value=self.home),
            patch.object(updates, "_update_peer", side_effect=RollbackError("private path")),
            patch("builtins.print") as output,
        ):
            fake_os.name = "nt"
            updates.native_peer()
        output.assert_called_once_with(json.dumps({"host": "recovery_required"}))

    def test_local_changes_survive(self):
        self.dest.write_text("my edit")
        self.u.check()
        outcome = self.u.check(approval=REV)
        self.assertEqual(outcome["result"]["local"]["codex"], "local_conflict")
        self.assertEqual(self.dest.read_text(), "my edit")
        self.assertEqual(self.u.check()["agents"]["codex"], "local_conflict")
        self.assertEqual(self.u.status()["status"], "partial")

    def test_stdio_and_wrapped(self):
        hub = Hub(self.source / "skills", self.home / "hub-state")
        self.addCleanup(hub.close)
        hub.updates = self.u
        args = {"name": "hub_update", "arguments": {"action": "check"}}
        for params in (args, {"name": "hub_call", "arguments": args}):
            result = hub.rpc(
                {
                    "id": 42,
                    "jsonrpc": "2.0",
                    "method": "tools/call",
                    "params": {
                        **params,
                        "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN},
                    },
                },
                {},
            )
            self.assertIn("available", str(result))
            self.assertNotIn(str(self.home), str(result))
        self.bundle.assert_not_called()

    def test_auto_needs_consent_when_policy_changes(self):
        self.u.mode("auto")
        (self.source / "joongi_hub/update-policy.json").write_text('{"schema":2}')
        self.assertEqual(self.u.check(daily=True)["status"], "review")
        self.assertEqual(self.dest.read_text(), "original")
        self.assertEqual(self.u.check(approval=REV)["status"], "updated")
