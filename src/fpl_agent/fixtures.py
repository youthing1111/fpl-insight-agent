"""Match-anchored ingest window from FPL `/fixtures/`.

Team news for a club's next match starts after its previous one kicked off, so that kickoff
is the default start of the ingest window. It's per club, not per gameweek: a gameweek can
span Friday to Monday, and a gameweek-wide anchor would drop a Saturday club's post-match
injury news.
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fpl_agent.http import PoliteClient


def _kickoff(fixture: dict) -> datetime | None:
    raw = fixture.get("kickoff_time")  # null for postponed / unscheduled fixtures
    return datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None


def last_kickoff(fixtures: list[dict], team_id: int, now: datetime) -> datetime | None:
    """Kickoff of the club's most recent fixture that has already kicked off."""
    return next(iter(past_kickoffs(fixtures, team_id, now)), None)


def fetch_last_kickoff(
    client: PoliteClient, api_base: str, team_id: int, now: datetime
) -> datetime | None:
    """The club's last kickoff, or None when the fixtures API is unavailable (context for
    answers, never a reason to fail)."""
    try:
        return last_kickoff(client.get(f"{api_base}/fixtures/").json(), team_id, now)
    except Exception:
        return None


def match_note(fixtures: list[dict], team_id: int, now: datetime, names: dict[int, str]) -> str:
    """The club's last and next match in words, for the agent's prompt: an article's "our next
    fixture against Leeds" is only readable once the model knows Leeds was already played."""
    own = [f for f in fixtures if team_id in (f.get("team_h"), f.get("team_a")) and _kickoff(f)]
    past = sorted((f for f in own if _kickoff(f) <= now), key=_kickoff)
    future = sorted((f for f in own if _kickoff(f) > now), key=_kickoff)
    parts = []
    if past:
        f = past[-1]
        h, a = names.get(f["team_h"], "?"), names.get(f["team_a"], "?")
        hs, as_ = f.get("team_h_score"), f.get("team_a_score")
        score = f"{h} {hs}-{as_} {a}" if hs is not None and as_ is not None else f"{h} vs {a}"
        parts.append(
            f"Last Premier League match (already played): {score}, "
            f"kicked off {_kickoff(f):%Y-%m-%d %H:%M} UTC."
        )
    if future:
        f = future[0]
        h, a = names.get(f["team_h"], "?"), names.get(f["team_a"], "?")
        parts.append(
            f"Next Premier League match: {h} vs {a}, kicks off {_kickoff(f):%Y-%m-%d %H:%M} UTC."
        )
    return " ".join(parts)


def fetch_fixtures(client: PoliteClient, api_base: str) -> list[dict]:
    """All fixtures, or [] when the API is unavailable (context for answers, never a reason
    to fail)."""
    try:
        return client.get(f"{api_base}/fixtures/").json()
    except Exception:
        return []


def match_context(
    fixtures: list[dict], team_id: int, now: datetime, names: dict[int, str]
) -> tuple[datetime | None, str]:
    """(last kickoff, match note) for one club; (None, "") without fixtures."""
    return last_kickoff(fixtures, team_id, now), match_note(fixtures, team_id, now, names)


def schedule(
    fixtures: list[dict], team_id: int, names: dict[int, str]
) -> list[tuple[datetime, str]]:
    """The club's Premier League fixtures as [(kickoff, "Home v Away")], oldest first, so an
    excerpt can be tagged with the match it was written before."""
    own = [f for f in fixtures if team_id in (f.get("team_h"), f.get("team_a")) and _kickoff(f)]
    return sorted(
        (_kickoff(f), f"{names.get(f['team_h'], '?')} v {names.get(f['team_a'], '?')}") for f in own
    )


def past_kickoffs(fixtures: list[dict], team_id: int, now: datetime) -> list[datetime]:
    """The club's kickoffs that are already past, newest first."""
    past = [
        k
        for f in fixtures
        if team_id in (f.get("team_h"), f.get("team_a"))
        and (k := _kickoff(f)) is not None
        and k <= now
    ]
    return sorted(past, reverse=True)


def window_start(
    client: PoliteClient,
    api_base: str,
    team_id: int,
    now: datetime,
    fallback_days: int,
) -> tuple[datetime, str]:
    """Return (since, reason): the last match's kickoff. Falls back to `fallback_days`
    before the first match of the season or when the fixtures API is unavailable."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    fallback = now - timedelta(days=fallback_days)
    try:
        fixtures = client.get(f"{api_base}/fixtures/").json()
    except Exception as exc:  # the window is a convenience; never block ingest on it
        return fallback, f"fixtures unavailable ({type(exc).__name__}), last {fallback_days} days"
    kickoffs = past_kickoffs(fixtures, team_id, now)
    if not kickoffs:
        return fallback, f"no match played yet, last {fallback_days} days"
    kickoff = kickoffs[0]
    return kickoff, f"since last match kickoff {kickoff:%Y-%m-%d %H:%M} UTC"


UK = ZoneInfo("Europe/London")


def presser_days(schedule: list[tuple[datetime, str]]) -> list[tuple[date, str]]:
    """[(press-conference day, match)]: the UK day before each Premier League match, when
    clubs hold the pre-match press conference. Oldest first."""
    return [((kickoff.astimezone(UK) - timedelta(days=1)).date(), m) for kickoff, m in schedule]


def refresh_due(
    last_ingest: datetime | None, schedule: list[tuple[datetime, str]], now: datetime
) -> tuple[date, str] | None:
    """The newest press-conference day that has fully ended (UK time) since the club's last
    ingest, if any: then one ingest may fetch its news (owner rule, 2026-12-05). None when
    no such day has passed. A club never ingested is due as soon as one has passed."""
    ended = [
        (day, m)
        for day, m in presser_days(schedule)
        if datetime.combine(day + timedelta(days=1), time.min, UK) <= now
    ]
    if not ended:
        return None
    day, match = ended[-1]
    end = datetime.combine(day + timedelta(days=1), time.min, UK)
    if last_ingest is not None and last_ingest.tzinfo is None:
        last_ingest = last_ingest.replace(tzinfo=UTC)  # SQLite drops the zone
    if last_ingest is None or last_ingest < end:
        return day, match
    return None
