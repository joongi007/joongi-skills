"""No external services or real keyrings are used here."""

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from joongi_hub import secret_use
from joongi_hub.errors import RpcError
from joongi_hub.service import Hub
from joongi_hub.upstream import MODERN
from tests.fixtures.credential_store import test_store as fake_store


class SecretTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.hub = self.make()
        self.manager = self.hub.secret_manager
        self.ui(action="enable")
        self.data = {
            "alias": "billing",
            "kind": "api_key",
            "values": {"key": "dummy-only-secret"},
            "mode": "https",
            "target": "https://api.example.org/check",
        }

    def make(self):
        hub = Hub(self.root / "skills", self.root / "state", credential_store_factory=fake_store)
        self.addCleanup(hub.close)
        return hub

    def ui(self, **args):
        return self.manager.manage({"profile": "global", **args})

    def agent(self, action, **args):
        return self.manager.call({"action": action, **args}, "local1", False)

    def grant(self, **opts):
        ticket = self.agent("request", alias="billing", kind="api_key")
        key = self.manager.view()["pending"][0]["id"]
        self.assertNotEqual(ticket["request_id"], key)
        self.ui(action="approve", id=key, **self.data, **opts)
        return {"request_id": ticket["request_id"]}

    def test_one_shot_and_owner(self):
        ref = self.grant()
        for view in (self.manager.view(), self.agent("list"), self.agent("status", **ref)):
            self.assertNotIn("dummy-only", json.dumps(view))
        self.assertNotIn("dummy-only", self.manager.path.read_text())
        self.assertEqual(
            self.manager.call({"action": "status", **ref}, "different", False)["status"],
            "unavailable",
        )
        with patch.object(secret_use, "use", return_value={"ok": True}) as invoke:
            with ThreadPoolExecutor(3) as pool:
                result = list(pool.map(lambda _: self.agent("use", **ref), range(3)))
            self.assertEqual(invoke.call_count, 1)
            self.assertEqual(sum(x.get("ok", False) for x in result), 1)
        self.assertFalse(self.manager.pending)

    def test_rotation_revoke_restart(self):
        ref = self.grant(remember=True, lifetime="session")
        second = self.make().secret_manager
        saved = second.view()["saved"]["billing"]
        self.assertNotIn("dummy-only", json.dumps(saved))
        second.manage({"action": "save", "profile": "global", "version": saved["ref"], **self.data})
        self.assertEqual(self.agent("status", **ref)["status"], "unavailable")
        with self.assertRaises(RpcError):
            self.ui(action="revoke", alias="billing", version=saved["ref"])
        ref = self.grant()
        with patch.object(secret_use, "use", side_effect=ValueError("dummy-only")):
            self.assertEqual(self.agent("use", **ref), {"status": "failed", "ok": False})
        self.ui(action="revoke", alias="billing", version=second.view()["saved"]["billing"]["ref"])
        self.assertEqual(self.agent("list")["items"], [])

    def test_expiry_release_disable_scope(self):
        ref = self.grant(lifetime="hour")
        with patch("joongi_hub.secret_manager.time.time", return_value=10**10):
            self.assertEqual(self.agent("status", **ref)["status"], "unavailable")
        ref = self.grant(lifetime="session")
        self.manager.close("local1")
        self.assertFalse(self.manager.pending)
        self.agent("release", **self.grant())
        ref = self.grant()
        self.ui(action="disable")
        self.assertIsNone(self.agent("list")["items"])
        self.assertEqual(self.agent("use", **ref)["status"], "unavailable")
        with self.assertRaises(RpcError):
            self.ui(action="enable", profile="other")
        with self.assertRaises(RpcError):
            self.agent("request", **self.data)

    def test_rpc_wrapped_and_private_panel(self):
        self.hub.configure_catalog({"exposure": "compact"})
        args = {
            "name": "hub_secret",
            "arguments": {"action": "request", "kind": "access_key", "alias": "aws"},
        }
        msg = {
            "id": 1,
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {
                "name": "hub_call",
                "arguments": args,
                "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN},
            },
        }
        with patch.object(
            self.hub.agent_panels, "open", return_value={"browser_opened": True}
        ) as panel:
            res = self.hub.rpc(msg, {"local_owner": True})
            panel.assert_called_once_with("global", view="secrets")
        self.assertIn("pending", str(res))
        self.assertNotIn("session=", str(res))
        msg["params"]["task"] = {}
        self.assertIn("error", self.hub.rpc(msg, {}))

    def test_reject_unsafe_destinations_and_unavailable_store(self):
        for target in ["http://example.org", "https://a@b", "https://b?k", "https://b#fragment"]:
            with self.assertRaises(RpcError):
                self.ui(action="save", **{**self.data, "target": target})
        with patch.object(
            secret_use, "validate_url", return_value=[(0, 0, 0, 0, ("127.0.0.1", 443))]
        ):
            with self.assertRaises(RpcError):
                secret_use.probe(self.data["target"], "api_key", self.data["values"])
        with patch.object(self.manager, "store", side_effect=RpcError(-32045, "locked")):
            with self.assertRaises(RpcError):
                self.ui(action="save", **self.data)
        self.assertFalse(self.manager.view()["saved"])

    def test_reject_retarget_and_profile_change(self):
        ref = self.grant(remember=True)
        state = self.manager.state()
        next(iter(state["leases"].values()))["target"] = "https://other.example.com/"
        self.manager.commit(state, "save")
        with patch.object(secret_use, "use") as call, self.assertRaises(RpcError):
            self.agent("use", **ref)
        call.assert_not_called()
        self.ui(action="clear")
        self.assertEqual(self.agent("status", **ref)["status"], "unavailable")

    def test_disabled_and_stateless_use(self):
        self.ui(action="disable")
        self.assertIsNone(self.agent("list")["items"])
        self.agent("request", kind="basic", alias="test")
        pending = self.manager.view()["pending"][0]
        with self.assertRaises(RpcError):
            self.ui(action="approve", id=pending["id"])
        self.ui(action="deny", id=pending["id"])
        self.ui(action="enable")
        self.manager.call(
            {"action": "request", "kind": "api_key", "alias": "demo"}, "http-local", False
        )
        pending = self.manager.view()["pending"][0]
        with self.assertRaises(RpcError):
            self.ui(action="approve", id=pending["id"], lifetime="hour", **self.data)

    def test_sinks(self):
        with (
            patch("http.client.HTTPSConnection") as conn,
            patch.object(secret_use, "validate_url", return_value=[(0, 0, 0, 0, ("8.8.8.8", 443))]),
        ):
            conn.return_value.getresponse.return_value.status = 302
            self.assertEqual(
                secret_use.probe(self.data["target"], "api_key", self.data["values"]),
                {"ok": False, "http_status": 302},
            )
            conn.return_value.request.assert_called_once_with(
                "GET", "/check", headers={"X-API-Key": "dummy-only-secret"}
            )
        with patch.object(secret_use, "quiet", return_value=True) as run:
            secret_use.use("docker", "sha256:" + "a" * 64, "api_key", self.data["values"])
            self.assertNotIn("dummy-only", str(run.call_args.args))
            self.assertIn("--network=none", run.call_args.args[0])
            self.assertIn(b"dummy-only", run.call_args.kwargs["payload"])
            secret_use.use(
                "aws",
                "my-bucket",
                "access_key",
                {
                    "access_key_id": "example",
                    "secret_access_key": "dummy-only",
                    "session_token": "",
                },
            )
            self.assertNotIn("dummy-only", str(run.call_args.args[0]))
