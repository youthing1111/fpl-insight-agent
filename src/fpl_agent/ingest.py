"""Ingest a club's recent news into the `source` table (idempotent, incremental).

Discovery: the PL content API and the club's own site (`sources/club_sites.py`, ADR 0016),
merged by normalized URL. After storing, the club is indexed and PL-written articles that
retell a club article are dropped (`dedup.find_pl_rewrites`)."""

import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import trafilatura
from sqlmodel import Session, col, select

from fpl_agent.db.models import IngestRun, Source, SourceKind, Team, utcnow
from fpl_agent.dedup import find_pl_rewrites, mark_duplicates, normalize_url
from fpl_agent.filters import exclusion_reason, men_names, page_tags
from fpl_agent.http import PoliteClient
from fpl_agent.kb.store import delete_chunks, index_club
from fpl_agent.llm import Embedder
from fpl_agent.sources.club_pages import club_page_text
from fpl_agent.sources.club_sites import CLUB_SITE_TAG, discover_club_site
from fpl_agent.sources.photos import is_training_gallery, photo_lines
from fpl_agent.sources.pl_video import (
    discover_pressers,
    download_audio,
    format_transcript,
    transcribe,
)
from fpl_agent.sources.premierleague import FeedItem, discover

MIN_TEXT_CHARS = 200  # below this, extraction almost certainly grabbed nav/boilerplate


@dataclass
class IngestReport:
    discovered: int = 0
    new: int = 0
    skipped: int = 0
    duplicates: int = 0  # stored rows marked as copies of another (same content_hash)
    excluded: int = 0  # not men's first team (women's, youth, promo); nothing is kept
    club_site: int = 0  # of `discovered`, found on the club's own site (before merging)
    # PL articles dropped as retellings of a club article: (PL title, club title, similarity)
    rewrites: list[tuple[str, str, float]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)  # seconds per step
    pressers: int = 0  # press-conference videos transcribed (M4)


def extract_text(html: str, url: str = "") -> str | None:
    """Article text: a per-domain extractor where trafilatura reads the wrong part of the
    page (`sources.club_pages`), else trafilatura."""
    text = club_page_text(url, html) if url else None
    if text is None:
        result = trafilatura.extract(html, output_format="json", include_comments=False)
        text = json.loads(result).get("text", "") if result else ""
    text = text.strip()
    return text if len(text) >= MIN_TEXT_CHARS else None


def page_meta(html: str) -> tuple[str | None, datetime | None]:
    """(title, publish date) from the page's metadata, for items a sitemap found by URL
    only. A date-only value counts as the end of that day (same as sitemap dates)."""
    meta = trafilatura.extract_metadata(html)
    if meta is None:
        return None, None
    when = None
    if meta.date:
        try:
            when = datetime.fromisoformat(meta.date).replace(tzinfo=UTC)
            if len(meta.date) == 10:
                when = when.replace(hour=23, minute=59, second=59)
        except ValueError:
            when = None
    return meta.title or None, when


def content_hash(text: str) -> str:
    """Hash of the text with case, punctuation, quote styles and whitespace normalised away,
    so the same story syndicated under two URLs gets the same hash."""
    norm = unicodedata.normalize("NFKC", text).casefold()
    norm = " ".join(re.sub(r"[^\w\s]", " ", norm).split())
    return hashlib.sha256(norm.encode()).hexdigest()


def _cache_path(raw_dir: Path, club: str, url: str) -> Path:
    return raw_dir / club / f"{hashlib.sha1(url.encode()).hexdigest()}.html"


def _fetch_html(item: FeedItem, client: PoliteClient, raw_dir: Path, club: str) -> tuple:
    """Return (html, cache_path). PL-native items already carry their body HTML."""
    if item.body_html:
        return f"<html><body><article>{item.body_html}</article></body></html>", None
    path = _cache_path(raw_dir, club, item.url)
    if path.exists():
        html = path.read_text()
    else:
        html = client.get(item.url).text
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html)
    return html, path


def _drop(session: Session, source: Source | None, path: str | Path | None) -> None:
    """Keep nothing of an excluded page: no row, no cached HTML. The rules re-run on every
    ingest, so there is no exclusion record either."""
    if source is not None:
        if source.id is not None:
            delete_chunks(session, [source.id])
            # Copies pointing at it become unlinked; mark_duplicates re-links them.
            for dup in session.exec(select(Source).where(Source.duplicate_of_id == source.id)):
                dup.duplicate_of_id = None
        session.delete(source)
    if path:
        Path(path).unlink(missing_ok=True)
    session.commit()


def _merge(a: FeedItem, b: FeedItem) -> FeedItem:
    """One item for a page both discoverers found: the PL feed's id, title and date, the
    club feed's body and categories when the PL feed lacks them."""
    tags = [*a.tags, *(t for t in b.tags if t not in a.tags)]
    return replace(
        a,
        external_id=a.external_id or b.external_id,
        title=a.title or b.title,
        tags=tags,
        body_html=a.body_html or b.body_html,
    )


def _discover_all(
    client: PoliteClient, team: Team, since: datetime, report: IngestReport
) -> list[FeedItem]:
    items = list(discover(client, team, since))
    try:
        site = list(discover_club_site(client, team, since))
    except Exception as exc:  # the club site is a second source: the PL feed still counts
        report.failed.append((f"{team.short_name} club site", f"{type(exc).__name__}: {exc}"))
        site = []
    report.club_site = len(site)
    merged: dict[str, FeedItem] = {}
    for item in [*items, *site]:
        key = normalize_url(item.url)
        merged[key] = _merge(merged[key], item) if key in merged else item
    return list(merged.values())


def _split_tags(tags: list[str]) -> tuple[list[str], list[str]]:
    """(page tags without their prefix, feed tags): club RSS categories are page tags."""
    page = [t.removeprefix("page:") for t in tags if t.startswith("page:")]
    return page, [t for t in tags if not t.startswith("page:")]


def refilter_club(session: Session, team: Team, men=None) -> int:
    """Re-apply the current exclusion rules to the club's stored sources, so a rule change
    also cleans rows ingested earlier. Uses stored text and `page:` tags; no network.
    Returns the number of rows removed."""
    men = men or men_names(session, team)
    removed = 0
    for source in session.exec(select(Source).where(Source.club == team.short_name)).all():
        page, feed = _split_tags([t for t in source.tags.split(",") if t])
        reason = exclusion_reason(
            title=source.title or "",
            text=source.text or "",
            tags=page,
            club_name=team.name,
            men=men,
            feed_tags=feed,
        )
        if reason:
            _drop(session, source, source.raw_path)
            removed += 1
    return removed


PHOTO_BLOCK = re.compile(r"(?:\n\n)?(?:^Photo: .*(?:\n|$))+\Z", re.M)  # appended by M6


def with_photo_captions(text: str | None, page_html: str) -> str | None:
    """M6: the gallery's photo captions (`sources.photos`) appended as "Photo: ..." lines,
    skipping any the article text already holds (Man City's figcaptions are in it)."""
    lines = [
        line
        for line in photo_lines(page_html).splitlines()
        if line.removeprefix("Photo: ") not in (text or "")
    ]
    if not lines:
        return text
    return "\n\n".join(filter(None, [text, "\n".join(lines)]))


def enrich_galleries(session: Session, team: Team) -> int:
    """Stored training galleries get their captions from the cached HTML (no refetch),
    recomputed each ingest; a changed text changes `content_hash`, so the next index
    re-embeds it."""
    done = 0
    for source in session.exec(select(Source).where(Source.club == team.short_name)).all():
        if not source.raw_path or not is_training_gallery(source.title or "", source.url):
            continue
        try:
            page = Path(source.raw_path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        # Recomputed every time (caption rules change); unchanged text isn't rewritten.
        base = PHOTO_BLOCK.sub("", source.text or "").rstrip() or None
        text = with_photo_captions(base, page)
        if source.kind is SourceKind.TRAINING_GALLERY and text == source.text:
            continue
        source.kind = SourceKind.TRAINING_GALLERY
        if text:
            source.text, source.content_hash = text, content_hash(text)
            source.error = None
        session.add(source)
        done += 1
    session.commit()
    return done


def ingest_club(
    session: Session,
    client: PoliteClient,
    team: Team,
    since: datetime,
    raw_dir: Path,
    embedder: Embedder | None = None,
    rewrite_similarity: float = 0.82,
    rewrite_window: timedelta = timedelta(hours=48),
    trigger: str = "cli",
    pressers: "PresserConfig | None" = None,
) -> IngestReport:
    """`embedder` given: index the club afterwards, drop PL retellings of club articles
    (similarity >= `rewrite_similarity`, published within `rewrite_window`) and record the
    run (`IngestRun`). Without it, call `finish_club` and `record_run` yourself."""
    started = utcnow()
    clock = time.monotonic()
    report = IngestReport()
    men = men_names(session, team)
    report.excluded += refilter_club(session, team, men)
    enrich_galleries(session, team)
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    stored = {normalize_url(s.url): s for s in session.exec(select(Source)).all()}
    items = _discover_all(client, team, since, report)
    report.timings["discover"] = time.monotonic() - clock
    clock = time.monotonic()
    for item in items:
        report.discovered += 1
        existing = stored.get(normalize_url(item.url))
        if existing and not existing.error:
            report.skipped += 1
            continue
        item_page, item_feed = _split_tags(item.tags)
        # Cheap pass on feed data (title, PL tags, club categories) so obvious exclusions
        # are never fetched. Anything needing page tags or body text is fetched, then
        # checked again below.
        if exclusion_reason(
            title=item.title,
            text="",
            tags=item_page,
            club_name=team.name,
            men=men,
            feed_tags=item_feed,
        ):
            _drop(session, existing, existing.raw_path if existing else None)
            report.excluded += 1
            continue

        source = existing or Source(club=team.short_name, kind=item.kind, url=item.url)
        source.external_id = item.external_id or None
        source.title = item.title
        source.published_at = item.published_at
        source.fetched_at = utcnow()
        tags = list(item.tags)
        try:
            html, path = _fetch_html(item, client, raw_dir, team.short_name)
            if f"{CLUB_SITE_TAG}:sitemap" in item.tags:  # found by URL: title, date from page
                title, when = page_meta(html)
                source.title = source.title or title
                if when and when.date() != item.published_at.date():
                    source.published_at = when  # the sitemap's lastmod was an update
                if source.published_at < since:  # an old article updated recently: skip
                    report.skipped += 1  # (its cached HTML stays, so no refetch next time)
                    continue
            text = extract_text(html, item.url)
            page = page_tags(html)
            reason = exclusion_reason(
                title=source.title or "",
                text=text or "",
                tags=[*item_page, *page],
                club_name=team.name,
                men=men,
                feed_tags=item_feed,
            )
            if reason:
                _drop(session, existing, path)
                report.excluded += 1
                continue
            tags += [f"page:{t}" for t in page]
            if is_training_gallery(source.title or "", item.url):
                source.kind = SourceKind.TRAINING_GALLERY
                text = with_photo_captions(text, html)
            source.text, source.raw_path = text, str(path) if path else None
            source.content_hash = content_hash(text) if text else None
            # Galleries are mostly images (handled in the image step); little text is expected.
            needs_text = source.kind is not SourceKind.TRAINING_GALLERY
            source.error = "no article text extracted" if needs_text and not text else None
        except Exception as exc:  # one bad page must not abort the run
            source.error = f"{type(exc).__name__}: {exc}"
        source.tags = ",".join(tags)
        if source.error:
            report.failed.append((item.url, source.error))
        else:
            report.new += 1
        session.add(source)
        session.commit()
        stored[normalize_url(source.url)] = source
    report.duplicates = mark_duplicates(session, team.short_name)
    report.timings["fetch"] = time.monotonic() - clock
    if embedder is not None:
        finish_club(session, team, embedder, report, rewrite_similarity, rewrite_window, pressers)
        record_run(session, team, since, started, report, trigger)
    return report


@dataclass(frozen=True)
class PresserConfig:
    """M4: transcribe PL-hosted press conferences. `whisper_model` "" turns it off."""

    client: PoliteClient
    since: datetime
    audio_dir: Path
    user_agent: str
    whisper_model: str = "mlx-community/whisper-large-v3-turbo"
    max_videos: int = 2  # per club per ingest, newest first (~1-3 min each)


def ingest_pressers(session: Session, team: Team, cfg: PresserConfig, report: IngestReport):
    """New PL-hosted pressers of the club → audio → transcript, stored as PRESSER_VIDEO
    sources (text = timestamped transcript). The audio is deleted afterwards (owner
    decision, 2026-12-05). Runs in the serial phase: one Whisper job at a time."""
    if not cfg.whisper_model:
        return
    clock = time.monotonic()
    men = men_names(session, team)
    try:
        videos = list(discover_pressers(cfg.client, team, cfg.since))
    except Exception as exc:  # the article ingest still counts
        report.failed.append((f"{team.short_name} PL videos", f"{type(exc).__name__}: {exc}"))
        return
    done = 0
    for video in videos:
        if done >= cfg.max_videos:
            break
        known = session.exec(select(Source).where(Source.url == video.url)).first()
        if known and not known.error:
            continue
        if exclusion_reason(
            title=video.title,
            text=video.description,
            tags=[],
            club_name=team.name,
            men=men,
            feed_tags=video.tags,
        ):
            report.excluded += 1
            continue
        source = known or Source(club=team.short_name, kind=SourceKind.PRESSER_VIDEO, url=video.url)
        source.external_id, source.title = video.external_id, video.title
        source.published_at, source.fetched_at = video.published_at, utcnow()
        source.tags = ",".join(["pl-video", *video.tags])
        audio = cfg.audio_dir / f"{video.external_id.replace(':', '-')}.wav"
        try:
            download_audio(cfg.client, video.stream_url, audio, cfg.user_agent)
            text = format_transcript(transcribe(audio, cfg.whisper_model))
            source.text, source.content_hash = text, content_hash(text) if text else None
            source.error = None if text else "empty transcript"
        except Exception as exc:  # one bad video must not abort the run
            source.error = f"{type(exc).__name__}: {exc}"
        finally:
            audio.unlink(missing_ok=True)  # never kept
        if source.error:
            report.failed.append((video.url, source.error))
        else:
            report.new += 1
            report.pressers += 1
        session.add(source)
        session.commit()
        done += 1
    report.timings["pressers"] = time.monotonic() - clock


def finish_club(
    session: Session,
    team: Team,
    embedder: Embedder,
    report: IngestReport,
    rewrite_similarity: float = 0.82,
    rewrite_window: timedelta = timedelta(hours=48),
    pressers: PresserConfig | None = None,
) -> None:
    """Transcribe new pressers (M4), index the club, then drop PL retellings of its club
    articles. Separate from the fetch so `fpl ingest --all` runs it one club at a time
    (Whisper, Ollama, sqlite-vec writes)."""
    if pressers is not None:
        ingest_pressers(session, team, pressers, report)
    clock = time.monotonic()
    index_club(session, team.short_name, embedder)
    for pl, club, score in find_pl_rewrites(
        session, team.short_name, rewrite_similarity, rewrite_window
    ):
        report.rewrites.append((pl.title or pl.url, club.title or club.url, score))
        _drop(session, pl, pl.raw_path)
    report.timings["index"] = time.monotonic() - clock


def record_run(
    session: Session,
    team: Team,
    since: datetime,
    started: datetime,
    report: IngestReport,
    trigger: str = "cli",
) -> IngestRun:
    run = IngestRun(
        club=team.short_name,
        since=since,
        started_at=started,
        new=report.new,
        failed=len(report.failed),
        trigger=trigger,
    )
    session.add(run)
    session.commit()
    return run


def last_run(session: Session, club: str) -> IngestRun | None:
    return session.exec(
        select(IngestRun)
        .where(IngestRun.club == club)
        .order_by(col(IngestRun.finished_at).desc())
        .limit(1)
    ).first()


def ingest_clubs(
    engine,
    client: PoliteClient,
    windows: list[tuple[Team, datetime]],
    raw_dir: Path,
    embedder: Embedder,
    workers: int = 4,
    rewrite_similarity: float = 0.82,
    rewrite_window: timedelta = timedelta(hours=48),
    on_done: Callable[[Team, IngestReport], None] = lambda _t, _r: None,
    pressers: Callable[[Team, datetime], PresserConfig | None] = lambda _t, _s: None,
) -> list[tuple[Team, IngestReport]]:
    """Several clubs: discovery and fetching in `workers` threads (each club's own site is
    its own host; the shared client keeps one rate limit per host across threads), then
    indexing one club at a time. Each thread has its own session on `engine`."""

    def fetch(team: Team, since: datetime) -> tuple[Team, IngestReport, datetime]:
        started = utcnow()
        with Session(engine, expire_on_commit=False) as session:
            try:
                report = ingest_club(session, client, team, since, raw_dir)
            except Exception as exc:  # one club must not abort the others
                report = IngestReport(failed=[(team.short_name, f"{type(exc).__name__}: {exc}")])
        return team, report, started

    out = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(fetch, team, since) for team, since in windows]
        since_of = {team.short_name: since for team, since in windows}
        with Session(engine, expire_on_commit=False) as session:
            for future in as_completed(futures):  # index each club as its fetch finishes
                team, report, started = future.result()
                if not (report.failed and report.discovered == 0 and not report.timings):
                    since = since_of[team.short_name]
                    finish_club(
                        session,
                        team,
                        embedder,
                        report,
                        rewrite_similarity,
                        rewrite_window,
                        pressers(team, since),
                    )
                    record_run(session, team, since, started, report)
                on_done(team, report)
                out.append((team, report))
    return out
