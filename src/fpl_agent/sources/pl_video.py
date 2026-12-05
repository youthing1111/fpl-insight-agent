"""Press-conference videos (M4): PL-hosted club pressers → audio → local transcript.

The PL content API's video feed carries club-supplied press conferences and interviews,
tagged `video-source:turnstile` (seen 2026-12-05: 21 of the 300 newest videos; not every
club every week). Each has a public HLS stream (`additionalInfo.mediaKindStreamingUrl`)
whose master playlist names a separate audio-only rendition, so only audio is fetched.

Owner decision (2026-12-05): PL streams only; the audio is downloaded for local
transcription and deleted after it; only the transcript (quotes + link) is kept.

ffmpeg fetches the audio segments itself (hundreds of 2 s segments: through PoliteClient's
1 s per-host limit that would take minutes longer). The robots.txt check and the master
playlist still go through PoliteClient; ffmpeg sends the same User-Agent.
"""

import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin

from fpl_agent.db.models import Team
from fpl_agent.http import PoliteClient

VIDEO_API = "https://api.premierleague.com/content/premierleague/video/EN/"
PL_VIDEO_PAGE = "https://www.premierleague.com/en/video/{id}/{slug}"
PRESSER_TAG = "video-source:turnstile"
MIN_SECONDS = 180  # shorter turnstile clips are trailers, not pressers
# Long-form features share the tag but aren't team news.
SKIP_TITLES = re.compile(r"^(PL Stories|The Big Interview)\b", re.I)
PARAGRAPH_SECONDS = 45  # a "[mm:ss]" timestamp starts a paragraph about this often


@dataclass(frozen=True)
class PresserVideo:
    external_id: str
    url: str  # the PL video page: what a citation links to
    title: str
    description: str
    published_at: datetime
    duration: int  # seconds
    stream_url: str  # HLS master playlist
    tags: list[str] = field(default_factory=list)


def parse_video(raw: dict) -> PresserVideo | None:
    tags = [t["label"] for t in raw.get("tags", [])]
    stream = (raw.get("additionalInfo") or {}).get("mediaKindStreamingUrl")
    title = raw.get("title") or ""
    if (
        PRESSER_TAG not in tags
        or not stream
        or (raw.get("duration") or 0) < MIN_SECONDS
        or SKIP_TITLES.search(title)
    ):
        return None
    return PresserVideo(
        external_id=f"video:{raw['id']}",
        url=PL_VIDEO_PAGE.format(id=raw["id"], slug=raw.get("titleUrlSegment") or ""),
        title=title,
        description=raw.get("description") or "",
        published_at=datetime.fromisoformat(raw["date"].replace("Z", "+00:00")),
        duration=int(raw.get("duration") or 0),
        stream_url=stream,
        tags=tags,
    )


def discover_pressers(
    client: PoliteClient, team: Team, since: datetime, max_pages: int = 3
) -> Iterator[PresserVideo]:
    """The club's PL-hosted pressers published after `since`, newest first."""
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    for page in range(max_pages):
        params = {"pageSize": 30, "page": page, "references": f"SDP_FOOTBALL_TEAM:{team.code}"}
        content = client.get(VIDEO_API, params=params).json().get("content", [])
        if not content:
            return
        dates = []
        for raw in content:
            when = datetime.fromisoformat(raw["date"].replace("Z", "+00:00"))
            dates.append(when)
            video = parse_video(raw)
            if video and when >= since:
                yield video
        if max(dates) < since:  # a whole page older than the window
            return


def audio_playlist(client: PoliteClient, master_url: str) -> str:
    """The audio-only rendition named in the HLS master playlist (EXT-X-MEDIA TYPE=AUDIO)."""
    master = client.get(master_url).text
    m = re.search(r'#EXT-X-MEDIA:[^\n]*TYPE=AUDIO[^\n]*URI="([^"]+)"', master)
    if not m:
        raise ValueError("no audio-only rendition in the master playlist")
    return urljoin(master_url, m.group(1))


def download_audio(client: PoliteClient, master_url: str, out: Path, user_agent: str) -> Path:
    """16 kHz mono WAV of the audio rendition (Whisper's input format)."""
    playlist = audio_playlist(client, master_url)
    if not client.allowed(playlist):
        raise PermissionError(f"robots.txt disallows {playlist}")
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-loglevel", "error", "-user_agent", user_agent,
        "-i", playlist, "-vn", "-ac", "1", "-ar", "16000", "-y", str(out),
    ]  # fmt: skip
    subprocess.run(cmd, check=True, capture_output=True, timeout=900)
    return out


def transcribe(path: Path, model: str) -> list[dict]:
    """Whisper segments [{start, end, text}] (mlx-whisper on Apple Silicon, local)."""
    import mlx_whisper  # heavy (MLX): only when a presser is transcribed

    result = mlx_whisper.transcribe(str(path), path_or_hf_repo=model, language="en")
    return [
        {"start": s["start"], "end": s["end"], "text": s["text"].strip()}
        for s in result["segments"]
        if s["text"].strip() not in ("", ".")
    ]


def _stamp(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"[{m:02d}:{s:02d}]"


def format_transcript(segments: list[dict]) -> str:
    """Paragraphs of about PARAGRAPH_SECONDS, each starting with its "[mm:ss]" time, so an
    excerpt says where in the video a sentence is. A quote spanning two paragraphs won't
    verify (the timestamp sits between them): rare, and it then just loses its marks."""
    paragraphs: list[str] = []
    current: list[str] = []
    start = None
    for seg in segments:
        if start is None:
            start = seg["start"]
        current.append(seg["text"])
        if seg["end"] - start >= PARAGRAPH_SECONDS:
            paragraphs.append(f"{_stamp(start)} {' '.join(current)}")
            current, start = [], None
    if current:
        paragraphs.append(f"{_stamp(start or 0)} {' '.join(current)}")
    return "\n\n".join(paragraphs)
