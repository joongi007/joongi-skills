"""Static documentation must remain navigable and inert without JavaScript."""

import re
import tempfile
import unittest
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from joongi_hub.code_graph import tool_definitions
from joongi_hub.service import Hub
from scripts.build_pages import ROOT, build, public_file
from scripts.build_site_docs import build_docs


class Links(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.ids = set()
        self.links = []
        self.tags = []
        self.feed(text)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        self.tags.append(tag)
        if "id" in attrs:
            if attrs["id"] in self.ids:
                raise AssertionError("Duplicate heading id: " + attrs["id"])
            self.ids.add(attrs["id"])
        if tag == "a" and "href" in attrs:
            self.links.append(attrs["href"])


class SiteDocsTests(unittest.TestCase):
    def test_reader_leads_with_intro_and_preserves_nested_content_safely(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "source"
            (root / "site/docs").mkdir(parents=True)
            (root / "site/docs/start.md").write_text(
                "# 읽기 시작\n\n첫 설명입니다.\n\n> ## 인용 안의 제목\n> 인용 본문\n\n"
                "```html\n<script>example</script>\n```\n\n## 다음 단계\n\n다음 설명입니다.\n",
                encoding="utf-8",
            )
            output = Path(directory) / "pages"
            build_docs(root, output, public_file)
            page = (output / "docs/start.html").read_text(encoding="utf-8")
            intro = page.index('class="document-intro"')
            toc = page.index('class="page-toc"')
            sections = page.index('class="document-sections"')
            self.assertLess(intro, page.index("첫 설명입니다."))
            self.assertLess(page.index("인용 본문"), toc)
            self.assertLess(toc, sections)
            self.assertLess(sections, page.index("다음 설명입니다."))
            self.assertEqual(page.count("첫 설명입니다."), 1)
            self.assertEqual(page.count("다음 설명입니다."), 1)
            self.assertIn("&lt;script&gt;example&lt;/script&gt;", page)
            self.assertNotIn("script", Links(page).tags)

    def test_guide_links_to_task_pages_and_skill_catalog_covers_packaged_skills(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            build_docs(ROOT, output, public_file)
            guide = (output / "guide.html").read_text(encoding="utf-8")
            parsed = Links(guide)
            self.assertNotIn("script", parsed.tags)
            self.assertNotIn("@DOCUMENT_CSP@", guide)
            self.assertNotIn("@ANALYTICS@", guide)
            skills = (output / "docs/skills.html").read_text(encoding="utf-8")
            sources = sorted((ROOT / "skills").glob("*/SKILL.md"))
            for source in sources:
                self.assertIn(f"<code>{source.parent.name}</code>", skills)
                self.assertNotIn(f"<code>{source.parent.name}</code>", guide)
            for filename in ("site/index.html", "README.md"):
                self.assertIn(
                    f"기본 스킬 {len(sources)}개", (ROOT / filename).read_text(encoding="utf-8")
                )
            self.assertIn("docs/skills.html#section-기본-스킬", parsed.links)
            pages = {
                p.resolve(): Links(p.read_text(encoding="utf-8")) for p in output.rglob("*.html")
            }
            self.assertTrue({"purpose", "skills", "mcp", "prompts", "details"} <= parsed.ids)
            for href in parsed.links:
                url = urlsplit(href)
                if url.scheme or url.netloc or url.path in {"./", ""}:
                    continue
                if url.path == "index.html":
                    home = Links((ROOT / "site/index.html").read_text(encoding="utf-8"))
                    if url.fragment:
                        self.assertIn(unquote(url.fragment), home.ids, href)
                    continue
                if url.path.startswith("screens/"):
                    image = (ROOT / "site" / unquote(url.path)).resolve()
                    self.assertEqual(image.parent, (ROOT / "site/screens").resolve())
                    self.assertTrue(image.is_file(), href)
                    self.assertEqual(image.suffix, ".png")
                    self.assertIn(f'src="{url.path}"', guide)
                    continue
                target = (output / unquote(url.path)).resolve()
                self.assertIn(target, pages, href)
                if url.fragment:
                    self.assertIn(unquote(url.fragment), pages[target].ids, href)
            self.assertFalse((output / "read/skills").exists())
            self.assertFalse((output / "read/refs").exists())
            self.assertFalse((output / "read/README.html").exists())

    def test_mcp_catalog_lists_the_tools_offered_by_a_fresh_hub(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            hub = Hub(ROOT / "skills", root / "state")
            output = root / "pages"
            build_docs(ROOT, output, public_file)
            page = (output / "docs/tools.html").read_text(encoding="utf-8")
            documented = re.findall(r"<code>(hub_\w+)</code>", page)
            self.assertCountEqual(documented, [tool["name"] for tool in hub.tools()])
            self.assertIn(f"기본 도구 {len(documented)}개", page)
            self.assertCountEqual(
                re.findall(r"<code>(graph_\w+)</code>", page),
                [tool["name"] for tool in tool_definitions()],
            )
            self.assertEqual(hub.registry.list(), [])

    def test_symlink_guide_cannot_replace_reader_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "source"
            (root / "site/docs").mkdir(parents=True)
            (root / "site/docs/start.md").write_text("# Reader")
            private = Path(directory) / "private.html"
            private.write_text("<script>secret</script>")
            try:
                (root / "site/guide.html").symlink_to(private)
            except OSError:
                self.skipTest("symlinks not available")
            output = Path(directory) / "pages"
            build_docs(root, output, public_file)
            self.assertFalse((output / "guide.html").exists())

    def test_render_links_tables_code_and_unsafe_markup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "source"
            docs = root / "site/docs"
            docs.mkdir(parents=True)
            (root / "site/docs/start.md").write_text(
                "# 시작\n[문서](links.md#한글-제목)\n", encoding="utf-8"
            )
            (docs / "links.md").write_text(
                "# 안내\n<!-- contract: hidden -->\n## 한글 제목\n## 한글 제목\n"
                '| 열 | 값 | "따옴표" <설명> |\n| --- | --- | --- |\n| a | b | c |\n'
                '\n## 설정 "예시"\n| 열 | 값 |\n| --- | --- |\n| 예 | 값 |\n\n'
                "```html\n<script>example</script>\n```\n"
                "<script>alert(1)</script>\n\n[bad](javascript:alert(1))\n"
                "[처음](start.md)\n[파일](../../LICENSE)\n",
                encoding="utf-8",
            )
            output = Path(directory) / "output"
            self.assertEqual(build_docs(root, output, public_file), 2)
            page = (output / "docs/links.html").read_text(encoding="utf-8")
            parsed = Links(page)
            self.assertNotIn("script", parsed.tags)
            self.assertNotIn('href="javascript:', page)
            self.assertNotIn("contract: hidden", page)
            self.assertIn("&lt;script&gt;example&lt;/script&gt;", page)
            self.assertIn("table", parsed.tags)
            self.assertIn('aria-label="한글 제목 · 표 1"', page)
            self.assertIn('aria-label="설정 &quot;예시&quot; · 표 2"', page)
            self.assertIn('scope="col"', page)
            self.assertIn('data-column="&quot;따옴표&quot; &lt;설명&gt;"', page)
            self.assertIn("section-한글-제목", parsed.ids)
            self.assertIn("section-한글-제목-1", parsed.ids)
            self.assertIn("start.html", parsed.links)
            self.assertIn(
                "https://github.com/joongi007/joongi-skills/blob/main/LICENSE", parsed.links
            )
            readme = (output / "docs/start.html").read_text(encoding="utf-8")
            self.assertIn("links.html#section-한글-제목", readme)

    def test_mermaid_is_manifest_data_and_escaped_source_until_static_render(self):
        import hashlib
        import json

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "source"
            (root / "site/docs").mkdir(parents=True)
            diagram = 'flowchart TD\nA["<script>alert(1)</script>"] --> B["Hub"]\n'
            (root / "site/docs/links.md").write_text(
                "# 도표\n```mermaid\n" + diagram + "```\n", encoding="utf-8"
            )
            output = Path(directory) / "pages"
            build_docs(root, output, public_file)
            manifest = json.loads((output / "mermaid-diagrams.json").read_text())
            self.assertEqual(manifest, {hashlib.sha256(diagram.encode()).hexdigest(): diagram})
            page = (output / "docs/links.html").read_text(encoding="utf-8")
            self.assertNotIn("script", Links(page).tags)
            self.assertIn("&lt;script&gt;", page)
            self.assertIn("data-mermaid-slot=", page)
            self.assertIn("default-src 'none'", unescape(page))

    def test_real_document_links_and_fragments_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "pages"
            build(output, "https://example.invalid/joongi-skills")
            self.assertEqual(
                len(list((output / "docs").glob("*.html"))),
                len(list((ROOT / "site/docs").glob("*.md"))),
            )
            pages = {
                p.resolve(): Links(p.read_text(encoding="utf-8")) for p in output.rglob("*.html")
            }
            for path, parsed in pages.items():
                for href in parsed.links:
                    url = urlsplit(href)
                    if url.scheme or url.netloc:
                        continue
                    target = (path.parent / unquote(url.path)).resolve() if url.path else path
                    if target == output.resolve():
                        target = output / "index.html"
                    self.assertTrue(target.is_file(), (path, href))
                    if url.fragment:
                        self.assertIn(unquote(url.fragment), pages[target].ids, (path, href))

    def test_private_markdown_and_symlinks_are_not_rendered(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "source"
            (root / "site/docs").mkdir(parents=True)
            for name in [
                "site/docs/install.md",
                "site/docs/.local/private.md",
                "site/docs/.aws/private.md",
                "docs/00-index.md",
                "README.md",
                "skills/example/SKILL.md",
                "refs/research/example.md",
            ]:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("# " + name, encoding="utf-8")
            try:
                (root / "site/docs/alias.md").symlink_to(root / "docs/00-index.md")
            except OSError:
                pass
            output = Path(directory) / "out"
            self.assertEqual(build_docs(root, output, public_file), 1)
            self.assertEqual(list((output / "docs").glob("*.html")), [output / "docs/install.html"])
            self.assertFalse((output / "read/docs/00-index.html").exists())
            self.assertIn(
                'content="0;url=../../../docs/install.html"',
                (output / "read/docs/installation/00-index.html").read_text(encoding="utf-8"),
            )
