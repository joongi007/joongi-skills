import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from joongi_hub.workflow import MAX_PAGE_BYTES, MAX_PAGES, list_methods

ROOT = Path(__file__).resolve().parents[1]


class WorkflowCatalogTest(unittest.TestCase):
    def test_method_search_orders_by_purpose(self):
        for query, expected in (
            ("PRD 기획", "bmad"),
            ("TDD 리뷰", "superpowers"),
            ("위키 세션 재개", "joongi"),
        ):
            with self.subTest(query=query):
                self.assertEqual(list_methods(query)[0]["name"], expected)
        self.assertEqual(list_methods("quantum"), [])

    def test_skill_discoverable_over_stdio(self):
        with tempfile.TemporaryDirectory() as directory:
            messages = [
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "workflow-test", "version": "1"},
                    },
                },
                {"method": "notifications/initialized"},
                {
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "hub_search",
                        "arguments": {"query": "LLM Wiki provenance"},
                    },
                },
                {
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "hub_read_skill",
                        "arguments": {
                            "name": "development-workflows",
                            "path": "references/joongi.md",
                        },
                    },
                },
                *[
                    {
                        "id": identity,
                        "method": "tools/call",
                        "params": {"name": "hub_search", "arguments": {"query": query}},
                    }
                    for identity, query in enumerate(
                        (
                            "장기 기억",
                            "기존 작업 이어서",
                            "왜 이렇게 설계했지",
                            "로봇 알고리즘 도구",
                            "Godot 2D 게임 스프라이트",
                            "MLflow 모델 평가",
                            "robotics sensor calibration",
                            "Maya Houdini",
                            "Unreal Unity",
                            "Gazebo Altium",
                        ),
                        start=4,
                    )
                ],
                {
                    "id": 14,
                    "method": "tools/call",
                    "params": {
                        "name": "hub_read_skill",
                        "arguments": {
                            "name": "development-workflows",
                            "path": "references/toolkits-robotics.md",
                        },
                    },
                },
                *[
                    {
                        "id": identity,
                        "method": "tools/call",
                        "params": {
                            "name": "hub_read_skill",
                            "arguments": {
                                "name": "development-workflows",
                                "path": f"references/toolkits{suffix}.md",
                            },
                        },
                    }
                    for identity, suffix in enumerate(
                        ("", "-visual", "-software", "-media"), start=16
                    )
                ],
                {
                    "id": 15,
                    "method": "tools/call",
                    "params": {
                        "name": "hub_search",
                        "arguments": {"query": "절차형 3D 오브젝트"},
                    },
                },
            ]
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "joongi_hub",
                    "stdio",
                    "--mode",
                    "stdio",
                    "--state-dir",
                    directory,
                ],
                cwd=ROOT,
                input="".join(
                    json.dumps({"jsonrpc": "2.0", **message}) + "\n" for message in messages
                ),
                capture_output=True,
                encoding="utf-8",
                timeout=30,
                check=True,
            )
        responses = {
            message["id"]: message for message in map(json.loads, result.stdout.splitlines())
        }
        for identity in range(1, 20):
            self.assertIn("result", responses[identity], responses[identity])
            self.assertFalse(responses[identity]["result"].get("isError"), responses[identity])
        self.assertIn("development-workflows", json.dumps(responses[2]))
        self.assertIn("workflow context", json.dumps(responses[3]))
        self.assertIn("workflow instructions", json.dumps(responses[3]))
        for identity in (2, *range(4, 14)):
            hits = json.loads(responses[identity]["result"]["content"][0]["text"])
            self.assertEqual(hits[0]["name"], "development-workflows")
        contents = json.loads(responses[14]["result"]["content"][0]["text"])
        self.assertIn("MuJoCo", contents["content"])
        self.assertIn("Altium Designer", contents["content"])
        for identity, expected in enumerate(
            ("hub_list_servers", "Maya", "DuckDB", "earshot"), start=16
        ):
            body = json.loads(responses[identity]["result"]["content"][0]["text"])
            self.assertIn(expected, body["content"])
        existing = json.loads(responses[15]["result"]["content"][0]["text"])
        self.assertEqual(existing[0]["name"], "building-procedural-3d")


@unittest.skipUnless(shutil.which("git"), "git required")
class WorkflowLocalTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.env = {
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        self.git("init", "-q")
        self.git("config", "user.name", "Workflow Fixture")
        self.git("config", "user.email", "workflow-fixture@example.invalid")
        self.write(".gitignore", ".local/\n")
        self.write(
            "docs/wiki/transport.md", "# Shared transport\n\nAliases: relay\n\nSee policy.\n"
        )
        self.git("add", ".")
        self.git("commit", "-qm", "Initial fixture")

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def git(self, *arguments):
        subprocess.run(
            ["git", *arguments],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            check=True,
            timeout=20,
        )

    def invoke(self, *arguments, cwd=None, check=True, input=None):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "joongi_hub", "workflow", *arguments],
            cwd=cwd or self.root,
            env=self.env,
            capture_output=True,
            input=input,
            encoding="utf-8",
            check=check,
            timeout=30,
        )
        return json.loads(result.stdout) if check else result

    def test_resume_in_fresh_process_and_worktree(self):
        self.assertIsNone(self.invoke("status")["selected"])
        self.invoke("select", "bmad")
        handoff = self.write(".local/sessions/relay.md", "Next: verify GRPC headers.\n")
        self.write(".local/sessions/other.md", "Separate task.\n")
        current = self.write(
            ".local/wiki/current.md", "# Current\nAliases: grpc\n\nSee the source.\n"
        )
        self.write(".local/wiki/old.md", "# Old\nAliases: grpc\nStatus: superseded\n\ngrpc\n")
        self.write(".local/wiki/oversized.md", "x" * (MAX_PAGE_BYTES + 1))
        worktree = Path(self.invoke("worktree", "relay")["path"]).resolve()
        context = self.invoke("context", "--task", "relay", "--query", "grpc relay", cwd=worktree)
        self.assertEqual(context["selected"], "bmad")
        self.assertRegex(context["checkout_head"], r"^[0-9a-f]{40,64}$")
        self.assertEqual(
            context["handoff"],
            {"path": str(handoff), "content": handoff.read_bytes().decode("utf-8")},
        )
        self.assertEqual(
            {page["path"] for page in context["wiki"]},
            {str(current), str(worktree / "docs/wiki/transport.md")},
        )
        self.assertEqual(context["skipped_pages"], 1)
        self.assertNotEqual(self.invoke("worktree", "relay", check=False).returncode, 0)
        self.assertIsNone(self.invoke("clear", cwd=worktree)["selected"])
        self.git("worktree", "remove", str(worktree))

    def test_unsafe_and_unignored_paths_are_rejected(self):
        self.assertNotEqual(self.invoke("context", "--task", "../other", check=False).returncode, 0)
        self.write(".gitignore", "")
        self.assertNotEqual(self.invoke("select", "joongi", check=False).returncode, 0)
        self.assertFalse((self.root / ".local").exists())

    def test_checkpoint_recovers_from_branch_in_context_and_compact_hook(self):
        worktree = Path(self.invoke("worktree", "relay")["path"])
        note = "Next: verify GRPC headers.\n"
        handoff = self.write(".local/sessions/relay.md", note)
        checkpoint = self.invoke(
            "checkpoint", "--verified", "Lease tests passed", "--next", "Test retry", cwd=worktree
        )
        self.assertEqual(self.invoke("context", cwd=worktree)["checkpoint"], checkpoint)
        self.assertEqual(handoff.read_text(encoding="utf-8"), note)
        self.assertIsNone(self.invoke("context")["checkpoint"])
        event = json.dumps(
            {
                "hook_event_name": "SessionStart",
                "source": "compact",
                "transcript_path": str(handoff),
            }
        )
        response = self.invoke("hook", cwd=worktree, input=event)["hookSpecificOutput"]
        self.assertEqual(response["hookEventName"], "SessionStart")
        self.assertIn("Test retry", response["additionalContext"])
        self.assertNotIn(note.strip(), response["additionalContext"])
        self.assertEqual(self.invoke("hook", input=event), {})
        self.git("worktree", "remove", str(worktree))

    def test_storage_and_cleanup_preserve_active_records_and_human_docs(self):
        for task in ("active", "old", "recent", "tracked"):
            flags = ["--complete"] if task != "active" else []
            self.invoke("checkpoint", task, "--verified", "Passed", "--next", "Review", *flags)
        tracked_checkpoint = ".local/checkpoints/tracked.json"
        self.git("add", "-f", tracked_checkpoint)
        for task in ("old", "active", "tracked"):
            path = self.root / ".local/checkpoints" / f"{task}.json"
            past = time.time() - 60 * 86400
            os.utime(path, (past, past))
        memo = self.write(".local/sessions/old.md", "Human note")
        wiki = self.write(".local/wiki/old.md", "# Old wiki\n")
        tracked = self.root / "docs/wiki/transport.md"
        preview = self.invoke("cleanup", "--older-than", "30")
        self.assertFalse(preview["applied"])
        self.assertEqual([row["task"] for row in preview["checkpoints"]], ["old"])
        self.assertTrue((self.root / ".local/checkpoints/old.json").is_file())
        self.assertEqual(self.invoke("storage")[".local/sessions"]["bytes"], memo.stat().st_size)
        self.assertNotEqual(self.invoke("cleanup", "--apply", check=False).returncode, 0)
        candidate = self.root / ".local/checkpoints/recent.json"
        previous = candidate.stat()
        os.utime(candidate, (past, past))
        stale = self.invoke(
            "cleanup", "--apply", "--preview-id", preview["preview_id"], check=False
        )
        self.assertNotEqual(stale.returncode, 0)
        self.assertTrue(candidate.exists())
        self.assertTrue((self.root / ".local/checkpoints/old.json").exists())
        os.utime(candidate, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        applied = self.invoke(
            "cleanup", "--older-than", "30", "--apply", "--preview-id", preview["preview_id"]
        )
        self.assertTrue(applied["applied"])
        self.assertEqual(preview["checkpoints"], applied["checkpoints"])
        self.assertEqual(self.invoke("cleanup")["checkpoints"], [])
        for path in (memo, wiki, tracked):
            self.assertTrue(path.is_file())
        self.assertIsNotNone(self.invoke("context", "--task", "active")["checkpoint"])
        self.assertIsNotNone(self.invoke("context", "--task", "recent")["checkpoint"])
        self.assertTrue((self.root / tracked_checkpoint).is_file())

    def test_context_keeps_other_sources_when_one_cannot_be_read(self):
        self.write(".local/checkpoints/relay.json", "{broken")
        note = self.write(".local/sessions/relay.md", "Continue reading the contract.")
        for index in range(MAX_PAGES + 1):
            self.write(f".local/wiki/page-{index}.md", "# Page")
        result = self.invoke("context", "--task", "relay", "--query", "relay")
        self.assertIsNone(result["checkpoint"])
        self.assertEqual(result["handoff"]["path"], str(note))
        self.assertEqual(result["wiki"][0]["name"], "Shared transport")
        self.assertEqual(len(result["warnings"]), 2)
        self.assertIn(".local/wiki", result["warnings"][1])

    def test_invalid_selection_is_preserved_and_context_still_recovers(self):
        file = self.write(".local/joongi-workflow.json", '{"method":[]}')
        self.write(".local/sessions/sample.md", "recover this")
        state = self.invoke("context", "--task", "sample")
        self.assertTrue(state["warnings"])
        self.assertEqual(state["handoff"]["content"], "recover this")
        self.assertNotEqual(self.invoke("clear", check=False).returncode, 0)
        self.assertEqual(file.read_text(), '{"method":[]}')

    def test_wiki_reports_verified_commit_as_advisory_metadata(self):
        head = self.invoke("context")["checkout_head"]
        self.write(
            ".local/wiki/current.md",
            f"# Current transport\nAliases: relay\nVerified-Commit: {head}\n\nSee ADR 014.\n",
        )
        result = self.invoke("context", "--query", "relay")
        hit = next(page for page in result["wiki"] if page["name"] == "Current transport")
        self.assertEqual(hit["description"], "See ADR 014.")
        self.assertEqual(hit["verified_commit"], head)
        self.assertEqual(hit["verified_checkout"], "same-head")
        self.git("commit", "--allow-empty", "-qm", "A different checkout")
        result = self.invoke("context", "--query", "relay")
        hit = next(page for page in result["wiki"] if page["name"] == "Current transport")
        self.assertEqual(hit["verified_checkout"], "different-head")

    def test_instruction_preview_does_not_write_and_respects_generated_files(self):
        preview = self.invoke("instructions", "--target", "claude")
        self.assertEqual(preview["action"], "create")
        self.assertTrue(preview["approval_required"])
        self.assertIn("--- /dev/null", preview["diff"])
        self.assertFalse((self.root / "CLAUDE.md").exists())
        agents = self.write("AGENTS.md", "# Existing project instructions")
        before = agents.read_bytes()
        preview = self.invoke("instructions")
        self.assertEqual(preview["action"], "append")
        self.assertIn("+## 프로젝트 위키와 작업 인계", preview["diff"])
        self.assertEqual(agents.read_bytes(), before)
        self.write("AGENTS.md", preview["proposal"].splitlines()[0] + "\n")
        self.assertEqual(self.invoke("instructions")["action"], "review")
        existing = "# Existing project instructions\n\n" + preview["proposal"]
        self.write("AGENTS.md", existing)
        self.assertEqual(self.invoke("instructions")["action"], "unchanged")
        self.assertEqual(agents.read_text(encoding="utf-8"), existing)
        generated = "# AGENTS.md\n\n<!-- Generated by the project. -->\n"
        self.write("AGENTS.md", generated)
        preview = self.invoke("instructions")
        self.assertEqual(preview["action"], "generated")
        self.assertEqual(preview["diff"], "")
        self.assertEqual(agents.read_text(encoding="utf-8"), generated)

    @unittest.skipIf(os.name == "nt", "symlinks need developer mode on Windows")
    def test_wiki_symlink_is_skipped_and_handoff_symlink_is_rejected(self):
        source = self.write("private.md", "# Outside\nSecret marker.\n")
        wiki_page = self.root / ".local/wiki/alias.md"
        wiki_page.parent.mkdir(parents=True)
        wiki_page.symlink_to(source)
        session = self.root / ".local/sessions/alias.md"
        session.parent.mkdir()
        session.symlink_to(source)
        self.assertEqual(self.invoke("context", "--query", "marker")["wiki"], [])
        result = self.invoke("context", "--task", "alias")
        self.assertIsNone(result["handoff"])
        self.assertEqual(len(result["warnings"]), 1)
        worktree_dir = self.root / ".local/worktrees"
        worktree_dir.symlink_to(self.root / "docs", target_is_directory=True)
        storage = self.invoke("storage")
        self.assertEqual(storage[".local/worktrees"], {"bytes": 0, "entries": 0, "partial": True})
        self.assertEqual(storage[".local/wiki"]["bytes"], 0)
