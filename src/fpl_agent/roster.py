"""Roster: teams and players from FPL bootstrap-static (names, ids, `active`), FPL's status
notes (`fpl_status`, one row per change) and shirt numbers from club squad pages. No stats."""

import logging
from datetime import UTC, datetime, timedelta

from sqlmodel import Session, col, func, select, update

from fpl_agent.db.models import FplStatus, Player, StatusLabel, Team, utcnow
from fpl_agent.http import PoliteClient
from fpl_agent.sources.club_squads import SQUAD_PAGES, SquadEntry, fetch_squad
from fpl_agent.text import fold

log = logging.getLogger(__name__)

FPL_STATUS_LABEL = {
    "a": StatusLabel.AVAILABLE,
    "d": StatusLabel.DOUBTFUL,
    "i": StatusLabel.OUT,
    "s": StatusLabel.OUT,
    "u": StatusLabel.OUT,  # left the club or out on loan
    "n": StatusLabel.OUT,  # not eligible (e.g. loanee against his parent club)
}


def _parse_time(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None


def as_utc(value: datetime) -> datetime:
    """SQLite drops the timezone; stored values are UTC."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _record_fpl_status(session: Session, elements: list[dict], now: datetime) -> int:
    """Compare each player's FPL note with his current row (`expires_at IS NULL`). Unchanged:
    nothing to do. Changed: close the current row (`expires_at = now`) and insert the new one
    as current. Returns the number of new rows."""
    current = {
        s.player_id: s
        for s in session.exec(select(FplStatus).where(col(FplStatus.expires_at).is_(None))).all()
    }
    added = 0
    for p in elements:
        row = FplStatus(
            player_id=p["id"],
            status=p.get("status", ""),
            label=FPL_STATUS_LABEL.get(p.get("status", ""), StatusLabel.UNKNOWN),
            news=p.get("news") or "",
            chance_this_round=p.get("chance_of_playing_this_round"),
            chance_next_round=p.get("chance_of_playing_next_round"),
            news_added=_parse_time(p.get("news_added")),
            synced_at=now,
        )
        prev = current.get(p["id"])
        key = ("status", "news", "chance_this_round", "chance_next_round")
        if prev and all(getattr(prev, k) == getattr(row, k) for k in key):
            continue
        if prev:
            prev.expires_at = now
        session.add(row)
        added += 1
    return added


def _name_keys(first: str, last: str) -> tuple[str, str, str]:
    first, last = fold(first).strip(), fold(last).strip()
    return f"{first} {last}", first.split()[0] if first else "", last.split()[-1] if last else ""


def match_squad_numbers(players: list[Player], entries: list[SquadEntry]) -> tuple[dict, list]:
    """Map club squad-page entries to FPL players. Tried in order, and a step counts only if
    it finds exactly one player among all of them (no matching by elimination), who isn't
    already matched: full name; first name + surname;
    FPL `web_name` equal to the site's surname, full name or first name ("Joao Pedro",
    "Estevao"); surname alone. Returns ({player_id: number}, unmatched entries)."""
    keyed = []
    for p in players:
        full, first, last = _name_keys(p.first_name, p.second_name)
        keyed.append((p, full, first, last, fold(p.web_name).split(".")[-1].strip()))
    numbers: dict[int, int] = {}
    unmatched = []
    for e in entries:
        full, first, last = _name_keys(e.first_name, e.last_name)
        steps = (
            [k for k in keyed if k[1] == full],
            [k for k in keyed if k[2] == first and k[3] == last],
            [k for k in keyed if k[4] in (fold(e.last_name).strip(), full, first)],
            [k for k in keyed if k[3] == last],
        )
        hit = next((s for s in steps if len(s) == 1), None)
        if hit and hit[0][0].id not in numbers:
            numbers[hit[0][0].id] = e.number
        else:
            unmatched.append(e)
    return numbers, unmatched


def sync_squad_numbers(session: Session, client: PoliteClient, team: Team) -> tuple[int, list]:
    """Set `squad_number` for the club's players from its official squad page. Players not on
    the page (left, on loan, not in the men's squad) get None. Returns (numbered, unmatched
    site entries); (0, []) for clubs without a configured page."""
    entries = fetch_squad(client, team.short_name)
    if entries is None:
        return 0, []
    players = session.exec(
        select(Player).where(Player.team_id == team.id, Player.active == True)  # noqa: E712
    ).all()
    numbers, unmatched = match_squad_numbers(list(players), entries)
    for p in players:
        p.squad_number = numbers.get(p.id)
    session.commit()
    return len(numbers), unmatched


def sync_roster(session: Session, client: PoliteClient, api_base: str) -> tuple[int, int]:
    """Upsert teams and players, then shirt numbers for clubs with a squad page. Players
    missing from the response (left the PL) are marked inactive rather than deleted."""
    data = client.get(f"{api_base}/bootstrap-static/").json()
    for t in data["teams"]:
        session.merge(Team(id=t["id"], code=t["code"], short_name=t["short_name"], name=t["name"]))
    session.flush()  # teams before players: foreign keys are enforced
    now = utcnow()
    seen = set()
    # FPL's squad_number is always null; keep numbers set from club squad pages.
    kept = dict(session.exec(select(Player.id, Player.squad_number)).all())
    for p in data["elements"]:
        seen.add(p["id"])
        session.merge(
            Player(
                id=p["id"],
                team_id=p["team"],
                web_name=p["web_name"],
                first_name=p["first_name"],
                second_name=p["second_name"],
                squad_number=p.get("squad_number") or kept.get(p["id"]),
                active=True,
                updated_at=now,
            )
        )
    session.flush()
    session.exec(update(Player).where(col(Player.id).not_in(seen)).values(active=False))
    _record_fpl_status(session, data["elements"], now)
    session.commit()
    for short_name in SQUAD_PAGES:
        team = get_team(session, short_name)
        try:
            if team:
                sync_squad_numbers(session, client, team)
        except Exception as exc:  # numbers are a nice-to-have; never fail the roster sync
            session.rollback()
            log.warning("squad numbers for %s not updated: %s", short_name, exc)
    return len(data["teams"]), len(data["elements"])


def roster_is_stale(session: Session, max_age: timedelta) -> bool:
    """True when the roster was never synced or the last sync is older than `max_age`."""
    last = session.exec(select(func.max(Player.updated_at))).one()
    if last is None:
        return True
    return datetime.now(UTC) - as_utc(last) > max_age


LEFT_CLUB_STATUS = "u"  # FPL: left the club or out on loan, but still listed under it


def current_players(session: Session, team: Team) -> list[Player]:
    """Players currently at the club: in bootstrap-static (`active`) and not marked by FPL as
    having left or gone on loan. Use this, not a raw `Player` query, for name matching."""
    left = select(FplStatus.player_id).where(
        col(FplStatus.expires_at).is_(None), FplStatus.status == LEFT_CLUB_STATUS
    )
    return list(
        session.exec(
            select(Player).where(
                Player.team_id == team.id,
                Player.active == True,  # noqa: E712
                col(Player.id).not_in(left),
            )
        ).all()
    )


def get_team(session: Session, short_name: str) -> Team | None:
    return session.exec(select(Team).where(Team.short_name == short_name.upper())).first()
