"""The downloadable bundle must contain the actual runtime and a usable bootstrap."""

import io
import json
import os
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from joongi_hub.errors import RpcError
from joongi_hub.skills import Skills
from scripts.build_pages import build
from scripts.install_manager import copy_tree, download_bundle, public_file
from scripts.skill_bundle import build as package_skill
from scripts.skill_bundle import clean, install


class PagesTests(unittest.TestCase):
    def test_build_bakes_url_and_download_extracts_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "pages"
            build(output, "https://example.invalid/project")
            self.assertTrue((output / "index.html").is_file())
            self.assertTrue((output / "docs/start.html").is_file())
            self.assertFalse(any(output.rglob("*.md")))
            self.assertNotIn("@DOWNLOAD_BASE@", (output / "install.sh").read_text())
            self.assertIn("https://example.invalid/project", (output / "install.sh").read_text())
            manifest = (output / "bundle-manifest.json").read_bytes()
            archive = (output / "joongi-skills.tar.gz").read_bytes()
            with (
                patch(
                    "urllib.request.urlopen",
                    side_effect=[
                        io.BytesIO(manifest),
                        io.BytesIO(archive),
                        io.BytesIO(b"fake-attestation"),
                    ],
                ),
                patch(
                    "scripts.verify_release.verify_download",
                    return_value={"revision": json.loads(manifest)["revision"]},
                ),
            ):
                source = download_bundle("https://example.invalid/project", root / "download")
            self.assertTrue((source / "scripts/install_manager.py").is_file())
            self.assertTrue((source / "scripts/check_docs.py").is_file())
            self.assertTrue((source / "tests/fixtures/mcp_server.py").is_file())
            for required in ("build.sh", "CONTRIBUTING.md", "scripts/skill_bundle.py"):
                self.assertTrue((source / required).is_file(), required)
            self.assertTrue((source / "skills/engineering-playbook/SKILL.md").is_file())
            self.assertTrue((source / "skills/usual-korean/SKILL.md").is_file())
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
                self.assertFalse(any("__pycache__" in name for name in bundle.getnames()))
                self.assertFalse(any(".local" in Path(name).parts for name in bundle.getnames()))
            self.assertEqual(json.loads(manifest)["archive"], "joongi-skills.tar.gz")

    def test_only_public_skill_files_can_be_read_installed_packaged_or_cleaned(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / ".local/share/joongi-skills/runtime/skills/demo"
            source.mkdir(parents=True)
            (source / "SKILL.md").write_text("---\nname: demo\ndescription: Local guide\n---\n")
            (source / ".env.example").write_text("TOKEN=")
            skills = Skills(source.parent)
            for path in [
                ".local/session.json",
                ".env.local",
                ".env.d/dev.json",
                "nested/.env/keys",
                ".code-review-graph/state.db",
                "example.key",
                "state.sqlite3-wal",
                "store.db3-shm",
                "state.sqlite-journal",
                "state.db-journal",
                "trace.LOG.1.gz",
                "local.db.gz",
                "nested/dist/x",
                "_site/index.json",
                ".idea/test",
                ".env.example/private.txt",
            ]:
                self.assertFalse(public_file(Path(path)))
                if ".env.example/" in path:
                    continue
                file = source / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("private")
                with self.assertRaises(RpcError):
                    skills.read("demo", path)
            self.assertEqual(set(skills.list()[0]["files"]), {"SKILL.md", ".env.example"})
            self.assertNotIn(
                ".local", {child["name"] for child in skills.read_directory("skill://demo/")}
            )
            with self.assertRaises(RpcError):
                skills.read_directory("skill://demo/.local")
            copy_tree(source, root / "copy")
            install(source, root)
            for directory in (root / "copy", root / ".claude/skills/demo"):
                self.assertEqual(
                    {p.name for p in directory.iterdir()}, {"SKILL.md", ".env.example"}
                )
            (root / ".claude/skills/demo/owner.md").write_text("keep")
            with self.assertRaises(ValueError):
                install(source, root)
            self.assertTrue((root / ".claude/skills/demo/owner.md").exists())
            package_skill(source, root)
            (root / "other.skill").write_text("keep")
            clean(root)
            self.assertFalse((root / "demo.skill").exists())
            self.assertEqual((root / "other.skill").read_text(), "keep")

    def test_skill_can_be_rebuilt_from_a_release_with_epoch_timestamps(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "skills/demo"
            source.mkdir(parents=True)
            manifest = source / "SKILL.md"
            manifest.write_bytes(b"demo")
            os.utime(manifest, (0, 0))
            package_skill(source, root)
            with zipfile.ZipFile(root / "demo.skill") as bundle:
                self.assertEqual(bundle.read("demo/SKILL.md"), b"demo")
                self.assertEqual(bundle.getinfo("demo/SKILL.md").date_time[0], 1980)

    def test_build_refuses_existing_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(ValueError):
                build(Path(temporary), "https://example.invalid/project")


if __name__ == "__main__":
    unittest.main()
