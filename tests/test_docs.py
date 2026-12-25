"""The checker must catch real inconsistencies without rejecting code examples."""

import re
import tempfile
import unittest
from pathlib import Path

from scripts.check_docs import check


class DocumentationChecks(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "docs").mkdir()
        (self.root / "docs/02-scope.md").write_text("| REQ-ONE | behavior |\n", encoding="utf-8")

    def write(self, name, text):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def test_valid_links_and_code_examples(self):
        self.write(
            "docs/00-index.md",
            "[scope](02-scope.md)\n[remote](https://example.com/missing)\n```md\n[sample](not-a-file.md)\n```\n",
        )
        self.assertEqual(check(self.root), [])

    def test_detects_missing_target_and_escape(self):
        self.write("docs/00-index.md", "[missing](gone.md)\n[escape](../../outside.md)\n")
        errors = check(self.root)
        self.assertTrue(any("broken local link" in error for error in errors))
        self.assertTrue(any("escapes repository" in error for error in errors))

    def test_duplicate_ids_and_unknown_requirement(self):
        self.write("docs/one.md", "문서 ID: DOC-SAME · 요구사항: REQ-ONE\n")
        self.write("docs/two.md", "문서 ID: DOC-SAME · 요구사항: REQ-MISSING\n")
        errors = check(self.root)
        self.assertTrue(any("duplicate document ID" in error for error in errors))
        self.assertTrue(any("unknown requirement REQ-MISSING" in error for error in errors))

    def test_route_requires_both_existing_file_and_discovery(self):
        self.write(
            "skills/example/SKILL.md",
            "---\nname: example\ndescription: A specific skill description\n"
            "---\n`references/missing.md`\n",
        )
        self.write("skills/example/references/unrouted.md", "Useful guidance\n")
        errors = check(self.root)
        self.assertTrue(any("missing routed reference" in error for error in errors))
        self.assertTrue(any("unrouted reference" in error for error in errors))

    def test_copying_an_install_example_does_not_also_apply_a_preview_or_remove_it(self):
        root = Path(__file__).resolve().parent.parent
        paths = [
            root / "README.md",
            root / "site/docs/install.md",
            *sorted((root / "docs/installation").glob("*.md")),
            *sorted((root / "docs/operations").glob("*.md")),
        ]
        for path in paths:
            content = path.read_text(encoding="utf-8")
            for match in re.finditer(
                r"^```(?:bash|sh|powershell)\n(.*?)^```", content, re.M | re.S
            ):
                commands = [
                    line
                    for line in match[1].splitlines()
                    if not line.lstrip().startswith("#")
                    and re.search(
                        r"\s(?:install|update|uninstall|stop|restart|open|configure|stdio|credentials)(?:\s|$)",
                        line,
                    )
                    and re.search(r"install[._]|joongi-(?:skills|hub)", line)
                ]
                with self.subTest(document=path.name, block=match[1][:80]):
                    self.assertLessEqual(len(commands), 1, commands)

    def test_repository_documents(self):
        self.assertEqual(check(Path(__file__).resolve().parent.parent), [])

    def test_adr_must_be_linked_from_index_outside_examples(self):
        self.write("docs/adr/0001-example.md", "# ADR-0001: Example\n")
        self.write("docs/adr/00-index.md", "```md\n[Example](0001-example.md)\n```\n")
        self.assertEqual(
            check(self.root), ["docs/adr/00-index.md: missing ADR entry for 0001-example.md"]
        )
        self.write("docs/adr/00-index.md", "[ADR-0001](0001-example.md)\n")
        self.assertEqual(check(self.root), [])
