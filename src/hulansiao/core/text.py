"""Text normalisation and sentence segmentation for mixed Chinese / English documents."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_WS = re.compile(r"[ \t 　]+")
# The bullet lookahead stays on its own line ([^\S\n]): scanning on through a run of blank
# lines from every newline in it would take time quadratic in the length of the run.
_SENTENCE_END = re.compile(
    r"(?<=[。！？!?；;])\s*|(?<=[.])\s+(?=[A-Z0-9\"'“(\[])|\n{2,}|\n(?=[^\S\n]*[-*•●▪◦・])"
)


@dataclass(frozen=True)
class Sentence:
    text: str
    start: int
    end: int


def clean_whitespace(text: str) -> str:
    """Collapse runs of horizontal whitespace; keep line breaks."""
    lines = [_WS.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(lines).strip()


def fold(text: str) -> str:
    """Comparison key: NFKC, case-folded, whitespace removed. Not offset-preserving."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def split_sentences(text: str) -> list[Sentence]:
    """Split on CJK and Latin sentence ends, blank lines and bullet starts, keeping offsets."""
    out: list[Sentence] = []
    pos = 0
    for match in _SENTENCE_END.finditer(text):
        cut = match.start()
        _append(out, text, pos, cut)
        pos = match.end()
    _append(out, text, pos, len(text))
    return out


def _append(out: list[Sentence], text: str, start: int, end: int) -> None:
    chunk = text[start:end]
    stripped = chunk.strip()
    if not stripped:
        return
    lead = len(chunk) - len(chunk.lstrip())
    s = start + lead
    out.append(Sentence(stripped, s, s + len(stripped)))


def find_all(text: str, needle: str) -> list[int]:
    """All start offsets of needle in text (non-overlapping)."""
    if not needle:
        return []
    hits: list[int] = []
    pos = text.find(needle)
    while pos != -1:
        hits.append(pos)
        pos = text.find(needle, pos + len(needle))
    return hits


def counted(n: int, noun: str) -> str:
    """The count followed by the noun in the matching number: counted(1, "file") is "1 file"."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def agree(n: int, singular: str, plural: str) -> str:
    """The form that agrees with a count of n: agree(1, "was", "were") is "was"."""
    return singular if n == 1 else plural


def truncate(text: str, limit: int = 240) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
