import html
import json

import pytest
import respx
from sqlmodel import select

from fpl_agent.db.models import Player
from fpl_agent.roster import match_squad_numbers, sync_roster
from fpl_agent.sources.club_squads import SQUAD_PAGES, SquadEntry, parse_chelsea_squad

API = "https://fpl.test/api"
SQUAD_URL = SQUAD_PAGES["CHE"][0]


def squad_page(players: list[dict]) -> str:
    """Synthetic page in the shape of chelseafc.com's TeamListing component."""
    props = html.escape(json.dumps({"header": {}, "players": {"players": players}}))
    return (
        f'<html><body><div data-component="TeamListing" data-props="{props}"></div></body></html>'
    )


def site(number, first, last, teams=("mensteam",)):
    return {
        "playerNumber": number,
        "playerFirstName": first,
        "playerLastName": last,
        "teams": list(teams),
    }


def fpl(id_, first, second, web):
    return Player(id=id_, team_id=6, first_name=first, second_name=second, web_name=web)


def test_parse_keeps_mens_team_with_numbers_and_trims_names():
    page = squad_page(
        [
            site("10", "Sam ", "Okoro "),
            site("", "No", "Number"),
            site("7", "Ada", "Women", teams=("womensteam",)),
        ]
    )
    assert parse_chelsea_squad(page) == [SquadEntry(10, "Sam", "Okoro")]
    with pytest.raises(ValueError):
        parse_chelsea_squad("<html>redesigned</html>")


def test_match_handles_accents_web_names_and_ambiguity():
    players = [
        fpl(1, "Sam", "Okoro", "Okoro"),
        fpl(2, "João Pedro", "Junqueira de Jesus", "João Pedro"),  # site: "Joao Pedro"
        fpl(3, "Estêvão", "Almeida de Oliveira", "Estêvão"),  # site: "Estevao Willian"
        fpl(4, "Pedro Lorenzo", "Neto", "Neto"),  # site: "Pedro Neto"
        fpl(5, "Tom", "Hale", "T.Hale"),
        fpl(6, "Ben", "Hale", "B.Hale"),
    ]
    entries = [
        SquadEntry(10, "Sam", "Okoro"),
        SquadEntry(9, "Joao", "Pedro"),
        SquadEntry(41, "Estevao", "Willian"),
        SquadEntry(7, "Pedro", "Neto"),
        SquadEntry(14, "Tom", "Hale"),
        SquadEntry(44, "Unknown", "Hale"),  # surname only, and two Hales: don't guess
        SquadEntry(31, "Not", "InFpl"),
    ]
    numbers, unmatched = match_squad_numbers(players, entries)
    assert numbers == {1: 10, 2: 9, 3: 41, 4: 7, 5: 14}
    assert [e.number for e in unmatched] == [44, 31]


@respx.mock
def test_numbers_come_from_the_club_page_and_survive_roster_syncs(polite, session):
    respx.get("https://fpl.test/robots.txt").respond(status_code=404)
    respx.get("https://www.chelseafc.com/robots.txt").respond(status_code=404)
    teams = [{"id": 6, "code": 8, "short_name": "CHE", "name": "Chelsea"}]
    elements = [
        {
            "id": 1,
            "team": 6,
            "web_name": "Okoro",
            "first_name": "Sam",
            "second_name": "Okoro",
            "squad_number": None,
        },
        {
            "id": 2,
            "team": 6,
            "web_name": "Gone",
            "first_name": "Gil",
            "second_name": "Gone",
            "squad_number": None,
        },
    ]
    respx.get(f"{API}/bootstrap-static/").respond(json={"teams": teams, "elements": elements})
    page = respx.get(SQUAD_URL).respond(text=squad_page([site("10", "Sam", "Okoro")]))

    sync_roster(session, polite, API)
    numbers = {p.web_name: p.squad_number for p in session.exec(select(Player)).all()}
    assert numbers == {"Okoro": 10, "Gone": None}  # not on the page: no number

    page.respond(status_code=503)  # club site down: FPL's nulls must not wipe the numbers
    sync_roster(session, polite, API)
    assert session.get(Player, 1).squad_number == 10
