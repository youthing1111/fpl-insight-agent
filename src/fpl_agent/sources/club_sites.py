"""Discovery straight from official club websites, beside the PL content API (ADR 0016).

The PL feed syndicates only part of some clubs' news (1-7 articles a fortnight for COV, HUL,
LEE, NEW, SUN), so each club's own site is read too. Three kinds of site, per
`docs/data-sources.md`:

- `rss_full`: `/rss.xml` carries the whole article HTML in `<description>` (one website
  platform: AVL, BOU, COV, EVE, FUL, HUL, IPS, NFO, SUN). Their article pages are rendered
  in the browser, so the feed is the only way to their text. Newest 20 items, no paging.
  `<category>` values (`/men`, `/women`, `/academy`, ...) become `page:` tags for the filter.
- `rss`: `/rss.xml` with links and summaries only (BRE, CRY); the page is fetched.
- `sitemap`: a news sitemap with dates (ARS, CHE, LEE, LIV, MCI, MUN, NEW, TOT); the page
  is fetched. `lastmod` can be an update time, so the page's own date wins when it has one.

BHA has neither (its listing embeds CMS JSON); it stays on the PL feed.
"""

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal

from fpl_agent.db.models import SourceKind, Team
from fpl_agent.http import PoliteClient
from fpl_agent.sources.premierleague import FeedItem

SiteKind = Literal["rss_full", "rss", "sitemap"]
CLUB_SITE_TAG = "club-site"  # feed tag on items found here, e.g. "club-site:rss_full"


@dataclass(frozen=True)
class ClubSite:
    kind: SiteKind
    urls: tuple[str, ...]  # the feed, or the sitemap file(s) holding the newest news
    news: str = r"/news/"  # an article URL's path must match this (sitemaps)


def _rss(host: str, kind: SiteKind = "rss_full") -> ClubSite:
    return ClubSite(kind, (f"https://{host}/rss.xml",))


CLUB_SITES: dict[str, ClubSite] = {
    "AVL": _rss("www.avfc.co.uk"),
    "BOU": _rss("www.afcb.co.uk"),
    "COV": _rss("www.ccfc.co.uk"),
    "EVE": _rss("www.evertonfc.com"),
    "FUL": _rss("www.fulhamfc.com"),
    "HUL": _rss("www.wearehullcity.co.uk"),
    "IPS": _rss("www.itfc.co.uk"),
    "NFO": _rss("www.nottinghamforest.co.uk"),
    "SUN": _rss("www.safc.com"),
    "BRE": _rss("www.brentfordfc.com", "rss"),
    "CRY": _rss("www.cpfc.co.uk", "rss"),
    "ARS": ClubSite("sitemap", ("https://www.arsenal.com/sitemaps/articles/1/sitemap.xml",)),
    "CHE": ClubSite("sitemap", ("https://www.chelseafc.com/en/sitemap.xml",), r"/en/news/article/"),
    "LEE": ClubSite(
        "sitemap",
        ("https://www.leedsunited.com/sitemaps/sitemap/0.xml",),
        r"/en/news/(?!tag/)[^/]+$",
    ),
    "LIV": ClubSite("sitemap", ("https://www.liverpoolfc.com/sitemap-news.xml",)),
    "MCI": ClubSite("sitemap", ("https://www.mancity.com/newssitemap.xml",)),
    "MUN": ClubSite(
        "sitemap",
        (
            "https://www.manutd.com/sitemaps/sitemap/0.xml",
            "https://www.manutd.com/sitemaps/sitemap/2.xml",
        ),
        r"/en/news/(?!tag/)[^/]+$",
    ),
    "NEW": ClubSite(
        "sitemap",
        ("https://www.newcastleunited.com/sitemaps/latest-news-sitemap.xml",),
        r"/en/news/(?!tag/)[^/]+$",
    ),
    "TOT": ClubSite(
        "sitemap", ("https://www.tottenhamhotspur.com/sitemap/news_1.xml",), r"/news/\d+/"
    ),
}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]  # "{namespace}lastmod" → "lastmod"


def _child_text(el: ET.Element, name: str) -> str | None:
    for child in el.iter():
        if _local(child.tag) == name and child.text:
            return child.text.strip()
    return None


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        d = parsedate_to_datetime(value)  # RSS: "Fri, 27 Nov 2026 19:00:00 GMT"
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))  # sitemap: ISO date(time)
        except ValueError:
            return None
        if len(value) == 10:  # date only: count it as the end of that day, so a same-day
            d = d.replace(hour=23, minute=59, second=59)  # article isn't cut by `since`
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def category_tag(category: str) -> str:
    """`/forest-women` → `forest women`: the filter's tag rules read words."""
    return category.strip().strip("/").replace("-", " ").strip()


def _kind(title: str) -> SourceKind:
    gallery = title.lower().startswith("training gallery")
    return SourceKind.TRAINING_GALLERY if gallery else SourceKind.NEWS


def parse_rss(xml: str, kind: SiteKind) -> list[FeedItem]:
    items = []
    for it in ET.fromstring(xml).iter("item"):
        link, title = _child_text(it, "link"), _child_text(it, "title") or ""
        published = _date(_child_text(it, "pubDate"))
        if not link or published is None:
            continue
        cats = [category_tag(c.text) for c in it.iter("category") if c.text and c.text.strip()]
        items.append(
            FeedItem(
                external_id="",
                url=link,
                title=title,
                published_at=published,
                kind=_kind(title),
                tags=[f"{CLUB_SITE_TAG}:{kind}", *(f"page:{c}" for c in cats if c)],
                body_html=(_child_text(it, "description") or None) if kind == "rss_full" else None,
            )
        )
    return items


def parse_sitemap(xml: str, news: str) -> list[FeedItem]:
    """Article URLs with a date. Titles come from the page later; `published_at` is the
    sitemap's date until the page gives its own."""
    pattern, items = re.compile(news), []
    for url in ET.fromstring(xml).iter():
        if _local(url.tag) != "url":
            continue
        loc = _child_text(url, "loc")
        when = _date(_child_text(url, "publication_date") or _child_text(url, "lastmod"))
        if not loc or when is None or not pattern.search(loc.split("?", 1)[0]):
            continue
        items.append(
            FeedItem(
                external_id="",
                url=loc,
                title="",
                published_at=when,
                kind=SourceKind.NEWS,
                tags=[f"{CLUB_SITE_TAG}:sitemap"],
            )
        )
    return items


def site_for(club: str) -> ClubSite | None:
    return CLUB_SITES.get(club)


def discover_club_site(client: PoliteClient, team: Team, since: datetime) -> Iterator[FeedItem]:
    """The club site's items published after `since` (nothing for a club without a site
    config). HTTP errors propagate: the caller records them and keeps the PL feed's items."""
    site = site_for(team.short_name)
    if site is None:
        return
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    seen: set[str] = set()
    for url in site.urls:
        xml = client.get(url, follow_redirects=True).text
        found = (
            parse_sitemap(xml, site.news) if site.kind == "sitemap" else parse_rss(xml, site.kind)
        )
        for item in found:
            if item.published_at >= since and item.url not in seen:
                seen.add(item.url)
                yield item
