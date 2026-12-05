"""Club-site discovery (RSS with full text, sitemaps), merging with the PL feed by URL, and
dropping PL retellings of club articles (ADR 0016). Synthetic feeds and pages only."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
import respx
from conftest import PRESSER_PARAGRAPHS, article_html
from kb_fakes import FakeEmbedder
from sqlmodel import select

from fpl_agent.db.models import Source, Team, utcnow
from fpl_agent.dedup import normalize_url, pl_rewrites
from fpl_agent.filters import exclusion_reason
from fpl_agent.ingest import ingest_club
from fpl_agent.sources import club_sites
from fpl_agent.sources.club_sites import ClubSite, parse_rss, parse_sitemap
from fpl_agent.sources.premierleague import CONTENT_API

CLUB = "https://www.club.test"
BODY = "".join(f"<p>{p}</p>" for p in PRESSER_PARAGRAPHS)


def _rfc(dt: datetime) -> str:
    return dt.strftime("%a, %d %b %Y %H:%M:%S GMT")


def rss(*items: tuple[str, str, datetime, list[str], str]) -> str:
    out = []
    for title, link, when, cats, body in items:
        cat = "".join(f"<category><![CDATA[{c}]]></category>" for c in cats)
        out.append(
            f"<item><title><![CDATA[{title}]]></title><link>{link}</link>"
            f"<pubDate>{_rfc(when)}</pubDate>{cat}"
            f"<description><![CDATA[{body}]]></description></item>"
        )
    return f"<rss><channel>{''.join(out)}</channel></rss>"


def test_rss_items_carry_body_and_categories_as_page_tags():
    now = datetime(2026, 11, 27, 19, 0, tzinfo=UTC)
    xml = rss(("Team news", f"{CLUB}/news/2026/november/27/team-news/", now, ["/men"], BODY))
    (item,) = parse_rss(xml, "rss_full")
    assert item.published_at == now and item.body_html.startswith("<p>The head coach")
    assert item.tags == ["club-site:rss_full", "page:men"]
    (summary,) = parse_rss(xml, "rss")  # a links-only feed: the page is fetched instead
    assert summary.body_html is None


def test_sitemap_keeps_news_urls_and_reads_dates():
    xml = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
        'xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">'
        f'<url id="x"><loc>{CLUB}/en/news/injury-update</loc><lastmod>2026-11-27</lastmod></url>'
        f"<url><loc>{CLUB}/en/news/tag/injuries</loc><lastmod>2026-11-27</lastmod></url>"
        f"<url><loc>{CLUB}/en/tickets</loc><lastmod>2026-11-27</lastmod></url>"
        f"<url><loc>{CLUB}/en/news/presser</loc><news:news>"
        "<news:publication_date>2026-11-26T10:00:00Z</news:publication_date></news:news></url>"
        "</urlset>"
    )
    items = parse_sitemap(xml, r"/en/news/(?!tag/)[^/]+$")
    assert [i.url.rsplit("/", 1)[-1] for i in items] == ["injury-update", "presser"]
    # A date-only value is the end of that day, so a same-day kickoff doesn't cut it.
    assert items[0].published_at == datetime(2026, 11, 27, 23, 59, 59, tzinfo=UTC)
    assert items[1].published_at == datetime(2026, 11, 26, 10, 0, tzinfo=UTC)


def test_normalize_url_joins_spellings_of_one_page():
    a = normalize_url("https://www.club.test/news/2026/a/?utm=x#top")
    assert a == normalize_url("http://club.test/news/2026/a") == "https://club.test/news/2026/a"


@pytest.mark.parametrize(
    ("tag", "excluded"),
    [
        ("forest women", True),
        ("women news", True),
        ("under 21s", True),
        ("Brentford U18s", True),
        ("academy", True),
        ("first team", False),
        ("team news", False),
    ],
)
def test_club_rss_categories_drive_the_filter(tag, excluded):
    reason = exclusion_reason(
        title="Lionesses win", text="", tags=[tag], club_name="Club", men=None
    )
    assert bool(reason) is excluded


@pytest.fixture
def sun(session, monkeypatch):
    team = Team(id=17, code=56, short_name="SUN", name="Sunderland")
    session.add(team)
    session.commit()
    monkeypatch.setattr(
        club_sites, "CLUB_SITES", {"SUN": ClubSite("rss_full", (f"{CLUB}/rss.xml",))}
    )
    respx.get("https://api.premierleague.com/robots.txt").respond(status_code=404)
    respx.get(f"{CLUB}/robots.txt").respond(status_code=404)
    return team


def _feed_item(id_, title, when, hotlink=None, body=None):
    return {
        "id": id_,
        "title": title,
        "titleUrlSegment": title.lower().replace(" ", "-"),
        "date": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "hotlinkUrl": hotlink,
        "body": body,
        "tags": [],
    }


@respx.mock
def test_rss_text_fills_a_page_the_pl_feed_links_to(polite, session, tmp_path, sun):
    """The PL feed links to a browser-rendered page (no text); the club feed has the same
    article (other URL spelling) with its text. One row, text from the feed, no page fetch."""
    now = utcnow().replace(tzinfo=UTC)
    page = "https://club.test/news/2026/november/27/le-bris-injury-update"
    respx.get(CONTENT_API).respond(json={"content": [_feed_item(1, "Injury update", now, page)]})
    shell = respx.get(page).respond(text="<html><body><div id='__nuxt'></div></body></html>")
    respx.get(f"{CLUB}/rss.xml").respond(
        text=rss(
            (
                "Le Bris injury update",
                f"{page.replace('club.test', 'www.club.test')}/",
                now,
                ["/team-news"],
                BODY,
            ),
            ("Lionesses in cup action", f"{CLUB}/news/women-cup", now, ["/women-news"], BODY),
        )
    )
    report = ingest_club(session, polite, sun, since=now - timedelta(days=2), raw_dir=tmp_path)
    (row,) = session.exec(select(Source)).all()
    assert row.url == page and row.external_id == "1"  # the PL feed's id and URL
    assert "hamstring" in row.text and row.error is None
    assert "page:team news" in row.tags
    assert shell.call_count == 0  # text came from the club feed
    assert (report.club_site, report.excluded) == (2, 1)  # the women's item, before any fetch


@respx.mock
def test_sitemap_item_gets_title_and_date_from_its_page(polite, session, tmp_path, monkeypatch):
    team = Team(id=12, code=14, short_name="LIV", name="Liverpool")
    session.add(team)
    session.commit()
    monkeypatch.setattr(
        club_sites, "CLUB_SITES", {"LIV": ClubSite("sitemap", (f"{CLUB}/sitemap-news.xml",))}
    )
    respx.get("https://api.premierleague.com/robots.txt").respond(status_code=404)
    respx.get(f"{CLUB}/robots.txt").respond(status_code=404)
    respx.get(CONTENT_API).respond(json={"content": []})
    today = utcnow().strftime("%Y-%m-%d")
    respx.get(f"{CLUB}/sitemap-news.xml").respond(
        text=(
            "<urlset>"
            f"<url><loc>{CLUB}/news/new-presser</loc><lastmod>{today}</lastmod></url>"
            f"<url><loc>{CLUB}/news/old-story</loc><lastmod>{today}</lastmod></url></urlset>"
        )
    )
    fresh = article_html("Slot press conference", PRESSER_PARAGRAPHS)
    respx.get(f"{CLUB}/news/new-presser").respond(text=fresh)
    old = article_html("Old story", PRESSER_PARAGRAPHS).replace(
        "<head>", '<head><meta property="article:published_time" content="2025-01-02">'
    )
    respx.get(f"{CLUB}/news/old-story").respond(text=old)
    report = ingest_club(
        session, polite, team, since=utcnow() - timedelta(days=2), raw_dir=tmp_path
    )
    (row,) = session.exec(select(Source)).all()
    assert row.title == "Slot press conference"
    assert report.skipped == 1  # updated recently, published in 2025: out of the window


def _src(id_, url, hours_ago):
    return Source(
        id=id_,
        club="SUN",
        kind="news",
        url=url,
        published_at=datetime(2026, 11, 27, 12, tzinfo=UTC) - timedelta(hours=hours_ago),
    )


def test_pl_rewrite_loses_to_the_club_article_within_the_window():
    club = _src(1, f"{CLUB}/news/gomez-goal-of-the-month", 0)
    pl = _src(2, "https://www.premierleague.com/en/news/9/gomez-wins", 2)
    late_pl = _src(3, "https://www.premierleague.com/en/news/10/gomez-again", 72)
    club2 = _src(4, f"{CLUB}/news/post-match", 1)
    v = {i: np.array([1.0, 0.0]) for i in (1, 2, 3, 4)}
    found = pl_rewrites([club, pl, late_pl, club2], v, threshold=0.82, window=timedelta(hours=48))
    assert [(p.id, c.id) for p, c, _ in found] == [(2, 1)]  # club vs club never compared
    v[2] = np.array([0.6, 0.8])  # similarity 0.6: a different story
    assert pl_rewrites([club, pl], v, 0.82, timedelta(hours=48)) == []


@respx.mock
def test_ingest_drops_the_pl_retelling_and_keeps_the_club_article(polite, session, tmp_path, sun):
    now = utcnow().replace(tzinfo=UTC)
    retold = BODY.replace("Saturday's match at home", "the weekend fixture")  # PL's wording
    respx.get(CONTENT_API).respond(
        json={"content": [_feed_item(5, "Gomez wins award", now, body=retold)]}
    )
    respx.get(f"{CLUB}/rss.xml").respond(
        text=rss(("Gomez wins goal of the month", f"{CLUB}/news/gomez", now, ["/men"], BODY))
    )
    report = ingest_club(
        session,
        polite,
        sun,
        since=now - timedelta(days=2),
        raw_dir=tmp_path,
        embedder=FakeEmbedder(),
    )
    rows = session.exec(select(Source)).all()
    assert [r.url for r in rows] == [f"{CLUB}/news/gomez"]
    assert [(p, c) for p, c, _ in report.rewrites] == [
        ("Gomez wins award", "Gomez wins goal of the month")
    ]


def test_exact_copy_keeps_the_club_page_canonical(session):
    from fpl_agent.dedup import mark_duplicates

    session.add(Team(id=17, code=56, short_name="SUN", name="Sunderland"))
    session.commit()  # before the sources: no relationship tells SQLAlchemy the order
    early_pl = _src(1, "https://www.premierleague.com/en/news/1/x", 5)  # published first
    club = _src(2, f"{CLUB}/news/x", 0)
    for s in (early_pl, club):
        s.content_hash, s.text = "h", "same text"
        session.add(s)
    session.commit()
    assert mark_duplicates(session, "SUN") == 1
    assert early_pl.duplicate_of_id == club.id and club.duplicate_of_id is None
