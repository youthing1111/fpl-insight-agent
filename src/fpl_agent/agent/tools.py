"""The agent's two read-only tools over the local knowledge base and roster, for every club
(ADR 0017).

Each call covers one club: its `club` argument, or the club of the players its text names
(matched league-wide through `roster.current_players`). A name that fits players at several
clubs, or a call that names no club and no player, is an error back to the model, never a
guess. `retrieve` (and a player's FPL note) adds what it finds to the question's
`Evidence`, numbered [n] for the whole question; the agent's answer cites only that
evidence. `query_db` reads fixed queries (never SQL).
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from sqlmodel import Session, col, select

from fpl_agent.db.models import FplStatus, Player, Source, SourceKind, Team, utcnow
from fpl_agent.fixtures import refresh_due
from fpl_agent.ingest import last_run
from fpl_agent.kb.answer import fpl_note_hits, fpl_notes_for
from fpl_agent.kb.entities import mentioned, player_patterns
from fpl_agent.kb.rerank import Reranker
from fpl_agent.kb.retrieve import _STOP, Hit, candidate_ids, search
from fpl_agent.llm import Embedder
from fpl_agent.roster import as_utc, current_players
from fpl_agent.status import club_status
from fpl_agent.text import fold


class ToolError(ValueError):
    """Bad tool call; the message goes back to the model as the tool result."""


# Cross-encoder logit a recent excerpt about the asked player needs to be ranked first.
RECENT_MIN_RERANK = 0.0


@dataclass
class Evidence:
    """Chunks collected for one question, in the order found, deduplicated. Capped so the
    agent's context fits the window: excerpts and FPL notes (negative chunk ids, one line
    each) have separate caps, so a club's list of notes never crowds out the next search."""

    max_chunks: int = 12
    max_notes: int = 12
    hits: dict[int, Hit] = field(default_factory=dict)  # chunk id -> hit
    dropped: int = 0

    def add(self, hits: list[Hit]) -> list[tuple[int, Hit, bool]]:
        """[(excerpt number, hit, is_new)] for hits kept."""
        out = []
        for h in hits:
            note = h.chunk.id < 0
            used = sum((i < 0) == note for i in self.hits)
            if h.chunk.id in self.hits:
                out.append((list(self.hits).index(h.chunk.id) + 1, h, False))
            elif used < (self.max_notes if note else self.max_chunks):
                self.hits[h.chunk.id] = h
                out.append((len(self.hits), h, True))
            else:
                self.dropped += 1
        return out


def _date(dt) -> str:
    return dt.strftime("%Y-%m-%d") if dt else "undated"


def _date_only(dt) -> bool:
    """A source dated without a time is stored as 23:59:59 that day (`club_sites._date`,
    `ingest.page_meta`), so `since` keeps it."""
    return (dt.hour, dt.minute, dt.second) == (23, 59, 59)


def _when(dt, last_kickoff=None, schedule=()) -> str:
    """Publish time, tagged with the Premier League match it was written before: a
    match-day preview and a post-match report share a date, and a three-week-old presser
    reads like last week's. `schedule` is the club's [(kickoff, "Home v Away")], oldest
    first (`fixtures.schedule`). A date-only source from a match day can't be placed
    either side of that match."""
    if not dt:
        return "undated"
    at = as_utc(dt)
    played = [(k, m) for k, m in schedule if last_kickoff and k <= as_utc(last_kickoff)]
    if _date_only(dt):
        out = f"{_date(dt)}, time not given"
        same_day = [m for k, m in played if k.date() == at.date()]
        if same_day:
            last = played[-1][1] == same_day[0]
            which = "the last match" if last else f"{same_day[0]}, an earlier match"
            return out + f", the day of {which}: before or after it is unknown"
        if last_kickoff and not schedule and at.date() == as_utc(last_kickoff).date():
            return out + ", the day of the last match: before or after it is unknown"
    else:
        out = dt.strftime("%Y-%m-%d %H:%M UTC")
    if not last_kickoff:
        return out
    if at >= as_utc(last_kickoff):
        return out + ", after the last match"
    before = next(((k, m) for k, m in played if k > at), None)
    if before is None or before == played[-1]:
        return out + ", before the last match"
    return out + f", before {before[1]} on {before[0]:%Y-%m-%d}, an earlier match"


def _fpl_line(p: Player, s: FplStatus | None) -> str:
    if s is None:
        return f"{p.web_name}: no FPL note"
    note = f' "{s.news}"' if s.news else ""
    updated = f" (FPL updated {_date(s.news_added)})" if s.news_added else ""
    return f"{p.web_name}: FPL {s.label.value}{note}{updated}"


# What people call clubs that FPL's names don't contain ("Man City", "Spurs", "Nott'm Forest").
CLUB_ALIASES: dict[str, tuple[str, ...]] = {
    "AVL": ("villa",),
    "BHA": ("brighton and hove albion",),
    "COV": ("coventry",),
    "CRY": ("palace",),
    "HUL": ("hull",),
    "IPS": ("ipswich",),
    "MCI": ("manchester city",),
    "MUN": ("manchester united", "man united"),
    "NFO": ("nottingham forest", "forest"),
    "TOT": ("tottenham", "tottenham hotspur"),
}


# Appended to "which club?" errors: the model otherwise picks a club itself.
ASK_USER = "If the user named no club or player, don't choose one: ask the user which."


@dataclass
class Toolbox:
    session: Session
    teams: list[Team]
    embedder: Embedder
    evidence: Evidence
    reranker: Reranker | None = None
    rerank_pool: int = 20
    k: int = 6  # excerpts per retrieve (FPL_RETRIEVE_K); not the model's choice
    # team id -> (last kickoff, last/next match in words), from FPL /fixtures/
    matches: dict = field(default_factory=dict)
    # team id -> [(kickoff, "Home v Away")], played and upcoming, oldest first
    schedules: dict = field(default_factory=dict)
    # Runs one club's ingest (fetch, index, record) and returns its IngestReport; None
    # turns the `ingest` tool off (evals: the same data every run).
    refresher: Callable[[Team], object] | None = None
    ingested: bool = False  # at most one ingest per question (one Toolbox per question)

    def __post_init__(self) -> None:
        self.by_team = {t.id: current_players(self.session, t) for t in self.teams}
        self.players = [p for t in self.teams for p in self.by_team[t.id]]
        self.team_of = {p.id: t for t in self.teams for p in self.by_team[t.id]}
        # League-wide, a surname alone counts only if no other current player has it;
        # within a club only if no teammate has it.
        self.patterns = player_patterns(self.players)
        self.club_patterns = {t.id: player_patterns(self.by_team[t.id]) for t in self.teams}
        self.club_keys = {
            t.id: sorted({fold(t.name), *CLUB_ALIASES.get(t.short_name, ())}) for t in self.teams
        }
        self.club_names = {
            t.id: re.compile(r"\b(" + "|".join(map(re.escape, self.club_keys[t.id])) + r")\b")
            for t in self.teams
        }

    def run(self, name: str, args: dict) -> tuple[str, str]:
        """(result text for the model, one-line summary for the UI)."""
        if not isinstance(args, dict):
            raise ToolError("arguments must be a JSON object")
        club = args.get("club")
        if name == "retrieve":
            return self.retrieve(args.get("query"), args.get("player"), club)
        if name == "query_db":
            return self.query_db(args.get("kind"), args.get("player"), args.get("days", 7), club)
        if name == "ingest" and self.refresher is not None:
            return self.ingest(club)
        tools = "retrieve, query_db or ingest" if self.refresher else "retrieve or query_db"
        raise ToolError(f"unknown tool {name!r}; use {tools}")

    def find_team(self, club) -> Team:
        name = fold(str(club)).strip()
        found = [
            t
            for t in self.teams
            if name == t.short_name.lower() or self.club_names[t.id].search(name)
        ]
        if len(found) != 1:
            clubs = ", ".join(t.name for t in self.teams)
            raise ToolError(f"unknown club {club!r}: one club per call, from {clubs}. {ASK_USER}")
        return found[0]

    def _named(self, text: str, team: Team | None = None) -> list[Player]:
        """Current players the text names: of `team`, or league-wide. A surname two clubs
        share ("James") names nobody league-wide, so it's looked up per club as well."""
        if team:
            ids = mentioned(text, self.club_patterns[team.id])
        else:
            ids = mentioned(text, self.patterns) or [
                i for t in self.teams for i in mentioned(text, self.club_patterns[t.id])
            ]
        return [p for p in self.players if p.id in ids]

    @staticmethod
    def _who(players: list[Player], team_of: dict) -> str:
        return ", ".join(f"{p.first_name} {p.second_name} ({team_of[p.id].name})" for p in players)

    def _one_club(self, text: str, players: list[Player]) -> Team:
        """The single club of `players`, else of the club names in `text`; an error otherwise."""
        by_id = {self.team_of[p.id].id: self.team_of[p.id] for p in players}  # Team: unhashable
        clubs = list(by_id.values())
        if len(clubs) > 1:
            raise ToolError(
                f"{text!r} names players at several clubs: {self._who(players, self.team_of)}. "
                "Pass 'club', one club per call."
            )
        if clubs:
            return clubs[0]
        named = [t for t in self.teams if self.club_names[t.id].search(fold(text))]
        if len(named) == 1:
            return named[0]
        if named:
            names = ", ".join(t.name for t in named)
            raise ToolError(f"{text!r} names several clubs ({names}). Pass 'club', one per call.")
        self._raise_if_partial(text)
        raise ToolError(f"no club or current player in {text!r}. Pass 'club'. {ASK_USER}")

    def _raise_if_partial(self, text: str) -> None:
        """A partial name that starts several players' names ("pedro"): list them."""
        cands = [p for _, ps in self._partial(text, self.players) if 1 < len(ps) <= 8 for p in ps]
        if cands:
            raise ToolError(
                f"{text!r} could be {self._who(cands, self.team_of)}. Pass 'club' or the full name."
            )

    def find_player(self, name: str, team: Team | None = None) -> Player:
        # "pedro" isn't a name key for João Pedro; expand_names adds his full name.
        pool = self.by_team[team.id] if team else self.players
        found = self._named(str(name), team) or self._named(
            self.expand_names(str(name), pool), team
        )
        if not found:
            if team is None:
                self._raise_if_partial(str(name))
            where = team.name if team else "Premier League"
            raise ToolError(f"no current {where} player matches {name!r}")
        self._one_club(str(name), found)  # raises when they play for different clubs
        return found[0]

    def expand_names(self, query: str, players: list[Player] | None = None) -> str:
        """Add the full name for a word that starts exactly one player's name ("cai" →
        Caicedo): a partial name matches nothing in BM25 and little in the vectors."""
        players = self.players if players is None else players
        extra = []
        for _, hits in self._partial(query, players):
            if len(hits) == 1 and hits[0].web_name not in extra:
                extra.append(hits[0].web_name)
        return f"{query} {' '.join(extra)}" if extra else query

    def _partial(self, query: str, players: list[Player]) -> list[tuple[str, list[Player]]]:
        """Per word that isn't a name yet: (word, players with a name word starting with it)."""
        out = []
        for word in re.findall(r"\w+", fold(query)):
            if len(word) < 3 or word in _STOP or self._named(word):
                continue
            out.append(
                (
                    word,
                    [
                        p
                        for p in players
                        if any(
                            w.startswith(word)
                            for w in fold(f"{p.web_name} {p.first_name} {p.second_name}").split()
                        )
                    ],
                )
            )
        return out

    def _match_line(self, team: Team) -> str:
        kickoff, note = self.matches.get(team.id, (None, ""))
        line = f"{team.name}." + (f" {note}" if note else "")
        if kickoff:
            line += (
                " Each excerpt says whether it was published after "
                f"{team.name}'s last Premier League match, or which match it came before."
            )
        return line

    def _due(self, team: Team):
        """(last IngestRun or None, the press-conference day due a refresh or None)."""
        run = last_run(self.session, team.short_name)
        due = refresh_due(
            run.finished_at if run else None, self.schedules.get(team.id, ()), utcnow()
        )
        return run, due

    def _freshness_line(self, team: Team) -> str:
        """When the club's news was last fetched, and whether a press-conference day has
        ended since: the agent decides whether to call `ingest` (owner rule, 2026-12-05)."""
        if self.refresher is None:
            return ""
        run, due = self._due(team)
        when = (
            f"was last fetched {run.finished_at:%Y-%m-%d %H:%M} UTC" if run else "was never fetched"
        )
        if due:
            day, match = due
            return (
                f"{team.name}'s news {when}; the press-conference day "
                f"{day:%Y-%m-%d} (before {match}) has ended since, so newer news may exist: "
                f"call ingest for {team.name}, then retrieve again."
            )
        return f"{team.name}'s news {when}; no press-conference day since."

    def ingest(self, club=None) -> tuple[str, str]:
        """Fetch and index one club's news now, if a press-conference day has ended since its
        last ingest. Refused otherwise, and after one ingest this question."""
        if not club:
            raise ToolError("ingest needs 'club'.")
        team = self.find_team(club)
        if self.ingested:
            raise ToolError("one ingest per question has already run; use retrieve.")
        run, due = self._due(team)
        if not due:
            when = f"{run.finished_at:%Y-%m-%d %H:%M} UTC" if run else "never"
            raise ToolError(
                f"{team.name}'s news is current (last fetched {when}, no press-conference "
                "day since); use retrieve."
            )
        self.ingested = True
        report = self.refresher(team)
        new, failed = getattr(report, "new", 0), len(getattr(report, "failed", []))
        text = (
            f"Fetched {team.name}'s news: {new} new articles"
            + (f", {failed} failed" if failed else "")
            + ". Call retrieve again to search them."
        )
        return text, f"{team.short_name} · {new} new"

    def retrieve(self, query=None, player=None, club=None) -> tuple[str, str]:
        """`query` is required: the schema says so but Ollama doesn't enforce it, so a call
        without one is an error back to the model (qwen3:8b left it out and got the club's
        newest articles, a shop ad among them, for an injury question)."""
        asked = str(query or "").strip()
        if not asked:
            raise ToolError("retrieve needs a 'query': what the user asks about, in English.")
        team = self.find_team(club) if club else None
        ids, p = None, None
        if player:
            p = self.find_player(player, team)
            team = team or self.team_of[p.id]
            ids = candidate_ids(
                self.session, team.short_name, must_match=self.club_patterns[team.id][p.id]
            )
        query = self.expand_names(asked, self.by_team[team.id] if team else None)
        team = team or self._one_club(query, self._named(query))
        kickoff = self.matches.get(team.id, (None, ""))[0]
        kept = self.evidence.add(self._search(team, query, ids, p, kickoff))
        # FPL's current status, numbered like an excerpt: a second signal for the answer's
        # label, without a separate query_db call. The asked player's note always (even
        # with no excerpt), then players the query names; a query naming none gets FPL's
        # list of the club's players not fully available. Never everyone the excerpts
        # name: a match report names 20 (and staff are matched by nothing here).
        players = [p] if p else []
        players += [q for q in self._named(query, team) if q not in players]
        club_list = not players
        if club_list:
            players = [r.player for r in club_status(self.session, team)]
        notes = [self.fpl_note(q) for q in players]
        schedule = self.schedules.get(team.id, ())
        blocks = [self._match_line(team)]
        if fresh_line := self._freshness_line(team):
            blocks.append(fresh_line)
        for n, h, new in kept:
            when = _when(h.source.published_at, kickoff, schedule)
            kind = (
                "transcript of a press-conference video: the manager's spoken words, "
                "reporters' questions included; "
                if h.source.kind is SourceKind.PRESSER_VIDEO
                else ""
            )
            head = f"[{n}] {h.source.title or 'Untitled'} ({kind}published {when})"
            if new and (others := self._other_clubs(h.chunk.text, team)):
                head += f"\nAlso names {others}: their news is not {team.name}'s."
            body = h.chunk.text if new else "(already shown above)"
            blocks.append(f"{head}\n{body}")
        if not kept:
            blocks.append("No excerpts found.")
        if club_list:
            head = f"FPL's {team.name} players not fully available (FPL editors, not a club quote)"
            blocks.append(
                f"{head}:\n" + "\n".join(notes)
                if notes
                else f"FPL lists no {team.name} player as unavailable."
            )
        elif notes:
            blocks.append(
                "FPL's current status (FPL editors, not a club quote):\n" + "\n".join(notes)
            )
        fresh = sum(new for _, _, new in kept)
        searched = f"searched {query!r} · " if query != asked else ""
        fpl = f" · {len(notes)} FPL notes" if notes else ""
        summary = f"{team.short_name} · {searched}{len(kept)} excerpts, {fresh} new{fpl}"
        return "\n\n".join(blocks), summary

    def _other_clubs(self, text: str, team: Team, limit: int = 5) -> str:
        """Players of other clubs a chunk names, in words: a match preview lists the
        opponent's injuries, which the model reported as this club's (eval 2026-12-01, B1).
        Only league-wide unique names, so a shared surname never tags an excerpt."""
        ids = set(mentioned(text, self.patterns))
        others = [p for p in self.players if p.id in ids and self.team_of[p.id].id != team.id]
        if not others:
            return ""
        names = [f"{p.web_name} ({self.team_of[p.id].name})" for p in others[:limit]]
        more = f" and {len(others) - limit} more" if len(others) > limit else ""
        return "other clubs' players: " + ", ".join(names) + more

    def _search(self, team: Team, query: str, ids, p: Player | None, kickoff) -> list[Hit]:
        """Top k excerpts. For a player, those published since the club's last match come
        first, the rest of k from the full search: ranking alone put a 20 Nov update above
        a 27 Nov one ("back in training") and the answer argued from the older (eval A1)."""

        def top(ids, k):
            return search(
                self.session,
                team.short_name,
                query,
                self.embedder,
                k=k,
                ids=ids,
                reranker=self.reranker,
                rerank_pool=self.rerank_pool,
            )

        if p is None or kickoff is None:
            return top(ids, self.k)
        recent = candidate_ids(
            self.session,
            team.short_name,
            since=kickoff,
            must_match=self.club_patterns[team.id][p.id],
        )
        hits = top(recent, self.k) if recent else []
        # Only recent excerpts the reranker finds relevant go first: any article naming the
        # player since the match (an award vote, a quiz) pushed older injury updates out
        # (retrieval eval 2026-12-06: Saka, James, Bradley, Barcola).
        hits = [h for h in hits if h.rerank_score is None or h.rerank_score >= RECENT_MIN_RERANK]
        if len(hits) < self.k:
            seen = {h.source.id for h in hits}  # one excerpt per article, as in `search`
            hits += [h for h in top(ids, self.k) if h.source.id not in seen][: self.k - len(hits)]
        return hits

    def fpl_note(self, p: Player) -> str:
        """One player's FPL status line; a current note is added to the evidence as [n]."""
        notes = fpl_notes_for(self.session, [p])
        line = _fpl_line(p, notes[0][1] if notes else None)
        if notes:  # citable as [n], like an excerpt, so the quote check covers it
            hit = fpl_note_hits(self.team_of[p.id], notes)[0]
            hit.chunk.id = -p.id  # distinct from real chunks and other players' notes
            kept = self.evidence.add([hit])
            if kept:
                line = f"[{kept[0][0]}] {line}"
        return line

    def query_db(self, kind, player=None, days=7, club=None) -> tuple[str, str]:
        team = self.find_team(club) if club else None
        if kind == "player":
            if not player:
                raise ToolError("kind='player' needs 'player'")
            p = self.find_player(player, team)
            shirt = f" · shirt #{p.squad_number}" if p.squad_number else ""
            text = (
                f"{p.first_name} {p.second_name} ({p.web_name}), "
                f"{self.team_of[p.id].name}{shirt}\n"
                f"{self.fpl_note(p)} [FPL editors, not a club quote]"
            )
            return text, p.web_name
        if kind not in ("injuries", "squad", "recent_sources"):
            raise ToolError("kind must be one of player, injuries, squad, recent_sources")
        if team is None:
            raise ToolError(f"kind={kind!r} needs 'club'")
        if kind == "injuries":
            rows = club_status(self.session, team)
            if not rows:
                return f"FPL lists no {team.name} player as unavailable.", "0 players"
            lines = [_fpl_line(r.player, r.fpl) for r in rows]
            return f"{team.name}, FPL editors' notes (not club quotes):\n" + "\n".join(lines), (
                f"{team.short_name} · {len(rows)} players"
            )
        if kind == "squad":
            rows = club_status(self.session, team, include_available=True)
            lines = [
                f"{r.player.web_name}"
                + (f" #{r.player.squad_number}" if r.player.squad_number else "")
                + f": FPL {r.fpl.label.value if r.fpl else 'no note'}"
                for r in rows
            ]
            return f"{team.name} squad:\n" + "\n".join(
                lines
            ), f"{team.short_name} · {len(rows)} players"
        if kind == "recent_sources":
            try:
                days = min(30, max(1, int(days)))
            except (TypeError, ValueError):
                days = 7
            since = utcnow() - timedelta(days=days)
            rows = self.session.exec(
                select(Source)
                .where(
                    Source.club == team.short_name,
                    col(Source.duplicate_of_id).is_(None),
                    col(Source.error).is_(None),
                    col(Source.published_at) >= since,
                )
                .order_by(col(Source.published_at).desc())
                .limit(30)
            ).all()
            if not rows:
                return f"No stored {team.name} articles in the last {days} days.", "0 sources"
            lines = [f"{_date(s.published_at)} · {s.title or s.url}" for s in rows]
            return f"{team.name} articles:\n" + "\n".join(lines), (
                f"{team.short_name} · {len(rows)} sources"
            )
        raise AssertionError(kind)
