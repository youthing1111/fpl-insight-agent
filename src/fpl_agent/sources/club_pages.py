"""Per-domain article text where trafilatura reads the wrong part of the page.

manutd.com (Next.js + Contentful): the article body is not in the HTML but in the React
Server Components payload (`self.__next_f.push([1, "..."])` strings), as Contentful rich
text at `article.bodyCopy.json`. trafilatura found only navigation and MUTV FAQ text there
(34 of 134 stored Man Utd articles, 2026-12-06).
"""

import json
import re
from urllib.parse import urlparse

_PUSH = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')
_LINE = re.compile(r"^[0-9a-f]+:(.*)$")
_BLOCKS = {
    "paragraph",
    "heading-1",
    "heading-2",
    "heading-3",
    "heading-4",
    "heading-5",
    "heading-6",
    "list-item",
    "blockquote",
}


def _payload(html: str) -> str:
    return "".join(json.loads(f'"{s}"') for s in _PUSH.findall(html))


def _bodies(obj, out: list[dict]) -> None:
    """Rich-text documents stored as `article.bodyCopy.json`, anywhere in `obj`."""
    if isinstance(obj, dict):
        body = (obj.get("article") or {}).get("bodyCopy") if "article" in obj else None
        doc = body.get("json") if isinstance(body, dict) else None
        if isinstance(doc, dict) and doc.get("nodeType") == "document":
            out.append(doc)
        for v in obj.values():
            _bodies(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _bodies(v, out)


def _inline(node: dict) -> str:
    if node.get("nodeType") == "text":
        return node.get("value", "")
    return "".join(_inline(c) for c in node.get("content", []))


def rich_text(doc: dict) -> str:
    """Contentful rich text as plain text, one block (paragraph, heading, list item) per
    line; embedded entries (images, videos) are skipped."""
    lines: list[str] = []

    def walk(node: dict) -> None:
        kids = node.get("content", [])
        if node.get("nodeType") in _BLOCKS and not any(c.get("nodeType") in _BLOCKS for c in kids):
            if text := " ".join(_inline(node).split()):
                lines.append(text)
            return
        for c in kids:
            walk(c)

    walk(doc)
    return "\n".join(lines)


def manutd_text(html: str) -> str | None:
    """The article body of a manutd.com page, or None when the payload has none."""
    docs: list[dict] = []
    for line in _payload(html).split("\n"):
        if m := _LINE.match(line):
            try:
                _bodies(json.loads(m.group(1)), docs)
            except ValueError:
                continue
    texts = [t for t in map(rich_text, docs) if t]
    return max(texts, key=len) if texts else None


def club_page_text(url: str, html: str) -> str | None:
    """Text from a per-domain extractor; None means use the generic one."""
    host = urlparse(url).netloc.lower()
    if host.endswith("manutd.com"):
        return manutd_text(html)
    return None
