"""Cross-project wiki snapshots require an owner-reviewed source and recipient."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from joongi_hub.context_share import ContextShare
from joongi_hub.errors import RpcError
from joongi_hub.service import Hub


class ContextShareTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.hub = Hub(self.root / "skills", self.root / "hub")
        self.addCleanup(self.hub.close)
        for name in ("api", "web", "other"):
            project = self.root / name
            (project / "docs/wiki").mkdir(parents=True)
            self.hub.projects.put({"id": name, "root": str(project)})
        self.page = self.root / "api/docs/wiki/auth.md"
        self.body = "# 인증 계약\nAliases: oauth, token\n세션 만료 기준입니다.\n\n보호된 공유 본문"
        self.page.write_bytes(self.body.encode("utf-8"))
        self.shares = self.hub.context_shares

    def publish(self):
        preview = self.shares.preview("api", "web", "docs/wiki/auth.md")
        return self.shares.publish(
            "api", "web", "docs/wiki/auth.md", preview["sha256"], preview["id"]
        )

    def test_only_recipient_can_find_and_read_pinned_snapshot(self):
        record = self.publish()
        web = self.hub.scoped("web")
        hits = json.loads(
            web.invoke("hub_context_search", {"query": "oauth"})["content"][0]["text"]
        )
        self.assertEqual(hits[0]["source"], "api")
        self.assertEqual(hits[0]["id"], record["id"])
        self.assertNotIn("content", hits[0])
        self.assertNotIn(str(self.root), json.dumps(hits))
        self.page.write_text("# Unreviewed edit", encoding="utf-8")
        details = json.loads(
            web.invoke("hub_context_read", {"id": record["id"]})["content"][0]["text"]
        )
        self.assertEqual(details["content"], self.body)
        self.assertIn("hub_context_search", web.session_instructions())
        self.assertIn("Skip wiki lookup", web.session_instructions())
        self.assertIn("hub_context_search", {tool["name"] for tool in web.tools()})
        self.assertNotIn("hub_context_read", self.hub.session_instructions())
        for profile in ("api", "other", "global"):
            hub = self.hub.scoped(profile)
            self.assertEqual(hub.search("hub_context_read", kind="tool"), [])
            with self.assertRaises(RpcError):
                hub.invoke("hub_context_read", {"id": record["id"]})

    def test_legacy_removal_invalidates_shares_before_reusing_an_id(self):
        for removed in ("api", "web"):
            record = self.publish()
            projects = self.hub.projects
            retained = [item for item in projects.list() if item["id"] != removed]
            projects.path.write_text(json.dumps(retained), encoding="utf-8")
            projects.put({"id": removed, "root": str(self.root / removed)})
            self.assertFalse(self.shares.rows())
            with self.assertRaises(RpcError):
                self.hub.scoped("web").invoke("hub_context_read", {"id": record["id"]})

    def test_same_id_and_root_after_reregistration_invalidates_preview(self):
        for project in ("api", "web"):
            original = self.shares.preview("api", "web", "docs/wiki/auth.md")
            self.hub.projects.delete(project)
            self.hub.projects.put({"id": project, "root": str(self.root / project)})
            with self.assertRaises(RpcError):
                self.shares.publish(
                    "api", "web", "docs/wiki/auth.md", original["sha256"], original["id"]
                )

    def test_changed_recipient_requires_fresh_confirmation(self):
        original = self.shares.preview("api", "web", "docs/wiki/auth.md")
        self.hub.projects.put({"id": "web", "root": str(self.root / "other")})
        with self.assertRaises(RpcError):
            self.shares.publish(
                "api", "web", "docs/wiki/auth.md", original["sha256"], original["id"]
            )
        self.assertFalse(self.shares.listing())
        self.assertNotEqual(self.publish()["id"], original["id"])

    def test_changed_shared_file_requires_review_and_revocation_invalidates_cache(self):
        original = self.shares.preview("api", "web", "docs/wiki/auth.md")
        self.page.write_text(self.body + "\n새 계약", encoding="utf-8")
        with self.assertRaises(RpcError):
            self.shares.publish(
                "api", "web", "docs/wiki/auth.md", original["sha256"], original["id"]
            )
        identity = self.publish()["id"]
        web = self.hub.scoped("web")
        self.assertTrue(web.context_shares.read(web.project, identity))
        ContextShare(self.hub.state_dir, self.hub.projects).revoke(identity)
        with self.assertRaises(RpcError):
            web.context_shares.read(web.project, identity)
        self.assertEqual(web.context_shares.received(web.project), [])

    def test_private_or_superseded_files_are_rejected_and_removed_project_revokes_access(self):
        for path in (".local/wiki/secret.md", "docs/wiki/../secret.md", "docs/architecture.md"):
            with self.subTest(path=path), self.assertRaises(RpcError):
                self.shares.preview("api", "web", path)
        record = self.publish()
        web = self.hub.scoped("web")
        self.page.write_text("# 폐기됨\nStatus: superseded\n이전 규칙", encoding="utf-8")
        with self.assertRaises(RpcError):
            self.shares.preview("api", "web", "docs/wiki/auth.md")
        self.hub.projects.delete("api")
        with self.assertRaises(RpcError):
            web.context_shares.read(web.project, record["id"])

    def test_owner_cli_publishes_and_recipient_discovers_over_stdio(self):
        base = [sys.executable, "-B", "-m", "joongi_hub"]
        state = ["--state-dir", str(self.hub.state_dir)]
        args = ["api", "web", "docs/wiki/auth.md"]
        preview = subprocess.check_output([*base, "context", *state, "preview", *args], timeout=15)
        record = json.loads(preview)
        result = subprocess.check_output(
            [
                *base,
                "context",
                *state,
                "publish",
                *args,
                "--sha256",
                record["sha256"],
                "--preview-id",
                record["id"],
            ],
            timeout=15,
        )
        shared = json.loads(result)
        requests = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"method": "notifications/initialized"},
            {
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "hub_context_read",
                    "arguments": {
                        "id": shared["id"],
                    },
                },
            },
        ]
        session = subprocess.run(
            [*base, "stdio", *state, "--mode", "stdio", "--profile", "web"],
            input="".join(json.dumps({"jsonrpc": "2.0", **row}) + "\n" for row in requests),
            encoding="utf-8",
            capture_output=True,
            timeout=20,
            check=True,
        )
        replies = {row["id"]: row for row in map(json.loads, session.stdout.splitlines())}
        self.assertIn("hub_context_search", replies[1]["result"]["instructions"])
        body = json.loads(replies[2]["result"]["content"][0]["text"])
        self.assertEqual(body["content"], self.body)
