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

    def wait(self):
        for _ in range(100):
            outcome = self.call("status")
            if outcome["status"] != "running":
                return outcome["status"]
            time.sleep(0.05)
        self.fail("timeout")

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
        self.assertEqual(self.call("run")["status"], "running")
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
        self.call("run")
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
        self.call("run")
        self.assertEqual(self.wait(), "completed")
        self.assertNotIn("billing", str(self.call("inspect")))
        self.assertNotIn("dummy-private", json.dumps(self.m.inspect(self.m.vault.state(), True)))

    def test_session_cleanup(self):
        self.manage(
            **{**self.body, "command": [sys.executable, "-c", "import time; time.sleep(10)"]}
        )
        self.call("run")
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
        self.manage(**{**self.body, "command": [], "mode": "compose"})
        job = ws.submit(project, "dev")
        with ws.db(write=False) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
        from joongi_hub.workspace import entry

        work = entry(row)
        self.assertNotIn("dummy-private", repr(work))
        with patch.object(environment, "workspace_vault", return_value=self.m.vault):
            self.assertEqual(
                environment.workspace_values(ws.directory.parent, work), {"TOKEN": "dummy-private"}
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
        with patch.object(Path, "cwd", return_value=self.root):
            self.assertEqual(environment.cli(args, self.hub), 0)
