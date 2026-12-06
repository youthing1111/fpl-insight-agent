"""Per-domain article extraction (`sources.club_pages`). Synthetic pages only."""

import json

from fpl_agent.ingest import extract_text
from fpl_agent.sources.club_pages import club_page_text

NAV = "Sponsor Image News Matches & Teams MUTV Tickets United Store Membership " * 5


def _doc(*paragraphs: str) -> dict:
    def para(text: str) -> dict:
        return {
            "nodeType": "paragraph",
            "data": {},
            "content": [{"nodeType": "text", "value": text, "marks": [], "data": {}}],
        }

    return {"nodeType": "document", "data": {}, "content": [para(p) for p in paragraphs]}


def _next_page(payload: list) -> str:
    """A Next.js page: navigation text in the HTML, data in RSC push strings."""
    lines = "".join(f"{i:x}:{json.dumps(obj)}\n" for i, obj in enumerate(payload))
    half = len(lines) // 2
    pushes = "".join(
        f"<script>self.__next_f.push([1,{json.dumps(part)}])</script>"
        for part in (lines[:half], lines[half:])
    )
    return f"<html><body><nav>{NAV}</nav><main></main>{pushes}</body></html>"


BODY = [
    "The boss spoke to club media at Carrington ahead of Sunday's trip.",
    "Harry Example is available again after serving a one-match suspension.",
    "Sam Testplayer and Joe Sample remain on the sidelines with knee injuries.",
]
FAQ = _doc("MUTV offers the most in-depth on-demand coverage. " * 10)


def test_manutd_body_comes_from_the_rsc_payload_not_the_faq_or_nav():
    page = _next_page(
        [
            {"membershipsFaqs": {"accordionSections": [{"content": {"json": FAQ}}]}},
            ["$", "div", None, {"children": {"article": {"bodyCopy": {"json": _doc(*BODY)}}}}],
        ]
    )
    url = "https://www.manutd.com/en/news/team-news-example"
    assert club_page_text(url, page) == "\n".join(BODY)
    assert extract_text(page, url) == "\n".join(BODY)


def test_other_domains_and_pages_without_a_body_use_the_generic_extractor():
    page = _next_page([{"membershipsFaqs": {"accordionSections": []}}])
    assert club_page_text("https://www.manutd.com/en/news/x", page) is None
    assert club_page_text("https://www.club.test/news/x", page) is None
