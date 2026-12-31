"""Measure local protocol fields with a byte counter. Real tokenizer is opt-in."""

import unittest
from pathlib import Path

from joongi_hub.upstream import MODERN
from scripts import measure_hub_payload as payload

ROOT = Path(__file__).resolve().parents[1]


class CatalogCost(unittest.TestCase):
    def test_report_tells_advertised_fields_from_client_payload_and_optional_prompts(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                row = payload.report(ROOT, "full", "project", str.encode, legacy=legacy)
                self.assertEqual(row["protocol"], "2025-11-25" if legacy else MODERN)
                self.assertEqual(
                    row["discovery_method"], "initialize" if legacy else "server/discover"
                )
                self.assertGreater(row["server_description"], 0)
                self.assertGreater(row["instructions"], 0)
                self.assertGreater(row["tool_descriptions"], 0)
                self.assertGreater(row["schemas"], 0)
                self.assertGreater(row["tools_list"], row["schemas"] + row["tool_descriptions"])
                self.assertTrue(row["prompts_supported"])
                self.assertEqual(row["local_prompt_count"], 0)
                self.assertGreater(row["prompts_list"], 0)
                self.assertEqual(
                    row["discovery_results"], row["startup_catalog"] + row["prompts_list"]
                )
                self.assertEqual(len(row["largest_tools"]), 5)

    def test_runtime_has_no_prompt_list_and_compact_keeps_the_capacity_route(self):
        runtime = payload.report(ROOT, "workspace", "project", str.encode)
        self.assertFalse(runtime["prompts_supported"])
        self.assertEqual(runtime["prompts_list"], 0)
        self.assertEqual(runtime["startup_catalog"], runtime["discovery_results"])
        full = payload.report(ROOT, "full", "project", str.encode)
        short = payload.report(ROOT, "compact", "project", str.encode)
        self.assertLess(short["visible_tools"], full["visible_tools"])
        self.assertLess(short["startup_catalog"], full["startup_catalog"])
        self.assertIn("hub_workspace_capacity", dict(short["largest_tools"]))

    def test_tokens_in_instructions_and_fields_are_not_double_counted(self):
        info = {"instructions": "abcd", "serverInfo": {"description": "xy"}}
        listing = {"tools": [{"name": "example", "description": "hello", "inputSchema": {}}]}
        row = payload.fields(info, listing, None, str.encode)
        self.assertEqual(row["server_description"], 2)
        self.assertEqual(row["instructions"], 4)
        self.assertEqual(row["tool_descriptions"], 5)
        self.assertEqual(row["schemas"], 2)
        self.assertEqual(
            row["startup_catalog"],
            len(b'{"instructions":"abcd","serverInfo":{"description":"xy"}}') + row["tools_list"],
        )
