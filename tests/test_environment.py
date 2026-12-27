import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from joongi_hub import environment, project_env, workspace_runtime
from joongi_hub.errors import RpcError
from joongi_hub.service import Hub
from tests.fixtures.credential_store import test_store as fake_store


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "app"
        self.root.mkdir()
        self.hub = Hub(base / "skills", base / "state", credential_store_factory=fake_store)
        self.addCleanup(self.hub.close)
        self.hub.projects.put({"id": "web", "root": str(self.root)})
        self.m = self.hub.scoped("web").environments
        self.switch("enable")
        self.file = self.root / ".env"
        self.file.write_text("TOKEN=dummy-private\n")
        self.body = dict(
            mode="process",
            command=[sys.executable, "-c", "import os; assert len(os.environ['TOKEN'])==13"],
            variables={"TOKEN": {"source": "dotenv"}},
            remember=True,
            auto=True,
        )

    def switch(self, action):
        self.m.vault.manage({"action": action, "profile": "web"})

    def call(self, action, **kw):
        return self.m.call({"action": action, **kw}, "test", False)

    def manage(self, action="configure", **kw):
        return self.m.manage({"action": action, "profile": "web", "preset": "dev", **kw})

    def reviewed_run(self):
        self.assertEqual(self.call("run")["status"], "approval_required")
        receipt = self.call("prepare")["request_id"]
        item = self.m.vault.state()["environments"]["dev"]
        self.manage("allow", id=environment.digest(receipt), ref=item["ref"])
        return self.call("run", request_id=receipt)

    def wait(self):
        for _ in range(100):
            outcome = self.call("status")
            if outcome["status"] != "running":
                return outcome["status"]
            time.sleep(0.05)
        self.fail("timeout")

    def test_failed_browser_open_keeps_one_receipt_and_explains_recovery(self):
        with patch.object(
            self.hub.agent_panels, "open", side_effect=OSError("unavailable")
        ) as opened:
            first = self.m.call({"action": "prepare"}, "agent", True)
            again = self.m.call({"action": "prepare"}, "agent", True)
        opened.assert_called_once()
        self.assertFalse(first["browser_opened"])
        self.assertEqual(first["request_id"], again["request_id"])
        self.assertIn("hub_open_settings", again["next"])
        self.assertNotIn("hub_open_settings", self.call("prepare")["next"])

    def test_owner_confirmed_project_only_secret(self):
        vault = self.m.vault
        request = dict(
            action="request",
            kind="api_key",
            alias="billing",
            mode="project",
            env={"BILLING_KEY": "key"},
            preset="dev",
            expires_at=int(time.time()) + 600,
        )
        receipt = vault.call(request, "client", False)["request_id"]
        self.assertEqual(vault.call(request, "client", False)["request_id"], receipt)
        pending = vault.view()["pending"]
        self.assertEqual(len(pending), 1)
        self.assertNotIn(receipt, str(pending))
        self.assertFalse(vault.state()["saved"])
        args = dict(
            request,
            action="approve",
            profile="web",
            id=pending[0]["id"],
            target="",
            values={"key": "fake"},
        )
        vault.manage(dict(args, remember=True))
        self.assertFalse(vault.state()["leases"])
        self.assertEqual(
            vault.call(dict(action="status", request_id=receipt), "client", False)["status"],
            "stored",
        )
        with self.assertRaises(RpcError):
            vault.call(dict(action="use", request_id=receipt), "client", False)
        mappings = {"BILLING_KEY": "hub://project/billing/key", "OTHER": "input"}
        self.call("prepare", bindings=mappings)
        self.assertEqual(self.m.inspect(vault.state(), True)["requests"][0]["bindings"], mappings)
        self.assertFalse(self.call("inspect")["presets"])
        self.assertEqual(self.file.read_text(), "TOKEN=dummy-private\n")
        for bad in [
            {"PATH": "input"},
            {"EXTRA": "actual-value"},
            {"EXTRA": "hub://project/billing/password"},
        ]:
            with self.assertRaises(RpcError):
                self.call("prepare", bindings=bad)

    def save_global(self, **extra):
        vault = self.hub.secret_manager
        vault.manage(dict(profile="global", action="enable"))
        vault.manage(
            dict(
                profile="global",
                action="save",
                alias="account",
                kind="password",
                values={"password": "test-global"},
                mode="store",
                **extra,
            )
        )
        return vault.state()["saved"]["account"]["ref"]

    def test_shared_script_requires_owner_and_reads_only_selected_values(self):
        version = self.save_global()
        self.file.write_text("TOKEN=local\nFALLBACK=first\nOTHER=unused\n")
        source = "hub://global/account/password?fallback=dotenv"
        missing = "hub://global/unset/key?fallback=dotenv"
        proposal = {"TOKEN": source, "FALLBACK": missing}
        ticket = self.call("prepare", bindings=proposal)["request_id"]
        self.assertEqual(self.call("run")["status"], "approval_required")
        request = self.m.inspect(self.m.vault.state(), True)["requests"][0]
        self.assertEqual(request["bindings"], proposal)
        config = dict(
            self.body,
            id=request["id"],
            variables={
                "TOKEN": {"source": source, "version": version},
                "FALLBACK": {"source": missing, "version": None},
            },
            command=[
                sys.executable,
                "-c",
                "import os,sys; sys.exit(0 if (os.environ.get('TOKEN'),"
                "os.environ.get('FALLBACK'),os.environ.get('OTHER'))"
                "==('test-global','second',None) else 1)",
            ],
        )
        self.manage(**config)
        self.file.write_text("TOKEN=local\nFALLBACK=second\nOTHER=unused\n")
        self.assertEqual(self.call("run", request_id=ticket)["status"], "running")
        self.assertEqual(self.wait(), "completed")
        for text in ("test-global", "second", version, "account"):
            self.assertNotIn(text, str(self.call("inspect")))
        other = self.root.parent / "other"
        other.mkdir()
        project = self.hub.projects.put({"id": "other", "root": str(other)})
        isolated = self.hub.scoped(project["id"]).environments
        isolated.vault.manage({"action": "enable", "profile": "other"})
        self.assertEqual(
            isolated.call({"action": "run"}, "test", False)["status"], "approval_required"
        )
        self.hub.secret_manager.manage(
            dict(
                profile="global",
                action="save",
                alias="unset",
                kind="api_key",
                values={"key": "now-present"},
                mode="store",
            )
        )
        with self.assertRaises(RpcError):
            self.reviewed_run()

    def test_absent_alias_reuse_requires_new_approval_after_revocation(self):
        self.hub.secret_manager.manage(dict(profile="global", action="enable"))
        for scope, vault in (("global", self.hub.secret_manager), ("project", self.m.vault)):
            with self.subTest(scope=scope):
                source = f"hub://{scope}/missing/key?fallback=dotenv"
                current = self.m.vault.state().get("environments", {}).get("dev", {})
                self.manage(
                    ref=current.get("ref"),
                    **dict(self.body, variables={"TOKEN": {"source": source}}),
                )
                self.assertEqual(self.reviewed_run()["status"], "running")
                self.assertEqual(self.wait(), "completed")
                profile = vault.hub.profile_id
                vault.manage(
                    dict(
                        profile=profile,
                        action="save",
                        alias="missing",
                        kind="api_key",
                        mode="store",
                        values={"key": "new-value"},
                    )
                )
                version = vault.state()["saved"]["missing"]["ref"]
                vault.manage(
                    dict(profile=profile, action="revoke", alias="missing", version=version)
                )
                self.assertTrue(self.call("inspect")["presets"]["dev"]["needs_review"])
                with self.assertRaises(RpcError):
                    self.reviewed_run()

    def test_changed_project_key_cannot_replace_visible_choice(self):
        vault = self.m.vault
        values = dict(
            profile="web",
            action="save",
            alias="account",
            kind="password",
            values={"password": "first"},
            mode="store",
        )
        vault.manage(values)
        first = vault.state()["saved"]["account"]["ref"]
        vault.manage(dict(values, version=first, values={"password": "second"}))
        with self.assertRaises(RpcError):
            self.manage(
                **dict(
                    self.body,
                    variables={
                        "TOKEN": {"source": "hub://project/account/password", "version": first}
                    },
                )
            )

    def test_revoke_removes_pending_one_time_values_and_approval_state(self):
        version = self.save_global()
        ticket = self.call("prepare")["request_id"]
        key = next(iter(self.m.requests))
        self.manage(
            **dict(
                self.body,
                id=key,
                remember=False,
                auto=False,
                variables={
                    "TOKEN": {"source": "hub://global/account/password", "version": version},
                    "EXTRA": {"source": "input", "value": "one-time-placeholder"},
                },
            )
        )
        self.assertEqual(self.call("status", request_id=ticket)["status"], "approved")
        self.hub.secret_manager.manage(
            dict(profile="global", action="revoke", alias="account", version=version)
        )
        self.assertEqual(self.call("status", request_id=ticket)["status"], "unavailable")
        self.assertNotIn(key, self.m.requests)
        for i in range(16):
            self.call("prepare", preset=f"app{i}")
        self.switch("clear")
        self.call("prepare")
        self.assertEqual(len(self.m.requests), 1)

    def test_global_reference_retirement_never_falls_back(self):
        version = self.save_global()
        variables = {
            "TOKEN": {"source": "hub://global/account/password?fallback=dotenv", "version": version}
        }
        self.manage(**dict(self.body, variables=variables))
        ref = self.m.vault.state()["environments"]["dev"]["ref"]
        with self.assertRaises(RpcError):
            self.manage("export", ref=ref)
        self.save_global(version=version)
        with self.assertRaises(RpcError):
            self.reviewed_run()
        with self.assertRaises(RpcError):
            self.manage(ref=ref, **dict(self.body, variables=variables))
        variables["TOKEN"]["version"] = self.hub.secret_manager.state()["saved"]["account"]["ref"]
        self.manage(ref=ref, **dict(self.body, variables=variables))
        for action in ("clear", "disable", "enable"):
            self.hub.secret_manager.manage(dict(profile="global", action=action))
            with self.assertRaises(RpcError):
                self.reviewed_run()
            inspection = self.call("inspect")["presets"]["dev"]
            self.assertTrue(inspection["needs_review"])
            self.assertFalse(inspection["auto"])

    def test_global_expiry_revoke_and_live_dotenv(self):
        version = self.save_global(expires_at=int(time.time()) + 600)
        variables = {"TOKEN": {"source": "hub://global/account/password?fallback=dotenv"}}
        self.manage(**dict(self.body, variables=variables))
        with patch("joongi_hub.secret_manager.time.time", return_value=time.time() + 800):
            with self.assertRaises(RpcError):
                self.reviewed_run()
        self.hub.secret_manager.manage(
            dict(profile="global", action="revoke", alias="account", version=version)
        )
        with self.assertRaises(RpcError):
            self.reviewed_run()
        ref = self.m.vault.state()["environments"]["dev"]["ref"]
        self.manage(ref=ref, **dict(self.body, variables={"TOKEN": {"source": "dotenv-live"}}))
        self.file.write_text("TOKEN=changed\n")
        self.assertEqual(self.reviewed_run()["status"], "running")
        self.assertEqual(self.wait(), "failed")
        self.file.unlink()
        with self.assertRaises(RpcError):
            self.reviewed_run()

    def test_stored_request_while_disabled_settles_after_enabling(self):
        self.save_global()
        manager = self.hub.secret_manager
        manager.manage({"profile": "global", "action": "disable"})
        request = manager.call(
            dict(action="request", alias="account", kind="password", mode="store"), "test", False
        )
        self.assertEqual(request["status"], "pending")
        manager.manage({"profile": "global", "action": "enable"})
        self.assertEqual(
            manager.call(dict(action="status", request_id=request["request_id"]), "test", False)[
                "status"
            ],
            "stored",
        )
        self.assertFalse(manager.view()["pending"])

    def test_cancelled_success_does_not_enable_dotenv_cleanup(self):
        self.manage(**self.body)
        state = self.m.vault.state()
        ref = state["environments"]["dev"]["ref"]
        self.m.verified["dev"] = ref
        child = Mock(returncode=0)
        child.poll.return_value = None
        with (
            patch.object(project_env, "spawn", return_value=(child, None)),
            patch.object(project_env, "stop"),
        ):
            self.reviewed_run()
            self.call("stop")
            self.assertEqual(self.wait(), "stopped")
        self.assertFalse(self.m.inspect(state, True)["presets"]["dev"]["verified"])
        with self.assertRaises(RpcError):
            self.manage("cleanup", ref=ref)
        self.assertTrue(self.file.exists())

    def test_replaced_keys_can_be_cleaned_up_after_os_recovers(self):
        vault = self.hub.secret_manager
        version = self.save_global()
        old = vault.store(version)
        original = vault.store
        with (
            patch.object(old, "save", side_effect=RpcError(-32045, "locked")),
            patch.object(
                vault, "store", side_effect=lambda ref: old if ref == version else original(ref)
            ),
        ):
            new = self.save_global(version=version)
        self.assertNotEqual(new, version)
        self.assertTrue(old.path.exists())
        self.assertEqual(vault.view()["cleanup_pending"], 1)
        result = vault.manage({"profile": "global", "action": "cleanup_retired"})
        self.assertEqual(result["cleanup_pending"], 0)
        self.assertFalse(old.path.exists())
        self.assertTrue(vault.store(new).path.exists())

    def test_registration_change_clears_automatic_permissions(self):
        from joongi_hub.local_auth import authenticate_local, local_token

        self.manage(**self.body)
        token = local_token(self.hub.state_dir, "web")
        self.hub.projects.delete("web")
        self.hub.projects.put({"id": "web", "root": str(self.root)})
        self.assertFalse(authenticate_local(self.hub.state_dir, token, "web"))
        current = self.hub.scoped("web").environments
        self.assertFalse(current.vault.state()["enabled"])
        current.vault.manage({"profile": "web", "action": "enable"})
        self.assertEqual(
            current.call({"action": "run"}, "test", False)["status"], "approval_required"
        )

    def test_names(self):
        (self.root / "compose.yaml").write_text("image: ${IMAGE:-demo}")
        (self.root / ".env.example").write_text("PATH=\nAPI_KEY=\n")
        (self.root / "application.yml").write_text("user: ${USER_NAME:demo}")
        info = self.call("inspect")
        self.assertEqual(
            [v["name"] for v in info["variables"]],
            ["API_KEY", "IMAGE", "PATH", "TOKEN", "USER_NAME"],
        )
        self.assertNotIn("dummy-private", str(info))
        self.assertTrue(info["variables"][2]["blocked"])
        self.switch("disable")
        self.assertFalse(self.call("inspect")["variables"])

    def test_copy_cleanup_and_export(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / ".gitignore").write_text(".env\n")
        self.manage(**self.body)
        ref = self.m.vault.state()["environments"]["dev"]["ref"]
        self.assertNotIn(ref, str(self.call("inspect")))
        self.assertNotIn("dummy-private", self.m.vault.path.read_text())
        with self.assertRaises(RpcError):
            self.manage("cleanup", ref=ref)
        self.assertEqual(self.reviewed_run()["status"], "running")
        self.assertEqual(self.wait(), "completed")
        self.file.write_text("TOKEN=changed")
        with self.assertRaises(RpcError):
            self.manage("cleanup", ref=ref)
        self.file.write_text("TOKEN=dummy-private\n")
        self.manage("cleanup", ref=ref)
        self.assertFalse(self.file.exists())
        self.manage("export", ref=ref)
        self.assertEqual(project_env.dotenv(self.file.read_text()), {"TOKEN": "dummy-private"})
        with self.assertRaises(FileExistsError):
            self.manage("export", ref=ref)
        self.manage("forget", ref=ref)
        self.assertEqual(self.call("run")["status"], "approval_required")

    def test_new_request_does_not_launch_previous_auto_preset_without_receipt(self):
        self.manage(**self.body)
        old = self.m.vault.state()["environments"]["dev"]["ref"]
        ticket = self.call("prepare", bindings={"TOKEN": "dotenv-live"})["request_id"]
        self.assertIn("request_id", self.call("run")["next"])
        self.file.write_text("TOKEN=once\n")
        self.manage(
            **{
                **self.body,
                "ref": old,
                "id": environment.digest(ticket),
                "remember": False,
                "variables": {"TOKEN": {"source": "dotenv-live"}},
                "command": [sys.executable, "-c", "import os; assert os.environ['TOKEN']=='once'"],
            }
        )
        missing = self.call("run")
        self.assertEqual(missing["status"], "approval_required")
        self.assertNotIn(ticket, str(missing))
        self.assertNotIn("dev", self.m.jobs)
        self.assertIn("request_id", self.call("status", request_id=ticket)["next"])
        self.assertEqual(self.call("run", request_id=ticket)["status"], "running")
        self.assertEqual(self.wait(), "completed")
        self.assertEqual(self.reviewed_run()["status"], "running")
        self.assertEqual(self.wait(), "completed")

    def test_owner_edit_resumes_saved_inputs_without_returning_values(self):
        self.manage(**self.body)
        ref = self.m.vault.state()["environments"]["dev"]["ref"]
        recipe = self.manage("edit", ref=ref)
        self.assertEqual(
            recipe,
            {"command": self.body["command"], "mode": "process", "bindings": {"TOKEN": "saved"}},
        )
        self.assertNotIn("dummy-private", str(recipe))
        self.file.write_text("TOKEN=changed")
        self.manage(**{**self.body, "ref": ref, "variables": {"TOKEN": {"source": "saved"}}})
        self.assertEqual(self.reviewed_run()["status"], "running")
        self.assertEqual(self.wait(), "completed")
        with self.assertRaises(RpcError):
            self.manage("edit", ref=ref)
        with self.assertRaises(RpcError):
            self.call("edit", ref=ref)

    def test_terminal_environment_receipts_are_evicted_before_live_ones(self):
        live = self.call("prepare", preset="active")["request_id"]
        for index in range(20):
            preset = f"job-{index}"
            receipt = self.call("prepare", preset=preset)["request_id"]
            self.manage("deny", id=environment.digest(receipt), preset=preset)
            self.assertEqual(self.call("prepare", preset=preset)["status"], "denied")
        self.assertEqual(self.call("status", request_id=live, preset="active")["status"], "pending")
        self.assertEqual(self.call("prepare")["status"], "pending")
        self.assertLessEqual(len(self.m.requests), 16)

    def test_changed_request_supersedes_outstanding_launch_even_after_denial(self):
        first = self.call("prepare")["request_id"]
        self.manage(**{**self.body, "id": environment.digest(first), "remember": False})
        new = self.call("prepare", bindings={"TOKEN": "input"})["request_id"]
        self.assertEqual(self.call("status", request_id=first)["status"], "superseded")
        self.assertNotIn("plan", self.m.requests[environment.digest(first)])
        self.manage("deny", id=environment.digest(new))
        with self.assertRaises(RpcError):
            self.call("run", request_id=first)
        self.assertNotIn("dev", self.m.jobs)

    def test_owner_can_revoke_one_unsaved_approval_without_stopping_others(self):
        first = self.call("prepare")["request_id"]
        other = self.call("prepare", preset="other")["request_id"]
        for name, ticket in (("dev", first), ("other", other)):
            self.m.manage(
                {
                    **self.body,
                    "action": "configure",
                    "profile": "web",
                    "id": environment.digest(ticket),
                    "remember": False,
                    "preset": name,
                }
            )
        active = self.m.inspect(self.m.vault.state(), True)["approvals"]
        self.assertEqual([r["name"] for r in active], ["dev", "other"])
        for private in ("dummy-private", first, other):
            self.assertNotIn(private, str(active))
        self.assertNotIn("approvals", self.call("inspect"))
        with self.assertRaises(RpcError):
            self.manage("cancel_approval", id=environment.digest(other))
        self.manage("cancel_approval", id=active[0]["id"])
        self.assertEqual(self.call("status", request_id=first)["status"], "unavailable")
        with self.assertRaises(RpcError):
            self.call("run", request_id=first)
        self.assertEqual(
            self.call("status", preset="other", request_id=other)["status"], "approved"
        )
        self.assertEqual(self.call("status", request_id=other)["status"], "approved")
        self.assertEqual(
            self.call("status", preset="dev", request_id=other)["status"], "unavailable"
        )
        self.switch("clear")
        self.assertEqual(
            self.call("status", preset="other", request_id=other)["status"], "unavailable"
        )

    def test_revoke_launch_receipt_preserves_config_without_automatic_host_access(self):
        self.manage(**self.body)
        receipt = self.call("prepare")["request_id"]
        identity = environment.digest(receipt)
        version = self.m.vault.state()["environments"]["dev"]["ref"]
        self.manage("allow", id=identity, ref=version)
        (approval,) = self.m.inspect(self.m.vault.state(), True)["approvals"]
        self.assertFalse(approval["auto"])
        self.manage("cancel_approval", id=approval["id"])
        self.assertEqual(self.call("status", request_id=receipt)["status"], "unavailable")
        with self.assertRaises(RpcError):
            self.call("run", request_id=receipt)
        self.assertFalse(self.m.vault.state()["environments"]["dev"]["auto"])

    def test_reapproval_after_command_inputs_changed_cannot_reuse_old_binding(self):
        self.manage(**self.body)
        (self.root / ".env.example").write_text("OPTIONAL=\n")
        self.assertEqual(self.call("run")["status"], "approval_required")
        request = self.call("prepare")["request_id"]
        current = self.m.inspect(self.m.vault.state(), True)["presets"]["dev"]
        self.assertTrue(current["needs_review"])
        self.assertTrue(current["command_changed"])
        self.assertFalse(current["auto"])
        self.assertEqual(current["command"], self.body["command"])
        args = {"id": environment.digest(request), "ref": current["ref"]}
        with self.assertRaisesRegex(RpcError, "프로젝트 설정"):
            self.manage("allow", **args)
        self.manage(**args, **self.body)
        self.assertEqual(self.call("run", request_id=request)["status"], "running")
        self.assertEqual(self.wait(), "completed")

    def test_once(self):
        ticket = self.call("prepare")["request_id"]
        self.assertEqual(ticket, self.call("prepare")["request_id"])
        key = environment.digest(ticket)
        self.manage(**{**self.body, "remember": False, "id": key})
        with self.assertRaises(RpcError):
            self.m.call({"action": "run", "request_id": ticket}, "other", False)
        self.call("run", request_id=ticket)
        self.assertEqual(self.wait(), "completed")
        with self.assertRaises(RpcError):
            self.call("run", request_id=ticket)
        self.assertFalse(self.call("inspect")["presets"])

    def test_disable_revokes(self):
        ticket = self.call("prepare")["request_id"]
        self.manage(**{**self.body, "remember": False, "id": environment.digest(ticket)})
        self.switch("disable")
        self.switch("enable")
        with self.assertRaises(RpcError):
            self.call("run", request_id=ticket)

    def test_file(self):
        code = (
            "import os,sys,pathlib; p=pathlib.Path(sys.argv[1]); "
            "assert os.environ['HUB_ENV_FILE']==str(p) and 'TOKEN' not in os.environ; "
            "assert p.read_text().startswith('TOKEN='); pathlib.Path('result').write_text(str(p))"
        )
        self.manage(
            **{**self.body, "mode": "file", "command": [sys.executable, "-c", code, "{env_file}"]}
        )
        self.reviewed_run()
        self.assertEqual(self.wait(), "completed")
        self.assertFalse(Path((self.root / "result").read_text()).exists())

    def test_invalid(self):
        for action in ("inspect", "prepare", "configure", "run", "export"):
            with self.assertRaises(RpcError):
                self.call(action, command=["hello"])
        with self.assertRaises(RpcError):
            self.manage(
                **{**self.body, "variables": {"LD_PRELOAD": {"source": "input", "value": "x"}}}
            )
        self.manage(**self.body)
        (self.root / "package.json").write_text("{}")
        self.assertEqual(self.call("run")["status"], "approval_required")
        self.file.unlink()
        self.file.symlink_to(self.root / "package.json")
        with self.assertRaises(RpcError):
            self.call("inspect")

    def test_alias(self):
        self.m.vault.manage(
            dict(
                profile="web",
                action="save",
                alias="billing",
                kind="api_key",
                values={"key": "dummy-private"},
                mode="https",
                target="https://api.example.org/check",
            )
        )
        url = "hub://project/billing/key"
        self.file.write_text("TOKEN=" + url)
        self.manage(**{**self.body, "variables": {"TOKEN": {"source": url}}})
        self.reviewed_run()
        self.assertEqual(self.wait(), "completed")
        self.assertNotIn("billing", str(self.call("inspect")))
        self.assertNotIn("dummy-private", json.dumps(self.m.inspect(self.m.vault.state(), True)))

    def test_session_cleanup(self):
        self.manage(
            **{**self.body, "command": [sys.executable, "-c", "import time; time.sleep(10)"]}
        )
        self.reviewed_run()
        self.m.close("test")
        self.assertEqual(self.wait(), "stopped")

    @unittest.skipUnless(Path("/dev/shm").is_dir(), "Requires shared memory")
    def test_compose(self):
        mock = Mock()
        entry = {"id": "a", "root": str(self.root), "preset": {"docker_socket": "/fake"}}
        with patch.object(
            workspace_runtime, "compose_model", return_value={"services": {"app": {}}}
        ):
            workspace_runtime.Runtime(mock).docker(entry, "up", secrets={"TOKEN": "dummy-private"})
        self.assertNotIn("dummy-private", str(mock.call_args.args))
        source = Path(mock.call_args.args[1]["secrets"]["TOKEN"]["file"])
        self.assertEqual(source.parent.parent, Path("/dev/shm"))
        self.assertFalse(source.exists())
        self.assertEqual(mock.call_args.args[1]["services"]["app"]["secrets"], ["TOKEN"])

    def test_terminal_status_provides_a_public_message_without_any_identifier(self):
        for status in ("denied", "unavailable", "superseded", "expired"):
            response = environment.approval_status(status)
            self.assertEqual(set(response), {"status", "user_message", "next"})
            self.assertTrue(response["user_message"])
            self.assertIn("Do not retry", response["next"])
            self.assertNotIn("submit", response["next"])

    def test_workspace_receipt_tracks_image_before_reserving_any_usage(self):
        project, ws = self.m.hub.project, self.hub.workspace
        config = {
            "backend": "compose",
            "docker_socket": str(self.root / "fixture.sock"),
            "kind": "job",
            "components": {"app": {"image": "fixture@sha256:" + "a" * 64}},
        }
        ws.configure(project, {"presets": {"verify": config}})
        self.manage(
            **{
                **self.body,
                "preset": "verify",
                "mode": "compose",
                "command": [],
                "workspace_revision": environment.configuration_id(self.m.presets()["verify"]),
            }
        )
        with patch.object(environment, "open_review") as opened:
            result = self.m.call({"action": "prepare", "preset": "verify"}, "http-local", False)
            self.assertEqual(result["status"], "connection_required")
            self.assertNotIn("request_id", result)
            opened.assert_not_called()
            self.assertFalse(self.m.requests)
            info = self.m.call({"action": "inspect"}, "http-local", False)
            self.assertEqual(info["presets"]["verify"]["approval"], "connection_required")
        receipt = self.call("prepare", preset="verify")["request_id"]
        key = environment.digest(receipt)
        ref = self.m.vault.state()["environments"]["verify"]["ref"]
        self.manage("allow", preset="verify", id=key, ref=ref, lifetime="session", max_uses=2)
        self.assertEqual(self.call("status", request_id=receipt)["status"], "approved")
        config["components"]["app"]["image"] = "fixture@sha256:" + "b" * 64
        ws.configure(project, {"presets": {"verify": config}})
        status = self.call("status", request_id=receipt)
        self.assertEqual(status["status"], "unavailable")
        self.assertNotIn("submit", status["next"])
        details = self.call("inspect")["presets"]["verify"]
        self.assertTrue(details["needs_review"])
        self.assertNotIn("submit", details["next"])
        revision = ws.status(project)["presets"][0]["revision"]
        with self.assertRaisesRegex(RpcError, "다시 검토"):
            ws.submit(
                project,
                "verify",
                request_id="stale-job",
                actor="test",
                revision=revision,
                permit=receipt,
            )
        self.assertEqual(self.m.vault.state()["execution_grants"][key]["remaining"], 2)
        with ws.db(write=False) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_new_bindings_cannot_start_old_work_or_kill_a_running_job(self):
        from joongi_hub import workspace_access

        project = self.m.hub.project
        self.hub.workspace.configure(
            project,
            {
                "presets": {
                    "dev": {
                        "backend": "compose",
                        "docker_socket": str(self.root / "fixture.sock"),
                        "kind": "job",
                        "components": {"app": {"image": "fixture@sha256:" + "b" * 64}},
                    }
                }
            },
        )
        self.manage(
            **{
                **self.body,
                "command": [],
                "mode": "compose",
                "workspace_revision": environment.configuration_id(self.m.presets()["dev"]),
                "variables": {"TOKEN": {"source": "dotenv"}},
            }
        )
        key = environment.digest(self.call("prepare")["request_id"])
        vault = self.m.vault
        ref = vault.state()["environments"]["dev"]["ref"]
        self.manage("allow", id=key, ref=ref, lifetime="session")
        work = {"name": "dev", "id": "running", "preset": {"_grant": key, "_env_ref": [ref, 0]}}
        with vault.lock:
            self.assertEqual(
                workspace_access.permission(
                    vault, vault.state(), "dev", "test", ref, job="running"
                ),
                key,
            )
        replacement = self.call("prepare", bindings={"TOKEN": "input"})
        for denied in (False, True):
            if denied:
                self.manage("deny", id=environment.digest(replacement["request_id"]))
            state = vault.state()
            workspace_access.valid(vault, state, work)
            with self.assertRaises(RpcError):
                workspace_access.valid(vault, state, work, starting=True)
            self.assertIsNone(workspace_access.permission(vault, state, "dev", "test", ref))
        self.manage("cancel_grant", id=key)
        with self.assertRaises(RpcError):
            workspace_access.valid(vault, vault.state(), work)

    def test_worker_binding(self):
        ws = self.hub.workspace
        project = self.m.hub.project
        ws.configure(
            project,
            {
                "presets": {
                    "dev": {
                        "backend": "compose",
                        "docker_socket": str(self.root / "fixture.sock"),
                        "kind": "job",
                        "components": {"test": {"image": "fixture@sha256:" + "a" * 64}},
                    }
                }
            },
        )
        self.save_global()
        self.manage(
            **{
                **self.body,
                "command": [],
                "mode": "compose",
                "workspace_revision": environment.configuration_id(self.m.presets()["dev"]),
                "variables": {
                    "TOKEN": {"source": "dotenv"},
                    "PASSWORD": {"source": "hub://global/account/password"},
                },
            }
        )
        receipt = self.call("prepare")["request_id"]
        ref = self.m.vault.state()["environments"]["dev"]["ref"]
        self.manage("allow", id=environment.digest(receipt), ref=ref, lifetime="session")
        self.assertTrue(self.m.vault.state()["execution_grants"])
        for revision, (mode, expected) in enumerate(
            (("paused", "paused"), ("manual", "approval_required"), ("auto", "approved"))
        ):
            self.m.vault.manage(
                dict(action="automation", profile="web", mode=mode, revision=revision)
            )
            view = self.call("status", request_id=receipt)
            self.assertEqual(view["status"], expected)
            if expected != "approved":
                self.assertNotIn("submit", view["next"])
            if mode == "paused":
                details = self.call("inspect")["presets"]["dev"]
                self.assertEqual(details["approval"], "paused")
                self.assertEqual(details["next"], view["next"])
        origin = self.root.rename(self.root.with_name("old"))
        self.root.mkdir()
        self.assertEqual(self.call("status", request_id=receipt)["status"], "unavailable")
        self.root.rmdir()
        origin.rename(self.root)
        self.assertFalse(self.m.vault.state()["execution_grants"])
        self.assertFalse(self.call("inspect")["presets"]["dev"]["auto"])
        job = ws.submit(project, "dev")
        with ws.db(write=False) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
        from joongi_hub.workspace import entry

        work = entry(row)
        self.assertNotIn("dummy-private", repr(work))
        with patch.object(environment, "workspace_vault", return_value=self.m.vault):
            self.assertEqual(
                environment.workspace_values(ws.directory.parent, work),
                {"TOKEN": "dummy-private", "PASSWORD": "test-global"},
            )
            work["preset"]["network"] = "default"
            with self.assertRaises(RpcError):
                environment.workspace_values(ws.directory.parent, work)

    def test_auto_revoked(self):
        self.manage(**self.body)
        self.switch("clear")
        self.assertEqual(self.call("run")["status"], "approval_required")

    def test_cli(self):
        from types import SimpleNamespace

        self.manage(**self.body)
        args = SimpleNamespace(argv=["--", *self.body["command"]], profile="web", preset="dev")

        def approve(hub, local):
            request = hub.environments.inspect(self.m.vault.state(), True)["requests"][0]
            self.manage(
                "allow", id=request["id"], ref=self.m.vault.state()["environments"]["dev"]["ref"]
            )
            return True

        with (
            patch.object(Path, "cwd", return_value=self.root),
            patch.object(environment, "open_review", side_effect=approve) as opened,
        ):
            self.assertEqual(environment.cli(args, self.hub), 0)
            opened.assert_called_once()
