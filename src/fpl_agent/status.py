"""Per-player availability view from FPL's own status notes (`fpl_status`, ADR 0006).

Club news is answered from the sources themselves through RAG (ADR 0007); this view is only
FPL's attributed note.
"""

from dataclasses import dataclass

from sqlmodel import Session, col, select

from fpl_agent.db.models import FplStatus, Player, StatusLabel, Team
from fpl_agent.roster import current_players


@dataclass
class PlayerStatus:
    player: Player
    fpl: FplStatus | None


def club_status(session: Session, team: Team, include_available: bool = False) -> list:
    players = current_players(session, team)
    ids = [p.id for p in players]
    fpl = {
        s.player_id: s
        for s in session.exec(
            select(FplStatus).where(
                col(FplStatus.player_id).in_(ids), col(FplStatus.expires_at).is_(None)
            )
        )
    }
    rows = [PlayerStatus(p, fpl.get(p.id)) for p in players]
    if not include_available:
        rows = [r for r in rows if r.fpl and r.fpl.label is not StatusLabel.AVAILABLE]
    order = {StatusLabel.OUT: 0, StatusLabel.DOUBTFUL: 1, StatusLabel.UNKNOWN: 2}
    return sorted(
        rows, key=lambda r: (order.get(r.fpl.label if r.fpl else None, 3), r.player.web_name)
    )
