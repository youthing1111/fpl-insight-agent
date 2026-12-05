from datetime import timedelta

import respx
from sqlmodel import select

from fpl_agent.db.models import Player, Team, utcnow
from fpl_agent.roster import roster_is_stale, sync_roster

API = "https://fpl.test/api"
TEAMS = [{"id": 6, "code": 8, "short_name": "CHE", "name": "Chelsea"}]


def element(id_: int, web_name: str) -> dict:
    return {"id": id_, "team": 6, "web_name": web_name, "first_name": "A", "second_name": web_name}


@respx.mock
def test_sync_marks_departed_players_inactive(polite, session):
    respx.get("https://fpl.test/robots.txt").respond(status_code=404)
    route = respx.get(f"{API}/bootstrap-static/")

    route.respond(json={"teams": TEAMS, "elements": [element(1, "Stays"), element(2, "Leaves")]})
    sync_roster(session, polite, API)
    route.respond(json={"teams": TEAMS, "elements": [element(1, "Stays"), element(3, "Signed")]})
    sync_roster(session, polite, API)

    active = {p.web_name: p.active for p in session.exec(select(Player)).all()}
    assert active == {"Stays": True, "Leaves": False, "Signed": True}


def test_roster_staleness(session):
    ttl = timedelta(hours=24)
    assert roster_is_stale(session, ttl)  # never synced
    session.add(Team(**TEAMS[0]))
    session.commit()
    session.add(Player(id=1, team_id=6, web_name="X", first_name="X", second_name="X"))
    session.commit()
    assert not roster_is_stale(session, ttl)
    player = session.get(Player, 1)
    player.updated_at = utcnow() - timedelta(hours=25)
    session.commit()
    assert roster_is_stale(session, ttl)


@respx.mock
def test_fpl_status_expires_only_when_the_note_changes(polite, session):
    from fpl_agent.db.models import FplStatus, StatusLabel
    from fpl_agent.roster import as_utc

    respx.get("https://fpl.test/robots.txt").respond(status_code=404)
    route = respx.get(f"{API}/bootstrap-static/")

    def sync(status, news, chance):
        p = element(1, "Mid") | {
            "status": status,
            "news": news,
            "chance_of_playing_next_round": chance,
            "news_added": "2026-11-21T16:30:05Z",
        }
        route.respond(json={"teams": TEAMS, "elements": [p]})
        sync_roster(session, polite, API)

    sync("a", "", None)
    sync("a", "", None)  # unchanged: no new row, still current
    (only,) = session.exec(select(FplStatus)).all()
    assert only.expires_at is None

    sync("d", "Back injury - 75% chance of playing", 75)
    old, new = session.exec(select(FplStatus).order_by(FplStatus.id)).all()
    assert (old.status, new.status, new.label, new.chance_next_round) == (
        "a",
        "d",
        StatusLabel.DOUBTFUL,
        75,
    )
    assert old.expires_at is not None and as_utc(old.expires_at) == as_utc(new.synced_at)
    assert new.expires_at is None  # the current status
