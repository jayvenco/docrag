"""Split extracted segments into overlapping chunks (~500-800 tokens).

Token counts are estimated (about 4 characters per token for English text), which
is accurate enough for chunk sizing and keeps the image free of tokenizer models.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.extract import Segment

CHARS_PER_TOKEN = 4
_SENT = re.compile(r"(?<=[.!?。])\s+|\n{2,}|\n(?=[-*•#\d])")


@dataclass
class ChunkData:
    text: str
    page: int | None
    char_start: int
    char_end: int
    location: str
    tokens: int


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // CHARS_PER_TOKEN)


def _units(text: str, max_chars: int) -> list[tuple[int, int]]:
    """Sentence/paragraph spans; hard-split anything longer than max_chars."""
    spans: list[tuple[int, int]] = []
    pos = 0
    for m in _SENT.finditer(text):
        if m.start() > pos:
            spans.append((pos, m.start()))
        pos = m.end()
    if pos < len(text):
        spans.append((pos, len(text)))
    out: list[tuple[int, int]] = []
    for a, b in spans:
        while b - a > max_chars:
            cut = text.rfind(" ", a + max_chars // 2, a + max_chars)
            cut = cut if cut > a else a + max_chars
            out.append((a, cut))
            a = cut
            while a < b and text[a] == " ":
                a += 1
        if b > a:
            out.append((a, b))
    return out


def chunk_segments(segments: list[Segment], chunk_tokens: int = 600, overlap_tokens: int = 80) -> list[ChunkData]:
    max_chars = chunk_tokens * CHARS_PER_TOKEN
    overlap_chars = min(overlap_tokens * CHARS_PER_TOKEN, max_chars // 2)
    chunks: list[ChunkData] = []
    for seg in segments:
        text = seg.text
        if seg.atomic and len(text) <= max_chars * 1.5:
            chunks.append(ChunkData(text, seg.page, 0, len(text), seg.location, estimate_tokens(text)))
            continue
        units = _units(text, max_chars)
        i = 0
        while i < len(units):
            start = units[i][0]
            j = i
            while j + 1 < len(units) and units[j + 1][1] - start <= max_chars:
                j += 1
            end = units[j][1]
            body = text[start:end].strip()
            if body:
                chunks.append(ChunkData(body, seg.page, start, end, seg.location, estimate_tokens(body)))
            if j + 1 >= len(units):
                break
            # step back to create overlap, but always make progress
            k = j + 1
            while k - 1 > i and end - units[k - 1][0] <= overlap_chars:
                k -= 1
            i = k
    return chunks
