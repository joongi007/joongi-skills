"""Retrieval contracts: identifiers, argument discovery, safe grep and scope."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from joongi_hub.errors import RpcError
from joongi_hub.review_graph import tool_definitions
from joongi_hub.service import Hub

ROOT = Path(__file__).resolve().parents[1]


class CatalogSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.hub = Hub(ROOT / "skills", Path(self.temp.name) / "state")
        self.addCleanup(self.hub.close)
        self.hub.register({"id": "docs", "transport": "stdio", "command": sys.executable})
        self.client = SimpleNamespace(
            config=next(c for c in self.hub.registry.list() if c["id"] == "docs"),
            version="2025-11-25",
            skill_entries=[],
            tools=[
                {
                    "name": "convert_to_markdown",
                    "description": "Convert a document to Markdown.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "source_uri": {
                                "type": "string",
                                "description": "The source file location.",
                            }
                        },
                    },
                },
                {
                    "name": "list_graph_stats_tool",
                    "description": "Get project graph statistics.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "repo_root": {
                                "type": "string",
                                "description": "Absolute project folder.",
                            }
                        },
                    },
                },
                {
                    "name": "getVersion",
                    "description": "Read the installed library version.",
                    "inputSchema": {"type": "object"},
                },
                {
                    "name": "a_general_guide",
                    "description": "convert to markdown " + ("generic tutorial " * 100),
                    "inputSchema": {"type": "object"},
                },
            ],
            close=lambda: None,
        )
        self.hub.clients["docs"] = self.client

    def test_local_skill_filter_excludes_connected_remote_skills(self):
        self.client.skill_entries = [
            {
                "frontmatter": {"name": "notes", "description": "notes"},
                "uri": "skill://notes",
            }
        ]
        combined = self.hub.search("notes", kind="skill")
        self.assertIn("docs__notes", [i["name"] for i in combined])
        local = self.hub.search("notes", kind="local_skill")
        self.assertEqual(local[0]["name"], "development-workflows")
        self.assertTrue(all(i["kind"] == "skill" and "server" not in i for i in local))
        self.assertIn("kind=local_skill", self.hub.session_instructions())

    def test_user_flow_discovery_and_adjacent_specialties(self):
        for query in (
            "가입 이탈",
            "취소 후 복구",
            "오류에서 돌아가기",
            "user flow",
            "onboarding",
            "approval fatigue",
            "게임 조작",
        ):
            with self.subTest(query=query):
                hit = self.hub.search(query, kind="local_skill", detail="summary")[0]
                self.assertEqual(hit["name"], "designing-user-flows")
                self.assertEqual(hit["categories"], ["design"])
        for query, expected in (
            ("버튼 간격", "applying-design-systems"),
            ("문장 교정", "usual-korean"),
            ("백엔드 구현", "engineering-playbook"),
            ("체크포인트 복구", "engineering-playbook"),
            ("게임 엔진", "development-workflows"),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.hub.search(query, kind="local_skill")[0]["name"], expected)

    def test_flow_summary_leads_to_full_original_and_individual_references(self):
        name = "designing-user-flows"
        source = ROOT / "skills" / name
        details = self.hub.catalog_item("skill", name)
        index = (source / "SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(details["description"], index.split("description: ")[1].splitlines()[0])
        self.assertEqual(self.hub.read_skill(name)["content"], index)
        references = sorted((source / "references").glob("*.md"))
        self.assertTrue(references)
        for file in references:
            path = file.relative_to(source).as_posix()
            with self.subTest(path=path):
                self.assertIn(path, index)
                self.assertIn(path, details["files"])
                self.assertEqual(
                    self.hub.read_skill(name, path)["content"], file.read_text(encoding="utf-8")
                )

    def test_specialist_guides_are_local_and_point_to_the_original_project(self):
        from scripts.evaluate_hub import CASES, GUIDES, REFERENCES

        for case, terms in (
            ("motion", ("UI 전환 효과", "transitions.dev")),
            ("storage", ("체크포인트 복구", "3FS")),
            ("reliability", ("AI 신뢰성", "garak")),
        ):
            with self.subTest(case=case):
                name = GUIDES[case]
                for term in terms:
                    self.assertEqual(self.hub.search(term, kind="local_skill")[0]["name"], name)
                base = ROOT / "skills" / name
                ref = f"references/{REFERENCES[case]}.md"
                self.assertIn(ref, (base / "SKILL.md").read_text(encoding="utf-8"))
                self.assertIn(CASES[case][2][0], (base / ref).read_text(encoding="utf-8"))

    def test_local_document_terms_are_not_remote_service_names(self):
        from scripts.evaluate_hub import PROVIDERS

        for name in PROVIDERS:
            self.hub.register({"id": name, "transport": "stdio", "command": sys.executable})
        with patch.object(self.hub, "probe", side_effect=AssertionError("unexpected connection")):
            for query, expected in (
                ("notes", "development-workflows"),
                ("docs", "engineering-playbook"),
                ("PR", "engineering-playbook"),
                ("issue", "engineering-playbook"),
                ("파일", "engineering-playbook"),
                ("시트", "engineering-playbook"),
                ("일정", "engineering-playbook"),
                ("이메일", "usual-korean"),
                ("색상", "applying-design-systems"),
                ("브라우저 탭", "engineering-playbook"),
                ("아키텍처", "engineering-playbook"),
            ):
                self.assertEqual(self.hub.search(query, kind="local_skill")[0]["name"], expected)
            self.assertEqual(self.hub.search("notion", kind="server")[0]["name"], "notion")
            for server in PROVIDERS:
                with self.subTest(server=server):
                    names = [r["name"] for r in self.hub.search(server, kind="server")]
                    self.assertIn(server, names)
                    self.assertNotIn(server, self.hub.clients)
        self.assertIn("Notes does not imply Notion", self.hub.session_instructions())

    def test_security_guidance_is_discoverable_without_a_codex_mcp_server(self):
        for query in (
            "codex",
            "security",
            "Codex Security",
            "보안 검수",
            "Gitleaks",
            "Trivy",
            "Semgrep",
            "Sigma",
            "NeuVector",
            "cvelistV5",
            "Linux 서버 보안",
            "security-audit-skill",
        ):
            with self.subTest(query=query):
                results = self.hub.search(query)
                self.assertTrue(
                    any(
                        item["kind"] == "skill" and item["name"] == "engineering-playbook"
                        for item in results
                    )
                )
        self.assertEqual([server["id"] for server in self.hub.registry.list()], ["docs"])

    def test_media_candidates_are_searchable_as_guidance_only(self):
        for query in (
            "media",
            "Agent-Reach",
            "yt-dlp",
            "claude-video",
            "earshot",
            "OpenMontage",
            "효과음",
        ):
            with self.subTest(query=query):
                hit = self.hub.search(query)[0]
                self.assertEqual((hit["kind"], hit["name"]), ("skill", "development-workflows"))
                self.assertFalse(self.hub.search(query, kind="server"))

    def test_exact_identifier_ranks_before_description_keyword_matches(self):
        result = self.hub.search("convert_to_markdown")
        self.assertEqual(result[0]["name"], "docs__convert_to_markdown")
        self.assertEqual(result[0]["kind"], "tool")

    def test_default_search_combines_skills_registered_servers_and_connected_tools(self):
        result = self.hub.search("")
        self.assertEqual({row["kind"] for row in result}, {"skill", "server", "tool"})
        self.assertTrue(any(row["name"] == "docs" and row["kind"] == "server" for row in result))

    def test_disconnected_and_disabled_registration_search_never_starts_servers_or_indexes_secrets(
        self,
    ):
        self.hub.register(
            {
                "id": "offline",
                "name": "Offline reference",
                "transport": "stdio",
                "command": sys.executable,
                "args": ["DO_NOT_INDEX_ARGUMENT"],
                "env": {"KEY": "DO_NOT_INDEX_ENV"},
                "enabled": False,
            }
        )
        with patch.object(
            self.hub, "client", side_effect=AssertionError("search must not connect")
        ):
            result = self.hub.search("offline", kind="server", detail="summary")
            self.assertEqual(len(result), 1)
            self.assertFalse(result[0]["enabled"])
            self.assertIsNone(result[0]["next_tool"])
            self.assertEqual(self.hub.search("DO_NOT_INDEX_ENV", mode="literal"), [])
            self.assertEqual(self.hub.search("DO_NOT_INDEX_ARGUMENT", mode="literal"), [])
            self.assertNotIn("env", result[0])
            self.assertNotIn("args", result[0])

    def test_registered_server_search_respects_project_selection(self):
        self.hub.register({"id": "private", "transport": "stdio", "command": sys.executable})
        project_root = Path(self.temp.name) / "project"
        project_root.mkdir()
        self.hub.projects.put({"id": "p", "root": str(project_root), "common_servers": ["docs"]})
        project = self.hub.scoped("p")
        self.assertEqual([row["name"] for row in project.search("", kind="server")], ["docs"])

    def test_argument_names_are_searchable_and_camel_case_is_split(self):
        self.assertEqual(self.hub.search("repo_root")[0]["name"], "docs__list_graph_stats_tool")
        self.assertEqual(self.hub.search("get version", match="all")[0]["name"], "docs__getVersion")

    def test_dimensions_and_software_names_guide_tool_selection(self):
        for query in ("Godot 2D 게임 스프라이트", "Godot 3D", "Blender 3D", "3D 게임 엔진"):
            with self.subTest(query=query):
                self.assertEqual(self.hub.search(query)[0]["name"], "development-workflows")
        for query in ("이미지 3D 모델링", "절차형 3D 오브젝트", "3D model from image"):
            with self.subTest(query=query):
                self.assertEqual(self.hub.search(query)[0]["name"], "building-procedural-3d")

    def test_dimension_routing_holds_when_the_tool_catalog_grows(self):
        self.client.tools.extend(
            {
                "name": f"record_{index}",
                "description": "Read a project record.",
                "inputSchema": {"type": "object"},
            }
            for index in range(125)
        )
        for query in ("Godot 3D", "Blender 3D", "3D 게임 엔진"):
            with self.subTest(query=query):
                self.assertEqual(self.hub.search(query)[0]["name"], "development-workflows")
        self.assertEqual(self.hub.search("이미지 3D 모델링")[0]["name"], "building-procedural-3d")

    def test_graph_arguments_and_security_terms_beat_unrelated_fragments(self):
        self.client.tools = tool_definitions()
        for query, name in (
            ("max_lines_per_file", "docs__get_review_context_tool"),
            (" MAX_LINES_PER_FILE ", "docs__get_review_context_tool"),
            ("ｍａｘ＿ｌｉｎｅｓ＿ｐｅｒ＿ｆｉｌｅ", "docs__get_review_context_tool"),
            ("ReDoS", "engineering-playbook"),
            ("정규식 취약점", "engineering-playbook"),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.hub.search(query)[0]["name"], name)

    def test_exact_tool_then_argument_then_similar_name(self):
        for name in ("get_source_uri", "source_uri"):
            self.client.tools.append({"name": name, "inputSchema": {"type": "object"}})
        for query in ("source_uri", " SOURCE_URI ", "ｓｏｕｒｃｅ＿ｕｒｉ"):
            with self.subTest(query=query):
                matches = self.hub.search(query, kind="tool")
                self.assertEqual(
                    [m["name"] for m in matches[:3]],
                    ["docs__source_uri", "docs__convert_to_markdown", "docs__get_source_uri"],
                )
                self.assertGreater(matches[0]["score"], matches[1]["score"])
                self.assertGreater(matches[1]["score"], matches[2]["score"])

    def test_bilingual_graph_keywords_find_same_tool_without_translation_service(self):
        self.client.tools = tool_definitions()
        for korean, english, name in [
            ("변경 영향", "affected", "get_impact_radius_tool"),
            ("호출 관계", "callers", "query_graph_tool"),
            ("코드 리뷰", "review context", "get_review_context_tool"),
            ("긴 함수", "large functions", "find_large_functions_tool"),
            ("도움말", "documentation", "get_docs_section_tool"),
            ("색인 상태", "index poll", "graph_project_status"),
            ("색인 생성", "background", "graph_build"),
        ]:
            for query in (korean, english):
                with self.subTest(query=query):
                    result = self.hub.search(query, kind="tool", match="all", limit=1)
                    self.assertEqual(result[0]["name"], "docs__" + name)

    def test_rare_terms_and_name_fields_outrank_description_noise(self):
        self.client.tools += [
            {
                "name": "a_noise_" + str(i),
                "description": "Convert document examples and broad examples.",
                "inputSchema": {},
            }
            for i in range(30)
        ]
        self.assertEqual(
            self.hub.search("convert markdown", limit=1)[0]["name"], "docs__convert_to_markdown"
        )

    def test_all_requires_both_terms_and_literal_does_not_interpret_regex(self):
        self.assertEqual(self.hub.search("markdown statistics", match="all"), [])
        self.assertEqual(self.hub.search("convert.*markdown", mode="literal"), [])
        result = self.hub.search("docs__convert_to_markdown", mode="literal")
        self.assertEqual([r["name"] for r in result], ["docs__convert_to_markdown"])

    def test_summary_length_includes_ellipsis_and_preserves_full_description(self):
        for size in (159, 160, 161, 320):
            with self.subTest(size=size):
                text = "가" * size
                self.client.tools[0]["description"] = text
                row = self.hub.search("convert_to_markdown", detail="summary", limit=1)[0]
                self.assertLessEqual(len(row["description"]), 160)
                self.assertEqual(row.get("description_truncated", False), size > 160)
                if size > 160:
                    self.assertTrue(row["description"].endswith("…"))
                full = self.hub.catalog_item("tool", "docs__convert_to_markdown")
                self.assertEqual(full["description"], text)

    def test_summary_then_exact_full_definition_keeps_origin_and_schema(self):
        small = self.hub.search("markdown", limit=1, detail="summary")[0]
        self.assertNotIn("inputSchema", small)
        self.assertEqual(small["server"], "docs")
        full = self.hub.search(small["name"], mode="literal", detail="full")[0]
        self.assertIn("source_uri", full["inputSchema"]["properties"])

    def test_filters_validation_and_no_automatic_connections(self):
        self.hub.register({"id": "pending", "transport": "stdio", "command": "missing-command"})
        self.assertTrue(self.hub.search("engineering", kind="skill"))
        self.assertEqual(self.hub.search("", kind="tool", server="pending"), [])
        self.assertEqual(self.hub.search("", server="pending")[0]["kind"], "server")
        self.assertNotIn("pending", self.hub.clients)
        for kwargs in [
            {"limit": True},
            {"limit": 0},
            {"limit": 101},
            {"mode": "semantic"},
            {"detail": "secret"},
            {"kind": "file"},
            {"match": "fuzzy"},
            {"server": 42},
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(RpcError):
                self.hub.search("x", **kwargs)

    def test_korean_suffixes_and_schema_defaults_do_not_break_lookup(self):
        self.assertEqual(self.hub.search("한국어")[0]["name"], "usual-korean")
        self.client.tools[0]["inputSchema"]["properties"]["source_uri"]["default"] = (
            "NEVER_INDEX_TOKEN"
        )
        self.assertEqual(self.hub.search("NEVER_INDEX_TOKEN", server="docs", mode="literal"), [])
        self.assertEqual(self.hub.search("NEVER_INDEX_TOKEN", server="docs", match="all"), [])

    def test_regex_missing_binary_has_no_python_backtracking_fallback(self):
        with (
            patch("joongi_hub.search.shutil.which", return_value=None),
            self.assertRaises(RpcError),
        ):
            self.hub.search("graph|markdown", mode="regex")

    @unittest.skipUnless(shutil.which("rg"), "ripgrep optional")
    def test_regex_alternation_invalid_patterns_and_nested_repetition(self):
        result = self.hub.search("^convert_to_markdown$", mode="regex", kind="tool")
        self.assertEqual([r["name"] for r in result], ["docs__convert_to_markdown"])
        with self.assertRaises(RpcError):
            self.hub.search("(", mode="regex")
        with self.assertRaises(RpcError):
            self.hub.search("(?=graph)", mode="regex")
        self.client.tools.append(
            {"name": "long_text", "description": "a" * 7000 + "!", "inputSchema": {}}
        )
        self.assertEqual(self.hub.search("(a+)+$", mode="regex", kind="tool"), [])

    def test_mcp_search_options_and_read_only_annotation(self):
        descriptor = next(t for t in self.hub.tools() if t["name"] == "hub_search")
        self.assertTrue(descriptor["annotations"]["readOnlyHint"])
        self.assertIn("literal", descriptor["inputSchema"]["properties"]["mode"]["enum"])
        result = self.hub.invoke(
            "hub_search", {"query": "source_uri", "kind": "tool", "limit": 1, "detail": "summary"}
        )
        self.assertNotIn("inputSchema", result["content"][0]["text"])
