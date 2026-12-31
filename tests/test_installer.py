"""Installer scenarios use isolated fake homes; never modify the developer's agents."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.install_manager import (
    Installer,
    InstallError,
    RollbackError,
    download_bundle,
    jsonc_data,
    jsonc_update,
    main,
)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.home = self.root / "home with spaces"
        self.home.mkdir()
        self.source = self.root / "source"
        self.skill = self.source / "skills/example"
        self.skill.mkdir(parents=True)
        (self.skill / "SKILL.md").write_text(
            "---\nname: example\ndescription: Example\n---\nContent\n"
        )
        package = self.source / "joongi_hub"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "__main__.py").write_text("print('hub-ok')\n")

    def installer(self, dry_run=False):
        return Installer(self.home, self.source, dry_run)

    def test_install_update_detects_new_agent_and_removes_deleted_reference(self):
        (self.home / ".claude").mkdir()
        (self.skill / "old.md").write_text("old")
        self.installer().install()
        (self.home / ".cursor").mkdir()
        (self.skill / "old.md").unlink()
        (self.skill / "SKILL.md").write_text("updated")
        self.installer().install()
        self.assertEqual((self.home / ".claude/skills/example/SKILL.md").read_text(), "updated")
        self.assertFalse((self.home / ".claude/skills/example/old.md").exists())
        self.assertTrue((self.home / ".cursor/skills/example/SKILL.md").exists())

    def add_bundled_skill(self, name):
        folder = self.source / "skills" / name
        folder.mkdir()
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Fixture skill\n---\nFixture guidance\n"
        )
        return folder

    def test_skills_only_launcher_updates_and_uninstalls_without_hub_registration(self):
        skill = self.add_bundled_skill("usual-korean")
        self.home.joinpath(".claude").mkdir()
        config = self.home / ".claude.json"
        original = '{"mcpServers":{"own": {"command":"existing"}}}\n'
        config.write_text(original, encoding="utf-8")
        args = ["--home", str(self.home), "--source", str(self.source)]
        self.assertEqual(main(["install", *args, "--skills-only", "--skill", "usual-korean"]), 0)
        installer = self.installer()
        self.assertTrue(installer.status()["skills_only"])
        self.assertFalse(installer.hub_installed())
        self.assertFalse((installer.runtime / "joongi_hub/__main__.py").exists())
        self.assertFalse((self.home / ".claude/skills/example").exists())
        self.assertEqual(config.read_text(encoding="utf-8"), original)

        (skill / "SKILL.md").write_text("updated", encoding="utf-8")
        (self.home / ".codex").mkdir()
        manager = installer.runtime / "scripts/install_manager.py"
        subprocess.run(
            [sys.executable, "-I", "-B", str(manager), "update", "--home", str(self.home)],
            check=True,
        )
        self.assertEqual(
            (self.home / ".agents/skills/usual-korean/SKILL.md").read_text(), "updated"
        )
        self.assertFalse((self.home / ".agents/skills/example").exists())
        self.assertFalse((self.home / ".codex/config.toml").exists())
        subprocess.run(
            [sys.executable, "-I", "-B", str(manager), "uninstall", "--home", str(self.home)],
            check=True,
        )
        self.assertFalse(manager.exists())
        self.assertFalse((self.home / ".agents/skills/usual-korean").exists())
        self.assertEqual(config.read_text(encoding="utf-8"), original)

    def test_next_update_with_legacy_runtime_helpers(self):
        # A prior release only copies these helper files when it installs its successor.
        source = Path(__file__).resolve().parents[1]
        scripts = self.root / "legacy/scripts"
        scripts.mkdir(parents=True)
        for filename in ("install_manager.py", "verify_release.py"):
            shutil.copy2(source / "scripts" / filename, scripts / filename)
        (scripts / "__init__.py").touch()
        self.add_bundled_skill("usual-korean")
        package = scripts.parent / "joongi_hub"
        package.mkdir()
        for filename in ("__init__.py", "errors.py", "skill_categories.py"):
            shutil.copy2(source / "joongi_hub" / filename, package / filename)
        (self.home / ".codex").mkdir()
        args = ["--home", str(self.home), "--source", str(self.source)]
        self.assertEqual(main(["install", *args, "--skills-only"]), 0)
        subprocess.run(
            [sys.executable, "-I", "-B", str(scripts / "install_manager.py"), "update", *args],
            check=True,
        )
        self.assertTrue((self.home / ".agents/skills/usual-korean/SKILL.md").exists())

    def test_legacy_manifest_preserves_per_agent_additions_and_removals(self):
        self.add_bundled_skill("applying-design-systems")
        manager = self.installer()
        manager.install(["claude", "codex"], exclude_categories=["design"])
        manager = self.installer()
        manager.stage_removal(self.home / ".agents/skills/example")
        manager._stage(
            self.home / ".agents/skills/applying-design-systems",
            self.source / "skills/applying-design-systems",
            "tree",
        )
        manager.manifest.pop("skill_selection_version")
        manager._apply()
        for _ in range(2):
            manager = self.installer()
            manager.updating = True
            manager.install(["claude", "codex"])
            self.assertFalse((self.home / ".agents/skills/example").exists())
            self.assertTrue((self.home / ".claude/skills/example").is_dir())
            self.assertTrue((self.home / ".agents/skills/applying-design-systems").is_dir())
            self.assertFalse((self.home / ".claude/skills/applying-design-systems").exists())

    def test_skills_only_operations_preserve_an_existing_hub(self):
        self.installer().install(["claude"])
        installer = self.installer()
        config = self.home / ".claude.json"
        original_config = config.read_bytes()
        runtime_skill = installer.runtime / "skills/example/SKILL.md"
        original_skill = runtime_skill.read_bytes()
        (self.skill / "SKILL.md").write_text("updated")
        installer.install(["claude"], skills_only=True)
        self.assertEqual(runtime_skill.read_bytes(), original_skill)
        self.assertEqual(config.read_bytes(), original_config)
        self.assertFalse(self.installer().status()["skills_only"])
        self.installer().uninstall(skills_only=True)
        self.assertTrue(self.installer().hub_installed())
        self.assertEqual(config.read_bytes(), original_config)
        self.assertFalse((self.home / ".claude/skills/example").exists())

    def test_category_exclusions_keep_runtime_sources_but_filter_native_installations(self):
        for name in (
            "engineering-playbook",
            "usual-korean",
            "applying-design-systems",
            "designing-user-flows",
            "creating-diagrams",
            "building-procedural-3d",
        ):
            self.add_bundled_skill(name)
        installer = self.installer()
        installer.install(["codex"], exclude_categories=["design"])
        destination = self.home / ".agents/skills"
        self.assertTrue((destination / "engineering-playbook/SKILL.md").is_file())
        self.assertTrue((destination / "usual-korean/SKILL.md").is_file())
        self.assertTrue((destination / "example/SKILL.md").is_file())
        for name in (
            "applying-design-systems",
            "designing-user-flows",
            "creating-diagrams",
            "building-procedural-3d",
        ):
            self.assertFalse((destination / name).exists())
            self.assertTrue((installer.runtime / "skills" / name / "SKILL.md").is_file())
        self.assertEqual(self.installer().status()["excluded_categories"], ["design"])

    def test_cli_category_exclusions_persist_accumulate_and_reset_for_new_agents(self):
        for name in ("engineering-playbook", "usual-korean", "applying-design-systems"):
            self.add_bundled_skill(name)
        root = ["--home", str(self.home), "--source", str(self.source)]
        self.assertEqual(
            main(["install", *root, "--agent", "claude", "--exclude-category", "design"]), 0
        )
        (self.home / ".copilot").mkdir()
        self.assertEqual(main(["update", "--home", str(self.home)]), 0)
        self.assertTrue((self.home / ".copilot/skills/example/SKILL.md").is_file())
        self.assertFalse((self.home / ".copilot/skills/applying-design-systems").exists())
        self.assertEqual(main(["update", *root, "--exclude-category", "documentation"]), 0)
        self.assertEqual(
            self.installer().manifest["excluded_categories"], ["design", "documentation"]
        )
        self.assertFalse((self.home / ".claude/skills/engineering-playbook").exists())
        self.assertFalse((self.home / ".copilot/skills/usual-korean").exists())
        self.assertEqual(
            main(
                [
                    "update",
                    *root,
                    "--reset-skill-selection",
                    "--exclude-category",
                    "development",
                ]
            ),
            0,
        )
        self.assertEqual(self.installer().manifest["excluded_categories"], ["development"])
        self.assertTrue((self.home / ".claude/skills/applying-design-systems/SKILL.md").is_file())
        self.assertTrue((self.home / ".copilot/skills/usual-korean/SKILL.md").is_file())
        self.assertEqual(main(["update", *root, "--reset-skill-selection"]), 0)
        self.assertEqual(self.installer().manifest["excluded_categories"], [])
        self.assertTrue((self.home / ".claude/skills/engineering-playbook/SKILL.md").is_file())

    def test_exclusion_removes_only_unchanged_owned_copies_and_protects_modified_skill(self):
        self.add_bundled_skill("applying-design-systems")
        self.add_bundled_skill("creating-diagrams")
        self.installer().install(["codex"])
        edited = self.home / ".agents/skills/applying-design-systems/SKILL.md"
        edited.write_text("local company design guidance")
        installer = self.installer()
        installer.install(["codex"], exclude_categories=["design"])
        self.assertEqual(edited.read_text(), "local company design guidance")
        self.assertFalse((self.home / ".agents/skills/creating-diagrams").exists())
        self.assertIn(".agents/skills/applying-design-systems", installer.manifest["entries"])
        self.assertTrue(
            any("Preserve locally changed excluded skill" in x for x in installer.messages)
        )
        with self.assertRaises(InstallError):
            self.installer().install(["codex"], reset_skill_selection=True)
        self.assertEqual(edited.read_text(), "local company design guidance")

    def test_excluded_unowned_company_skill_is_not_claimed_or_removed(self):
        self.add_bundled_skill("applying-design-systems")
        target = self.home / ".agents/skills/applying-design-systems"
        target.mkdir(parents=True)
        company_file = target / "SKILL.md"
        company_file.write_text("company-owned guidance")
        self.installer().install(["codex"], exclude_categories=["design"])
        self.assertEqual(company_file.read_text(), "company-owned guidance")
        self.assertNotIn(
            ".agents/skills/applying-design-systems", self.installer().manifest["entries"]
        )
        with self.assertRaises(InstallError):
            self.installer().install(["codex"], reset_skill_selection=True)
        self.assertEqual(company_file.read_text(), "company-owned guidance")

    def test_dry_run_exclusion_does_not_change_files_or_saved_selection(self):
        self.add_bundled_skill("applying-design-systems")
        self.installer().install(["codex"])
        existing = self.installer()
        original_manifest = existing.manifest_path.read_bytes()
        original_skill = (
            self.home / ".agents/skills/applying-design-systems/SKILL.md"
        ).read_bytes()
        self.installer(dry_run=True).install(["codex"], exclude_categories=["design"])
        self.assertEqual(existing.manifest_path.read_bytes(), original_manifest)
        self.assertEqual(
            (self.home / ".agents/skills/applying-design-systems/SKILL.md").read_bytes(),
            original_skill,
        )

    def test_invalid_category_selection_is_rejected_before_any_installation(self):
        for categories in (["unknown"], "design", [None]):
            with self.subTest(categories=categories):
                with self.assertRaises(InstallError):
                    self.installer().install(["codex"], exclude_categories=categories)
                self.assertEqual(list(self.home.iterdir()), [])
        with self.assertRaises(SystemExit):
            main(["status", "--home", str(self.home), "--exclude-category", "design"])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_installed_runtime_contains_category_policy_and_retains_choice_on_update(self):
        installer = Installer(self.home, Path(__file__).resolve().parents[1])
        installer.install(["codex"], exclude_categories=["design"])
        self.assertTrue((installer.runtime / "joongi_hub/catalog_preferences.py").is_file())
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(installer.runtime / "scripts/install_manager.py"),
                "update",
                "--home",
                str(self.home),
                "--agent",
                "codex",
            ],
            capture_output=True,
            timeout=40,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(self.installer().manifest["excluded_categories"], ["design"])
        self.assertFalse((self.home / ".agents/skills/applying-design-systems").exists())
        self.assertTrue((self.home / ".agents/skills/usual-korean/SKILL.md").is_file())

    def test_windows_wsl_backend_is_preserved_and_uses_argument_list(self):
        installer = self.installer()
        backend = {"distribution": "Ubuntu", "launcher": "/home/example/.local/bin/joongi-hub"}
        installer.manifest["wsl_backend"] = backend
        installer.install(["codex"])
        code = (installer.runtime / "scripts/hub_launcher.py").read_text()
        self.assertIn("subprocess.call", code)
        self.assertIn("wsl.exe", code)
        self.assertIn("sys.argv[1:]", code)
        self.assertEqual(self.installer().manifest["wsl_backend"], backend)
        self.assertTrue((installer.runtime / "scripts/verify_release.py").is_file())

    def test_delegated_mode_and_start_use_wsl_state_without_creating_native_state(self):
        installer = self.installer()
        backend = {"distribution": "Ubuntu", "launcher": "/home/example/.local/bin/joongi-hub"}
        installer.manifest["wsl_backend"] = backend
        installer.install(["codex"])
        with patch("scripts.install_manager.run_wsl_hub") as forwarded:
            self.assertEqual(
                main(
                    [
                        "update",
                        "--home",
                        str(self.home),
                        "--source",
                        str(self.source),
                        "--mode",
                        "http",
                        "--start",
                        "--port",
                        "0",
                    ]
                ),
                0,
            )
        expected = [["configure", "--mode", "http"], ["start", "--port", "0"]]
        if os.name == "nt":
            expected.insert(0, ["components", "--expect", "skills,hub,runtime"])
        self.assertEqual(
            [call.args for call in forwarded.call_args_list],
            [(backend, command) for command in expected],
        )
        self.assertFalse((self.home / ".local/share/joongi-hub/connection.json").exists())

    def test_dry_run_writes_nothing(self):
        installer = self.installer(dry_run=True)
        installer.install(["claude", "codex"])
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertTrue(installer.messages)

    def test_installed_manager_uninstalls_itself_and_preserves_exit_status(self):
        home = self.root / "self uninstall 한글"
        Installer(home, Path(__file__).resolve().parents[1]).install(["codex"])
        manager = (
            home / ".local/bin" / ("joongi-skills.cmd" if os.name == "nt" else "joongi-skills")
        )
        hub = home / ".local/bin" / ("joongi-hub.cmd" if os.name == "nt" else "joongi-hub")
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "hub_search", "arguments": {"query": "usual-korean"}},
            },
        ]
        stdio = subprocess.run(
            [str(hub), "stdio"],
            input="".join(json.dumps(m) + "\n" for m in messages).encode(),
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(stdio.returncode, 0)
        replies = [json.loads(line) for line in stdio.stdout.splitlines()]
        self.assertIn("usual-korean", replies[-1]["result"]["content"][0]["text"])
        failed = subprocess.run([str(manager), "invalid-action"], capture_output=True, timeout=30)
        self.assertEqual(failed.returncode, 2)
        self.assertTrue(failed.stderr)
        result = subprocess.run(
            [str(manager), "uninstall", "--home", str(home)], capture_output=True, timeout=30
        )
        self.assertFalse(manager.exists())
        self.assertFalse((home / ".local/share/joongi-skills/runtime").exists())
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))

    def test_cli_uses_utf8_for_korean_paths_under_legacy_windows_encoding(self):
        (self.source / "LICENSE").write_text("MIT License\n", encoding="utf-8")
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(Path(__file__).resolve().parents[1] / "scripts/install_manager.py"),
                "install",
                "--home",
                str(self.root / "한국어 홈"),
                "--source",
                str(self.source),
                "--agent",
                "codex",
            ],
            env={**os.environ, "PYTHONIOENCODING": "cp1252"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("한국어 홈", result.stdout)
        launcher = (
            self.root
            / "한국어 홈/.local/bin"
            / ("joongi-hub.cmd" if os.name == "nt" else "joongi-hub")
        )
        launched = subprocess.run([str(launcher)], capture_output=True, timeout=20)
        self.assertEqual(launched.returncode, 0, launched.stderr.decode("utf-8", errors="replace"))
        self.assertIn(b"hub-ok", launched.stdout)
        self.assertEqual(
            (self.root / "한국어 홈/.local/share/joongi-skills/runtime/LICENSE").read_text(),
            "MIT License\n",
        )

    def test_foreign_skill_conflict_aborts_before_runtime_install(self):
        foreign = self.home / ".claude/skills/example"
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_text("mine")
        with self.assertRaises(InstallError):
            self.installer().install(["claude"])
        self.assertFalse((self.home / ".local").exists())
        self.assertEqual((foreign / "SKILL.md").read_text(), "mine")

    def test_modified_skill_is_preserved_on_update_and_uninstall(self):
        self.installer().install(["claude"])
        target = self.home / ".claude/skills/example/SKILL.md"
        target.write_text("local edits")
        with self.assertRaises(InstallError):
            self.installer().install(["claude"])
        self.installer().uninstall()
        self.assertEqual(target.read_text(), "local edits")
        self.assertFalse((self.home / ".local/share/joongi-skills/runtime").exists())

    def test_json_registration_preserves_unrelated_settings_and_secret(self):
        config = self.home / ".claude.json"
        unrelated = {
            "mcpServers": {"other": {"command": "other", "env": {"TOKEN": "secret"}}},
            "theme": "light",
        }
        config.write_text(json.dumps(unrelated))
        self.installer().install(["claude"])
        installed = json.loads(config.read_text())
        self.assertEqual(installed["mcpServers"]["other"], unrelated["mcpServers"]["other"])
        manifest = (self.home / ".local/share/joongi-skills/installation.json").read_text()
        self.assertNotIn("secret", manifest)
        self.installer().uninstall()
        self.assertEqual(json.loads(config.read_text()), unrelated)

    def test_codex_registration_preserves_toml_and_removes_only_managed_block(self):
        config = self.home / ".codex/config.toml"
        config.parent.mkdir()
        original = 'model = "example"\n[mcp_servers.other]\ncommand = "other"\n'
        config.write_text(original)
        self.installer().install(["codex"])
        self.assertTrue((self.home / ".agents/skills/example/SKILL.md").exists())
        self.installer().install(["codex"])
        self.assertEqual(config.read_text().count("BEGIN joongi-skills"), 1)
        self.installer().uninstall()
        self.assertEqual(config.read_text(), original)

    def test_existing_mcp_name_is_not_overwritten(self):
        config = self.home / ".claude.json"
        config.write_text('{"mcpServers":{"joongi-hub":{"command":"mine"}}}')
        with self.assertRaises(InstallError):
            self.installer().install(["claude"])
        self.assertEqual(
            json.loads(config.read_text())["mcpServers"]["joongi-hub"]["command"], "mine"
        )
        self.assertFalse((self.home / ".local").exists())

    def test_copilot_registration_tools_and_unrelated_settings(self):
        path = self.home / ".copilot/mcp-config.json"
        path.parent.mkdir()
        original = {"mcpServers": {"other": {"command": "other"}}, "preference": "keep"}
        path.write_text(json.dumps(original))
        self.installer().install(["copilot"])
        data = json.loads(path.read_text())
        self.assertEqual(data["mcpServers"]["joongi-hub"]["type"], "local")
        self.assertEqual(data["mcpServers"]["joongi-hub"]["tools"], ["*"])
        self.installer().install(["copilot"])
        self.installer().uninstall()
        self.assertEqual(json.loads(path.read_text()), original)

    def test_opencode_jsonc_preserves_comments_strings_and_user_changes(self):
        path = self.home / ".config/opencode/opencode.jsonc"
        path.parent.mkdir(parents=True)
        original = (
            '{ // user preferences\n  "model": "keep, } // literal",\n'
            '  "mcp": { /* servers */ "other": {"type":"local", "command":["other"]}, },\n}\n'
        )
        path.write_text(original)
        self.installer().install(["opencode"])
        installed = path.read_text()
        self.assertIn("// user preferences", installed)
        self.assertIn("/* servers */", installed)
        self.assertIn('"model": "keep, } // literal"', installed)
        data = jsonc_data(installed)
        self.assertEqual(data["mcp"]["joongi-hub"]["command"][-1], "stdio")
        self.installer().install(["opencode"])
        path.write_text(
            path.read_text().replace('"model": "keep, } // literal"', '"model": "new-model"')
        )
        self.installer().uninstall()
        remaining = path.read_text()
        self.assertIn("// user preferences", remaining)
        self.assertEqual(jsonc_data(remaining)["model"], "new-model")
        self.assertNotIn("joongi-hub", jsonc_data(remaining)["mcp"])
        self.assertEqual(jsonc_data(remaining)["mcp"]["other"], data["mcp"]["other"])

    def test_opencode_both_config_files_keep_precedence_and_detect_conflicts(self):
        directory = self.home / ".config/opencode"
        directory.mkdir(parents=True)
        (directory / "opencode.json").write_text('{"model":"baseline"}')
        (directory / "opencode.jsonc").write_text('{/* override */"model":"override"}')
        self.installer().install(["opencode"])
        self.assertEqual((directory / "opencode.json").read_text(), '{"model":"baseline"}')
        self.assertIn("joongi-hub", jsonc_data((directory / "opencode.jsonc").read_text())["mcp"])
        self.installer().uninstall()
        (directory / "opencode.json").write_text('{"mcp":{"joongi-hub":{"type":"local"}}}')
        with self.assertRaises(InstallError):
            self.installer().install(["opencode"])

    def test_opencode_foreign_and_modified_registration_is_preserved(self):
        path = self.home / ".config/opencode/opencode.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"mcp":{"joongi-hub":{"type":"local","command":["mine"]}}}')
        with self.assertRaises(InstallError):
            self.installer().install(["opencode"])
        path.write_text("{}")
        self.installer().install(["opencode"])
        data = json.loads(path.read_text())
        data["mcp"]["joongi-hub"]["enabled"] = False
        path.write_text(json.dumps(data))
        self.installer().uninstall()
        self.assertFalse(json.loads(path.read_text())["mcp"]["joongi-hub"]["enabled"])

    def test_jsonc_remove_any_member_position_keeps_valid_siblings(self):
        for original in [
            '{"mcp":{"joongi-hub":{},"a":{}}}',
            '{"mcp":{"a":{},"joongi-hub":{},"z":{}}}',
            '{"mcp":{"a":{},"joongi-hub":{}}}',
            '{"mcp":{"joongi-hub":{},}}',
        ]:
            with self.subTest(original=original):
                expected = jsonc_data(original)
                del expected["mcp"]["joongi-hub"]
                self.assertEqual(
                    jsonc_data(jsonc_update(original, "mcp", "joongi-hub", None)), expected
                )

    def test_jsonc_rejects_ambiguous_duplicates_and_invalid_comments(self):
        for value in ['{"mcp":{},"mcp":{}}', "{ /* unfinished", '{"mcp": []}']:
            with self.subTest(value=value), self.assertRaises((InstallError, ValueError)):
                jsonc_update(value, "mcp", "joongi-hub", {})

    def test_update_detects_copilot_and_opencode_without_manual_registration(self):
        self.installer().install(["claude"])
        (self.home / ".copilot").mkdir()
        (self.home / ".config/opencode").mkdir(parents=True)
        self.installer().install()
        self.assertIn(
            "joongi-hub",
            json.loads((self.home / ".copilot/mcp-config.json").read_text())["mcpServers"],
        )
        self.assertIn(
            "joongi-hub",
            jsonc_data((self.home / ".config/opencode/opencode.json").read_text())["mcp"],
        )

    def test_modified_mcp_registration_is_preserved(self):
        self.installer().install(["claude"])
        config = self.home / ".claude.json"
        value = json.loads(config.read_text())
        value["mcpServers"]["joongi-hub"]["args"] = ["mine"]
        config.write_text(json.dumps(value))
        self.installer().uninstall()
        self.assertEqual(
            json.loads(config.read_text())["mcpServers"]["joongi-hub"]["args"], ["mine"]
        )

    @unittest.skipIf(os.name == "nt", "symlink privileges vary on Windows")
    def test_symlinked_agent_directory_is_rejected(self):
        external = self.root / "external"
        external.mkdir()
        (self.home / ".claude").symlink_to(external, target_is_directory=True)
        with self.assertRaises(InstallError):
            self.installer().install(["claude"])
        self.assertEqual(list(external.iterdir()), [])

    @unittest.skipIf(os.name == "nt", "POSIX launcher; Windows exercised through installer tests")
    def test_launcher_handles_spaces_and_does_not_modify_runtime(self):
        self.installer().install(["claude"])
        launcher = self.home / ".local/bin/joongi-hub"
        result = subprocess.run([str(launcher)], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), "hub-ok")
        runtime = self.home / ".local/share/joongi-skills/runtime"
        self.assertEqual(list(runtime.rglob("__pycache__")), [])
        self.installer().install(["claude"])

    def test_uninstall_is_idempotent_and_keeps_foreign_skill(self):
        self.installer().install(["cursor"])
        foreign = self.home / ".cursor/skills/mine"
        foreign.mkdir()
        (foreign / "SKILL.md").write_text("mine")
        self.installer().uninstall()
        self.installer().uninstall()
        self.assertEqual((foreign / "SKILL.md").read_text(), "mine")

    def test_no_agents_still_installs_hub_without_creating_agent_dirs(self):
        self.installer().install()
        self.assertTrue((self.home / ".local/share/joongi-skills/runtime").exists())
        self.assertFalse((self.home / ".claude").exists())

    def test_update_removes_retired_skills_but_preserves_foreign_skills(self):
        self.installer().install(["claude"])
        foreign = self.home / ".claude/skills/foreign"
        foreign.mkdir()
        (foreign / "SKILL.md").write_text("mine")
        shutil.rmtree(self.skill)
        self.installer().install(["claude"])
        self.assertFalse((self.home / ".claude/skills/example").exists())
        self.assertEqual((foreign / "SKILL.md").read_text(), "mine")

    def test_download_rejects_traversal_before_writing(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            info = tarfile.TarInfo("../escaped")
            info.size = 4
            archive.addfile(info, io.BytesIO(b"oops"))
        raw = data.getvalue()
        manifest = json.dumps(
            {"sha256": hashlib.sha256(raw).hexdigest(), "revision": "a" * 40}
        ).encode()
        with (
            patch(
                "urllib.request.urlopen",
                side_effect=[
                    io.BytesIO(manifest),
                    io.BytesIO(raw),
                    io.BytesIO(b"fake-attestation"),
                ],
            ),
            patch("scripts.verify_release.verify_download", return_value={"revision": "a" * 40}),
        ):
            with self.assertRaises(InstallError):
                download_bundle("https://example.invalid", self.root / "extract")
        self.assertFalse((self.root / "escaped").exists())

    def test_download_rejects_checksum_mismatch(self):
        manifest = json.dumps({"sha256": "0" * 64}).encode()
        with patch(
            "urllib.request.urlopen", side_effect=[io.BytesIO(manifest), io.BytesIO(b"wrong")]
        ):
            with self.assertRaises(InstallError):
                download_bundle("https://example.invalid", self.root / "extract")

    def test_stale_manifest_aborts_without_changing_newer_installation(self):
        first = self.installer()
        second = self.installer()
        first.install(["claude"])
        with self.assertRaises(InstallError):
            second.install(["cursor"])
        self.assertFalse((self.home / ".cursor").exists())
        self.assertEqual(self.installer().manifest["agents"], ["claude"])

    def test_write_failure_rolls_back_existing_skill_and_runtime(self):
        self.installer().install(["claude"])
        original = (self.home / ".claude/skills/example/SKILL.md").read_text()
        (self.skill / "SKILL.md").write_text("new source")
        original_write = Path.write_bytes

        def fail_launcher(path, content):
            if path.name.startswith("joongi-hub"):
                raise OSError("simulated disk failure")
            return original_write(path, content)

        with patch.object(Path, "write_bytes", fail_launcher):
            with self.assertRaises(OSError):
                self.installer().install(["claude"])
        self.assertEqual((self.home / ".claude/skills/example/SKILL.md").read_text(), original)
        launcher_name = "joongi-hub.cmd" if os.name == "nt" else "joongi-hub"
        self.assertTrue((self.home / ".local/bin" / launcher_name).exists())
        self.assertFalse((self.home / ".local/share/joongi-skills/install.lock").exists())

    def test_recheck_original_and_manifest_after_health_check(self):
        config = self.home / ".codex/config.toml"
        config.parent.mkdir()
        config.write_bytes(b'model = "test"\n')
        self.installer().install(["codex"])
        marker = b"\n# saved by another editor\n"
        original = config.read_bytes()
        manager = self.installer()

        def late_save(_):
            (backup,) = config.parent.glob(".joongi-backup-*/original")
            backup.write_bytes(original + marker)

        manager.health_check = late_save
        with self.assertRaises(InstallError):
            manager.install(["codex"])
        self.assertEqual(config.read_bytes(), original + marker)
        manager = self.installer()
        replacement = json.dumps({**manager.manifest, "external": True}).encode()
        manager.health_check = lambda _: manager.manifest_path.write_bytes(replacement)
        with self.assertRaises(InstallError):
            manager.install(["codex"])
        self.assertEqual(manager.manifest_path.read_bytes(), replacement)
        self.assertEqual(config.read_bytes(), original + marker)

    def test_editor_replaces_settings_after_backup(self):
        config = self.home / ".codex/config.toml"
        config.parent.mkdir()
        original = b'model = "local-choice"\n'
        edited = original + b"# changed by editor\n"
        config.write_bytes(original)
        installer = self.installer()
        rename = Path.rename

        def save_after_move(path, destination):
            moved = rename(path, destination)
            if path == config:
                pending = path.with_suffix(".tmp")
                pending.write_bytes(edited)
                pending.replace(config)
            return moved

        with patch.object(Path, "rename", save_after_move), self.assertRaises(RollbackError):
            installer.install(["codex"])
        (backup,) = config.parent.glob(".joongi-backup-*/original")
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(config.read_bytes(), edited)
        self.assertFalse(installer.runtime.exists())
        self.assertFalse(installer.manifest_path.exists())

    def test_one_failed_rollback_keeps_original_and_restores_other_paths(self):
        config = self.home / ".codex/config.toml"
        config.parent.mkdir()
        original = b'model = "local-choice"\n'
        config.write_bytes(original)
        installer = self.installer()
        installer.health_check = unittest.mock.Mock(side_effect=OSError("health check failed"))
        move = installer._move_new

        def deny_restore(path, destination):
            if path.name == "original" and destination == config:
                raise PermissionError("busy")
            return move(path, destination)

        with (
            patch.object(installer, "_move_new", deny_restore),
            self.assertRaises(RollbackError) as error,
        ):
            installer.install(["codex"])
        (backup,) = config.parent.glob(".joongi-backup-*/original")
        self.assertEqual(backup.read_bytes(), original)
        self.assertIn(str(backup), str(error.exception))
        self.assertFalse(installer.runtime.exists())
        self.assertFalse((self.home / ".agents/skills/example").exists())
        self.assertFalse((installer.state / "install.lock").exists())

    def test_verified_bootstrap_and_fresh_clone_reinstall(self):
        revision = "a" * 40
        (self.source / "joongi_hub/connections.py").write_text("", encoding="utf-8")
        (self.source.parent / ".verified-revision").write_text(revision, encoding="ascii")
        args = ["--home", str(self.home), "--source", str(self.source)]
        with patch.dict(
            os.environ, {"JOONGI_INSTALL_DOWNLOAD_BASE": "https://example.invalid/project"}
        ):
            self.assertEqual(main(["install", *args]), 0)
        installed = self.installer()
        self.assertEqual(installed.manifest["source"], str(installed.runtime))
        self.assertEqual(installed.manifest["release_revision"], revision)
        with (
            patch(
                "scripts.install_manager.__file__",
                str(installed.runtime / "scripts/install_manager.py"),
            ),
            patch("scripts.install_manager.download_bundle") as download,
        ):
            self.assertEqual(main(["install", "--home", str(self.home)]), 0)
            download.assert_not_called()
        installed = self.installer()
        self.assertEqual(installed.manifest["download_base"], "https://example.invalid/project")
        self.assertEqual(installed.manifest["release_revision"], revision)
        installed.uninstall()
        self.assertNotIn("download_base", self.installer().manifest)
        self.assertEqual(main(["install", *args]), 0)
        self.assertEqual(self.installer().manifest["source"], str(self.source))
        self.assertNotIn("release_revision", self.installer().manifest)

    def test_update_ignores_only_managed_runtime_bytecode(self):
        self.installer().install(["codex"])
        cache = self.installer().runtime / "joongi_hub/__pycache__"
        cache.mkdir()
        (cache / "__main__.cpython-312.pyc").write_bytes(b"test")
        self.installer().install(["codex"])
        self.assertFalse(cache.exists())
        cache.mkdir()
        (cache / "local.cpython-312.pyc").write_bytes(b"test")
        with self.assertRaises(InstallError):
            self.installer().install(["codex"])

    def test_update_does_not_reinstall_removed_native_skills(self):
        self.installer().install(["codex"])
        self.installer().uninstall(skills_only=True)
        args = ["--home", str(self.home), "--source", str(self.source)]
        self.assertEqual(main(["update", *args]), 0)
        self.assertFalse((self.home / ".agents/skills/example").exists())
        self.assertEqual(main(["install", *args]), 0)
        self.assertTrue((self.home / ".agents/skills/example/SKILL.md").exists())

    def test_changes_before_apply_are_not_overwritten(self):
        path = self.home / ".agents/skills/example"
        for operation in ("create", "update", "remove"):
            with self.subTest(operation=operation):
                manager = self.installer()
                if operation == "remove":
                    manager.stage_removal(path)
                else:
                    manager._stage(path, self.skill, "tree")
                path.mkdir(parents=True, exist_ok=True)
                file = path / "SKILL.md"
                file.write_text("editing")
                with self.assertRaises(InstallError):
                    manager._apply()
                self.assertEqual(file.read_text(), "editing")
                shutil.rmtree(path)
                self.installer().install(["codex"])

    def test_update_remembers_pages_source(self):
        with patch.dict(
            os.environ, {"JOONGI_INSTALL_DOWNLOAD_BASE": "https://example.invalid/project"}
        ):
            self.assertEqual(
                main(["install", "--home", str(self.home), "--source", str(self.source)]), 0
            )
        with patch("scripts.install_manager.download_bundle", return_value=self.source) as download:
            self.assertEqual(main(["update", "--home", str(self.home)]), 0)
            self.assertEqual(download.call_args[0][0], "https://example.invalid/project")

    def test_explicit_local_source_clears_saved_pages_url(self):
        installer = self.installer()
        installer.manifest["download_base"] = "https://example.invalid/project"
        installer.install()
        with patch("scripts.install_manager.download_bundle") as download:
            self.assertEqual(
                main(["update", "--home", str(self.home), "--source", str(self.source)]), 0
            )
            download.assert_not_called()
        self.assertNotIn("download_base", self.installer().manifest)

    def test_codex_inline_or_single_quoted_existing_name_is_preserved(self):
        config = self.home / ".codex/config.toml"
        config.parent.mkdir()
        for original in ("[mcp_servers.'joongi-hub']\ncommand='mine'\n", "mcp_servers = {}\n"):
            config.write_text(original)
            with self.assertRaises(InstallError):
                self.installer().install(["codex"])
            self.assertEqual(config.read_text(), original)

    def test_manifest_parent_traversal_cannot_remove_files_outside_home(self):
        outside = self.root / "external.txt"
        outside.write_text("do not delete")
        installer = self.installer()
        installer.manifest["entries"]["../external.txt"] = {
            "kind": "file",
            "sha256": hashlib.sha256(outside.read_bytes()).hexdigest(),
        }
        with self.assertRaises(InstallError):
            installer.uninstall()
        self.assertEqual(outside.read_text(), "do not delete")

    def test_settings_changed_during_planning_are_not_overwritten(self):
        config = self.home / ".claude.json"
        config.write_text('{"theme":"original"}')
        installer = self.installer()
        installer._config("claude", self.home / ".local/bin/joongi-hub")
        config.write_text('{"theme":"changed while planning"}')
        with self.assertRaises(InstallError):
            installer._apply()
        self.assertEqual(json.loads(config.read_text()), {"theme": "changed while planning"})


if __name__ == "__main__":
    unittest.main()
