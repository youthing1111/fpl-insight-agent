"""Duplicate sources, three ways:

- Same page, two URL spellings (PL feed link vs club sitemap, `www.` or not, trailing
  slash): `normalize_url` makes them one key, so ingest stores one row.
- Same text under two URLs (a `link.chelseafc.com` redirect and the canonical article):
  same `content_hash`. One row per hash stays canonical; the others point at it via
  `duplicate_of_id` and aren't indexed.
- A PL-written article retelling a club article (ADR 0016): `find_pl_rewrites`, by the
  similarity of their chunk embeddings. Only club vs PL pairs are compared: two club
  articles (a pre- and a post-match press conference) score as high as a real duplicate.
"""

from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import numpy as np
from sqlalchemy import text as sql
from sqlmodel import Session, col, select

from fpl_agent.db.models import Chunk, Source

PL_HOST = "premierleague.com"


def normalize_url(url: str) -> str:
    """One key per page: https, no `www.`, no query or fragment, no trailing slash."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").removeprefix("www.")
    return f"https://{host}{parts.path.rstrip('/')}"


def is_pl_article(source: Source) -> bool:
    return (urlsplit(source.url).hostname or "").endswith(PL_HOST)


def _rank(source: Source) -> tuple:
    """Lower is better: a non-redirect host, the club's page over a PL copy (ADR 0016), then
    the earliest published, then the oldest row. Earliest-first keeps the choice stable as
    later copies arrive."""
    host = urlsplit(source.url).hostname or ""
    redirect = host.startswith("link.")
    published = source.published_at or datetime.max
    if published.tzinfo is not None:
        published = published.astimezone(UTC).replace(tzinfo=None)
    return (redirect, is_pl_article(source), published, source.id)


def mark_duplicates(session: Session, club: str) -> int:
    """Recompute duplicate links for a club. Returns the number of rows marked duplicate."""
    rows = session.exec(
        select(Source).where(Source.club == club, col(Source.content_hash).is_not(None))
    ).all()
    groups: dict[str, list[Source]] = {}
    for s in rows:
        groups.setdefault(s.content_hash, []).append(s)
    marked = 0
    for group in groups.values():
        canonical, *dupes = sorted(group, key=_rank)
        canonical.duplicate_of_id = None
        for d in dupes:
            d.duplicate_of_id = canonical.id
            marked += 1
    session.commit()
    return marked


def source_vectors(session: Session, club: str) -> dict[int, np.ndarray]:
    """Unit vector per indexed source: the mean of its chunk embeddings (`chunk_vec`)."""
    rows = session.exec(
        sql(
            "select c.source_id, v.embedding from chunk c join chunk_vec v on v.chunk_id = c.id "
            "where c.club = :club"
        ).bindparams(club=club)
    ).all()
    sums: dict[int, list[np.ndarray]] = {}
    for source_id, blob in rows:
        sums.setdefault(source_id, []).append(np.frombuffer(blob, dtype=np.float32))
    out = {}
    for sid, vecs in sums.items():
        v = np.mean(vecs, axis=0)
        n = float(np.linalg.norm(v))
        if n:
            out[sid] = v / n
    return out


def pl_rewrites(
    sources: list[Source],
    vectors: dict[int, np.ndarray],
    threshold: float,
    window: timedelta,
) -> list[tuple[Source, Source, float]]:
    """(PL article, club article, similarity) for every PL article that retells a club
    article published within `window` of it. The club's copy always wins."""
    pl = [s for s in sources if is_pl_article(s) and s.id in vectors]
    club = [s for s in sources if not is_pl_article(s) and s.id in vectors]
    found = []
    for p in pl:
        best = None
        for c in club:
            if p.published_at and c.published_at and abs(_naive(p) - _naive(c)) > window:
                continue
            score = float(vectors[p.id] @ vectors[c.id])
            if score >= threshold and (best is None or score > best[2]):
                best = (p, c, score)
        if best:
            found.append(best)
    return found


def _naive(s: Source) -> datetime:
    d = s.published_at
    return d.astimezone(UTC).replace(tzinfo=None) if d.tzinfo else d


def find_pl_rewrites(
    session: Session, club: str, threshold: float, window: timedelta
) -> list[tuple[Source, Source, float]]:
    """`pl_rewrites` over the club's indexed canonical sources (run after `index_club`)."""
    sources = session.exec(
        select(Source).where(
            Source.club == club,
            col(Source.duplicate_of_id).is_(None),
            col(Source.id).in_(select(Chunk.source_id).where(Chunk.club == club)),
        )
    ).all()
    return pl_rewrites(list(sources), source_vectors(session, club), threshold, window)
