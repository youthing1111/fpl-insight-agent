from sqlmodel import Session

from fpl_agent.db.models import Source, SourceKind, Team, utcnow
from fpl_agent.dedup import mark_duplicates


def _source(session: Session, url: str, content_hash: str) -> Source:
    s = Source(
        club="CHE",
        kind=SourceKind.NEWS,
        url=url,
        title="Team news",
        text="Synthetic text.",
        published_at=utcnow(),
        content_hash=content_hash,
    )
    session.add(s)
    session.commit()
    return s


def test_dedup_prefers_canonical_url_then_earliest(session):
    session.add(Team(id=6, code=8, short_name="CHE", name="Chelsea"))
    session.commit()
    redirect = _source(session, "https://link.club.test/abc", "h1")
    canonical = _source(session, "https://www.club.test/news/a", "h1")
    other = _source(session, "https://www.club.test/news/b", "h2")
    assert mark_duplicates(session, "CHE") == 1
    assert redirect.duplicate_of_id == canonical.id
    assert canonical.duplicate_of_id is None and other.duplicate_of_id is None
