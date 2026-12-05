from datetime import timedelta

import httpx
import pytest
import respx
from conftest import PRESSER_PARAGRAPHS, article_html
from sqlmodel import select

from fpl_agent.db.models import Source, SourceKind, Team, utcnow
from fpl_agent.ingest import ingest_club
from fpl_agent.sources import club_sites
from fpl_agent.sources.premierleague import CONTENT_API, discover, parse_item

TEAM = Team(id=6, code=8, short_name="CHE", name="Chelsea")  # detached; copy per DB test


@pytest.fixture(autouse=True)
def no_club_sites(monkeypatch):
    """These tests cover the PL feed; club sites have their own (test_club_sites.py)."""
    monkeypatch.setattr(club_sites, "CLUB_SITES", {})


def new_team() -> Team:
    return Team(**TEAM.model_dump())


CLUB_URL = "https://club.test/news/article/head-coach-team-news"


def _iso(delta: timedelta) -> str:
    return (utcnow() - delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def feed_item(id_: int, title: str, age: timedelta, *, hotlink=None, body=None, tags=()):
    return {
        "id": id_,
        "title": title,
        "titleUrlSegment": title.lower().replace(" ", "-"),
        "date": _iso(age),
        "hotlinkUrl": hotlink,
        "body": body,
        "tags": [{"label": t} for t in tags],
    }


FEED = [
    feed_item(
        3,
        "Head coach team news",
        timedelta(hours=2),
        hotlink=CLUB_URL,
        tags=["franchise:injury-news", "label:Club News"],
    ),
    feed_item(
        2,
        "Injury round-up",
        timedelta(days=1),
        body="".join(f"<p>{p}</p>" for p in PRESSER_PARAGRAPHS),
    ),
    feed_item(1, "Training gallery: Back at it", timedelta(days=2), hotlink="https://club.test/g"),
    feed_item(0, "Old news", timedelta(days=30), hotlink="https://club.test/old"),
]


def test_parse_item_prefers_club_url_and_detects_galleries():
    club = parse_item(FEED[0])
    assert club.url == CLUB_URL and club.body_html is None
    assert "franchise:injury-news" in club.tags
    native = parse_item(FEED[1])
    assert native.url.startswith("https://www.premierleague.com/en/news/2/")
    assert native.body_html
    assert parse_item(FEED[2]).kind is SourceKind.TRAINING_GALLERY


@respx.mock
def test_discover_pages_past_out_of_order_items(polite):
    respx.get("https://api.premierleague.com/robots.txt").respond(status_code=404)
    old = feed_item(9, "Republished old article", timedelta(days=300), hotlink="https://c.test/o")
    app_link = feed_item(8, "Match report", timedelta(hours=5), hotlink="plapp://match/1")
    pages = {
        "0": [FEED[0], old, FEED[1]],  # an old item mid-page must not end the scan
        "1": [app_link, FEED[2], FEED[3]],
        "2": [FEED[3]],  # nothing in window: stop
    }
    route = respx.get(CONTENT_API).mock(
        side_effect=lambda req: httpx.Response(
            200, json={"content": pages.get(req.url.params["page"], [])}
        )
    )
    items = list(discover(polite, TEAM, utcnow() - timedelta(days=7)))
    assert all(i.url.startswith("https://") for i in items)
    assert [i.external_id for i in items] == ["3", "2", "1"]
    assert route.call_count == 3


@respx.mock
def test_ingest_is_incremental(polite, session, tmp_path):
    team = new_team()
    session.add(team)
    session.commit()
    respx.get("https://api.premierleague.com/robots.txt").respond(status_code=404)
    respx.get("https://club.test/robots.txt").respond(status_code=404)
    respx.get(CONTENT_API).respond(json={"content": FEED})
    club_page = respx.get(CLUB_URL).respond(
        text=article_html("Head coach team news", PRESSER_PARAGRAPHS)
    )
    respx.get("https://club.test/g").respond(text="<html><body><img src='a.jpg'></body></html>")

    first = ingest_club(session, polite, team, since=utcnow() - timedelta(days=7), raw_dir=tmp_path)
    assert (first.discovered, first.new, first.skipped, first.failed) == (3, 3, 0, [])
    gallery = session.exec(select(Source).where(Source.url == "https://club.test/g")).one()
    assert gallery.kind is SourceKind.TRAINING_GALLERY and gallery.raw_path  # kept for images

    stored = session.exec(select(Source).where(Source.url == CLUB_URL)).one()
    assert "hamstring" in stored.text and "Shop" not in stored.text
    assert stored.raw_path and stored.tags.startswith("franchise:injury-news")

    second = ingest_club(
        session, polite, team, since=utcnow() - timedelta(days=7), raw_dir=tmp_path
    )
    assert (second.new, second.skipped) == (0, 3)
    assert club_page.call_count == 1  # stored sources are not refetched


def test_content_hash_ignores_formatting_but_not_content():
    from fpl_agent.ingest import content_hash

    a = "Alonso said: “Caicedo will be assessed.”\n\nMore to follow."
    b = 'alonso said:  "Caicedo will be assessed." More to follow.'
    assert content_hash(a) == content_hash(b)
    assert content_hash(a) != content_hash(a.replace("assessed", "out"))


@respx.mock
def test_womens_pages_are_excluded_and_nothing_is_kept(polite, session, tmp_path):
    team = new_team()
    session.add(team)
    session.commit()
    respx.get("https://api.premierleague.com/robots.txt").respond(status_code=404)
    respx.get("https://club.test/robots.txt").respond(status_code=404)
    women_url = "https://club.test/news/article/women-team-news"
    feed = [feed_item(5, "Head coach team news", timedelta(hours=1), hotlink=women_url)]
    respx.get(CONTENT_API).respond(json={"content": feed})
    tags = "<script>googletag.pubads().setTargeting('tags', 'Women');</script>"
    page = respx.get(women_url).respond(
        text=article_html("Team news", PRESSER_PARAGRAPHS).replace("</body>", f"{tags}</body>")
    )

    first = ingest_club(session, polite, team, since=utcnow() - timedelta(days=7), raw_dir=tmp_path)
    assert (first.new, first.excluded) == (0, 1)
    assert session.exec(select(Source)).all() == []
    assert not any(tmp_path.rglob("*.html"))  # no content kept on disk either

    # No exclusion record: the next run fetches the page again and the rules drop it again.
    second = ingest_club(
        session, polite, team, since=utcnow() - timedelta(days=7), raw_dir=tmp_path
    )
    assert second.excluded == 1 and page.call_count == 2
    assert session.exec(select(Source)).all() == []


@respx.mock
def test_obvious_exclusions_are_never_fetched(polite, session, tmp_path):
    team = new_team()
    session.add(team)
    session.commit()
    respx.get("https://api.premierleague.com/robots.txt").respond(status_code=404)
    feed = [
        feed_item(
            6,
            "Win signed boots",
            timedelta(hours=1),
            hotlink="https://club.test/promo",
            tags=["franchise:Giveaways"],
        ),
        feed_item(
            7, "Confirmed Chelsea Women line up", timedelta(hours=2), hotlink="https://club.test/w"
        ),
    ]
    respx.get(CONTENT_API).respond(json={"content": feed})
    report = ingest_club(
        session, polite, team, since=utcnow() - timedelta(days=7), raw_dir=tmp_path
    )
    assert report.excluded == 2  # respx would raise if either club page were requested


def test_refilter_removes_stored_rows_that_new_rules_exclude(session, tmp_path):
    from fpl_agent.ingest import refilter_club

    team = new_team()
    session.add(team)
    session.commit()
    raw = tmp_path / "youth.html"
    raw.write_text("<html></html>")
    session.add_all(
        [
            Source(
                club="CHE",
                kind=SourceKind.NEWS,
                url="https://c.test/u18",
                title="U18 report",
                tags="label:Club News,page:Under-18s",
                text="x",
                raw_path=str(raw),
            ),
            Source(
                club="CHE",
                kind=SourceKind.NEWS,
                url="https://c.test/pc",
                title="Team news",
                tags="page:Premier League",
                text="The head coach spoke.",
            ),
        ]
    )
    session.commit()
    assert refilter_club(session, team) == 1
    assert [s.url for s in session.exec(select(Source)).all()] == ["https://c.test/pc"]
    assert not raw.exists()
