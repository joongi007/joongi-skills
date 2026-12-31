"""Search-first contracts across real HTTP and stdio, sources and selection boundaries."""

import base64
import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from joongi_hub.errors import RpcError
from joongi_hub.resources import resource_uri
from joongi_hub.search import Document, SearchCache, rank
from joongi_hub.skills import Skills
from joongi_hub.upstream import MODERN, VERSIONS
from tests import test_hub as hub_fixtures

ROOT = Path(__file__).resolve().parents[1]
TOOLS = [
    {
        "name": "ordinary",
        "description": "Convert a report.",
        "inputSchema": {"type": "object", "properties": {"input": {"type": "string"}}},
    },
    {
        "name": "app",
        "description": "A visual application",
        "inputSchema": {"type": "object"},
        "_meta": {"ui": {"resourceUri": "ui://catalog/view"}},
    },
    {
        "name": "work",
        "description": "Task work",
        "inputSchema": {"type": "object"},
        "execution": {"taskSupport": "required"},
    },
]


def seed(hub):
    config = hub.register({"id": "fixture", "transport": "stdio", "command": sys.executable})
    client = SimpleNamespace(
        config=config,
        version="2025-11-25",
        tools=TOOLS,
        skill_entries=[],
        capabilities={},
        close=lambda: None,
        connect=lambda: None,
        request=Mock(return_value={"content": [{"type": "text", "text": "executed"}]}),
    )
    hub.clients["fixture"] = client
    return client


def skill_root(root, name="same-guide", text="Company guidance"):
    folder = root / name
    (folder / "references").mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {text}\n---\n# {text}\n", encoding="utf-8"
    )
    (folder / "references/rules.md").write_text(text, encoding="utf-8")
    return root


def modern(method, params):
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {
            **params,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": MODERN,
                "io.modelcontextprotocol/clientCapabilities": {
                    "extensions": {
                        "io.modelcontextprotocol/skills": {},
                        "io.modelcontextprotocol/ui": {},
                    }
                },
            },
        },
    }


class CatalogBoundaries(unittest.TestCase):
    hub: hub_fixtures.Hub
    setUp = hub_fixtures.HubTest.setUp

    def test_app_only_actions_are_not_model_search_results(self):
        client = seed(self.hub)
        client.tools = [
            *client.tools,
            {
                "name": "private_form",
                "inputSchema": {"type": "object"},
                "_meta": {"ui": {"visibility": ["app"]}},
            },
        ]
        self.assertEqual(self.hub.search("private_form", kind="tool", match="all"), [])
        with self.assertRaises(RpcError):
            self.hub.catalog_item("tool", "fixture__private_form")
        with self.assertRaises(RpcError):
            self.hub.invoke("hub_call", {"name": "fixture__private_form", "arguments": {}})
        hub_fixtures.review_fixture(self, "private_form")
        result = self.hub.rpc(
            modern("tools/call", {"name": "fixture__private_form", "arguments": {}}), {}
        )
        self.assertIn("result", result)
        self.assertEqual(client.request.call_count, 1)

    def test_task_augmentation_checks_actual_definition_in_search_and_compact(self):
        client = seed(self.hub)
        client.tools = [
            {**t, "execution": {"taskSupport": "forbidden"}} if t["name"] == "ordinary" else t
            for t in client.tools
        ]
        for exposure in ("search-first", "compact"):
            self.hub.configure_catalog({"exposure": exposure})
            for direct in (True, False):
                for short, task in (("ordinary", True), ("work", False)):
                    name = "fixture__" + short
                    params = (
                        {"name": name, "arguments": {}}
                        if direct
                        else {"name": "hub_call", "arguments": {"name": name, "arguments": {}}}
                    )
                    if task:
                        params["task"] = {}
                    answer = self.hub.rpc(
                        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
                        {"ready": True, "version": "2025-11-25"},
                    )
                    self.assertEqual(answer["error"]["code"], -32602)
        client.request.assert_not_called()

    def test_live_connection_drops_changed_or_removed_cached_tools(self):
        client = seed(self.hub)
        self.assertTrue(self.hub.search("ordinary"))
        self.hub.registry.put({**client.config, "enabled": False})
        self.assertFalse(self.hub.search("ordinary"))
        self.assertNotIn("fixture__app", [t["name"] for t in self.hub.tools()])
        self.assertNotIn("fixture", self.hub.clients)

    def test_compact_preserves_app_task_and_hidden_schema(self):
        seed(self.hub)
        self.hub.configure_catalog({"exposure": "compact"})
        names = {t["name"] for t in self.hub.tools()}
        self.assertTrue({"fixture__work", "fixture__app", "hub_workspace_capacity"} <= names)
        self.assertNotIn("hub_status", names)
        self.assertIn("inputSchema", self.hub.catalog_item("tool", "hub_status"))
        self.assertIn(
            "content", self.hub.invoke("hub_call", {"name": "hub_status", "arguments": {}})
        )

    def test_auto_reads_pin_definition_and_account(self):
        policy = self.hub.tool_policy
        config = {"id": "example", "policy": {}}
        tool = {"name": "list_notes", "annotations": {"readOnlyHint": True}}
        for name in ("delete", "read_secret", "send_email", "read_shell"):
            other = {**tool, "name": name}
            with self.assertRaises(RpcError):
                policy.enable_reads(config, [other], [other], "v1")
        policy.enable_reads(config, [tool], [tool], "v1")
        policy.authorize(config, tool, {}, auth_epoch="v1")
        with self.assertRaises(RpcError):
            policy.authorize(config, tool, {}, auth_epoch="v2")
        with self.assertRaises(RpcError):
            policy.authorize(config, {**tool, "description": "changed"}, {}, auth_epoch="v1")
        with self.assertRaises(RpcError):
            policy.authorize(config, tool, {}, auth_epoch="v1")

    def test_three_stages_keep_summary_light_and_schema_exact(self):
        seed(self.hub)
        summary = self.hub.search("ordinary")
        self.assertEqual(len(summary), 1)
        self.assertNotIn("inputSchema", summary[0])
        detail = self.hub.catalog_item("tool", "fixture__ordinary")
        self.assertEqual(detail["inputSchema"], TOOLS[0]["inputSchema"])
        self.assertNotIn("result", detail)
        value = self.hub.invoke("hub_call", {"name": "fixture__ordinary", "arguments": {}})
        self.assertEqual(value["content"][0]["text"], "executed")
        self.assertEqual(len(self.hub.search("")), 5)
        self.assertTrue(all("files" not in item for item in self.hub.search("")))

    def test_source_namespaces_preserve_original_bytes_manifests_and_directory_names(self):
        roots = [skill_root(self.directory / name, text=name) for name in ("company", "private")]
        self.hub.configure_catalog(
            {
                "sources": [
                    {"id": name, "path": str(root)}
                    for name, root in zip(("company", "private"), roots, strict=True)
                ]
            }
        )
        for name, root in zip(("company", "private"), roots, strict=True):
            identity = name + "__same-guide"
            item = self.hub.catalog_item("skill", identity)
            self.assertEqual(item["uri"], f"skill://{identity}/same-guide/SKILL.md")
            manifest = self.hub.skills.entry(identity)
            self.assertEqual(manifest["frontmatter"]["name"], "same-guide")
            content = self.hub.skills.read_uri(item["uri"])
            self.assertEqual(
                content["content"].encode(), (root / "same-guide/SKILL.md").read_bytes()
            )
            for resource in manifest["resources"]:
                raw = self.hub.skills.read_uri(resource["uri"])
                data = (
                    raw["content"].encode() if "content" in raw else base64.b64decode(raw["blob"])
                )
                self.assertEqual(resource["digest"], "sha256:" + hashlib.sha256(data).hexdigest())
            listing = self.hub.skills.read_directory(f"skill://{identity}/same-guide/references")
            self.assertEqual(
                listing[0]["uri"], f"skill://{identity}/same-guide/references/rules.md"
            )
        self.hub.configure_catalog({"disabled": {"source": ["company"]}})
        with self.assertRaises(RpcError):
            self.hub.skills.read("company__same-guide")
        self.assertEqual(self.hub.skills.read("private__same-guide")["name"], "private__same-guide")

    def test_project_selects_qualified_common_source_without_crossing_project_boundaries(self):
        root = skill_root(self.directory / "company")
        self.hub.configure_catalog({"sources": [{"id": "company", "path": str(root)}]})
        project = self.directory / "project"
        project.mkdir()
        self.hub.projects.put(
            {"id": "one", "root": str(project), "common_skills": ["company__same-guide"]}
        )
        child = self.hub.scoped("one")
        self.assertEqual([s["name"] for s in child.skills.list()], ["company__same-guide"])
        self.assertIn("Company", child.skills.read("company__same-guide")["content"])
        with self.assertRaises(RpcError):
            child.skills.read("usual-korean")
        self.hub.configure_catalog({"disabled": {"source": ["company"]}})
        with self.assertRaises(RpcError):
            child.skills.read("company__same-guide")

    def test_compact_search_can_route_settings_and_usage_in_korean(self):
        self.hub.configure_catalog({"exposure": "compact"})
        for query, tool in [
            ("검색 설정", "hub_catalog_status"),
            ("검색 설정 변경", "hub_catalog_configure"),
            ("Hub 설정 화면 열기", "hub_open_settings"),
            ("MCP 등록", "hub_open_settings"),
            ("허브 업데이트", "hub_update"),
            ("키 등록 여부", "hub_secret"),
            ("도구 추천", "development-workflows"),
            ("Hub 업데이트", "hub_update"),
            ("스킬 업데이트", "hub_skills_plan"),
            ("통계", "hub_catalog_usage"),
            ("사용 통계", "hub_catalog_usage"),
            ("사용 통계 삭제", "hub_catalog_usage_reset"),
            ("검색 설정 초기화", "hub_catalog_reset"),
        ]:
            with self.subTest(query=query):
                self.assertEqual(self.hub.search(query)[0]["name"], tool)
        self.assertEqual(self.hub.search("unknown__environment"), [])

    def test_valid_extended_source_identifiers_work_for_projects(self):
        folder = skill_root(self.directory / "company")
        ids = ["company-", "corp--new"]
        self.hub.configure_catalog({"sources": [{"id": i, "path": str(folder)} for i in ids]})
        names = [i + "__same-guide" for i in ids]
        self.hub.projects.put({"id": "one", "root": str(self.directory), "common_skills": names})
        self.assertEqual([s["name"] for s in self.hub.scoped("one").skills.list()], names)

    def test_inherited_categories_follow_common_source_and_local_overrides(self):
        folder = skill_root(self.directory / "company")
        name = "company__same-guide"
        self.hub.configure_catalog(
            {"sources": [{"id": "company", "path": str(folder), "category": "design"}]}
        )
        self.hub.projects.put({"id": "one", "root": str(self.directory), "common_skills": [name]})
        child = self.hub.scoped("one")
        (item,) = child.skills.list()
        self.assertEqual(item["categories"], ["design"])
        self.assertTrue(child.search(name))
        child.configure_catalog({"disabled": {"category": ["design"]}})
        self.assertFalse(child.search(name))
        self.assertFalse(child.skills.inventory()[0]["search_enabled"])
        self.assertFalse(child.skills.entries())
        with self.assertRaises(RpcError):
            child.read_resource(item["uri"])
        with self.assertRaises(RpcError):
            child.read_skill(name)
        self.hub.configure_catalog({"category_overrides": {"skill:" + name: ["documentation"]}})
        self.assertTrue(child.search(name))
        child.configure_catalog({"category_overrides": {"skill:" + name: ["design"]}})
        self.assertFalse(child.search(name))
        child.configure_catalog(reset=True)
        self.assertTrue(child.read_skill(name))
        self.hub.configure_catalog({"disabled": {"category": ["documentation"]}})
        self.assertFalse(child.search(name))

    def test_common_server_and_remote_skill_keep_categories_in_project(self):
        client = seed(self.hub)
        name = "fixture__example"
        self.hub.configure_catalog(
            {"category_overrides": {"server:fixture": ["development"], "skill:" + name: ["design"]}}
        )
        self.hub.projects.put(
            {"id": "one", "root": str(self.directory), "common_servers": ["fixture"]}
        )
        child = self.hub.scoped("one")
        client.config = child.registry.list()[0]
        child.clients["fixture"] = client
        entry = {"uri": "skill://example/SKILL.md", "frontmatter": {"name": "example"}}
        client.skill_entries = [entry]
        child.configure_catalog({"disabled": {"category": ["tools", "design"]}})
        inventory = child.catalog_settings()["inventory"]
        self.assertEqual(inventory["servers"][0]["categories"], ["development"])
        self.assertTrue(inventory["servers"][0]["search_enabled"])
        self.assertEqual(inventory["skills"][0]["categories"], ["design"])
        self.assertFalse(child.remote_skill_enabled("fixture", entry))
        child.configure_catalog({"disabled": {"category": ["tools"]}})
        self.assertTrue(child.remote_skill_enabled("fixture", entry))
        child.configure_catalog({"disabled": {"category": ["development"]}})
        self.assertFalse(child.catalog_server_enabled(client.config))
        self.assertFalse(child.remote_skill_enabled("fixture", entry))
        self.hub.configure_catalog({"disabled": {"server": ["fixture"]}})
        child.configure_catalog(reset=True)
        self.assertFalse(child.catalog_server_enabled(client.config))

    def test_disabling_skill_or_category_hides_all_local_read_paths_and_reset_restores(self):
        for identity in ("applying-design-systems", "designing-user-flows"):
            for disabled in ({"category": ["design"]}, {"skill": [identity]}):
                with self.subTest(identity=identity, disabled=disabled):
                    self.hub.configure_catalog({"disabled": disabled})
                    self.assertNotIn(identity, [item["name"] for item in self.hub.search(identity)])
                    self.assertNotIn(identity, self.hub.bundled_guides())
                    self.assertNotIn(identity, [s["name"] for s in self.hub.skills.list()])
                    self.assertNotIn(Skills.uri(identity), [s["uri"] for s in self.hub.resources()])
                    with self.assertRaises(RpcError):
                        self.hub.skills.read(identity)
                    with self.assertRaises(RpcError):
                        self.hub.read_resource(Skills.uri(identity))
                    with self.assertRaises(RpcError):
                        self.hub.skills.read_directory(f"skill://{identity}/references")
                    with self.assertRaises(RpcError):
                        self.hub.catalog_item("skill", identity)
                    self.hub.configure_catalog(reset=True)
                    self.assertEqual(self.hub.search(identity)[0]["name"], identity)

    def test_builtin_names_resolve_in_every_exposure_without_remote_calls(self):
        client = seed(self.hub)
        client.tools = [
            *client.tools,
            {"name": "hub_list_servers", "inputSchema": {"type": "object"}},
        ]
        for mode in ("compact", "search-first", "all-native"):
            self.hub.configure_catalog({"exposure": mode})
            for query, expected in (
                ("MCP 등록 여부", "hub_list_servers"),
                ("MCP 등록", "hub_open_settings"),
                ("키 등록 여부", "hub_secret"),
            ):
                with self.subTest(mode=mode, query=query):
                    self.assertEqual(self.hub.search(query, kind="tool")[0]["name"], expected)
            for spelling in (" HUB_LIST_SERVERS ", "ｈｕｂ＿ｌｉｓｔ＿ｓｅｒｖｅｒｓ"):
                for match_mode in ("keyword", "literal"):
                    self.assertEqual(
                        self.hub.search(spelling, mode=match_mode)[0]["name"], "hub_list_servers"
                    )
            self.assertEqual(
                self.hub.search("hub_list_servers", server="fixture")[0]["name"],
                "fixture__hub_list_servers",
            )
            for name in (
                "hub_list_servers",
                "hub_search",
                "hub_3d_review",
                "hub_catalog_configure",
            ):
                self.assertEqual([item["name"] for item in self.hub.search(name)], [name])
                self.assertIn("inputSchema", self.hub.catalog_item("tool", name))
            self.assertEqual(self.hub.search("hub_not_a_real_action"), [])
        client.request.assert_not_called()

    def test_remote_skill_only_reads_listed_paths_and_verifies_content(self):
        client = seed(self.hub)
        name = "fixture__example"
        uri = "skill://example/references/a%20b.md"
        raw = "참조 문서".encode()
        client.skill_entries = [
            {
                "uri": "skill://example/SKILL.md",
                "frontmatter": {"name": "example"},
                "resources": [
                    {
                        "uri": uri,
                        "size": len(raw),
                        "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
                    }
                ],
            }
        ]
        client.request.return_value = {"contents": [{"uri": uri, "text": raw.decode()}]}
        self.assertEqual(
            self.hub.catalog_item("skill", name)["files"], ["SKILL.md", "references/a b.md"]
        )
        self.assertEqual(self.hub.read_skill(name, "references/a b.md")["content"], raw.decode())
        self.assertEqual(client.request.call_count, 1)
        with self.assertRaises(RpcError):
            self.hub.read_skill(name, "../other/SKILL.md")
        self.hub.configure_catalog({"disabled": {"skill": [name]}})
        with self.assertRaises(RpcError):
            self.hub.read_skill(name, "references/a b.md")
        self.assertEqual(client.request.call_count, 1)

    def test_remote_disabled_skill_cannot_be_read_by_saved_resource_or_native_uri(self):
        client = seed(self.hub)
        uri = "skill://remote-guide/SKILL.md"
        client.skill_entries = [
            {"uri": uri, "frontmatter": {"name": "remote-guide"}, "resources": [{"uri": uri}]}
        ]
        client.request.reset_mock()
        self.hub.configure_catalog({"disabled": {"skill": ["fixture__remote-guide"]}})
        proxied = resource_uri("fixture", uri)
        with self.assertRaises(RpcError):
            self.hub.read_resource(proxied)
        for method in ("skills/get", "resources/directory/read"):
            response = self.hub.rpc(modern(method, {"uri": proxied}), {})
            self.assertIn("error", response)
        for resources in ([{"uri": uri}], "dynamic"):
            client.skill_entries[0]["resources"] = resources
            for original in (
                "skill://remote-guide/references/unlisted.md",
                "skill://remote-guide/references",
            ):
                with self.assertRaises(RpcError):
                    self.hub.read_resource(resource_uri("fixture", original))
                response = self.hub.rpc(
                    modern("resources/directory/read", {"uri": resource_uri("fixture", original)}),
                    {},
                )
                self.assertIn("error", response)
        self.assertEqual(client.request.call_count, 0)

    def test_common_skill_source_and_project_mcp_cannot_shadow_each_other(self):
        pack = skill_root(self.directory / "pack")
        self.hub.configure_catalog({"sources": [{"id": "fixture", "path": str(pack)}]})
        project = {"id": "project", "root": str(self.directory)}
        self.hub.projects.put(project)
        child = self.hub.scoped("project")
        server = seed(child)
        server.skill_entries = [
            {"frontmatter": {"name": "same-guide"}, "uri": "skill://same-guide/SKILL.md"}
        ]
        name = "fixture__same-guide"
        self.hub.projects.put({**project, "common_skills": [name]})
        child = self.hub.scoped("project")
        self.assertEqual(len(child.search(name, kind="skill")), 1)
        self.assertIn("Company guidance", child.read_skill(name)["content"])
        self.assertTrue(child.catalog_settings()["inventory"]["warnings"])
        server.request.assert_not_called()
        child.remove("fixture")
        with self.assertRaises(RpcError):
            seed(child)

    def test_remote_read_stops_if_selection_changes_before_response(self):
        client = seed(self.hub)
        name = "fixture__Legal.Docs"
        uri = "skill://Legal.Docs/SKILL.md"
        client.skill_entries = [{"frontmatter": {"name": "Legal.Docs"}, "uri": uri}]

        def change(*_args):
            self.hub.configure_catalog({"disabled": {"skill": [name]}})
            return {"contents": [{"uri": uri, "text": "old"}]}

        client.request.side_effect = change
        self.assertEqual(self.hub.search(name)[0]["name"], name)
        with self.assertRaises(RpcError):
            self.hub.read_skill(name)
        with self.assertRaises(RpcError):
            self.hub.catalog_item("skill", name)
        self.assertEqual(client.request.call_count, 1)

    def test_namespace_collisions_rejected_in_both_registration_orders(self):
        seed(self.hub)
        root = skill_root(self.directory / "external")
        with self.assertRaises(RpcError):
            self.hub.configure_catalog({"sources": [{"id": "fixture", "path": str(root)}]})
        self.hub.configure_catalog({"sources": [{"id": "company", "path": str(root)}]})
        with self.assertRaises(RpcError):
            self.hub.register({"id": "company", "transport": "stdio", "command": sys.executable})

    def test_stdio_updates_redacted_sources_by_id_without_losing_other_settings(self):
        folders = [skill_root(self.directory / name) for name in ("one", "two")]

        def save(patch, revision):
            return self.hub.invoke(
                "hub_catalog_configure", {"patch": patch, "revision": revision}, local_owner=True
            )

        old = self.hub.catalog_settings(owner=False)["revision"]
        save({"sources": [{"id": "one", "path": str(folders[0])}]}, old)
        with self.assertRaises(RpcError):
            save({"usage_enabled": True}, old)
        with self.assertRaises(RpcError):
            self.hub.invoke("hub_catalog_reset", {"revision": old}, local_owner=True)
        now = self.hub.catalog_settings(owner=False)
        self.assertNotIn("path", now["settings"]["sources"][0])
        result = save({"sources": [{"id": "two", "path": str(folders[1])}]}, now["revision"])
        self.assertNotIn(str(self.directory), str(result))
        now = self.hub.catalog_settings(owner=False)
        self.assertEqual([s["id"] for s in now["settings"]["sources"]], ["one", "two"])
        save(
            {"sources": [{"id": "two", "category": "design"}], "remove_sources": ["one"]},
            now["revision"],
        )
        (remaining,) = self.hub.catalog_preferences.sources()
        self.assertEqual(remaining["path"], str(folders[1]))
        self.assertEqual(remaining["category"], "design")
        self.assertTrue(folders[0].exists())

    def test_readonly_mcp_cannot_change_owner_preferences_even_through_hub_call(self):
        for name, arguments in [
            ("hub_catalog_configure", {"patch": {"exposure": "all-native"}}),
            ("hub_catalog_reset", {}),
            ("hub_catalog_usage_reset", {}),
        ]:
            with self.assertRaises(RpcError):
                self.hub.invoke(name, arguments)
            with self.assertRaises(RpcError):
                self.hub.invoke("hub_call", {"name": name, "arguments": arguments})
        self.hub.invoke(
            "hub_catalog_configure", {"patch": {"usage_enabled": True}}, local_owner=True
        )
        self.assertTrue(self.hub.catalog_preferences.get()["usage_enabled"])

    def test_statistics_store_only_verified_names_and_failure_does_not_change_actual_call(self):
        seed(self.hub)
        self.assertFalse(self.hub.usage_stats.path.exists())
        self.hub.configure_catalog({"usage_enabled": True})
        secret = "sk-sensitive-pretend-token"
        for call in [
            lambda: self.hub.invoke("hub_get_item", {"kind": "skill", "name": secret}),
            lambda: self.hub.invoke("hub_read_skill", {"name": secret}),
            lambda: self.hub.invoke("fixture__" + secret, {}),
        ]:
            with self.assertRaises(RpcError):
                call()
        self.hub.search(secret)
        snapshot = self.hub.usage_stats.snapshot(enabled=True)
        self.assertNotIn(secret, json.dumps(snapshot))
        self.assertNotIn(secret.encode(), self.hub.usage_stats.path.read_bytes())
        with patch.object(
            self.hub.usage_stats, "record", side_effect=RpcError(-1, "stats unavailable")
        ):
            self.assertTrue(self.hub.search("engineering"))
            self.assertEqual(
                self.hub.invoke("fixture__ordinary", {})["content"][0]["text"], "executed"
            )

    def test_preparation_cache_invalidation_boundedness_and_result_isolation(self):
        cache = SearchCache()

        def doc(name, description):
            return Document(
                {"kind": "skill", "name": name, "description": description},
                {
                    "name": name,
                    "aliases": name,
                    "description": description,
                    "server": "",
                    "parameters": "",
                },
            )

        first = [doc("first", "zebra")]
        self.assertEqual(rank(first, "zebra", cache=cache)[0]["name"], "first")
        result = rank(first, "zebra", cache=cache)
        result[0]["name"] = "mutated"
        self.assertEqual(rank(first, "zebra", cache=cache)[0]["name"], "first")
        self.assertGreater(cache.status()["hits"], 0)
        self.assertFalse(rank([doc("first", "tiger")], "zebra", cache=cache))
        rank([doc("second", "another")], "another", cache=cache)
        self.assertEqual(cache.status()["entries"], 2)


class CatalogTransport(hub_fixtures.HttpHubFixture):
    def test_real_stdio_and_http_discovery_and_catalog_agree_in_every_protocol_version(self):
        seed(self.hub)
        code = (
            "import sys; from pathlib import Path; from joongi_hub.service import Hub; "
            "from joongi_hub.__main__ import serve_stdio; "
            "from tests.test_catalog_contract import seed; "
            "h=Hub(Path(sys.argv[1]),Path(sys.argv[2])); seed(h); "
            "serve_stdio(h); h.close()"
        )
        for version in VERSIONS:

            def message(identity, method, params, version=version):
                if version == MODERN:
                    params = {
                        **params,
                        "_meta": {"io.modelcontextprotocol/protocolVersion": version},
                    }
                return {"jsonrpc": "2.0", "id": identity, "method": method, "params": params}

            messages = (
                [message(1, "server/discover", {})]
                if version == MODERN
                else [
                    message(1, "initialize", {"protocolVersion": version}),
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                ]
            )
            requests = [
                message(2, "tools/list", {}),
                message(3, "tools/call", {"name": "hub_search", "arguments": {"query": ""}}),
                message(
                    4,
                    "tools/call",
                    {
                        "name": "hub_get_item",
                        "arguments": {"kind": "tool", "name": "fixture__ordinary"},
                    },
                ),
            ]
            process = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    code,
                    str(ROOT / "skills"),
                    str(self.directory / ("stdio-" + version)),
                ],
                cwd=ROOT,
                input="".join(json.dumps(m) + "\n" for m in messages + requests),
                encoding="utf-8",
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(process.returncode, 0, process.stderr)
            replies = {row["id"]: row for row in map(json.loads, process.stdout.splitlines())}
            _, headers, body = self.request("POST", "/mcp", messages[0])
            handshake = json.loads(body)["result"]
            self.assertEqual(handshake, replies[1]["result"])
            self.assertIn("development-workflows", handshake["instructions"])
            self.assertIn("hub_approval_status", handshake["instructions"])
            if version == MODERN:
                server = handshake["_meta"]["io.modelcontextprotocol/serverInfo"]
            else:
                server = handshake["serverInfo"]
            self.assertEqual(server["name"], "joongi-hub")
            self.assertIn("current profile", server["description"])
            session = (
                {
                    "MCP-Session-Id": next(
                        value for key, value in headers.items() if key.lower() == "mcp-session-id"
                    )
                }
                if version != MODERN
                else {}
            )
            if version != MODERN:
                self.request("POST", "/mcp", messages[1], headers=session)
            for message_ in requests:
                _, _, body = self.request("POST", "/mcp", message_, headers=session)
                response = json.loads(body)
                expected = replies[message_["id"]]["result"]
                if message_["method"] == "tools/list":
                    # The local settings window requires a local stdio owner.
                    expected = {
                        **expected,
                        "tools": [
                            tool
                            for tool in expected["tools"]
                            if tool["name"] != "hub_open_settings"
                        ],
                    }
                self.assertEqual(response["result"], expected)
            listed = replies[2]["result"]["tools"]
            names = {item["name"] for item in listed}
            self.assertNotIn("fixture__ordinary", names)
            self.assertIn("fixture__app", names)
            self.assertIn("fixture__work", names)
            results = json.loads(replies[3]["result"]["content"][0]["text"])
            self.assertLessEqual(len(results), 5)
            self.assertTrue(all("inputSchema" not in item for item in results))
        self.hub.configure_catalog({"exposure": "all-native"})
        response = self.hub.rpc(modern("tools/list", {}), {})
        self.assertIn("fixture__ordinary", {item["name"] for item in response["result"]["tools"]})

    def test_auto_read_grants_require_owner_and_current_review(self):
        client = seed(self.hub)
        client.config["policy"] = {}
        self.hub.register(client.config)
        self.hub.clients["fixture"] = client
        client.tools = [
            {
                "name": "list_events",
                "annotations": {"readOnlyHint": True},
                "inputSchema": {"type": "object"},
            }
        ]
        headers = {"X-Hub-Token": self.server.token}

        def review():
            view = next(s for s in self.hub.state()["servers"] if s["id"] == "fixture")
            return {
                "server": "fixture",
                "profile": "global",
                "revision": view["review_revision"],
                "tools": client.tools,
            }

        body = review()
        url = "/api/v1/permissions/auto"
        self.assertEqual(self.request("POST", url, body)[0], 403)
        self.hub.auth.consent_epoch(client.config, rotate=True)
        self.assertEqual(self.request("POST", url, body, headers=headers)[0], 400)
        self.assertEqual(self.request("POST", url, review(), headers=headers)[0], 200)
        grant = self.hub.tool_policy.grants()[0]
        self.assertEqual(grant["scope"], "auto")
        self.hub.tool_policy.revoke_grant(grant["id"])
        self.assertEqual(self.hub.tool_policy.grants(), [])

    def test_http_api_uses_same_defaults_and_mutations_require_management_auth(self):
        seed(self.hub)
        status, _, body = self.request(path="/api/v1/search?q=")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), self.hub.search(""))
        status, _, body = self.request(path="/api/v1/catalog/item?kind=tool&name=fixture__ordinary")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["inputSchema"], TOOLS[0]["inputSchema"])
        status, _, _ = self.request("POST", "/api/v1/catalog/settings", {"usage_enabled": True})
        self.assertEqual(status, 403)
        headers = {"X-Hub-Token": self.server.token}
        current = self.hub.catalog_settings()["revision"]
        path = "/api/v1/catalog/settings"
        update = {"usage_enabled": True}
        self.assertEqual(self.request("POST", path, update, headers=headers)[0], 400)
        headers["X-Hub-Revision"] = current
        self.assertEqual(self.request("POST", path, update, headers=headers)[0], 200)
        for url, payload in ((path, {"usage_enabled": False}), ("/api/v1/catalog/reset", {})):
            self.assertEqual(self.request("POST", url, payload, headers=headers)[0], 400)
        self.assertTrue(self.hub.catalog_preferences.get()["usage_enabled"])
