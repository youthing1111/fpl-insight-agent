"""M4: PL-hosted presser discovery, audio playlist, transcript format (synthetic data)."""

from datetime import UTC, datetime

from fpl_agent.sources.pl_video import audio_playlist, format_transcript, parse_video


def _raw(**over):
    raw = {
        "id": 42,
        "title": "Manager on team news",
        "titleUrlSegment": "manager-on-team-news",
        "description": "The boss gives an injury update.",
        "date": "2026-12-03T14:59:00Z",
        "duration": 900,
        "tags": [{"label": "video-source:turnstile"}, {"label": "VOD"}],
        "additionalInfo": {"mediaKindStreamingUrl": "https://media.test/v42/index.m3u8"},
    }
    return raw | over


def test_only_long_club_pressers_are_kept():
    v = parse_video(_raw())
    assert v.url == "https://www.premierleague.com/en/video/42/manager-on-team-news"
    assert v.external_id == "video:42" and v.published_at == datetime(
        2026, 12, 3, 14, 59, tzinfo=UTC
    )
    assert parse_video(_raw(tags=[{"label": "VOD"}])) is None  # PL's own highlights
    assert parse_video(_raw(duration=60)) is None  # a trailer
    assert parse_video(_raw(title="PL Stories: Hull City")) is None  # a documentary
    assert parse_video(_raw(additionalInfo={})) is None  # nothing to stream


class _Client:
    def __init__(self, text):
        self.text = text

    def get(self, url):
        return self


def test_the_audio_only_rendition_is_picked_from_the_master_playlist():
    master = (
        "#EXTM3U\n"
        '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="UND",DEFAULT=YES,URI="audio300_1.m3u8"\n'
        "#EXT-X-STREAM-INF:BANDWIDTH=3049761\nvideo_2600000.m3u8\n"
    )
    url = audio_playlist(_Client(master), "https://media.test/v42/index.m3u8")
    assert url == "https://media.test/v42/audio300_1.m3u8"


def test_transcript_paragraphs_start_with_their_time():
    segs = [
        {"start": 19.0, "end": 23.0, "text": "Can we start with team news?"},
        {"start": 23.0, "end": 70.0, "text": "No updates as we were."},
        {"start": 70.0, "end": 75.0, "text": "He could be back for the weekend."},
    ]
    assert format_transcript(segs) == (
        "[00:19] Can we start with team news? No updates as we were.\n\n"
        "[01:10] He could be back for the weekend."
    )
