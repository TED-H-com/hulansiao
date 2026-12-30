"""Text normalisation and sentence segmentation for mixed Chinese / English documents."""

from __future__ import annotations

import codecs
import re
import unicodedata
from dataclasses import dataclass
from typing import Final

#: Python text codecs no web page is written in: idna refuses to replace bad bytes, undefined
#: decodes nothing, punycode takes time that grows with the square of the input's length, and
#: UTF-7 and Python's string escapes rewrite what a page says and can give lone surrogates.
NOT_PAGE_CODECS: Final = frozenset(
    {"idna", "undefined", "punycode", "utf-7", "unicode-escape", "raw-unicode-escape"}
)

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


def counted(n: int, noun: str) -> str:
    """The count followed by the noun in the matching number: counted(1, "file") is "1 file"."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def agree(n: int, singular: str, plural: str) -> str:
    """The form that agrees with a count of n: agree(1, "was", "were") is "was"."""
    return singular if n == 1 else plural


def truncate(text: str, limit: int = 240) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def page_codec(charset: str | None) -> str | None:
    """The Python codec for a charset a page or a server declares; None when it declares none,
    one Python does not know, a codec for bytes (base64, zlib, ...), rot13, or one of
    NOT_PAGE_CODECS. Callers then read the page as UTF-8 or refuse it."""
    name = (charset or "").strip().strip("\"'").strip()
    if not name:
        return None
    try:
        codec = codecs.lookup(name).name
        if codec in NOT_PAGE_CODECS:
            return None
        # LookupError for a codec that does not turn bytes into text (empty input skips the
        # check, so one byte is decoded).
        b"a".decode(codec, errors="replace")
    except (LookupError, UnicodeError):
        return None
    return codec
