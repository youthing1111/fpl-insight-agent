"""Paragraph chunking with char offsets, so every chunk is a verbatim slice of its source."""

import re
from dataclasses import dataclass

# ~300 tokens of English is ~1,200 characters; chunks are sized in characters to stay
# tokenizer-independent.
MAX_CHARS = 1200
OVERLAP_CHARS = 300  # a short last paragraph is repeated at the start of the next chunk

_PARAGRAPH = re.compile(r"[^\n]+")
_SENTENCE_END = re.compile(r"(?<=[.!?\u2019'\"])\s+(?=[A-Z\u2018'\"\u201c])")


@dataclass(frozen=True)
class Span:
    start: int
    end: int


def _pieces(text: str, max_chars: int) -> list[Span]:
    """Paragraph spans; a paragraph longer than `max_chars` is cut at sentence ends."""
    out = []
    for m in _PARAGRAPH.finditer(text):
        if not m.group().strip():
            continue
        start, end = m.start(), m.end()
        if end - start <= max_chars:
            out.append(Span(start, end))
            continue
        cut = start
        for s in _SENTENCE_END.finditer(text, start, end):
            if s.start() - cut > max_chars:
                out.append(Span(cut, s.start()))
                cut = s.end()
        while end - cut > 2 * max_chars:  # no sentence ends at all: hard cut
            out.append(Span(cut, cut + max_chars))
            cut += max_chars
        out.append(Span(cut, end))
    return out


def chunk_text(
    text: str, max_chars: int = MAX_CHARS, overlap_chars: int = OVERLAP_CHARS
) -> list[Span]:
    """Group paragraphs into chunks of up to ~`max_chars`. The last paragraph of a chunk is
    carried into the next one when it's short, so a statement split across paragraphs
    ("Asked about Caicedo..." / "'It's a knock'") stays retrievable together."""
    pieces = _pieces(text, max_chars)
    chunks: list[Span] = []
    group: list[Span] = []
    for p in pieces:
        if group and p.end - group[0].start > max_chars:
            chunks.append(Span(group[0].start, group[-1].end))
            last = group[-1]
            group = [last] if last.end - last.start <= overlap_chars and len(group) > 1 else []
        group.append(p)
    if group:
        chunks.append(Span(group[0].start, group[-1].end))
    return chunks


def sentences(text: str) -> list[Span]:
    """Sentence spans (paragraph breaks always end a sentence)."""
    out = []
    for m in _PARAGRAPH.finditer(text):
        start = m.start()
        for s in _SENTENCE_END.finditer(text, m.start(), m.end()):
            out.append(Span(start, s.start()))
            start = s.end()
        if text[start : m.end()].strip():
            out.append(Span(start, m.end()))
    return out
