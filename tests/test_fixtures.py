from datetime import UTC, date, datetime

import httpx
import respx

from fpl_agent.fixtures import last_kickoff, window_start

API = "https://fpl.test/api"
NOW = datetime(2026, 11, 24, 12, tzinfo=UTC)
FIXTURES = [
    {"team_h": 6, "team_a": 13, "kickoff_time": "2026-11-21T15:00:00Z"},  # latest played
    {"team_h": 20, "team_a": 6, "kickoff_time": "2026-11-08T14:00:00Z"},
    {"team_h": 18, "team_a": 6, "kickoff_time": "2026-11-27T20:00:00Z"},  # future
    {"team_h": 6, "team_a": 8, "kickoff_time": None},  # postponed
    {"team_h": 1, "team_a": 2, "kickoff_time": "2026-11-23T20:00:00Z"},  # other clubs
]


def test_last_kickoff_is_the_clubs_latest_past_match():
    assert last_kickoff(FIXTURES, 6, NOW) == datetime(2026, 11, 21, 15, tzinfo=UTC)
    assert last_kickoff(FIXTURES, 99, NOW) is None


@respx.mock
def test_window_start_falls_back_when_fixtures_unavailable(polite):
    respx.get("https://fpl.test/robots.txt").respond(status_code=404)
    route = respx.get(f"{API}/fixtures/")

    route.respond(json=FIXTURES)
    since, reason = window_start(polite, API, 6, NOW, fallback_days=7)
    assert since == datetime(2026, 11, 21, 15, tzinfo=UTC) and "last match" in reason

    since, _ = window_start(polite, API, 99, NOW, fallback_days=7)  # no match played yet
    assert since == datetime(2026, 11, 17, 12, tzinfo=UTC)

    route.side_effect = httpx.ConnectError("down")
    since, reason = window_start(polite, API, 6, NOW, fallback_days=7)
    assert since == datetime(2026, 11, 17, 12, tzinfo=UTC) and "unavailable" in reason


def test_a_refresh_is_due_once_a_press_conference_day_has_ended_since_the_last_ingest():
    from fpl_agent.fixtures import refresh_due

    # Saturday 5 Dec 15:00 UK kickoff: the press-conference day is Friday 4 Dec (UK).
    sched = [(datetime(2026, 12, 5, 15, 0, tzinfo=UTC), "Chelsea v Leeds")]
    fri_noon = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    sat_9am = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    assert refresh_due(None, sched, fri_noon) is None  # the day hasn't ended yet
    assert refresh_due(None, sched, sat_9am) == (date(2026, 12, 4), "Chelsea v Leeds")
    thu = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
    assert refresh_due(thu, sched, sat_9am) == (date(2026, 12, 4), "Chelsea v Leeds")
    assert refresh_due(fri_noon, sched, sat_9am) is not None  # fetched before the presser
    after = datetime(2026, 12, 5, 8, 0)  # naive, as SQLite returns it: after the day ended
    assert refresh_due(after, sched, sat_9am) is None
