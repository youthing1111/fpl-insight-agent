"""Discovery via the Premier League content API.

The feed carries both PL-written articles (body included) and club-produced articles
syndicated from official club sites (`hotlinkUrl` points at the club page). Filtering by
`references=SDP_FOOTBALL_TEAM:<opta code>` gives one club's stream, so this works for all
20 clubs without a per-club discovery adapter.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

from fpl_agent.db.models import SourceKind, Team
from fpl_agent.http import PoliteClient

CONTENT_API = "https://api.premierleague.com/content/premierleague/text/EN/"
PL_SITE = "https://www.premierleague.com/en/news"


@dataclass(frozen=True)
class FeedItem:
    external_id: str
    url: str
    title: str
    published_at: datetime
    kind: SourceKind
    tags: list[str] = field(default_factory=list)
    body_html: str | None = None  # present for PL-native articles; club articles need a fetch


def parse_item(raw: dict) -> FeedItem:
    tags = [t["label"] for t in raw.get("tags", [])]
    url = (
        raw.get("hotlinkUrl")
        or raw.get("canonicalUrl")
        or f"{PL_SITE}/{raw['id']}/{raw.get('titleUrlSegment', '')}".rstrip("/")
    )
    title = raw.get("title") or ""
    kind = (
        SourceKind.TRAINING_GALLERY
        if title.lower().startswith("training gallery")
        else SourceKind.NEWS
    )
    return FeedItem(
        external_id=str(raw["id"]),
        url=url,
        title=title,
        published_at=datetime.fromisoformat(raw["date"].replace("Z", "+00:00")),
        kind=kind,
        tags=tags,
        body_html=raw.get("body") or None,
    )


PAGE_SIZE = 30  # the API silently caps pageSize at 30


def discover(
    client: PoliteClient,
    team: Team,
    since: datetime,
    max_pages: int = 15,
) -> Iterator[FeedItem]:
    """Yield the club's feed items published after `since`.

    The feed is only *roughly* newest-first (re-published old articles appear mid-page), so
    out-of-window items are skipped rather than ending the scan; paging stops once a whole
    page falls outside the window.
    """
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    seen: set[str] = set()
    for page in range(max_pages):
        params = {
            "pageSize": PAGE_SIZE,
            "page": page,
            "references": f"SDP_FOOTBALL_TEAM:{team.code}",
        }
        content = client.get(CONTENT_API, params=params).json().get("content", [])
        in_window = 0
        for raw in content:
            item = parse_item(raw)
            if item.published_at < since or item.external_id in seen:
                continue
            seen.add(item.external_id)
            in_window += 1  # counted even if skipped below, so paging isn't cut short
            if not item.url.startswith(("http://", "https://")):
                continue  # app deep links (plapp://match/…) carry no body and can't be fetched
            yield item
        if in_window == 0:
            return
