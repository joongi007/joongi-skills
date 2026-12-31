"""Render static documentation with optional trusted public-site analytics."""

from __future__ import annotations

import hashlib
import html
import json
import posixpath
import re
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

if __package__:
    from scripts.site_analytics import TAG, document_csp
else:
    from site_analytics import TAG, document_csp

SOURCE_URL = "https://github.com/joongi007/joongi-skills/blob/main/"
DOC_GROUPS = {
    "시작하기": ("start", "install"),
    "스킬과 도구": ("skills", "toolkits", "tools"),
    "외부 연결": ("mcp", "browser"),
    "개발 환경": ("workspace", "modules", "secrets"),
    "참고 자료": ("reference",),
}
LEGACY_DOCS = {
    "read/docs/00-index.html": "docs/start.html",
    "read/docs/getting-started/00-index.html": "docs/start.html",
    "read/docs/installation/00-index.html": "docs/install.html",
    "read/docs/architecture/02-compatibility.html": "docs/reference.html",
}


def destination(source: Path) -> str:
    return source.relative_to("site").with_suffix(".html").as_posix()


def relative(target: str, current: str) -> str:
    return quote(posixpath.relpath(target, posixpath.dirname(current)), safe="/.-_")


def slug(text: str) -> str:
    return re.sub(r"\s+", "-", re.sub(r"[^\w\s-]", "", text.lower()).strip())


def content(source: str) -> str:
    """Hide skill metadata and build contracts, preserving code examples verbatim."""
    source = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n", "", source, count=1, flags=re.S)
    lines = []
    fence = None
    comment = False
    for line in source.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker and not comment:
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                fence = None
            lines.append(line)
        elif fence:
            lines.append(line)
        elif comment or line.lstrip().startswith("<!--"):
            comment = "-->" not in line
        else:
            lines.append(line)
    return "\n".join(lines)


def label_tables(tokens):
    """Keep column headings attached to cells when narrow screens stack a row."""
    headings = []
    column = 0
    for index, token in enumerate(tokens):
        if token.type == "table_open":
            headings = []
        elif token.type == "tr_open":
            column = 0
            token.attrSet("role", "row")
        elif token.type in {"thead_open", "tbody_open"}:
            token.attrSet("role", "rowgroup")
        elif token.type == "th_open":
            token.attrSet("role", "columnheader")
            token.attrSet("scope", "col")
            headings.append(
                "".join(
                    child.content
                    for child in tokens[index + 1].children or []
                    if child.type in {"text", "code_inline"}
                )
            )
        elif token.type == "td_open":
            token.attrSet("role", "cell")
            if column < len(headings):
                token.attrSet("data-column", headings[column])
            column += 1


def build_docs(root: Path, output: Path, public_file, *, analytics=False) -> int:
    directory = root / "site" / "docs"
    if directory.is_symlink() or directory.parent.is_symlink():
        return 0
    sources = sorted(
        p.relative_to(root)
        for p in directory.glob("*.md")
        if p.is_file()
        and not p.is_symlink()
        and p.resolve().is_relative_to(root.resolve())
        and public_file(p.relative_to(root))
        and public_file(p.resolve().relative_to(root.resolve()))
    )
    if not sources:
        return 0
    # The reader's entry page is curated separately from the repository tree.
    # Only the reviewed site template is trusted HTML; Markdown stays inert.
    guide = root / "site" / "guide.html"
    has_guide = (
        guide.is_file()
        and not guide.is_symlink()
        and guide.resolve().is_relative_to(root.resolve())
        and public_file(guide.relative_to(root))
    )
    if has_guide:
        output.mkdir(parents=True, exist_ok=True)
        guide_html = guide.read_text(encoding="utf-8")
        guide_html = guide_html.replace(
            "@DOCUMENT_CSP@", html.escape(document_csp(analytics), quote=True)
        ).replace("@ANALYTICS@", TAG if analytics else "")

    try:
        from markdown_it import MarkdownIt
    except ImportError as error:
        raise RuntimeError(
            "Install build dependencies: pip install -r requirements-docs.txt"
        ) from error

    parser = MarkdownIt("js-default", {"html": False})
    diagrams = {}
    original_fence = parser.renderer.rules["fence"]

    def render_fence(tokens, index, options, environment):
        token = tokens[index]
        if token.info.strip() != "mermaid":
            return original_fence(tokens, index, options, environment)
        if len(token.content) > 16000:
            raise ValueError("Mermaid source exceeds 16,000 characters")
        identity = hashlib.sha256(token.content.encode()).hexdigest()
        diagrams[identity] = token.content
        image = relative("diagrams/" + identity + ".svg", environment["current"])
        return (
            '<figure class="mermaid-diagram">'
            f'<p data-mermaid-slot="{identity}" data-mermaid-src="{image}">'
            "도표 이미지 빌드 전입니다. 원문을 펼쳐 볼 수 있습니다.</p>"
            "<details><summary>Mermaid 원문 보기</summary><pre><code>"
            + html.escape(token.content)
            + "</code></pre></details></figure>"
        )

    parser.renderer.rules["fence"] = render_fence

    def render_table(tokens, index, *_):
        label = html.escape(tokens[index].meta["table_label"], quote=True)
        return (
            f'<div class="table-scroll" role="region" aria-label="{label}" tabindex="0">'
            '<table role="table">'
        )

    parser.renderer.rules["table_open"] = render_table
    parser.renderer.rules["table_close"] = lambda *_: "</table></div>\n"
    pages = {}
    for source in sources:
        tokens = parser.parse(content((root / source).read_text(encoding="utf-8")))
        label_tables(tokens)
        headings = []
        table_number = 0
        counts = {}
        for i, token in enumerate(tokens):
            if token.type == "heading_open":
                inline = tokens[i + 1]
                label = "".join(
                    t.content for t in inline.children or [] if t.type in {"text", "code_inline"}
                )
                base = slug(label)
                count = counts.get(base, 0)
                counts[base] = count + 1
                identifier = "section-" + base + (f"-{count}" if count else "")
                token.attrSet("id", identifier)
                headings.append((token.tag, label, identifier))
            elif token.type == "table_open":
                table_number += 1
                section = headings[-1][1] if headings else source.stem
                token.meta["table_label"] = f"{section} · 표 {table_number}"
        pages[source] = {
            "tokens": tokens,
            "headings": headings,
            "title": headings[0][1] if headings else source.stem,
        }

    def link(target: str, source: Path) -> str:
        url = urlsplit(target)
        if url.scheme or url.netloc:
            return target
        if url.path.startswith("/"):
            return target
        normalized = (
            posixpath.normpath((source.parent / unquote(url.path)).as_posix())
            if url.path
            else source.as_posix()
        )
        path = Path(normalized)
        if path in pages:
            fragment = "section-" + unquote(url.fragment) if url.fragment else ""
            return urlunsplit(
                ("", "", relative(destination(path), destination(source)), url.query, fragment)
            )
        if re.fullmatch(r"site/screens/[a-z0-9-]+\.png", normalized):
            return relative(normalized.removeprefix("site/"), destination(source))
        if path == Path("site/index.html"):
            return target
        if path.is_relative_to("site/docs"):
            raise ValueError(f"Unknown web document: {source}: {target}")
        # Keep source-only files (JSON, examples, licenses) reachable without copying them.
        if normalized.startswith("../") or normalized == "..":
            raise ValueError(f"Documentation link escapes source: {source}: {target}")
        return (
            SOURCE_URL
            + quote(normalized, safe="/.-_")
            + ("#" + url.fragment if url.fragment else "")
        )

    sections = dict(DOC_GROUPS)
    known = {name for group in sections.values() for name in group}
    sections["기타"] = tuple(sorted(s.stem for s in sources if s.stem not in known))

    def menus(current):
        guide_state = ' aria-current="location"'
        if current == "guide.html":
            guide_state = ' aria-current="page"'
        elif current == "docs/tools.html" or not has_guide:
            guide_state = ""
        navigation = ""
        for group, names in sections.items():
            links = []
            for name in names:
                for source in sources:
                    if source.stem != name:
                        continue
                    href = html.escape(relative(destination(source), current), quote=True)
                    active = ' aria-current="page"' if destination(source) == current else ""
                    label = html.escape(pages[source]["title"])
                    links.append(f'<li><a href="{href}"{active}>{label}</a></li>')
            if links:
                navigation += f"<strong>{group}</strong><ul>{''.join(links)}</ul>"
        template = Path(__file__).with_name("templates") / "docs-navigation.html"
        home = relative("index.html", current)
        return (
            template.read_text(encoding="utf-8")
            .format(
                navigation=navigation,
                guide_state=guide_state,
                tools_state=' aria-current="page"' if current == "docs/tools.html" else "",
                home=home,
                tools=relative("docs/tools.html", current),
                doc_home=relative("guide.html", current) if has_guide else home,
            )
            .split("@LAYOUT@", 1)
        )

    if has_guide:
        header, sidebar = menus("guide.html")
        (output / "guide.html").write_text(
            guide_html.replace("@DOC_HEADER@", header).replace("@DOC_NAV@", sidebar),
            encoding="utf-8",
        )
    for source, page in pages.items():
        current = destination(source)
        for token in page["tokens"]:
            for child in token.children or []:
                if child.type == "link_open":
                    child.attrSet("href", link(child.attrGet("href") or "", source))
                elif child.type == "image":
                    target = child.attrGet("src") or ""
                    if not urlsplit(target).scheme and not target.startswith("/"):
                        normalized = posixpath.normpath(
                            (source.parent / unquote(target)).as_posix()
                        )
                        if re.fullmatch(r"site/screens/[a-z0-9-]+\.png", normalized):
                            asset = root / normalized
                            if (
                                not asset.is_file()
                                or asset.is_symlink()
                                or asset.parent.is_symlink()
                            ):
                                raise ValueError(f"Missing screenshot: {target}")
                            child.attrSet("src", link(target, source))
                            continue
                        child.attrSet(
                            "src",
                            SOURCE_URL.replace("github.com/", "raw.githubusercontent.com/").replace(
                                "/blob/", "/"
                            )
                            + quote(normalized, safe="/.-_"),
                        )
        toc = "".join(
            f'<li class="toc-{tag}"><a href="#{html.escape(identifier)}">'
            f"{html.escape(label)}</a></li>"
            for tag, label, identifier in page["headings"]
            if tag in {"h2", "h3"}
        )
        # Keep the title and introduction ahead of reader controls, without
        # parsing generated HTML or giving raw Markdown another trust path.
        split = next(
            (
                index
                for index, token in enumerate(page["tokens"])
                if token.type == "heading_open" and token.tag == "h2" and token.level == 0
            ),
            len(page["tokens"]),
        )
        intro = parser.renderer.render(page["tokens"][:split], parser.options, {"current": current})
        body = parser.renderer.render(page["tokens"][split:], parser.options, {"current": current})

        title = html.escape(page["title"])
        home = relative("index.html", current)
        doc_home = relative("guide.html", current) if has_guide else home
        template = Path(__file__).with_name("templates") / "document.html"
        header, sidebar = menus(current)
        rendered = template.read_text(encoding="utf-8").format(
            analytics=TAG if analytics else "",
            csp=html.escape(document_csp(analytics), quote=True),
            title=title,
            tokens=relative("tokens.css", current),
            stylesheet=relative("docs.css", current),
            navigation_css=relative("navigation.css", current),
            home=home,
            doc_home=doc_home,
            header=header,
            sidebar=sidebar,
            toc=toc,
            intro=intro,
            body=body,
        )
        # Fenced examples, indented code and Mermaid source can scroll on narrow screens.
        rendered = rendered.replace("<pre>", '<pre tabindex="0">')
        target = output / current
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8")
    destinations = {destination(source) for source in sources}
    for previous, current in LEGACY_DOCS.items():
        if current not in destinations:
            continue
        target = output / previous
        target.parent.mkdir(parents=True, exist_ok=True)
        href = html.escape(relative(current, previous), quote=True)
        target.write_text(
            '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
            '<meta name="robots" content="noindex"><title>문서 이동 · Joongi Hub</title>'
            f'<meta http-equiv="refresh" content="0;url={href}"></head>'
            f'<body><a href="{href}">새 문서 열기</a></body></html>',
            encoding="utf-8",
        )
    if diagrams:
        (output / "mermaid-diagrams.json").write_text(
            json.dumps(diagrams, ensure_ascii=False), encoding="utf-8"
        )
    return len(pages)
