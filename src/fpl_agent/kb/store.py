"""Chunk store and its two indexes inside `fpl.db` (ADR 0005).

- `chunk` (SQLModel table): the verbatim spans and their provenance.
- `chunk_fts` (FTS5): keyword index over title + chunk text, rowid = chunk.id.
- `chunk_vec` (sqlite-vec `vec0`): one embedding per chunk, cosine distance, `club` as a
  metadata column so k-NN can filter by club.

Everything here is derived from `source` and can be rebuilt by `index_club`.
"""

from collections import defaultdict
from dataclasses import dataclass, field

import sqlite_vec
from sqlalchemy import text as sql
from sqlmodel import Session, col, select

from fpl_agent.db.models import Chunk, Source
from fpl_agent.kb.chunk import chunk_text
from fpl_agent.llm import Embedder


def table_sql(session: Session, name: str) -> str | None:
    return session.exec(
        sql("select sql from sqlite_master where name = :n").bindparams(n=name)
    ).scalar()


# Porter stemming: "suspended" finds "suspension", "injured" finds "injury".
FTS_TOKENIZE = "porter unicode61 remove_diacritics 2"


def ensure_fts(session: Session) -> None:
    """Create the FTS5 table; one made with another tokenizer is rebuilt from the stored
    chunks (no re-embedding)."""
    existing = table_sql(session, "chunk_fts")
    if existing and FTS_TOKENIZE in existing:
        return
    if existing:
        session.exec(sql("drop table chunk_fts"))
    session.exec(
        sql(f"create virtual table chunk_fts using fts5(title, body, tokenize = '{FTS_TOKENIZE}')")
    )
    if existing:
        session.exec(
            sql(
                "insert into chunk_fts(rowid, title, body) "
                "select c.id, coalesce(s.title, ''), c.text from chunk c "
                "join source s on s.id = c.source_id"
            )
        )


def ensure_indexes(session: Session, dim: int) -> None:
    """Create the FTS5 and vec0 tables. A different embedding dimension means a different
    model, so the old vectors are dropped (and re-embedded by `index_club`), never mixed."""
    ensure_fts(session)
    existing = table_sql(session, "chunk_vec")
    if existing and f"float[{dim}]" not in existing:
        delete_all_chunks(session)
        session.exec(sql("drop table chunk_vec"))
    session.exec(
        sql(
            "create virtual table if not exists chunk_vec using vec0("
            f"chunk_id integer primary key, embedding float[{dim}] distance_metric=cosine, "
            "club text)"
        )
    )


def _delete_chunk_ids(session: Session, ids: list[int]) -> None:
    if not ids:
        return
    marks = ",".join(str(int(i)) for i in ids)
    if table_sql(session, "chunk_vec"):
        session.exec(sql(f"delete from chunk_vec where chunk_id in ({marks})"))
    if table_sql(session, "chunk_fts"):
        session.exec(sql(f"delete from chunk_fts where rowid in ({marks})"))
    session.exec(sql(f"delete from chunk where id in ({marks})"))


def delete_chunks(session: Session, source_ids: list[int]) -> None:
    """Remove a source's chunks from all three tables (call before deleting the source)."""
    if not source_ids:
        return
    ids = session.exec(select(Chunk.id).where(col(Chunk.source_id).in_(source_ids))).all()
    _delete_chunk_ids(session, list(ids))


def delete_all_chunks(session: Session) -> None:
    _delete_chunk_ids(session, list(session.exec(select(Chunk.id)).all()))


@dataclass
class IndexReport:
    sources: int = 0  # canonical sources in the index after the run
    indexed: int = 0  # sources (re)chunked and embedded in this run
    chunks: int = 0  # chunks added in this run
    removed: int = 0  # sources whose chunks were dropped (duplicate, deleted, changed)
    model: str = ""
    errors: list[str] = field(default_factory=list)


def embed_document(title: str | None, body: str) -> str:
    """What gets embedded for a chunk: the title gives a short paragraph its context."""
    return f"{title}\n\n{body}" if title else body


def index_club(session: Session, club: str, embedder: Embedder) -> IndexReport:
    """Bring the club's index in line with its canonical sources. Incremental: only sources
    that are new, changed or embedded with another model are (re)embedded."""
    report = IndexReport(model=embedder.model)
    if table_sql(session, "chunk_fts"):
        ensure_fts(session)  # an older index: rebuilt with the current tokenizer
    canonical = {
        s.id: s
        for s in session.exec(
            select(Source).where(
                Source.club == club,
                col(Source.duplicate_of_id).is_(None),
                col(Source.error).is_(None),
                col(Source.text).is_not(None),
                col(Source.content_hash).is_not(None),
            )
        ).all()
    }
    current: dict[int, list[Chunk]] = defaultdict(list)
    for c in session.exec(select(Chunk).where(Chunk.club == club)).all():
        current[c.source_id].append(c)

    stale = [
        sid
        for sid, chunks in current.items()
        if sid not in canonical
        or any(
            c.source_hash != canonical[sid].content_hash or c.embed_model != embedder.model
            for c in chunks
        )
    ]
    delete_chunks(session, stale)
    report.removed = len(stale)
    todo = [s for sid, s in canonical.items() if sid not in current or sid in stale]
    report.sources = len(canonical)
    if not todo:
        session.commit()
        return report

    pending: list[tuple[Source, int, int, int]] = []
    for s in todo:
        for i, span in enumerate(chunk_text(s.text or "")):
            pending.append((s, i, span.start, span.end))
    vectors = embedder.embed([embed_document(s.title, s.text[a:b]) for s, _, a, b in pending])
    ensure_indexes(session, len(vectors[0]))
    for (s, i, a, b), vector in zip(pending, vectors, strict=True):
        chunk = Chunk(
            source_id=s.id,
            club=club,
            ord=i,
            start=a,
            end=b,
            text=s.text[a:b],
            source_hash=s.content_hash,
            published_at=s.published_at,
            embed_model=embedder.model,
        )
        session.add(chunk)
        session.flush()
        session.exec(
            sql("insert into chunk_fts(rowid, title, body) values (:id, :t, :b)").bindparams(
                id=chunk.id, t=s.title or "", b=chunk.text
            )
        )
        session.exec(
            sql("insert into chunk_vec(chunk_id, embedding, club) values (:id, :e, :c)").bindparams(
                id=chunk.id, e=sqlite_vec.serialize_float32(vector), c=club
            )
        )
    session.commit()
    report.indexed = len(todo)
    report.chunks = len(pending)
    return report
