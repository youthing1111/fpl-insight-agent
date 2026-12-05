"""Storage schema: the roster, FPL's status notes and the raw sources every answer cites."""

from datetime import UTC, datetime
from enum import StrEnum

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class SourceKind(StrEnum):
    NEWS = "news"
    PRESSER_VIDEO = "presser_video"
    TRAINING_GALLERY = "training_gallery"


class StatusLabel(StrEnum):
    AVAILABLE = "available"
    DOUBTFUL = "doubtful"
    OUT = "out"
    UNKNOWN = "unknown"


class Team(SQLModel, table=True):
    """Club, from FPL bootstrap-static. `code` is the Opta id the PL content API uses."""

    id: int = Field(primary_key=True)  # FPL team id
    code: int = Field(unique=True)
    short_name: str = Field(unique=True)
    name: str


class Player(SQLModel, table=True):
    """Roster row from FPL bootstrap-static (names and ids for matching; no stats).
    `squad_number` comes from the club's squad page, because FPL's is always null."""

    id: int = Field(primary_key=True)  # FPL element id
    team_id: int = Field(foreign_key="team.id", index=True)
    web_name: str
    first_name: str
    second_name: str
    squad_number: int | None = None
    active: bool = True  # False once the player drops out of bootstrap-static (left the PL)
    updated_at: datetime = Field(default_factory=utcnow)


class FplStatus(SQLModel, table=True):
    """FPL's own availability note for a player (bootstrap-static `elements[]`), one row per
    change. Written by FPL editors, not a club quote, so it's always attributed to FPL."""

    __tablename__ = "fpl_status"

    id: int | None = Field(default=None, primary_key=True)
    player_id: int = Field(foreign_key="player.id", index=True)
    status: str  # FPL code: a available, d doubtful, i injured, s suspended, u left/loan, n n/a
    label: StatusLabel  # our label for FPL's `status` code
    news: str = ""
    chance_this_round: int | None = None  # FPL's percentage, kept as published
    chance_next_round: int | None = None
    news_added: datetime | None = None  # when FPL last edited the note
    synced_at: datetime = Field(default_factory=utcnow)  # valid from: first sync that saw it
    # Valid until: set only when a sync finds a different note for the player. NULL means this
    # is the player's current FPL status.
    expires_at: datetime | None = Field(default=None, index=True)


class Source(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    club: str = Field(foreign_key="team.short_name", index=True)
    kind: SourceKind
    url: str = Field(unique=True)
    external_id: str | None = Field(default=None, index=True)  # e.g. PL content id
    title: str | None = None
    tags: str = ""  # comma-separated feed tags, e.g. "franchise:injury-news,label:Club News"
    published_at: datetime | None = Field(default=None, index=True)
    fetched_at: datetime = Field(default_factory=utcnow)
    raw_path: str | None = None  # local cache of the fetched HTML under data/raw/
    text: str | None = None  # cleaned article text or transcript
    error: str | None = None  # set when fetch/extraction failed; retried on next ingest
    # Derived at ingest.
    content_hash: str | None = Field(default=None, index=True)  # dedup (same story, 2 URLs)
    # Set on every row of a duplicate group except the canonical one, so one story is indexed
    # and cited once.
    duplicate_of_id: int | None = Field(default=None, foreign_key="source.id", index=True)


class IngestRun(SQLModel, table=True):
    """One finished ingest of a club (CLI or the agent's `ingest` tool). A run that finds
    nothing new still counts: `Source.fetched_at` can't tell "checked" from "never"."""

    id: int | None = Field(default=None, primary_key=True)
    club: str = Field(foreign_key="team.short_name", index=True)
    since: datetime  # the window's start
    started_at: datetime
    finished_at: datetime = Field(default_factory=utcnow, index=True)
    new: int = 0
    failed: int = 0
    trigger: str = "cli"  # "cli" or "agent"


class Chunk(SQLModel, table=True):
    """A retrievable span of a canonical source (M2b knowledge base, ADR 0005/0007).

    `text` is exactly `source.text[start:end]`, so citations map back to the source. The
    vector (`chunk_vec`, sqlite-vec) and keyword (`chunk_fts`, FTS5) indexes are virtual
    tables keyed by `chunk.id`, managed in `kb/store.py`. Derived data: rebuilt from `source`
    whenever the source text, the chunker or the embedding model changes.
    """

    id: int | None = Field(default=None, primary_key=True)
    source_id: int = Field(foreign_key="source.id", index=True)
    club: str = Field(index=True)
    ord: int  # position within the source
    start: int  # char offsets into source.text
    end: int
    text: str
    source_hash: str  # source.content_hash when chunked; a mismatch means re-chunk
    published_at: datetime | None = None
    embed_model: str
