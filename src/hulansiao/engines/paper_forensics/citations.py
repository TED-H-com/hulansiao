"""In-text citation markers and the claims they are attached to.

Numeric markers ([3], [1, 4], [2-5]) map to reference labels; author-year markers
("(Vaswani et al., 2017)", "Vaswani et al. (2017)") map to the reference whose first author
and year match. The claim a marker supports is the part of its sentence between the previous
marker and this one, or the whole sentence when that part is too short to stand alone.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from hulansiao.core.text import Sentence
from hulansiao.engines.paper_forensics.references import ReferenceList, Style

MIN_CLAIM_WORDS: Final = 4
MAX_RANGE: Final = 50

_NUMERIC = re.compile(r"\[(\d{1,4}(?:\s*[-–,;]\s*\d{1,4})*)\]")
_PAIR = re.compile(r"\d{1,4}\s*[,;]\s*\d{1,4}")
_INTERVAL = re.compile(
    r"(?:\b(?:CI|CrI|confidence interval|credible interval|prediction interval|range)"
    r"|信賴區間|置信区间|可信區間|範圍|范围)\s*(?:[:=：]|of|is|為|为)?\s*$",
    re.IGNORECASE,
)
_PARTICLES = r"(?:van|von|de|der|den|da|di|del|della|le|la|du)"
#: A surname, with lower-case particles in front ("van der Berg") or inside ("Smith van Dijk").
_NAME = rf"(?:{_PARTICLES}\s+)*[A-Z][\w'’\-]+(?:\s+{_PARTICLES}\s+[A-Z][\w'’\-]+)?"
_AUTHORS = rf"(?P<name>{_NAME})(?:\s+et\s+al\.?|\s+(?:and|&)\s+{_NAME})?"
_PARENTHETICAL = re.compile(r"\(([^()]{4,400})\)")
_ITEM = re.compile(
    rf"^\s*(?:(?:see|e\.g\.|cf\.|i\.e\.)(?:,)?\s+)?{_AUTHORS},?\s+"
    r"(?P<year>(?:19|20)\d{2})(?P<suffix>[a-z])?\b"
)
_NARRATIVE = re.compile(
    rf"{_AUTHORS}\s+\((?P<year>(?:19|20)\d{{2}})(?P<suffix>[a-z])?[^()]{{0,40}}\)"
)
_LEADING_JOINER = re.compile(r"^(?:[,;:]\s*|(?:and|but|while|whereas|as)\s+)+", re.IGNORECASE)


@dataclass(frozen=True)
class Marker:
    start: int
    end: int
    text: str
    references: tuple[int, ...]


@dataclass(frozen=True)
class Citation:
    """One reference cited by one sentence."""

    reference: int
    marker: str
    sentence: Sentence
    claim: str
    #: Number of references cited together at this marker group.
    cites: int


@dataclass(frozen=True)
class Dangling:
    """A numeric marker naming a label the reference list does not have."""

    label: int
    marker: str
    sentence: Sentence


def numeric_labels(inner: str) -> list[int] | None:
    """'1, 3-5' -> [1, 3, 4, 5]; None for ranges that run backwards or are implausibly wide."""
    labels: list[int] = []
    for part in re.split(r"\s*[,;]\s*", inner.strip()):
        bounds = re.split(r"\s*[-–]\s*", part)
        if len(bounds) == 1:
            labels.append(int(bounds[0]))
            continue
        low, high = int(bounds[0]), int(bounds[-1])
        if high < low or high - low > MAX_RANGE:
            return None
        labels.extend(range(low, high + 1))
    return labels


def _fold(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    return "".join(ch for ch in decomposed if ch.isalpha()).casefold()


class CitationIndex:
    """Finds markers in sentences and resolves them against one reference list."""

    def __init__(self, references: ReferenceList) -> None:
        self._list = references
        self._by_label: dict[int, int] = {}
        self.ambiguous: set[int] = set()
        for ref in references.references:
            if ref.label is not None:
                label = int(ref.label)
                if label in self._by_label:
                    self.ambiguous.add(label)
                self._by_label[label] = ref.index
        self._numeric = references.style in (Style.BRACKET, Style.NUMBERED)
        self._by_author: dict[tuple[str, int], list[int]] = {}
        for ref in references.references:
            if ref.authors and ref.year is not None:
                key = (_fold(ref.authors[0].split()[-1]), ref.year)
                self._by_author.setdefault(key, []).append(ref.index)

    def markers(self, text: str, offset: int = 0) -> tuple[list[Marker], list[tuple[int, str]]]:
        """Markers in `text` (offsets shifted by `offset`) and labels that resolve to nothing."""
        found: list[Marker] = []
        dangling: list[tuple[int, str]] = []
        if self._numeric:
            for match in _NUMERIC.finditer(text):
                if _PAIR.fullmatch(match[1]) and (
                    _INTERVAL.search(text[max(0, match.start() - 64) : match.start()])
                    or text[match.end() : match.end() + 4].lstrip().startswith(("%", "％"))
                ):
                    continue
                labels = numeric_labels(match.group(1))
                if labels is None or 0 in labels:
                    continue
                known = [
                    self._by_label[n]
                    for n in labels
                    if n in self._by_label and n not in self.ambiguous
                ]
                dangling.extend((n, match.group(0)) for n in labels if n not in self._by_label)
                if known:
                    found.append(
                        Marker(
                            offset + match.start(),
                            offset + match.end(),
                            match.group(0),
                            tuple(known),
                        )
                    )
            return found, dangling
        for match in _PARENTHETICAL.finditer(text):
            refs = [r for item in match.group(1).split(";") for r in self._resolve_item(item)]
            if refs:
                found.append(
                    Marker(
                        offset + match.start(), offset + match.end(), match.group(0), tuple(refs)
                    )
                )
        taken = [(m.start - offset, m.end - offset) for m in found]
        for match in _NARRATIVE.finditer(text):
            if any(a <= match.start() < b for a, b in taken):
                continue
            refs = self._resolve(match.group("name"), match.group("year"), match.group("suffix"))
            if refs:
                found.append(
                    Marker(
                        offset + match.start(), offset + match.end(), match.group(0), tuple(refs)
                    )
                )
        found.sort(key=lambda m: m.start)
        return found, dangling

    def _resolve_item(self, item: str) -> list[int]:
        match = _ITEM.match(item)
        if match is None:
            return []
        return self._resolve(match.group("name"), match.group("year"), match.group("suffix"))

    def _resolve(self, name: str, year: str, suffix: str | None) -> list[int]:
        candidates = self._by_author.get((_fold(name.rsplit(maxsplit=1)[-1]), int(year)), [])
        if len(candidates) == 1:
            return list(candidates)
        if suffix and len(candidates) > ord(suffix) - ord("a"):
            return [candidates[ord(suffix) - ord("a")]]
        return []

    def cite(self, sentences: Iterable[Sentence]) -> tuple[list[Citation], list[Dangling]]:
        citations: list[Citation] = []
        dangling: list[Dangling] = []
        for sentence in sentences:
            markers, unknown = self.markers(sentence.text, sentence.start)
            dangling.extend(Dangling(label, text, sentence) for label, text in unknown)
            for group in _groups(sentence.text, sentence.start, markers):
                claim = claim_text(sentence, group, markers)
                refs = list(dict.fromkeys(r for marker in group for r in marker.references))
                text = " ".join(marker.text for marker in group)
                citations.extend(Citation(r, text, sentence, claim, len(refs)) for r in refs)
        return citations, dangling


def _groups(text: str, offset: int, markers: Sequence[Marker]) -> list[list[Marker]]:
    """Adjacent markers ('[1], [2]' or '[1][2]') form one group."""
    groups: list[list[Marker]] = []
    for marker in markers:
        if groups:
            gap = text[groups[-1][-1].end - offset : marker.start - offset]
            if re.fullmatch(r"[\s,;]*", gap):
                groups[-1].append(marker)
                continue
        groups.append([marker])
    return groups


def strip_markers(text: str, offset: int, markers: Sequence[Marker]) -> str:
    """`text` (starting at absolute `offset`) without the given markers, whitespace collapsed."""
    pieces: list[str] = []
    cursor = 0
    for marker in markers:
        start, end = marker.start - offset, marker.end - offset
        if end <= 0 or start >= len(text):
            continue
        pieces.append(text[cursor : max(start, cursor)])
        cursor = max(cursor, end)
    pieces.append(text[cursor:])
    joined = re.sub(r"\s+([.,;:!?])", r"\1", " ".join("".join(pieces).split()))
    return joined.strip()


def claim_text(sentence: Sentence, group: Sequence[Marker], markers: Sequence[Marker]) -> str:
    """The clause a marker group supports, or the whole sentence when the clause is short."""
    previous_end = max(
        (m.end for m in markers if m.end <= group[0].start and m not in group),
        default=sentence.start,
    )
    piece = sentence.text[previous_end - sentence.start : group[0].start - sentence.start]
    clause = _LEADING_JOINER.sub("", strip_markers(piece, previous_end, markers)).strip(" ,;:")
    if len(clause.split()) >= MIN_CLAIM_WORDS:
        return clause
    return strip_markers(sentence.text, sentence.start, markers)
