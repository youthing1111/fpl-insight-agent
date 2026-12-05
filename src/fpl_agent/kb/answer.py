"""Cited answers: retrieved chunks → qwen3 (JSON schema) → quote check in code.

The model is given numbered chunks and FPL's notes for the players named in the question.
Each returned quote must be a verbatim substring of its cited source's text (after
normalising quote marks and whitespace) or it loses its quote marks. The model's reply is
shown as written; with nothing retrieved, it says so in its own words.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlmodel import Session, col, select

from fpl_agent.db.models import Chunk, FplStatus, Player, Source, SourceKind, StatusLabel, Team
from fpl_agent.kb.entities import mentioned, player_patterns
from fpl_agent.kb.prompts import CHAT_FORMAT, FPL_FALLBACK_RULES, SYSTEM
from fpl_agent.kb.rerank import Reranker
from fpl_agent.kb.retrieve import Hit, search
from fpl_agent.llm import ChatResult, Embedder, OllamaChat
from fpl_agent.roster import as_utc, current_players
from fpl_agent.text import fold

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
FPL_URL = "https://fantasy.premierleague.com/"

_QUOTES = str.maketrans(
    {0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-"}
)


def normalise(text: str) -> str:
    """Quote marks, dashes, whitespace, case and accents don't count: the model writes
    "Tomás" for a source's "Tomas", which is the same wording."""
    return fold(re.sub(r"\s+", " ", text.translate(_QUOTES)).strip())


def quote_in_source(quote: str, source_text: str) -> bool:
    """A quote counts only if it is a verbatim span of the source (3+ words)."""
    q = normalise(quote).strip(" '\".")
    return len(q.split()) >= 3 and q in normalise(source_text)


@dataclass
class Citation:
    n: int  # number in the prompt's context
    source: Source | None
    quote: str
    verified: bool


@dataclass
class Answer:
    question: str
    text: str
    labels: list[tuple[str, StatusLabel]] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    hits: list[Hit] = field(default_factory=list)
    fpl_notes: list[tuple[Player, FplStatus]] = field(default_factory=list)
    llm: ChatResult | None = None
    # The agent replied without tools (out of scope): free text, not from the sources.
    direct: bool = False
    cited: list[int] = field(default_factory=list)  # source numbers the text cites, [n]
    # The agent's tool-call and tool-result messages for this question, kept for history.
    trace: list = field(default_factory=list)  # LangChain messages

    @property
    def verified(self) -> list[Citation]:
        return [c for c in self.citations if c.verified]

    @property
    def rejected(self) -> list[Citation]:
        return [c for c in self.citations if not c.verified]


def fpl_notes_for(session: Session, players: list[Player]) -> list[tuple[Player, FplStatus]]:
    by_id = {p.id: p for p in players}
    rows = session.exec(
        select(FplStatus).where(
            col(FplStatus.player_id).in_(list(by_id)), col(FplStatus.expires_at).is_(None)
        )
    ).all()
    return [(by_id[r.player_id], r) for r in rows]


def _date(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d") if dt else "undated"


def _when(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M UTC") if dt else "undated"


def newest_first(hits: list[Hit]) -> list[Hit]:
    """Context order for the model: same-day preview vs. post-match report is common, so
    order by publish time, not just retrieval score."""
    return sorted(
        hits,
        key=lambda h: as_utc(h.source.published_at) if h.source.published_at else _EPOCH,
        reverse=True,
    )


def build_messages(
    team: Team,
    question: str,
    hits: list[Hit],
    notes: list[tuple[Player, FplStatus]],
    today: datetime,
    last_kickoff: datetime | None = None,
    history: list[tuple[str, str]] | None = None,
) -> list[dict]:
    """With `last_kickoff`, each excerpt is tagged before/after the club's last match: a
    match-day preview and a post-match report share a publish date, so the date alone can't
    tell the model which statement is newer relative to the match."""
    blocks = []
    for n, h in enumerate(hits, start=1):
        when = _when(h.source.published_at)
        if last_kickoff and h.source.published_at:
            after = as_utc(h.source.published_at) >= as_utc(last_kickoff)
            when += ", after the last match" if after else ", before the last match"
        blocks.append(
            f"[{n}] {h.source.title or 'Untitled'} (published {when}, {h.source.url})\n"
            f"{h.chunk.text}"
        )
    context = "\n\n".join(blocks)
    if last_kickoff:
        context = f"The last match kicked off {_when(last_kickoff)}.\n\n{context}"
    if notes:
        lines = [
            f"- {p.web_name}: FPL status {s.label.value}"
            + (f', "{s.news}"' if s.news else "")
            + (f" (FPL updated {_date(s.news_added)})" if s.news_added else "")
            for p, s in notes
        ]
        context += "\n\nFPL notes (FPL editors, not a club source; do not cite):\n" + "\n".join(
            lines
        )
    earlier = ""
    if history:  # follow-ups: "and him?" needs the earlier turns; not a source, not citable
        turns = "\n".join(f"Q: {q}\nA: {a}" for q, a in history)
        earlier = f"Earlier in this conversation (context only, not a source):\n{turns}\n\n"
    return [
        {"role": "system", "content": SYSTEM.format(club=team.name, today=_date(today))},
        {"role": "user", "content": f"{earlier}Sources:\n\n{context}\n\nQuestion: {question}"},
    ]


# A quoted span in the answer text, optionally followed by its source number ("..." [2]).
_QUOTED = re.compile(r'["\u201c]([^"\u201d\n]+?)["\u201d]([^\[\n"\u201c]{0,60}?\[(\d+)\])?')


def _check_span(m: re.Match, hits: list[Hit], citations: list[Citation]) -> str:
    quote, tail, n = m.group(1).strip(), m.group(2) or "", m.group(3)
    if len(quote.split()) < 3:
        return m.group(0)  # a short phrase in quote marks, not a citation
    candidates = [int(n)] if n else range(1, len(hits) + 1)
    found = next(
        (
            i
            for i in candidates
            if 1 <= i <= len(hits) and quote_in_source(quote, hits[i - 1].source.text or "")
        ),
        None,
    )
    num = found or (int(n) if n else 0)
    source = hits[num - 1].source if 1 <= num <= len(hits) else None
    citations.append(Citation(n=num, source=source, quote=quote, verified=found is not None))
    return m.group(0) if found is not None else f"{quote}{tail}"


# A sentence copied without quote marks: 6+ words, so a short stock phrase ("He is
# available.") that happens to match isn't presented as a quote.
MIN_COPY_WORDS = 6
_CITE = re.compile(r"\[(\d+)\]")
_BREAK = re.compile(r"[.!?:][*_\u201d\"]*\s+")  # a sentence or clause end before a copy
_QUOTE_CHARS = '"\u201c\u201d'


def _mark_copies(text: str, hits: list[Hit], citations: list[Citation]) -> str:
    """A sentence or clause right before "[n]" that is word for word in source n gets
    quote marks and counts as a verified quote: qwen3:8b copies sentences as bold text or
    plain prose, and `_QUOTED` only sees spans in quote marks (eval 2026-12-01). A span
    with a quote mark in it was `_QUOTED`'s to check."""
    out, pos = [], 0
    for m in _CITE.finditer(text):
        n = int(m.group(1))
        seg = text[pos : m.start()]
        pos = m.end()
        start = max(seg.rfind("\n"), seg.rfind("]")) + 1  # after the last line or [n]
        body = seg[start:].rstrip().rstrip("*_").rstrip()
        breaks = [b.end() for b in _BREAK.finditer(body) if b.end() < len(body)]
        core = body[breaks[-1] if breaks else 0 :].lstrip(" \t-*>_")
        if (
            1 <= n <= len(hits)
            and len(core.split()) >= MIN_COPY_WORDS
            and not any(c in core for c in _QUOTE_CHARS)
            and quote_in_source(core, hits[n - 1].source.text or "")
        ):
            lead = seg[: start + len(body) - len(core)].rstrip("*_")
            citations.append(Citation(n=n, source=hits[n - 1].source, quote=core, verified=True))
            out.append(f'{lead}"{core}" {m.group()}')
        else:
            out.append(seg + m.group())
    out.append(text[pos:])
    return "".join(out)


def check_quotes(text: str, hits: list[Hit]) -> tuple[str, list[Citation]]:
    """Check every quoted span (3+ words) against its cited source, or any source when it
    cites none. Nothing is marked: a span that isn't word for word in a source loses its
    quote marks, so it's never presented as a direct quote. Then an unmarked sentence
    copied word for word from the source it cites gains quote marks (`_mark_copies`)."""
    citations: list[Citation] = []
    text = _QUOTED.sub(lambda m: _check_span(m, hits, citations), text)
    return _mark_copies(text, hits, citations), citations


def _safe_cut(s: str) -> int:
    """Where `s` can be cut so that `check_quotes` of each side equals its reading of the
    whole: right after the last "[n]" or newline outside quote marks (no quoted span and no
    copied sentence runs across either). 0 if none yet."""
    cut, quotes = 0, 0
    for m in re.finditer(r'\[\d+\]|\n|["\u201c\u201d]', s):
        if m.group() in _QUOTE_CHARS:
            quotes += 1
        elif m.group() == "\n":
            quotes = 0  # a quoted span never crosses a line
            cut = m.end()
        elif quotes % 2 == 0:
            cut = m.end()
    return cut


class QuoteStream:
    """`check_quotes` while the reply streams. Text is held up to the next "[n]" or line
    end outside quote marks (an unmarked sentence may still turn out to be a copy of the
    source it cites), then checked: the reply appears sentence by sentence. Joined, the
    output equals `check_quotes` of the whole reply."""

    def __init__(self, hits: Callable[[], list[Hit] | None]) -> None:
        self.hits = hits  # read at each check (excerpts arrive as tools run); None = no check
        self.buf = ""

    def feed(self, text: str) -> str:
        self.buf += text
        return self._drain(final=False)

    def close(self) -> str:
        return self._drain(final=True)

    def _drain(self, final: bool) -> str:
        hits = self.hits()
        cut = len(self.buf) if final or hits is None else _safe_cut(self.buf)
        done, self.buf = self.buf[:cut], self.buf[cut:]
        if hits is None or not done:
            return done
        return check_quotes(done, hits)[0]


_REF = re.compile(r"\[(\d+)\]")


def cited_sources(text: str, hits: list[Hit]) -> list[int]:
    """The source numbers the answer cites ([n]), in order of first use."""
    out: list[int] = []
    for n in map(int, _REF.findall(text)):
        if 1 <= n <= len(hits) and n not in out:
            out.append(n)
    return out


def parse_answer(raw: str) -> dict:
    """The schema constrains output, but a truncated stream can still break JSON."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.S)
        data = json.loads(m.group()) if m else {}
    return data if isinstance(data, dict) else {}


def ask_llm(
    team: Team,
    question: str,
    hits: list[Hit],
    notes: list[tuple[Player, FplStatus]],
    chat: OllamaChat,
    schema: dict | None,
    on_event: Callable[[str, str], None] | None = None,
    now: datetime | None = None,
    extra_rules: str = "",
    last_kickoff: datetime | None = None,
    history: list[tuple[str, str]] | None = None,
) -> tuple[dict, ChatResult]:
    messages = build_messages(
        team, question, hits, notes, now or datetime.now(UTC), last_kickoff, history
    )
    if extra_rules:
        messages[0]["content"] += "\n" + extra_rules
    result = chat.complete(messages, schema=schema, on_event=on_event)
    return (parse_answer(result.content) if schema else {}), result


def check(data: dict, hits: list[Hit]) -> tuple[list[Citation], list[tuple[str, StatusLabel]]]:
    citations = []
    for c in data.get("citations") or []:
        try:
            n = int(c.get("source"))
        except (TypeError, ValueError):
            n = 0
        quote = str(c.get("quote") or "").strip()
        source = hits[n - 1].source if 1 <= n <= len(hits) else None
        ok = bool(source and quote and quote_in_source(quote, source.text or ""))
        citations.append(Citation(n=n, source=source, quote=quote, verified=ok))
    labels = []
    for p in data.get("players") or []:
        try:
            labels.append((str(p["player"]), StatusLabel(p["label"])))
        except (KeyError, ValueError, TypeError):
            continue
    return citations, labels


def fpl_note_hits(team: Team, notes: list[tuple[Player, FplStatus]]) -> list[Hit]:
    """FPL status notes as in-memory excerpts (never stored), so the answer can cite them and
    the quote check verifies against the note's text."""
    hits = []
    for i, (p, s) in enumerate(notes, start=1):
        text = f"{p.first_name} {p.second_name} ({p.web_name}): FPL status {s.label.value}."
        if s.news:
            text += f" {s.news}."
        when = s.news_added or s.synced_at
        source = Source(
            club=team.short_name,
            kind=SourceKind.NEWS,  # in memory only; the title and URL mark it as FPL's
            url=FPL_URL,
            title=f"FPL status note: {p.web_name}",
            text=text,
            published_at=when,
        )
        chunk = Chunk(
            id=-i,
            source_id=0,
            club=team.short_name,
            ord=0,
            start=0,
            end=len(text),
            text=text,
            source_hash="",
            published_at=when,
            embed_model="",
        )
        hits.append(Hit(chunk=chunk, source=source, score=0.0))
    return hits


def answer_question(
    session: Session,
    team: Team,
    question: str,
    embedder: Embedder,
    chat: OllamaChat,
    k: int = 6,
    ids: list[int] | None = None,
    on_phase: Callable[[str], None] | None = None,
    on_event: Callable[[str, str], None] | None = None,
    now: datetime | None = None,
    reranker: Reranker | None = None,
    rerank_pool: int = 20,
) -> Answer:
    """Retrieve, ask the model, check its quotes. `ids` restricts retrieval to candidate
    chunks."""
    phase = on_phase or (lambda _p: None)
    phase("retrieving")
    hits = search(
        session,
        team.short_name,
        question,
        embedder,
        k=k,
        ids=ids,
        reranker=reranker,
        rerank_pool=rerank_pool,
    )
    return answer_from_hits(session, team, question, hits, chat, on_phase, on_event, now)


def answer_from_hits(
    session: Session,
    team: Team,
    question: str,
    hits: list[Hit],
    chat: OllamaChat,
    on_phase: Callable[[str], None] | None = None,
    on_event: Callable[[str, str], None] | None = None,
    now: datetime | None = None,
    extra_player_ids: set[int] | None = None,
    last_kickoff: datetime | None = None,
    history: list[tuple[str, str]] | None = None,
) -> Answer:
    """The cited answer over given chunks (newest first), with FPL notes for the players the
    question names (plus `extra_player_ids`, e.g. players the agent looked up), and the quote
    check. The agent calls this with its collected evidence."""
    phase = on_phase or (lambda _p: None)
    players = current_players(session, team)
    named = set(mentioned(question, player_patterns(players))) | (extra_player_ids or set())
    notes = fpl_notes_for(session, [p for p in players if p.id in named])
    hits = newest_first(hits)
    rules = ""
    if not hits and notes:  # no club news: FPL's notes become the citable sources (ADR 0012)
        hits, rules = fpl_note_hits(team, notes), FPL_FALLBACK_RULES

    phase(f"asking {chat.model}")
    _, result = ask_llm(
        team,
        question,
        hits,
        [] if rules else notes,  # in the fallback the notes are already the sources
        chat,
        None,  # a normal prose answer (CHAT_FORMAT), shown as written
        on_event,
        now,
        extra_rules=CHAT_FORMAT + ("\n" + rules if rules else ""),
        last_kickoff=last_kickoff,
        history=history,
    )

    phase("checking quotes")
    text, citations = check_quotes(result.content.strip(), hits)
    ans = Answer(
        question=question,
        text=text,
        citations=citations,
        hits=hits,
        fpl_notes=notes,
        llm=result,
        cited=cited_sources(text, hits),
    )
    return ans
