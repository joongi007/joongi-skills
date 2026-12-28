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


class WslDetectionTests(unittest.TestCase):
    @patch.object(updates.sys, "platform", "linux")
    @patch.object(updates.os, "uname", create=True)
    @patch.object(updates.subprocess, "check_output")
    def test_missing_client_environment_and_mismatched_distribution(self, output, uname):
        uname.return_value.release = "6.18-microsoft-standard-WSL2"
        with patch.dict(os.environ, clear=True):
            for root in (b"\\\\wsl.localhost\\Ubuntu-22.04\\\n", b"\\\\wsl$\\Ubuntu-22.04\\"):
                output.return_value = root
                self.assertEqual(updates.wsl_distribution(), "Ubuntu-22.04")
            self.assertEqual(output.call_args.args[0], ["/usr/bin/wslpath", "-w", "/"])
            os.environ["WSL_DISTRO_NAME"] = "Other"
            self.assertEqual(updates.wsl_distribution(), "")
            os.environ.pop("WSL_DISTRO_NAME")
            for root in (b"\\\\host\\Other", b"C:\\", b"\\\\wsl$\\..\\", b"\\\\wsl$\\A\\B"):
                output.return_value = root
                self.assertEqual(updates.wsl_distribution(), "")
            output.side_effect = OSError()
            self.assertEqual(updates.wsl_distribution(), "")
            uname.return_value.release = "6.18-generic"
            output.reset_mock()
            self.assertEqual(updates.wsl_distribution(), "")
            output.assert_not_called()

    def test_missing_proof_does_not_start_a_windows_process(self):
        with (
            patch.object(updates, "wsl_distribution", return_value=""),
            patch.object(updates.subprocess, "check_output") as lookup,
            patch.object(updates.subprocess, "run") as command,
        ):
            self.assertEqual(updates.windows_peer(Path.cwd(), REV, True), {})
            lookup.assert_not_called()
            command.assert_not_called()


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

    def test_automatic_refreshes_managed_copies_without_adding_mcp_registration(self):
        (self.home / ".claude").mkdir()
        manager = Installer(self.home, self.source)
        manager.install(["claude"], skills_only=True, skill_names=["example"])
        dest = self.home / ".claude/skills/example/SKILL.md"
        self.assertEqual(dest.read_text(), "new")
        self.skill.write_text("next")
        self.u.mode("auto")
        self.assertEqual(self.u.status()["agents"]["claude"], "managed")
        self.assertEqual(self.u.check(daily=True)["status"], "updated")
        self.assertEqual(dest.read_text(), "next")
        self.assertEqual(self.u.check()["status"], "current")
        self.assertFalse((self.home / ".claude.json").exists())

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

    def test_verified_full_cli_repair_only_clears_its_own_partial_status(self):
        self.peer.return_value = {"host": "failed"}
        self.u.mode("auto")
        self.assertEqual(self.u.check(daily=True)["status"], "partial")
        original = self.u.status()
        manager = Installer(self.home, self.source)
        manager.dry_run = True
        updates.record_cli_update(manager, {"codex": "updated"})
        manager.dry_run = False
        for report in ({}, {"host": "unlinked"}, {"codex": "local_conflict"}):
            updates.record_cli_update(manager, report)
        manager.manifest["release_revision"] = "b" * 40
        updates.record_cli_update(manager, {"codex": "updated"})
        manager.manifest["release_revision"] = REV
        manager.skipped["codex"] = "local_conflict"
        updates.record_cli_update(manager, {"codex": "updated"})
        self.assertEqual(self.u.status(), original)
        manager.skipped.clear()
        updates.record_cli_update(manager, {"codex": "updated"})
        result = self.u.status()
        self.assertEqual(result["status"], "updated")
        self.assertEqual(result["mode"], "auto")
        self.assertFalse(result["retry"])
        self.assertEqual(result["result"]["windows"]["codex"], "updated")
        self.assertEqual(self.u.check()["status"], "current")

    def test_new_agent_review_clears_only_after_confirmed_cli_registration(self):
        self.u.mode("auto")
        self.assertEqual(self.u.check(daily=True)["status"], "updated")
        (self.home / ".claude").mkdir()
        self.assertEqual(self.u.check(request=True)["status"], "review")
        manager = Installer(self.home, self.source)
        peer = {"codex": "updated"}
        updates.record_cli_update(manager, peer)
        self.assertEqual(self.u.status()["status"], "review")
        manager.install(["claude", "codex"])
        updates.record_cli_update(manager, peer)
        self.assertEqual(self.u.status()["status"], "updated")
        self.assertTrue(manager.registration_matches("claude"))

    @unittest.skipIf(os.name == "nt", "Requires symlinks")
    def test_shared_skills_do_not_mask_a_separate_managed_registration(self):
        directory = self.home / ".claude"
        directory.mkdir()
        manager = Installer(self.home, self.source)
        manager.install(["claude", "codex"])
        config = self.home / ".claude.json"
        original = config.read_bytes()
        moved = directory.rename(self.home / "windows-skills")
        directory.symlink_to(moved, target_is_directory=True)
        self.peer.return_value = {"claude": "linked"}
        self.u.mode("auto")
        config.write_text("{}")
        response = self.u.check(request=True)
        self.assertEqual(response["status"], "partial")
        self.assertEqual(response["result"]["local"]["claude"], "local_conflict")
        self.assertEqual(config.read_text(), "{}")
        repair = Installer(self.home, self.source)
        repair.skipped["claude"] = "external_path"
        config.unlink()
        updates.record_cli_update(repair, self.peer.return_value)
        self.assertEqual(self.u.status()["status"], "partial")
        self.assertEqual(self.u.read()["status"], "partial")
        config.write_bytes(original)
        updates.record_cli_update(repair, self.peer.return_value)
        self.assertEqual(self.u.status()["status"], "updated")
        self.assertEqual(self.u.status()["result"]["local"]["claude"], "shared")
        config.unlink()
        self.assertEqual(self.u.status()["result"]["local"]["claude"], "local_conflict")

    def test_shared_path_only_counts_when_windows_updated_the_same_agent(self):
        local = {"claude": "external_path", "codex": "updated"}
        hosts, issues = updates.host_results(self.inst, local, {"claude": "linked"})
        self.assertFalse(issues)
        self.assertEqual(hosts["local"]["claude"], "shared")
        self.assertEqual(hosts["windows"]["claude"], "updated")
        for peer in ({}, {"codex": "linked"}, {"claude": "updated"}):
            self.assertEqual(updates.host_results(self.inst, local, peer)[1], {"external_path"})
        self.assertEqual(local["claude"], "external_path")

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

    def test_delegated_peer_rechecks_wsl_components_before_install(self):
        argv = ["native", "", str(self.home), "null", str(self.source), REV, "1", "0", "runtime"]
        with (
            patch.object(updates.sys, "argv", argv),
            patch.object(updates, "os") as fake_os,
            patch.object(Path, "home", return_value=self.home),
            patch.object(updates, "_update_peer") as apply,
            patch("builtins.print") as output,
        ):
            fake_os.name = "nt"
            updates.native_peer()
        apply.assert_not_called()
        output.assert_called_once_with(json.dumps({"host": "components_mismatch"}))

    def test_previous_wsl_launcher_can_only_upgrade_full_peer(self):
        argv = ["native", "", str(self.home), "null", str(self.source), REV, "1", "0"]
        with (
            patch.object(updates.sys, "argv", argv),
            patch.object(updates, "os") as fake_os,
            patch.object(Path, "home", return_value=self.home),
            patch.object(updates, "_update_peer", return_value={}) as apply,
            patch("builtins.print") as output,
        ):
            fake_os.name = "nt"
            updates.native_peer()
            apply.assert_called_once()
            with patch.object(updates, "installed_components", return_value=["runtime"]):
                updates.native_peer()
            apply.assert_called_once()
            output.assert_called_with(json.dumps({"host": "components_mismatch"}))

    def test_native_recovery_reports_only_a_status(self):
        argv = [
            "native",
            "",
            str(self.home),
            "null",
            str(self.source),
            REV,
            "0",
            "0",
            "skills,hub,runtime",
        ]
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
