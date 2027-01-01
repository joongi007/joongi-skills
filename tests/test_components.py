"""Exercise the public installer and the actual installed stdio endpoint."""

from __future__ import annotations

import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from joongi_hub.errors import RpcError
from joongi_hub.service import Hub
from scripts.install_manager import COMPONENTS, Installer, InstallError, main

ROOT = Path(__file__).resolve().parents[1]


def request(index, method, **params):
    return {"jsonrpc": "2.0", "id": index, "method": method, "params": params}


class SelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        (self.home / ".codex").mkdir()
        self.config = self.home / ".codex/config.toml"
        self.config.write_text('# existing\n[mcp_servers.other]\ncommand = "other"\n')
        self.state = self.home / ".local/share/joongi-hub"
        self.state.mkdir(parents=True)
        self.owner = self.state / "user-data"
        self.owner.write_text("retained")
        self.manager = lambda: Installer(self.home, ROOT)

    def manage(self, action, *args):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(
                main([action, "--home", str(self.home), "--source", str(ROOT), *args]), 0
            )

    def stdio(self, manager, *calls):
        messages = [
            request(1, "initialize"),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            request(2, "tools/list"),
            *calls,
        ]
        p = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(manager.runtime / "scripts/hub_launcher.py"),
                "stdio",
                "--state-dir",
                str(self.state),
            ],
            cwd=self.home,
            input="".join(json.dumps(x) + "\n" for x in messages),
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=25,
            env={k: v for k, v in os.environ.items() if not k.startswith("JOONGI_")}
            | {"HOME": str(self.home), "USERPROFILE": str(self.home), "PYTHONUTF8": "1"},
        )
        return {row["id"]: row for row in map(json.loads, p.stdout.splitlines())}

    def test_all_combinations_switch_update_uninstall_and_preserve_user_data(self):
        options = [
            option for size in (1, 2, 3) for option in itertools.combinations(COMPONENTS, size)
        ]
        for components in options + [("skills",)]:
            with self.subTest(components=components):
                args = ["--components", ",".join(components)]
                if "skills" in components:
                    args += ["--skill", "usual-korean"]
                self.manage("install", *args)
                self.manage("update")
                manager = self.manager()
                status = manager.status()
                self.assertEqual(status["components"], list(components))
                self.assertEqual(self.owner.read_text(), "retained")
                config = self.config.read_text()
                self.assertIn("[mcp_servers.other]", config)
                self.assertEqual("joongi-hub" in config, components != ("skills",))
                self.assertEqual(
                    status["native_copies"].get("codex", []),
                    ["usual-korean"] if "skills" in components else [],
                )
                self.assertEqual(
                    status["bundled_source"],
                    ["usual-korean"] if {"skills", "hub"} <= set(components) else [],
                )
                if "skills" not in components:
                    self.assertFalse(list((manager.runtime / "skills").rglob("SKILL.md")))
                if components == ("skills",):
                    self.assertFalse(manager.hub_installed())
                    continue
                replies = self.stdio(
                    manager,
                    request(3, "tools/call", name="hub_workspace_capacity", arguments={}),
                    request(4, "tools/call", name="hub_list_servers", arguments={}),
                    request(
                        5,
                        "tools/call",
                        name="hub_call",
                        arguments={"name": "hub_workspace_capacity", "arguments": {}},
                    ),
                    request(6, "resources/list"),
                )
                tools = replies[2]["result"]["tools"]
                names = {tool["name"] for tool in tools}
                self.assertEqual("hub_workspace_capacity" in names, "runtime" in components)
                self.assertEqual("hub_search" in names, "hub" in components)
                self.assertEqual("result" in replies[3], "runtime" in components)
                self.assertEqual("result" in replies[4], "hub" in components)
                self.assertEqual("result" in replies[5], {"hub", "runtime"} <= set(components))
                self.assertEqual("result" in replies[6], "hub" in components)
                info = json.dumps([tools, replies[1]["result"]], ensure_ascii=False)
                self.assertNotIn("engineering-playbook", info)
                self.assertNotIn("building-procedural-3d", info)
                if "hub" not in components:
                    self.assertNotIn("hub_environment", info)
                    self.assertNotIn("hub_secret", info)
                    self.assertEqual(replies[1]["result"]["capabilities"], {"tools": {}})
                if "runtime" not in components:
                    self.assertNotIn("hub_workspace_", info)
        self.manage("uninstall")
        self.assertFalse(self.manager().runtime.exists())
        self.assertEqual(self.owner.read_text(), "retained")
        self.assertIn("[mcp_servers.other]", self.config.read_text())

    def test_native_only_copy_does_not_change_an_empty_source_on_update(self):
        for option in ("--hub-only", "--runtime-only"):
            self.manage("install", option)
            before = self.manager().status()
            self.manage("install", "--skills-only", "--skill", "usual-korean")
            self.manage("update")
            after = self.manager().status()
            self.assertEqual(after["components"], before["components"])
            self.assertEqual(after["native_copies"]["codex"], ["usual-korean"])
            self.assertEqual(after["bundled_source"], [])
            self.manage("uninstall")

    def test_user_flows_can_be_installed_read_and_removed_without_hub(self):
        name = "designing-user-flows"
        before = self.config.read_bytes()
        self.manage("install", "--skills-only", "--skill", name)
        self.manage("update")
        state = self.manager().status()
        self.assertEqual(state["native_copies"], {"codex": [name]})
        self.assertEqual(state["bundled_source"], [])
        self.assertFalse(self.manager().hub_installed())
        self.assertEqual(before, self.config.read_bytes())
        dest = self.home / ".agents/skills" / name
        source = ROOT / "skills" / name
        for path in source.rglob("*.md"):
            self.assertEqual((dest / path.relative_to(source)).read_bytes(), path.read_bytes())
        self.manage("uninstall")
        self.assertFalse(dest.exists())
        self.assertEqual(before, self.config.read_bytes())

    def test_explicit_prior_selection_excludes_new_guide_until_reset(self):
        all_names = sorted(path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md"))
        previous = [name for name in all_names if name != "designing-user-flows"]
        args = [option for name in previous for option in ("--skill", name)]
        self.manage("install", "--components", "skills,hub", *args)
        self.manage("update")
        state = self.manager().status()
        self.assertEqual(state["native_copies"]["codex"], previous)
        self.assertEqual(state["bundled_source"], previous)
        self.manage("install", "--reset-skill-selection")
        state = self.manager().status()
        self.assertIn("designing-user-flows", all_names)
        self.assertEqual(state["native_copies"]["codex"], all_names)
        self.assertEqual(state["bundled_source"], all_names)

    def test_web_native_choices_use_same_inventory_and_defaults_as_cli(self):
        (self.home / ".claude").mkdir()
        self.manage("install", "--components", "skills,hub", "--agent", "claude")
        hub = Hub(ROOT / "skills", self.state)
        self.addCleanup(hub.close)
        manager = hub.skill_manager
        manager.home = self.home
        manager.apply(manager.plan("install", ["usual-korean"], ["codex", "cursor"])["id"])
        for command in ([], ["update"]):
            if command:
                self.manage(*command)
            state = self.manager().status()
            for agent in ["codex", "cursor"]:
                self.assertEqual(state["native_copies"].get(agent), ["usual-korean"])
                self.assertIn(agent, state["native_only_agents"])
                self.assertNotIn(agent, self.manager().manifest.get("configs", {}))
        self.manage("install", "--runtime-only")
        self.assertFalse((self.home / ".agents/skills/usual-korean").exists())
        self.assertFalse((self.home / ".cursor/skills/usual-korean").exists())

    def test_update_named_selection_from_new_public_bundle(self):
        import shutil

        (self.home / ".claude").mkdir()
        self.manage("install", "--agent", "claude", "--skill", "usual-korean")
        self.manage("install", "--agent", "codex", "--skills-only", "--skill", "usual-korean")
        changed = self.home / "v2"
        shutil.copytree(self.manager().runtime, changed)
        source = changed / "skills/usual-korean/SKILL.md"
        source.write_text(source.read_text(encoding="utf-8") + "\nVersion 2", encoding="utf-8")
        for names in (["usual-korean"], None):
            updater = Installer(self.home, changed)
            updater.updating = True
            updater.install(skill_names=names)
            for root in (".agents", ".claude"):
                dest = self.home / root / "skills/usual-korean/SKILL.md"
                self.assertTrue(dest.read_text(encoding="utf-8").endswith("Version 2"))

    def test_reconcile_other_agents_does_not_register_native_only_agents(self):
        self.config.unlink()
        self.manage("install", "--agent", "claude")
        self.manage("install", "--agent", "codex", "--skills-only", "--skill", "usual-korean")
        for flags in (
            ["--runtime-only", "--agent", "claude"],
            ["--hub-only"],
            ["--components", "skills,hub"],
        ):
            self.manage("install", *flags)
            self.assertFalse(self.config.exists())
            self.assertIn("codex", self.manager().status()["native_only_agents"])
        self.manage("install", "--agent", "codex")
        self.assertTrue(self.config.exists())

    def test_replacing_overlay_reconciles_all_copies_immediately(self):
        (self.home / ".claude").mkdir()
        self.manage("install", "--hub-only")
        for agent in ("codex", "claude"):
            self.manage("install", "--skills-only", "--agent", agent, "--skill", "usual-korean")
        self.manage("install", "--hub-only", "--agent", "codex")
        after = self.manager().status()["native_copies"]
        self.assertEqual(after, {"codex": [], "claude": []})
        self.manage("update")
        self.assertEqual(self.manager().status()["native_copies"], after)

    def test_named_copy_does_not_opt_into_future_bundle_additions(self):
        import shutil

        from tests.test_projects import skill

        (self.home / ".claude").mkdir()
        self.manage("install", "--components", "skills,hub", "--agent", "claude")
        self.manage("install", "--skills-only", "--agent", "cursor", "--skill", "usual-korean")
        changed = self.home / "next"
        shutil.copytree(self.manager().runtime, changed)
        skill(changed / "skills", "upcoming-skill", "new release")
        updater = Installer(self.home, changed)
        updater.updating = True
        updater.install()
        state = self.manager().status()
        self.assertIn("upcoming-skill", state["native_copies"]["claude"])
        self.assertEqual(state["native_copies"]["cursor"], ["usual-korean"])

    def test_agent_exclusions_work_even_when_no_default_skills_are_enabled(self):
        for flag in ("--hub-only", "--runtime-only"):
            self.manage("install", flag, "--agent", "claude")
            self.manage(
                "install", "--skills-only", "--agent", "codex", "--exclude-category", "design"
            )
            for command in ([], ["update"]):
                if command:
                    self.manage(*command)
                native = self.manager().status()["native_copies"]
                self.assertEqual(
                    native["codex"],
                    ["development-workflows", "engineering-playbook", "usual-korean"],
                )
                self.assertEqual(native["claude"], [])
            self.manage("uninstall")

    def test_new_skill_only_agent_is_not_an_mcp_target_on_update(self):
        for initial in ([], ["--hub-only"], ["--runtime-only"], ["--components", "hub,runtime"]):
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                (home / ".claude").mkdir()
                common = ["--home", str(home), "--source", str(ROOT)]
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["install", *common, "--agent", "claude", *initial]), 0)
                    for command in (
                        ["install", "--skills-only", "--agent", "codex", "--skill", "usual-korean"],
                        ["update"],
                        ["update", "--skills-only"],
                        ["install"],
                        ["update"],
                    ):
                        self.assertEqual(main([*command, *common]), 0)
                        state = Installer(home, ROOT).status()
                        self.assertEqual(state["native_copies"]["codex"], ["usual-korean"])
                        self.assertFalse((home / ".codex/config.toml").exists())
                        if initial:
                            self.assertEqual(state["native_copies"]["claude"], [])
                    self.assertEqual(main(["install", *common, "--agent", "codex"]), 0)
                self.assertTrue((home / ".codex/config.toml").exists())

    def test_agent_only_selection_survives_update_and_does_not_expand_the_catalog(self):
        (self.home / ".claude").mkdir()
        for args in (
            ["--hub-only"],
            ["--runtime-only"],
            ["--components", "skills,hub", "--skill", "usual-korean"],
        ):
            self.manage("install", *args)
            before = self.manager().status()
            self.manage(
                "install", "--agent", "codex", "--skills-only", "--skill", "engineering-playbook"
            )
            for command in [["update"], ["update", "--skills-only"], ["install"]] + (
                [["install", "--components", "skills,hub,runtime"]]
                if args[0] == "--components"
                else []
            ):
                self.manage(*command)
                after = self.manager().status()
                self.assertIn("engineering-playbook", after["native_copies"]["codex"])
                self.assertEqual(
                    after["native_copies"].get("claude", []),
                    before["native_copies"].get("claude", []),
                )
                self.assertEqual(after["bundled_source"], before["bundled_source"])
            self.manage("uninstall")

    def test_explicit_native_update_restores_previously_removed_selection_only(self):
        self.manage("install", "--components", "skills,hub", "--skill", "usual-korean")
        self.manage("uninstall", "--skills-only")
        self.manage("update")
        self.assertEqual(self.manager().status()["native_copies"]["codex"], [])
        self.manage("update", "--skills-only")
        state = self.manager().status()
        self.assertEqual(state["native_copies"]["codex"], ["usual-korean"])
        self.assertEqual(state["bundled_source"], ["usual-korean"])

    def test_removed_copies_do_not_reappear_when_only_another_agent_returns(self):
        (self.home / ".claude").mkdir()
        self.manage("install", "--hub-only", "--agent", "claude")
        self.manage("install", "--skills-only", "--agent", "codex", "--skill", "usual-korean")
        self.manage("install", "--runtime-only")
        self.manage(
            "install", "--skills-only", "--agent", "claude", "--skill", "engineering-playbook"
        )
        self.manage("update")
        self.assertEqual(
            self.manager().status()["native_copies"],
            {"codex": [], "claude": ["engineering-playbook"]},
        )

    def test_web_registration_reenables_mcp_for_later_component_switches(self):
        (self.home / ".claude").mkdir()
        self.manage("install", "--agent", "claude")
        hub = Hub(ROOT / "skills", self.state)
        self.addCleanup(hub.close)
        skills = hub.skill_manager
        connections = hub.agent_connections
        skills.home = connections.home = self.home
        skills.apply(skills.plan("install", ["usual-korean"], ["codex"])["id"])
        connections.apply(connections.plan(["codex"])["id"])
        self.assertNotIn("codex", self.manager().status()["native_only_agents"])
        self.manage("install", "--components", "skills")
        self.assertNotIn("joongi-hub", self.config.read_text())
        self.manage("install", "--with-hub")
        self.assertTrue(self.manager().registration_matches("codex"))
        self.assertEqual(self.manager().status()["native_copies"]["codex"], ["usual-korean"])

    def test_restore_single_agent_uses_the_saved_name_filter(self):
        (self.home / ".claude").mkdir()
        self.manage("install", "--components", "skills,hub", "--skill", "usual-korean")
        self.manage("uninstall", "--skills-only")
        self.manage("update", "--skills-only", "--agent", "codex")
        for _ in range(2):
            self.assertEqual(
                self.manager().status()["native_copies"], {"codex": ["usual-korean"], "claude": []}
            )
            self.manage("update")

    def test_native_overlay_remembers_shared_and_per_agent_names_across_removal(self):
        (self.home / ".claude").mkdir()
        for args, target in (
            (["--hub-only"], []),
            (["--runtime-only"], ["--agent", "codex"]),
            (["--agent", "claude"], ["--agent", "codex"]),
        ):
            with self.subTest(args=args, target=target):
                self.manage("install", *args)
                self.manage("install", "--skills-only", *target, "--skill", "usual-korean")
                for remove in (False, True):
                    if remove:
                        self.manage("uninstall", "--skills-only")
                        self.manage("update")
                        self.assertFalse(self.manager().status()["native_copies"]["codex"])
                    self.manage("update", "--skills-only", *target)
                    self.manage("update")
                    state = self.manager().status()["native_copies"]
                    self.assertEqual(state["codex"], ["usual-korean"])
                    if remove and target:
                        self.assertEqual(state["claude"], [])
                self.manage("uninstall")

    def test_mcp_registration_first_does_not_expand_later_skill_selection(self):
        (self.home / ".claude").mkdir()
        self.manage("install", "--agent", "claude")
        hub = Hub(ROOT / "skills", self.state)
        self.addCleanup(hub.close)
        skills = hub.skill_manager
        connections = hub.agent_connections
        skills.home = connections.home = self.home
        connections.apply(connections.plan(["codex", "cursor"])["id"])
        self.manage("update")
        self.assertFalse(self.manager().status()["native_copies"]["codex"])
        skills.apply(skills.plan("install", ["usual-korean"], ["codex"])["id"])
        self.manage("install", "--skills-only", "--agent", "cursor", "--skill", "usual-korean")
        self.manage("update")
        state = self.manager().status()
        for agent in ("codex", "cursor"):
            self.assertEqual(state["native_copies"][agent], ["usual-korean"])
            self.assertTrue(self.manager().registration_matches(agent))

    def test_modified_copy_does_not_hide_a_new_web_install_after_removal(self):
        self.manage("install")
        root = self.home / ".agents/skills"
        modified = root / "usual-korean/SKILL.md"
        modified.write_text("local edits")
        self.manage("uninstall", "--skills-only")
        hub = Hub(ROOT / "skills", self.state)
        self.addCleanup(hub.close)
        skills = hub.skill_manager
        skills.home = self.home
        skills.apply(skills.plan("install", ["engineering-playbook"], ["codex"])["id"])
        self.manage("update")
        self.assertEqual(modified.read_text(), "local edits")
        self.assertTrue((root / "engineering-playbook/SKILL.md").is_file())
        self.assertEqual(
            self.manager().status()["native_copies"]["codex"],
            ["engineering-playbook", "usual-korean"],
        )

    def test_reinstall_preserves_partial_restore_and_full_restore_enables_new_agents(self):
        (self.home / ".claude").mkdir()
        self.manage("install", "--skill", "usual-korean")
        self.manage(
            "install", "--skills-only", "--agent", "codex", "--skill", "engineering-playbook"
        )
        self.manage("uninstall", "--skills-only")
        self.manage("update", "--skills-only", "--agent", "codex")
        self.manage("install")
        self.assertEqual(self.manager().status()["native_copies"]["claude"], [])
        self.manage("update", "--skills-only")
        (self.home / ".cursor").mkdir()
        self.manage("update")
        copies = self.manager().status()["native_copies"]
        self.assertEqual(copies["cursor"], ["usual-korean"])
        self.assertEqual(copies["claude"], copies["cursor"])
        self.assertEqual(copies["codex"], ["engineering-playbook", "usual-korean"])

    def test_mcp_only_web_registration_accepts_first_category_selection(self):
        self.manage("install", "--hub-only", "--agent", "claude")
        hub = Hub(ROOT / "skills", self.state)
        self.addCleanup(hub.close)
        connections = hub.agent_connections
        connections.home = self.home
        connections.apply(connections.plan(["codex"])["id"])
        self.manage("install", "--skills-only", "--agent", "codex", "--exclude-category", "design")
        self.manage("update")
        self.assertEqual(
            self.manager().status()["native_copies"]["codex"],
            ["development-workflows", "engineering-playbook", "usual-korean"],
        )

    def test_pre_component_agents_without_mcp_remain_native_only(self):
        (self.home / ".claude").mkdir()
        for route in ("web", "cli"):
            with self.subTest(route=route):
                self.manage("install", "--agent", "claude")
                self.manage(
                    "install", "--skills-only", "--agent", "codex", "--skill", "usual-korean"
                )
                manager = self.manager()
                old = manager.manifest
                old["skill_selection_version"] = 1
                for field in (
                    "native_only_agents",
                    "agent_selection",
                    "components",
                    "bundled_names",
                ):
                    old.pop(field, None)
                if route == "web":
                    old["agents"].remove("codex")
                else:
                    old["skill_overrides"] = {}
                    old["skill_names"] = ["usual-korean"]
                manager._apply()
                from joongi_hub.updates import managed_agents

                self.assertIn("codex", managed_agents(self.manager()))
                self.manage("update")
                self.manage("update")
                state = self.manager().status()
                self.assertEqual(state["native_copies"]["codex"], ["usual-korean"])
                self.assertNotIn("joongi-hub", self.config.read_text())
                self.assertTrue(self.manager().registration_matches("claude"))
                self.manage("uninstall")

    def downgrade_selection(self, *, standalone=False, verified_release=False):
        manager = self.manager()
        state = manager.manifest
        for field in (
            "custom_skills",
            "native_only_agents",
            "agent_selection",
            "components",
            "bundled_names",
        ):
            state.pop(field, None)
        if standalone:
            for field in ("skill_selection_version", "skills_only", "native_skills_disabled"):
                state.pop(field, None)
        else:
            state["skill_selection_version"] = 1
        if verified_release:
            # Current skill files no longer match the frozen pre-component checkout.
            state["release_revision"] = "a" * 40
        state["agents"] = sorted(state.get("configs", {}))
        manager._apply(record_source=False)

    def test_legacy_checkout_recovers_only_the_original_public_skill_inventory(self):
        self.manage("install", "--agent", "codex", "--skill", "usual-korean")
        manager = self.manager()
        self.downgrade_selection()
        # The previous installer recorded file hashes. Replay the public LF inventory
        # from ca40930 without requiring Git history or trusting a current checkout.
        record = manager.manifest_path
        state = json.loads(record.read_text(encoding="utf-8"))
        self.assertNotIn("release_revision", state)
        runtime = manager.runtime.relative_to(self.home).as_posix()
        inventory = ROOT / "tests/fixtures/skills_ca40930.sha256"
        checksums = inventory.read_text(encoding="ascii").splitlines()
        original = {path: digest for digest, path in (line.split("  ", 1) for line in checksums)}
        copy = ".agents/skills/usual-korean"
        prefix = "skills/usual-korean/"
        entries = state["entries"]
        entries[runtime]["files"].update(original)
        entries[copy]["files"] = {
            path.removeprefix(prefix): value
            for path, value in original.items()
            if path.startswith(prefix)
        }
        record.write_text(json.dumps(state), encoding="utf-8")
        self.assertNotIn(copy, self.manager().manifest.get("custom_skills", {}))
        # Even if this copy matches, an unrelated file change makes the fork unverified.
        entries[runtime]["files"]["skills/engineering-playbook/SKILL.md"] = "0" * 64
        record.write_text(json.dumps(state), encoding="utf-8")
        self.assertIn(copy, self.manager().manifest["custom_skills"])

    def test_legacy_web_connection_and_single_copy_remain_distinct(self):
        from joongi_hub.updates import apply_release

        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                for directory in (".claude", ".cursor"):
                    (self.home / directory).mkdir(exist_ok=True)
                self.manage("install", "--agent", "claude")
                with self.subTest(phase="connect"):
                    hub = Hub(ROOT / "skills", self.state)
                    self.addCleanup(hub.close)
                    conn, skills = hub.agent_connections, hub.skill_manager
                    conn.home = skills.home = self.home
                    conn.apply(conn.plan(["cursor", "codex"])["id"])
                    skills.apply(skills.plan("install", ["usual-korean"], ["codex"])["id"])
                self.downgrade_selection()
                if automatic:
                    apply_release(self.manager(), "a" * 40, automatic=True)
                else:
                    self.manage("update")
                self.manage("update")
                state = self.manager().status()
                self.assertEqual(state["native_copies"]["codex"], ["usual-korean"])
                self.assertEqual(state["native_copies"]["cursor"], [])
                self.assertEqual(
                    sorted(state["native_copies"]["claude"]), sorted(state["bundled_source"])
                )
                for agent in ("claude", "codex", "cursor"):
                    self.assertTrue(self.manager().registration_matches(agent))
                self.manage("uninstall")

    def test_legacy_custom_copy_remains_unchanged_until_source_is_confirmed(self):
        from tests.test_projects import skill

        (self.home / ".claude").mkdir()
        self.manage("install", "--agent", "claude")
        custom = self.home / "my-team" / "skills"
        names = ["team", "usual-korean"]
        for name in names:
            skill(custom, name, "original team")
        hub = Hub(custom, self.state)
        self.addCleanup(hub.close)
        skills = hub.skill_manager
        skills.home = self.home
        skills.apply(skills.plan("install", names, ["codex"])["id"])
        self.downgrade_selection(verified_release=True)
        self.manage("update")
        self.manage("update")
        for name in names:
            target = self.home / ".agents/skills" / name / "SKILL.md"
            self.assertEqual(target.read_bytes(), (custom / name / "SKILL.md").read_bytes())
        self.assertFalse(self.manager().registration_matches("codex"))
        public = Hub(ROOT / "skills", self.home / "public")
        self.addCleanup(public.close)
        public.skill_manager.home = self.home
        blocked = public.skill_manager.plan("install", ["usual-korean"], ["codex"])
        self.assertEqual(blocked["actions"][0]["action"], "blocked")
        skills.apply(skills.plan("install", names, ["codex"])["id"])
        skill(custom, "team", "team update")
        skills.apply(skills.plan("update", ["team"], ["codex"])["id"])
        self.assertIn("team update", (self.home / ".agents/skills/team/SKILL.md").read_text())
        self.assertEqual(set(self.manager().manifest["custom_skills"].values()), {str(custom)})

    def test_legacy_web_copy_without_launcher_never_opts_in_to_mcp(self):
        (self.home / ".claude").mkdir()
        hub = Hub(ROOT / "skills", self.state)
        self.addCleanup(hub.close)
        manager = hub.skill_manager
        manager.home = self.home
        manager.apply(manager.plan("install", ["usual-korean"], ["codex"])["id"])
        self.downgrade_selection(standalone=True)
        for _ in range(2):
            self.manage("update")
            state = self.manager().status()
            self.assertEqual(state["components"], ["skills"])
            self.assertFalse(self.manager().hub_installed())
            self.assertFalse(self.manager().manifest.get("configs"))
            self.assertEqual(state["native_copies"]["codex"], ["usual-korean"])
            self.assertFalse(state["native_copies"].get("claude"))

    def test_legacy_checkout_connections_without_a_launcher(self):
        (self.home / ".cursor").mkdir()
        for action in ("connect", "combined", "separate"):
            with self.subTest(action=action):
                hub = Hub(ROOT / "skills", self.state)
                self.addCleanup(hub.close)
                conn, skills = hub.agent_connections, hub.skill_manager
                conn.home = skills.home = self.home
                agents = ["cursor"] if action == "separate" else ["cursor", "codex"]
                conn.apply(conn.plan(agents)["id"])
                if action != "connect":
                    skills.apply(skills.plan("install", ["usual-korean"], ["codex"])["id"])
                self.downgrade_selection(standalone=True)
                original = self.config.read_bytes()
                for _ in range(2):
                    self.manage("update")
                    current = self.manager()
                    copies = current.status()["native_copies"]
                    self.assertEqual(copies["cursor"], [])
                    self.assertEqual(
                        copies["codex"], [] if action == "connect" else ["usual-korean"]
                    )
                    self.assertEqual(set(current.manifest["configs"]), set(agents))
                    self.assertEqual(self.config.read_bytes(), original)
                self.manage("uninstall")

    def test_legacy_overlaid_update_with_no_explicit_override_preserves_team_copy(self):
        from tests.test_projects import skill

        self.manage("install", "--agent", "codex")
        custom = self.home / "team" / "skills"
        skill(custom, "usual-korean", "team version")
        manager = self.manager()
        target = self.home / ".agents/skills/usual-korean"
        manager._stage(target, custom / "usual-korean", "tree")
        manager._apply()
        self.downgrade_selection(verified_release=True)
        self.assertFalse(self.manager().manifest.get("skill_overrides"))
        self.manage("update")
        self.assertIn("team version", (target / "SKILL.md").read_text())

    def test_legacy_private_mirror_does_not_prove_bundled_origin(self):
        from tests.test_projects import skill

        custom = self.home / "personal"
        names = ["usual-korean", "mine-only"]
        for name in names:
            skill(custom / "skills", name, "private mirror")
        Installer(self.home, custom).install(["codex"], skills_only=True)
        old = self.manager()
        old.manifest["skill_overrides"] = {".agents/skills/" + name: True for name in names}
        old._apply(record_source=False)
        self.downgrade_selection()
        for _ in range(2):
            self.manage("update")
            status = self.manager().status()
            self.assertCountEqual(status["native_copies"]["codex"], names)
            self.assertFalse(self.manager().hub_installed())
            for name in names:
                path = self.home / ".agents/skills" / name / "SKILL.md"
                self.assertIn("private mirror", path.read_text())

    def test_legacy_fork_with_public_install_files_keeps_its_own_skills(self):
        import shutil

        from tests.test_projects import skill

        custom = self.home / "fork"
        custom.mkdir()
        for name in ("VERSION", "LICENSE", "install.sh", "install.ps1"):
            shutil.copy2(ROOT / name, custom / name)
        shutil.copytree(ROOT / "skills", custom / "skills")
        for name in ("usual-korean", "mine-only"):
            skill(custom / "skills", name, "user fork")
        (self.home / ".cursor").mkdir()
        hub = Hub(custom / "skills", self.state)
        self.addCleanup(hub.close)
        conn = hub.agent_connections
        conn.home = self.home
        conn.apply(conn.plan(["cursor"])["id"])
        installer = Installer(self.home, custom)
        installer.install(["codex"], skills_only=True, skill_names=["usual-korean", "mine-only"])
        self.downgrade_selection()
        for _ in range(2):
            self.manage("update")
            current = self.manager()
            self.assertEqual(current.status()["components"], ["skills"])
            self.assertFalse(current.hub_installed())
            self.assertTrue(current.registration_matches("cursor"))
            self.assertFalse(current.status()["native_copies"].get("cursor"))
            for name in ("usual-korean", "mine-only"):
                self.assertIn(
                    "user fork", (self.home / ".agents/skills" / name / "SKILL.md").read_text()
                )

    def test_first_migration_cannot_leave_an_obsolete_manager_in_charge(self):
        self.manage("install", "--agent", "codex")
        self.downgrade_selection()
        current = self.manager()
        before = current.manifest_path.read_bytes()
        for name in ("components.py", "installed-components.json"):
            (current.runtime / "joongi_hub" / name).unlink()
        with self.assertRaisesRegex(InstallError, "without --skills-only"):
            current.install(["codex"], skills_only=True)
        self.assertEqual(current.manifest_path.read_bytes(), before)

    def test_latest_checkout_never_restores_a_pre_component_manager(self):
        self.manage("install", "--agent", "codex")
        old = self.home / "older"
        for folder in ("skills", "scripts", "joongi_hub"):
            (old / folder).mkdir(parents=True)
        for name in ("scripts/install_manager.py", "joongi_hub/__main__.py"):
            (old / name).write_text("raise RuntimeError('old')")
        state = self.manager()
        state.manifest["source"] = str(old)
        state._apply(record_source=False)
        self.downgrade_selection()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["update", "--home", str(self.home)]), 0)
        self.assertEqual(self.manager().manifest["source"], str(ROOT))
        installed = self.manager().runtime / "scripts/install_manager.py"
        self.assertEqual(installed.read_bytes(), (ROOT / "scripts/install_manager.py").read_bytes())
        for only in (False, True):
            with self.assertRaisesRegex(InstallError, "predates component selection"):
                Installer(self.home, old).install(["codex"], skills_only=only)

    def test_legacy_team_directory_is_not_the_official_bundle_after_first_update(self):
        from tests.test_projects import skill

        custom = self.home / "team" / "skills"
        names = ["usual-korean", "private"]
        for name in names:
            skill(custom, name, "private copy")
        hub = Hub(custom, self.state)
        self.addCleanup(hub.close)
        manager = hub.skill_manager
        manager.home = self.home
        manager.apply(manager.plan("install", names, ["codex"])["id"])
        old = self.manager()
        old.manifest["source"] = str(custom.parent)
        old._apply(record_source=False)
        self.downgrade_selection(standalone=True)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["update", "--home", str(self.home)]), 0)
        mirror = Hub(self.manager().runtime / "skills", self.home / "mirror")
        self.addCleanup(mirror.close)
        manager = mirror.skill_manager
        manager.home = self.home
        plan = manager.plan("install", names, ["codex"])
        self.assertEqual(plan["source"], str(custom))
        self.assertTrue(plan["custom_source"])
        self.assertEqual([row["action"] for row in plan["actions"]], ["unchanged", "unchanged"])
        manager.apply(plan["id"])
        self.assertEqual(set(self.manager().manifest["custom_skills"].values()), {str(custom)})
        self.manage("update")
        for name in names:
            self.assertIn(
                "private copy", (self.home / ".agents/skills" / name / "SKILL.md").read_text()
            )

    def test_full_restore_of_one_overlay_keeps_other_mcp_clients_empty(self):
        (self.home / ".claude").mkdir()
        for mode in ("--hub-only", "--runtime-only"):
            self.manage("install", mode)
            self.manage(
                "install", "--skills-only", "--agent", "codex", "--exclude-category", "design"
            )
            original = self.manager().status()["native_copies"]
            self.assertEqual(original["claude"], [])
            self.manage("uninstall", "--skills-only")
            self.manage("update", "--skills-only")
            self.manage("update")
            self.assertEqual(self.manager().status()["native_copies"], original)
            self.manage("uninstall")

    def test_web_custom_restore_does_not_replace_paused_public_choices(self):
        from tests.test_projects import skill

        self.manage("install", "--skill", "engineering-playbook")
        custom = self.home / "team"
        skill(custom, "usual-korean", "team choice")
        hub = Hub(custom, self.state)
        self.addCleanup(hub.close)
        skills = hub.skill_manager
        skills.home = self.home
        for attempt in range(2):
            if attempt:
                self.manage("uninstall", "--skills-only")
            skills.apply(skills.plan("install", ["usual-korean"], ["codex"])["id"])
        self.manage("update")
        self.assertEqual(self.manager().status()["native_copies"]["codex"], ["usual-korean"])
        self.manage("update", "--skills-only")
        self.assertEqual(
            self.manager().status()["native_copies"]["codex"],
            ["engineering-playbook", "usual-korean"],
        )
        self.assertIn(
            "team choice", (self.home / ".agents/skills/usual-korean/SKILL.md").read_text()
        )

    def test_skills_restore_reports_partial_conflict_but_restores_other_agents(self):
        (self.home / ".claude").mkdir()
        self.manage("install", "--skill", "usual-korean", "--skill", "engineering-playbook")
        edited = self.home / ".agents/skills/usual-korean/SKILL.md"
        edited.write_text("local")
        self.manage("uninstall", "--skills-only")
        cmd = ["update", "--skills-only", "--source", str(ROOT), "--home", str(self.home)]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(cmd), 2)
            self.assertIn("skipped", error.getvalue())
        self.assertEqual(edited.read_text(), "local")
        self.assertEqual(
            self.manager().status()["native_copies"]["claude"],
            ["engineering-playbook", "usual-korean"],
        )

    def test_first_scoped_name_after_full_install_keeps_other_copies_unmodified(self):
        import shutil

        from tests.test_projects import skill

        (self.home / ".claude").mkdir()
        self.manage("install")
        self.manage("install", "--skills-only", "--agent", "codex", "--skill", "usual-korean")
        changed = self.home / "next"
        shutil.copytree(self.manager().runtime, changed)
        skill(changed / "skills", "new-skill", "new release")
        file = "engineering-playbook/SKILL.md"
        (changed / "skills" / file).write_text("revised")
        updater = Installer(self.home, changed)
        updater.updating = True
        updater.install()
        copies = self.manager().status()["native_copies"]
        self.assertIn("new-skill", copies["claude"])
        self.assertNotIn("new-skill", copies["codex"])
        self.assertEqual((self.home / ".claude/skills" / file).read_text(), "revised")
        self.assertEqual(
            (self.home / ".agents/skills" / file).read_bytes(),
            (ROOT / "skills" / file).read_bytes(),
        )

    def test_scoped_reset_survives_update_but_not_new_category_exclusions(self):
        (self.home / ".claude").mkdir()
        self.manage("install", "--exclude-category", "design")
        selected = self.manager().status()["native_copies"]["claude"]
        self.manage("install", "--skills-only", "--agent", "codex", "--reset-skill-selection")
        for _ in range(2):
            state = self.manager().status()
            self.assertEqual(state["native_copies"]["claude"], selected)
            self.assertEqual(state["native_copies"]["codex"], state["bundled_source"])
            self.manage("update")
        self.manage("update", "--exclude-category", "design")
        self.assertEqual(self.manager().status()["native_copies"]["codex"], selected)

    def test_move_clone_then_update_new_agent_from_selected_snapshot(self):
        self.manage("install", "--components", "skills,hub", "--skill", "usual-korean")
        manager = self.manager()
        record = manager.state / "installation.json"
        manifest = json.loads(record.read_text())
        manifest["source"] = str(self.home / "missing")
        record.write_text(json.dumps(manifest))
        (self.home / ".claude").mkdir()

        runner = self.home / "separate-test-home"
        runner.mkdir()

        def snapshot(*args):
            return subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(manager.runtime / "scripts/install_manager.py"),
                    "update",
                    "--home",
                    str(self.home),
                    *args,
                ],
                cwd=self.home,
                capture_output=True,
                timeout=30,
                env={k: v for k, v in os.environ.items() if not k.startswith("JOONGI_")}
                | {"HOME": str(runner), "USERPROFILE": str(runner)},
            )

        result = snapshot()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.manager().status()["native_copies"]["claude"], ["usual-korean"])
        self.assertNotEqual(snapshot("--reset-skill-selection").returncode, 0)
        self.assertEqual(self.manager().status()["bundled_source"], ["usual-korean"])

    def test_skill_bootstrap_expands_from_full_checkout_and_supports_explicit_reset(self):
        self.manage("install", "--skills-only", "--skill", "usual-korean")
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(self.manager().runtime / "scripts/install_manager.py"),
                "install",
                "--components",
                "skills,hub",
                "--home",
                str(self.home),
                "--source",
                str(ROOT),
            ],
            check=True,
            capture_output=True,
        )
        self.assertEqual(self.manager().status()["bundled_source"], ["usual-korean"])
        self.manage("install", "--reset-skill-selection", "--skill", "applying-design-systems")
        status = self.manager().status()
        self.assertEqual(status["native_copies"]["codex"], ["applying-design-systems"])
        self.assertEqual(status["bundled_source"], ["applying-design-systems"])
        self.assertFalse((self.home / ".agents/skills/usual-korean").exists())
        local = self.home / ".agents/skills/applying-design-systems/SKILL.md"
        local.write_text("locally edited")
        self.manage("uninstall")
        self.assertEqual(local.read_text(), "locally edited")
        self.assertFalse(self.manager().status()["components"])

    def test_dry_run_and_removed_registration(self):
        dry = Installer(self.home, ROOT, dry_run=True)
        dry.install(["codex"], components=["hub", "skills"], skill_names=["usual-korean"])
        self.assertTrue(
            any("Hub bundled search source: usual-korean" in line for line in dry.messages)
        )
        self.assertFalse(dry.runtime.exists())
        self.manage("install", "--runtime-only")
        manager = self.manager()
        text = self.config.read_text()
        self.config.write_text(text.replace(manager.manifest["configs"]["codex"]["block"], ""))
        with self.assertRaisesRegex(InstallError, "registration"):
            manager.install(["codex"], components=["hub"])
        self.assertNotIn("joongi-hub", self.config.read_text())

    def test_stateless_http_omits_unavailable_actions_in_every_component_mix(self):
        for active in [("hub", "runtime"), ("runtime",), COMPONENTS]:
            with patch("joongi_hub.components.installed", return_value=active):
                hub = Hub(ROOT / "skills", self.home / "-".join(active))
            self.addCleanup(hub.close)
            hub.projects.put({"id": "example", "root": str(self.home)})
            scope = hub.scoped("example")
            scope.workspace.configure(
                scope.project,
                {
                    "presets": {
                        "lint": {
                            "kind": "job",
                            "backend": "compose",
                            "docker_socket": str(self.home / "docker.sock"),
                            "components": {"check": {"image": "test:v1"}},
                        }
                    }
                },
            )
            for mode in ("compact", "search-first"):
                if "hub" in active:
                    scope.configure_catalog({"exposure": mode})
                context = {"http": True, "owner": "http-local", "version": "2026-07-28"}
                hidden = {
                    "hub_open_settings",
                    "hub_workspace_submit",
                    "hub_workspace_stop",
                    "hub_infra_lease",
                }
                tools = scope.rpc(request(1, "tools/list"), context)["result"]["tools"]
                self.assertFalse(hidden.intersection(t["name"] for t in tools))
                if "hub" in active:
                    response = scope.rpc(
                        request(
                            2,
                            "tools/call",
                            name="hub_search",
                            arguments={"query": "hub_workspace_submit"},
                        ),
                        context,
                    )
                    self.assertEqual(json.loads(response["result"]["content"][0]["text"]), [])
                self.assertIn("hub_workspace_submit", [t["name"] for t in scope.tools()])

    def test_runtime_discovery_distinguishes_local_session_and_stateless_http(self):
        with patch("joongi_hub.components.installed", return_value=("runtime",)):
            hub = Hub(ROOT / "skills", self.state)
            self.addCleanup(hub.close)
            hub.projects.put({"id": "example", "root": str(self.home)})
            scope = hub.scoped("example")
            scope.workspace.configure(
                scope.project,
                {
                    "presets": {
                        "lint": {
                            "kind": "job",
                            "backend": "compose",
                            "docker_socket": str(self.home / "docker.sock"),
                            "components": {"check": {"image": "test:v1"}},
                        }
                    }
                },
            )
            local = scope.session_instructions()
            self.assertIn("hub_open_settings", local)
            self.assertIn("hub_workspace_submit", local)
            context = {"http": True, "owner": "http-local", "version": "2026-07-28"}
            for index, method in enumerate(("server/discover", "tools/list")):
                result = scope.rpc(request(index, method), context)["result"]
                self.assertNotIn(
                    "skills", result["_meta"]["io.modelcontextprotocol/serverInfo"]["description"]
                )
                self.assertNotIn("hub_open_settings", str(result))
                self.assertNotIn("hub_workspace_submit", str(result))
            status = scope.workspace.status(scope.project)
            status["presets"][0]["credential_delivery"] = True
            with patch.object(scope.workspace, "status", return_value=status):
                self.assertNotIn("hub_workspace_submit", scope.session_instructions())
                for name in ("hub_workspace_configure", "hub_workspace_capacity"):
                    result = json.loads(scope.invoke(name, {})["content"][0]["text"])
                    self.assertEqual(result["requires_hub"], ["lint"])
                    self.assertEqual(result["presets"], [])

    def test_incomplete_or_obsolete_source_cannot_claim_a_focused_install(self):
        self.manage("install", "--runtime-only")
        old = self.home / "older"
        (old / "skills").mkdir(parents=True)
        with self.assertRaisesRegex(InstallError, "full checkout"):
            Installer(self.home, old).install(components=["runtime"])
        (old / "joongi_hub").mkdir()
        (old / "joongi_hub/__main__.py").write_text("print('old')")
        for components in (["hub"], ["runtime"], ["hub", "runtime"]):
            with self.assertRaisesRegex(InstallError, "cannot select components"):
                Installer(self.home, old).install(components=components)
        self.assertEqual(self.manager().status()["components"], ["runtime"])

    def test_native_overlay_uses_the_saved_verified_release(self):
        self.manage("install", "--runtime-only")
        cur = self.manager()
        manifest = cur.manifest
        manifest.update(download_base="https://example.invalid/trial", source=str(cur.runtime))
        cur.manifest_path.write_text(json.dumps(manifest))
        with (
            patch(
                "scripts.install_manager.__file__", str(cur.runtime / "scripts/install_manager.py")
            ),
            patch("scripts.install_manager.download_bundle", return_value=ROOT) as download,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                main(
                    [
                        "install",
                        "--home",
                        str(self.home),
                        "--skills-only",
                        "--skill",
                        "usual-korean",
                    ]
                ),
                0,
            )
        download.assert_called_once()
        self.assertTrue((self.home / ".agents/skills/usual-korean/SKILL.md").exists())
        self.assertEqual(self.manager().status()["components"], ["runtime"])

    def test_partial_release_does_not_retire_a_separate_native_copy_on_reinstall(self):
        self.manage("install", "--components", "skills,hub", "--skill", "usual-korean")
        cur = self.manager()
        cur.manifest.update(
            download_base="https://example.invalid/trial",
            source=str(cur.runtime),
            release_revision="a" * 40,
        )
        cur.manifest_path.write_text(json.dumps(cur.manifest))
        native = self.home / ".agents/skills/engineering-playbook/SKILL.md"
        with (
            patch(
                "scripts.install_manager.__file__", str(cur.runtime / "scripts/install_manager.py")
            ),
            patch("scripts.install_manager.download_bundle", return_value=ROOT),
            redirect_stdout(io.StringIO()),
        ):
            common = ["--home", str(self.home)]
            for args in (
                ["install", "--skills-only", "--skill", "engineering-playbook"],
                ["update"],
                ["install"],
            ):
                self.assertEqual(main([*args, *common]), 0)
                self.assertTrue(native.is_file())
                self.assertEqual(self.manager().status()["bundled_source"], ["usual-korean"])
        self.manage("install", "--components", "skills")
        self.assertNotIn("download_base", self.manager().manifest)
        self.assertEqual(self.manager().manifest["source"], str(ROOT))

    def test_switch_accounts_for_explicit_agents_without_default_detection_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            Installer(home, ROOT).install(["codex"], components=["skills"])
            native = home / ".agents/skills/usual-korean/SKILL.md"
            self.assertTrue(native.exists())
            Installer(home, ROOT).install(components=["hub"])
            self.assertFalse(native.exists())
            self.assertTrue(Installer(home, ROOT).registration_matches("codex"))
            Installer(home, ROOT).install(["claude"], components=["hub"])
            Installer(home, ROOT).install(components=["skills", "hub"])
            self.assertTrue((home / ".claude/skills/usual-korean/SKILL.md").exists())

    def test_plain_reinstall_preserves_connection_overrides(self):
        manager = self.manager()
        manager.connection = {
            "command": "example",
            "args": [
                "stdio",
                "--state-dir",
                str(self.home / "state"),
                "--skills-dir",
                str(self.home / "personal"),
            ],
        }
        manager.install(["codex"], components=["hub"])
        original = self.config.read_bytes()
        self.manage("install")
        self.assertEqual(self.config.read_bytes(), original)

    def test_custom_standalone_source_stays_separate_from_bundled_updates(self):
        from tests.test_projects import skill

        self.manage("install", "--hub-only")
        custom = self.home / "my-team"
        for name in ("team", "usual-korean"):
            skill(custom, name, "local team")
        hub = Hub(custom, self.state)
        self.addCleanup(hub.close)
        manager = hub.skill_manager
        manager.home = self.home
        self.assertEqual(manager.status()["available"], ["team", "usual-korean"])
        with patch("scripts.install_manager.download_bundle") as download:
            plan = manager.plan("install", ["team", "usual-korean"], ["codex"], refresh=True)
            manager.apply(plan["id"])
            download.assert_not_called()
        self.manage("uninstall", "--skills-only")
        self.manage("update", "--skills-only")
        self.manage("update")
        self.assertEqual(self.manager().status()["native_copies"]["codex"], [])
        self.assertFalse((self.home / ".agents/skills/usual-korean").exists())
        manager.apply(manager.plan("install", ["team", "usual-korean"], ["codex"])["id"])
        self.manage("install", "--components", "skills,hub")
        for name in ("team", "usual-korean"):
            target = self.home / f".agents/skills/{name}/SKILL.md"
            self.assertIn("local team", target.read_text())
        self.assertEqual(self.manager().manifest["source"], str(ROOT))
        skill(custom, "team", "changed team")
        update = manager.plan("update", ["team"], ["codex"])
        manager.apply(update["id"])
        self.assertIn("changed team", (self.home / ".agents/skills/team/SKILL.md").read_text())
        remove = manager.plan("remove", ["usual-korean"], ["codex"])
        manager.apply(remove["id"])
        self.assertNotIn(".agents/skills/usual-korean", self.manager().manifest["custom_skills"])

    def test_empty_manifest_is_a_fresh_install(self):
        for _ in range(2):
            self.manage("install", "--skill", "usual-korean")
            self.assertEqual(self.manager().status()["bundled_source"], ["usual-korean"])
            self.manage("uninstall")

    def test_checkout_can_use_a_private_directory_named_skills(self):
        from tests.test_projects import skill

        personal = self.home / "alternate" / "skills"
        for name in ("usual-korean", "team"):
            skill(personal, name, "mine")
        hub = Hub(personal, self.state)
        self.addCleanup(hub.close)
        manager = hub.skill_manager
        manager.home = self.home
        plan = manager.plan("install", ["usual-korean", "team"], ["codex"])
        manager.apply(plan["id"])
        self.manage("install", "--components", "skills,hub")
        for name in ("usual-korean", "team"):
            self.assertIn("mine", (self.home / f".agents/skills/{name}/SKILL.md").read_text())

    def test_update_recalls_an_explicit_agent_with_only_native_copies(self):
        from tests.test_projects import skill

        source = self.home / "source"
        skill(source / "skills", "api", "original")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            Installer(home, source).install(["codex"], skills_only=True)
            self.assertFalse((home / ".codex").exists())
            skill(source / "skills", "api", "new")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["update", "--home", str(home), "--source", str(source)]), 0)
            self.assertIn("new", (home / ".agents/skills/api/SKILL.md").read_text())

    def test_runtime_update_and_removal_leave_vm_and_binding_with_owner(self):
        from joongi_hub.workspace import DEFAULTS, Workspace

        self.manage("install", "--runtime-only")
        workspace = Workspace(self.state)
        profiles = [self.home / ".colima/default", self.home / ".jh-12345678/.colima/jh-12345678"]
        snapshots = {}
        for path in profiles:
            path.mkdir(parents=True)
            for name in ("colima.yaml", "disk-marker"):
                file = path / name
                snapshots[file] = name.encode("ascii")
                file.write_bytes(snapshots[file])
        vm = {
            "id": "owner-local",
            "name": "jh-12345678",
            "base": str(profiles[1].parent),
            "home": str(profiles[1].parent.parent),
            "share": str(self.home / "example"),
            "instance": str(profiles[1].parent / "_lima/colima-jh-12345678"),
            "managed": True,
            "kubernetes": False,
        }
        with workspace.db() as db:
            workspace.save(db, "policy", {**DEFAULTS, "_colima": vm})
            workspace.save(db, "colima_state", {"state": "stopped"})
        for action in ("update", "uninstall"):
            self.manage(action)
            if action == "update":
                launcher = self.manager().runtime / "scripts/hub_launcher.py"
                report = subprocess.check_output(
                    [
                        sys.executable,
                        "-I",
                        "-B",
                        str(launcher),
                        "workspace",
                        "--state-dir",
                        str(self.state),
                        "colima",
                        "status",
                    ],
                    encoding="utf-8",
                    timeout=20,
                )
                self.assertEqual(json.loads(report)["profile"], vm["name"])
            for path, content in snapshots.items():
                self.assertEqual(path.read_bytes(), content)
            with workspace.db(write=False) as db:
                self.assertEqual(workspace.setting(db, "policy")["_colima"], vm)
                self.assertEqual(workspace.setting(db, "colima_state"), {"state": "stopped"})
            self.assertEqual(self.owner.read_text(), "retained")

    def test_custom_state_managed_registration_also_protects_active_runs(self):
        from joongi_hub.workspace import Workspace

        folder = self.home / "custom state"
        manager = self.manager()
        manager.connection = {"command": "example", "args": ["stdio", "--state-dir", str(folder)]}
        manager.install(["codex"], components=["runtime"])
        with Workspace(folder).db() as db:
            db.execute(
                "INSERT INTO jobs(id,profile,root,name,config,state,note,created) "
                "VALUES ('a','p','/p','tests','{}','cleaning','cleanup',1)"
            )
        with self.assertRaisesRegex(InstallError, "cleanup"):
            self.manager().install(components=["hub"])
        with self.assertRaisesRegex(InstallError, "cleanup"):
            self.manager().uninstall()

    def test_edited_registration_blocks_switch_without_partial_removal(self):
        self.manage("install", "--runtime-only")
        original = self.config.read_text().replace("stdio", "modified-stdio")
        self.config.write_text(original)
        with self.assertRaises(InstallError):
            self.manager().install(components=["skills"])
        self.assertEqual(self.config.read_text(), original)
        self.assertEqual(self.manager().status()["components"], ["runtime"])
        self.assertFalse((self.home / ".agents/skills").exists())

    def test_runtime_removal_waits_for_cleanup(self):
        self.manage("install", "--runtime-only")
        from joongi_hub.workspace import Workspace

        workspace = Workspace(self.state)
        with workspace.db() as db:
            db.execute(
                "INSERT INTO jobs(id,profile,root,name,config,state,note,created) "
                "VALUES ('a','p','/p','tests','{}','cleaning','cleanup',1)"
            )
        for change in (["skills"], ["hub"]):
            with self.assertRaisesRegex(InstallError, "cleanup"):
                self.manager().install(components=change)
        with self.assertRaisesRegex(InstallError, "cleanup"):
            self.manager().uninstall()
        self.assertEqual(self.manager().status()["components"], ["runtime"])

    def test_same_names_do_not_inherit_bundle_keywords_or_tools(self):
        personal = self.home / ".agents/skills"
        names = ["engineering-playbook", "development-workflows", "building-procedural-3d"]
        for name in names:
            (personal / name / "references").mkdir(parents=True)
            (personal / name / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: Personal recipes\n---\nCheese.\n"
            )
            (personal / name / "references/documentation-testing.md").write_text("Cheese.")
        with patch("joongi_hub.components.installed", return_value=("hub",)):
            custom = Hub(personal, self.state)
        self.addCleanup(custom.close)
        default = Hub(ROOT / "skills", self.home / "default")
        self.addCleanup(default.close)
        default.projects.put(
            {
                "id": "meal",
                "root": str(self.home),
                "skill_paths": [".agents/skills"],
                "common_skills": names,
            }
        )
        for hub in [custom, default.scoped("meal")]:
            self.assertFalse(hub.search("garak", kind="local_skill"))
            self.assertFalse(hub.search("media", kind="local_skill"))
            self.assertEqual(len(hub.search("recipes", kind="local_skill")), 3)
            self.assertNotIn("development-workflows", hub.session_instructions())
            self.assertNotIn("engineering-playbook", hub.session_instructions())
            self.assertNotIn("hub_3d_review", [t["name"] for t in hub.tools()])
            with self.assertRaises(RpcError):
                hub.invoke("hub_3d_review", {})

    def test_empty_custom_and_disabled_guides_do_not_route_to_missing_skills(self):
        personal = self.home / "guide"
        (personal / "team").mkdir(parents=True)
        (personal / "team/SKILL.md").write_text(
            "---\nname: team\ndescription: team notes\n---\nLocal notes only.\n"
        )
        with patch("joongi_hub.components.installed", return_value=("hub",)):
            hub = Hub(self.home / "empty", self.state)
            self.addCleanup(hub.close)
            self.assertFalse(hub.search("notes", kind="local_skill"))
            self.assertNotIn("engineering-playbook", hub.session_instructions())
            hub.configure_catalog({"sources": [{"id": "local", "path": str(personal)}]})
            self.assertEqual(len(hub.search("notes", kind="local_skill")), 1)
            self.assertNotIn("development-workflows", hub.session_instructions())
            with self.assertRaises(RpcError):
                hub.invoke("hub_workspace_capacity", {})
        default = Hub(ROOT / "skills", self.home / "default")
        self.addCleanup(default.close)
        self.assertIn("engineering-playbook", default.session_instructions())
        default.configure_catalog(
            {
                "disabled": {
                    "skill": [
                        "engineering-playbook",
                        "development-workflows",
                        "building-procedural-3d",
                    ]
                }
            }
        )
        info = default.session_instructions() + str(default.tools())
        for name in ("engineering-playbook", "development-workflows", "building-procedural-3d"):
            self.assertNotIn(name, info)
            self.assertNotIn(
                name, [item["name"] for item in default.search(name, kind="local_skill")]
            )
