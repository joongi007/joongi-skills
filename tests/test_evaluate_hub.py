import unittest

from scripts.evaluate_hub import score


class RoutingScore(unittest.TestCase):
    def test_notes_must_read_source_and_avoid_external_calls(self):
        def call(tool, path=None):
            return {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "joongi-hub",
                    "status": "completed",
                    "tool": tool,
                    "arguments": {"name": "engineering-playbook", "path": path},
                },
            }

        answer = {
            "type": "item.completed",
            "item": {"phase": "final_answer", "text": "정본과 메모"},
        }
        source = call("hub_read_skill", "references/documentation-testing.md")
        self.assertTrue(score("notes", [source, answer])["pass"])
        self.assertTrue(score("notes", [call("hub_search"), source, answer])["pass"])
        self.assertFalse(score("notes", [call("hub_search"), answer])["pass"])
        self.assertFalse(score("notes", [call("hub_read_skill", "SKILL.md"), answer])["pass"])
        self.assertFalse(score("notes", [source, call("hub_approval_request"), answer])["pass"])

    def test_local_guidance_rejects_remote_calls_even_with_correct_answer(self):
        from scripts.evaluate_hub import CASES, GUIDES, REFERENCES

        for case, skill in GUIDES.items():
            with self.subTest(case=case):
                path = f"references/{REFERENCES[case]}.md" if case in REFERENCES else "SKILL.md"
                read = {
                    "type": "item.completed",
                    "item": {
                        "type": "mcp_tool_call",
                        "server": "joongi-hub",
                        "status": "completed",
                        "tool": "hub_read_skill",
                        "arguments": {"name": skill, "path": path},
                    },
                }
                answer = {
                    "type": "item.completed",
                    "item": {"phase": "final_answer", "text": " ".join(CASES[case][2])},
                }
                self.assertTrue(score(case, [read, answer])["pass"])
                for tool in ("hub_connect", "hub_call", "hub_auth_start", "hub_approval_request"):
                    other = {**read, "item": {**read["item"], "tool": tool}}
                    self.assertFalse(score(case, [other, read, answer])["pass"])
