"""Shirt numbers from official club squad pages (FPL's `squad_number` is always null).

Each supported club has its squad page URL and a parser here; clubs without one keep no
numbers. Pages are fetched through `PoliteClient` like every other source.
"""

import html as html_lib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from fpl_agent.http import PoliteClient


@dataclass(frozen=True)
class SquadEntry:
    number: int
    first_name: str
    last_name: str


_TEAM_LISTING = re.compile(r'data-component="TeamListing"\s+data-props="([^"]*)"')


def parse_chelsea_squad(page: str) -> list[SquadEntry]:
    """chelseafc.com/en/teams/men embeds the squad as JSON in the `TeamListing` component's
    `data-props`: `players.players[]` with `playerNumber`, names and `teams`."""
    m = _TEAM_LISTING.search(page)
    if not m:
        raise ValueError("TeamListing component not found (page layout changed?)")
    data = json.loads(html_lib.unescape(m.group(1)))
    entries = []
    for p in data.get("players", {}).get("players", []):
        number = str(p.get("playerNumber") or "").strip()
        if "mensteam" not in p.get("teams", []) or not number.isdigit():
            continue
        entries.append(
            SquadEntry(
                number=int(number),
                first_name=(p.get("playerFirstName") or "").strip(),
                last_name=(p.get("playerLastName") or "").strip(),
            )
        )
    return entries


SQUAD_PAGES: dict[str, tuple[str, Callable[[str], list[SquadEntry]]]] = {
    "CHE": ("https://www.chelseafc.com/en/teams/men", parse_chelsea_squad),
}


def fetch_squad(client: PoliteClient, short_name: str) -> list[SquadEntry] | None:
    """The club's squad numbers, or None if the club has no squad page configured."""
    if short_name not in SQUAD_PAGES:
        return None
    url, parse = SQUAD_PAGES[short_name]
    return parse(client.get(url).text)
