"""Hybrid retrieval: FTS5 BM25 + sqlite-vec k-NN, merged with reciprocal rank fusion (RRF).

Dense retrieval alone misses exact player names, BM25 alone misses paraphrase ("knock" vs
"injury"); RRF needs no score calibration between the two. A low-weight recency ranking is
fused in too, so newer statements win ties. With a reranker, the top `rerank_pool` fused
candidates are re-ordered by a cross-encoder (fused again with recency) before the cut to k.
"""

import re
from dataclasses import dataclass
from datetime import datetime

import sqlite_vec
from sqlalchemy import text as sql
from sqlmodel import Session, col, select

from fpl_agent.db.models import Chunk, Source
from fpl_agent.kb.rerank import Reranker
from fpl_agent.kb.store import embed_document, table_sql
from fpl_agent.llm import QUERY_INSTRUCTION, Embedder
from fpl_agent.roster import as_utc
from fpl_agent.text import fold

RRF_K = 60
RECENCY_WEIGHT = 0.5
# Cross-encoder logit an excerpt needs. Off: the retrieval eval sweep (2026-12-06) lost recall
# faster than it gained precision (-6: 0.67/0.93 -> 0.73/0.82; -4 empties the no-answer
# queries at 0.78 recall).
MIN_RERANK = float("-inf")
_STOP_WORDS = (
    "a an and are as at be been but by can could did do does for from had has have he her "
    "his how i if in is it its me of on or our she so than that the their them they this "
    "to was we were what when where which who will with would you your about any there"
)
_STOP = set(_STOP_WORDS.split())


@dataclass
class Hit:
    chunk: Chunk
    source: Source
    score: float
    bm25_rank: int | None = None
    vec_rank: int | None = None
    rerank_score: float | None = None  # cross-encoder logit, when a reranker ran


def fts_query(question: str) -> str | None:
    """Plain-word OR query (FTS5 syntax characters can't leak in)."""
    words = [w for w in re.findall(r"\w+", fold(question)) if w not in _STOP and len(w) > 1]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words)) or None


def has_index(session: Session) -> bool:
    return (
        table_sql(session, "chunk_vec") is not None and table_sql(session, "chunk_fts") is not None
    )


def _in(ids: list[int] | None) -> str:
    return "" if ids is None else f" and c.id in ({','.join(str(int(i)) for i in ids)})"


def _bm25(session: Session, club: str, q: str, pool: int, ids: list[int] | None) -> list[int]:
    rows = session.exec(
        sql(
            "select c.id from chunk_fts f join chunk c on c.id = f.rowid "
            f"where chunk_fts match :q and c.club = :club{_in(ids)} "
            "order by bm25(chunk_fts) limit :pool"
        ).bindparams(q=q, club=club, pool=pool)
    ).all()
    return [r[0] for r in rows]


def _vec(session: Session, club: str, v: list[float], pool: int, ids: list[int] | None):
    blob = sqlite_vec.serialize_float32(v)
    if ids is None:
        stmt = sql(
            "select chunk_id from chunk_vec where embedding match :v and k = :pool "
            "and club = :club order by distance"
        ).bindparams(v=blob, pool=pool, club=club)
    else:  # a small candidate set: exact distances, no k-NN index needed
        stmt = sql(
            "select chunk_id from chunk_vec c where 1"
            f"{_in(ids).replace('c.id', 'c.chunk_id')} "
            "order by vec_distance_cosine(embedding, :v) limit :pool"
        ).bindparams(v=blob, pool=pool)
    return [r[0] for r in session.exec(stmt).all()]


def candidate_ids(
    session: Session,
    club: str,
    since: datetime | None = None,
    must_match: re.Pattern[str] | None = None,
) -> list[int]:
    """Chunk ids of a club, optionally published since `since` and matching a folded-text
    pattern (e.g. a player's names)."""
    chunks = session.exec(select(Chunk).where(Chunk.club == club)).all()
    out = []
    for c in chunks:
        if since and (c.published_at is None or as_utc(c.published_at) < as_utc(since)):
            continue
        if must_match and not must_match.search(fold(c.text)):
            continue
        out.append(c.id)
    return out


def search(
    session: Session,
    club: str,
    question: str,
    embedder: Embedder,
    k: int = 6,
    pool: int = 30,
    ids: list[int] | None = None,
    reranker: Reranker | None = None,
    rerank_pool: int = 20,
) -> list[Hit]:
    """Top-k chunks for a question, at most one per article, optionally restricted to
    candidate chunk `ids`."""
    if (ids is not None and not ids) or not has_index(session):
        return []
    q = fts_query(question)
    bm25 = _bm25(session, club, q, pool, ids) if q else []
    vec = _vec(session, club, embedder.embed([QUERY_INSTRUCTION + question])[0], pool, ids)
    union = list(dict.fromkeys(bm25 + vec))
    if not union:
        return []
    chunks = {c.id: c for c in session.exec(select(Chunk).where(col(Chunk.id).in_(union)))}
    sources = {
        s.id: s
        for s in session.exec(
            select(Source).where(col(Source.id).in_({c.source_id for c in chunks.values()}))
        )
    }
    oldest = datetime.min.replace(tzinfo=None)
    by_date = sorted(
        union,
        key=lambda i: (
            as_utc(chunks[i].published_at).replace(tzinfo=None)
            if chunks[i].published_at
            else oldest
        ),
        reverse=True,
    )
    scores: dict[int, float] = dict.fromkeys(union, 0.0)
    for ranked, weight in ((bm25, 1.0), (vec, 1.0), (by_date, RECENCY_WEIGHT)):
        for rank, cid in enumerate(ranked, start=1):
            scores[cid] += weight / (RRF_K + rank)
    fused = sorted(union, key=lambda i: scores[i], reverse=True)
    rerank: dict[int, float] = {}
    if reranker is not None:
        pool_ids = fused[: max(k, rerank_pool)]
        passages = [
            embed_document(sources[chunks[i].source_id].title, chunks[i].text) for i in pool_ids
        ]
        rerank = dict(zip(pool_ids, reranker.score(question, passages), strict=True))
        # Below this the cross-encoder reads the passage as unrelated: no excerpt beats a
        # junk one (the agent then says the news has nothing and falls back on FPL's note).
        pool_ids = [i for i in pool_ids if rerank[i] >= MIN_RERANK]
        by_rerank = sorted(pool_ids, key=lambda i: rerank[i], reverse=True)
        in_pool = set(pool_ids)
        dates = [i for i in by_date if i in in_pool]
        scores = dict.fromkeys(pool_ids, 0.0)
        for ranked, weight in ((by_rerank, 1.0), (dates, RECENCY_WEIGHT)):
            for rank, cid in enumerate(ranked, start=1):
                scores[cid] += weight / (RRF_K + rank)
        fused = sorted(pool_ids, key=lambda i: scores[i], reverse=True)
    # One excerpt per article, its best-ranked chunk: a second chunk of the same article
    # took a slot from another source (retrieval eval 2026-12-06: recall 0.87 -> 0.94).
    top, seen = [], set()
    for i in fused:
        if chunks[i].source_id in seen:
            continue
        seen.add(chunks[i].source_id)
        top.append(i)
        if len(top) == k:
            break
    return [
        Hit(
            chunk=chunks[i],
            source=sources[chunks[i].source_id],
            score=scores[i],
            bm25_rank=bm25.index(i) + 1 if i in bm25 else None,
            vec_rank=vec.index(i) + 1 if i in vec else None,
            rerank_score=rerank.get(i),
        )
        for i in top
    ]
