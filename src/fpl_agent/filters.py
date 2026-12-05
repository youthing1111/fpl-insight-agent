"""Ingest-time exclusion of content that isn't about the men's first team.

FPL covers only the men's first team, but club sites publish women's, youth/academy and
men's news into the same feed with the same PL tags. Rules, first match wins:

0. Promotional PL feed tag (`franchise:Giveaways`, `label:Gaming`, ...) → exclude, even
   when it names a player ("Win boots signed by Morgan Rogers").
1. First-team page tag (`Men`, `Premier League`, `FA Cup`, ...) → keep.
2. Youth tag or title (`Under-18s`, `Academy`, `U18 - FA Youth Cup`, "Under-17" ...)
   → exclude. Player names can't override this: FPL lists academy players too.
3. Full name of an active rostered player → keep. Full names, because surnames collide
   across teams (Reece James vs Lauren James).
4. Women's tag, title or text phrase → exclude.
5. Youth phrase in the text ("FA Youth Cup", "Premier League 2") → exclude.
6. Otherwise keep: important men's pages are often untagged, so nothing is required.
"""

import re

from sqlmodel import Session

from fpl_agent.db.models import Team
from fpl_agent.roster import current_players
from fpl_agent.text import fold

_WOMEN_TAG = re.compile(r"^(women\b.*|womens .*|uefa womens .*|.* women|.* feminines)$", re.I)
_WOMEN_TITLE = re.compile(r"\b(women|wsl|cfcw)\b", re.I)
# PL feed tags (`franchise:` / `label:`) of promotional content, compared casefolded.
_PROMO_FEED_TAGS = {
    "franchise:giveaways",
    "label:giveaways",
    "franchise:competitions",
    "label:competitions",
    "franchise:gaming",
    "label:gaming",
}
_FIRST_TEAM_TAGS = {
    "men",
    "premier league",
    "fa cup",
    "carabao cup",
    "uefa champions league",
    "uefa europa league",
    "uefa conference league",
    # Club RSS categories (`/first-team`, `/team-news`), as words (`club_sites.category_tag`).
    "first team",
    "team news",
}
_YOUTH_TAG = re.compile(
    r"^(under[- ]\d+s?|u\d\d\b.*|.* u\d\ds?|academy|cobham next gen|development squad|.*youth.*"
    r"|pl2)$",
    re.I,
)
_YOUTH_TITLE = re.compile(
    r"\b(under-?\d\ds?|u\d\ds?|youth cup|academy|pl2|premier league 2|made in cobham"
    r"|cobham next gen)\b",
    re.I,
)
_YOUTH_TEXT = re.compile(
    r"\b(fa youth cup|under-18 premier league|premier league 2|uefa youth league)\b"
)
_AD_TAGS = re.compile(r"setTargeting\(\s*'tags'\s*,\s*'([^']*)'\s*\)")  # chelseafc.com


def page_tags(html: str) -> list[str]:
    """Editorial tags of a club article page, or [] when the page has none we recognise."""
    m = _AD_TAGS.search(html)
    return [t.strip() for t in m.group(1).split(",") if t.strip()] if m else []


def _women_text(club_name: str) -> re.Pattern[str]:
    club = re.escape(fold(club_name))
    return re.compile(
        rf"\b(women\W?s super league|wsl|women\W?s champions league|{club} (fc )?women)\b"
    )


def men_names(session: Session, team: Team) -> re.Pattern[str] | None:
    """Regex over folded text matching the club's current players (not left/on loan) by full
    name, plus
    `web_name` where it differs from the surname (e.g. "Joao Pedro", "Estevao")."""
    players = current_players(session, team)
    names = set()
    for p in players:
        names.add(fold(f"{p.first_name} {p.second_name}"))
        if fold(p.web_name) != fold(p.second_name):
            names.add(fold(p.web_name))
    names = {n for n in names if len(n) >= 4}
    if not names:
        return None
    alternation = "|".join(sorted(map(re.escape, names), key=len, reverse=True))
    return re.compile(rf"\b({alternation})\b")


def exclusion_reason(
    *,
    title: str,
    text: str,
    tags: list[str],
    club_name: str,
    men: re.Pattern[str] | None,
    feed_tags: list[str] = (),
) -> str | None:
    """Why the page isn't men's first-team content, or None to keep it. `tags` are the
    club page's editorial tags, `feed_tags` the PL content API tags."""
    if tag := next((t for t in feed_tags if t.casefold() in _PROMO_FEED_TAGS), None):
        return f"promotional (feed tag {tag!r})"
    if any(t.casefold() in _FIRST_TEAM_TAGS for t in tags):
        return None
    if tag := next((t for t in tags if _YOUTH_TAG.match(t)), None):
        return f"youth (tag {tag!r})"
    if m := _YOUTH_TITLE.search(title):
        return f"youth (title {m.group(0)!r})"
    if men and men.search(fold(f"{title}\n{text}")):
        return None
    if tag := next((t for t in tags if _WOMEN_TAG.match(t)), None):
        return f"women's team (tag {tag!r})"
    if _WOMEN_TITLE.search(title):
        return "women's team (title)"
    if m := _women_text(club_name).search(fold(text)):
        return f"women's team (text {m.group(0)!r})"
    if m := _YOUTH_TEXT.search(fold(text)):
        return f"youth (text {m.group(0)!r})"
    return None
