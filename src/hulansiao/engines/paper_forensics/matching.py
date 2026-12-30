"""Does a work found in an index match the reference that cites it?

Titles are compared after Unicode folding (accents, case, punctuation and markup removed) with
rapidfuzz: whole-title similarity, the same without spaces (PDF extraction drops or adds
spaces), and main title against full title (one side may omit the subtitle). Authors are
compared by folded surname. A found work is only called a *different* work when the title
disagrees, the found title does not occur anywhere in the reference text and no author
matches, so a parsing slip on our side never turns into an accusation.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from rapidfuzz import fuzz

from hulansiao.engines.paper_forensics.lookup import Work
from hulansiao.engines.paper_forensics.references import Reference

TITLE_MATCH: Final = 90.0
MAIN_TITLE_MATCH: Final = 95.0
TITLE_IN_ENTRY: Final = 92.0
TITLE_ABSENT: Final = 75.0
MIN_ENTRY_TITLE_WORDS: Final = 4

_MARKUP = re.compile(r"<[^>]{1,200}>")
_RETRACTED_PREFIX = re.compile(
    r"^\s*(?:retracted(?:\s+article)?|withdrawn)\s*[:.\-]\s*", re.IGNORECASE
)
_NOTICE = re.compile(
    r"^\s*(?:retraction(?:\s+notice)?|notice\s+of\s+retraction|correction|corrigendum|erratum"
    r"|expression\s+of\s+concern|withdrawal(?:\s+notice)?)\b",
    re.IGNORECASE,
)
_SUBTITLE = re.compile(r"\s*(?::|\?|!|\s[-–—]\s)\s*")


def fold(text: str) -> str:
    """Comparison form: markup removed, accents stripped, case-folded, punctuation to spaces."""
    decomposed = unicodedata.normalize("NFKD", _MARKUP.sub(" ", text))
    bare = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    return " ".join(re.sub(r"[\W_]+", " ", bare).split())


def clean_title(title: str) -> str:
    """Title without markup or a 'RETRACTED:' prefix, whitespace collapsed."""
    return " ".join(_RETRACTED_PREFIX.sub("", _MARKUP.sub(" ", title)).split())


def is_notice(title: str) -> bool:
    """Retraction notices, errata and expressions of concern are not the work they concern."""
    return bool(_NOTICE.match(title))


def title_similarity(cited: str, found: str) -> float:
    """0-100 similarity of two titles."""
    a, b = fold(clean_title(cited)), fold(clean_title(found))
    if not a or not b:
        return 0.0
    best = max(fuzz.ratio(a, b), fuzz.ratio(a.replace(" ", ""), b.replace(" ", "")))
    for whole, other in ((cited, b), (found, a)):
        main = fold(_SUBTITLE.split(clean_title(whole), maxsplit=1)[0])
        if len(main.split()) >= 3 and main != fold(clean_title(whole)):
            score = fuzz.ratio(main, other)
            if score >= MAIN_TITLE_MATCH:
                best = max(best, score)
    return float(best)


def surname_key(name: str) -> str:
    return fold(name).replace(" ", "")


def found_surnames(authors: Sequence[str]) -> set[str]:
    """Keys for every word of every found author name ('Aidan N. Gomez' -> gomez, aidan, n)."""
    keys: set[str] = set()
    for author in authors:
        family, _, given = author.partition(",")
        words = (family if given else author).split()
        keys.update(surname_key(w) for w in words if len(surname_key(w)) > 1)
        # Multi-word surnames ("van der Berg") are cited as one name.
        keys.update(surname_key(" ".join(words[i:])) for i in range(1, len(words)))
    return keys


def author_overlap(cited: Sequence[str], found: Sequence[str]) -> float | None:
    """Share of cited surnames that occur among the found authors; None when either is empty."""
    if not cited or not found:
        return None
    keys = found_surnames(found)
    hits = sum(1 for name in cited if surname_key(name) in keys)
    return hits / len(cited)


@dataclass(frozen=True)
class Comparison:
    title: float
    in_entry: float
    authors: float | None
    year_gap: int | None
    #: The found title occurs word for word in the entry (any length, two words or more).
    mentioned: bool = False

    @property
    def same(self) -> bool:
        """The found work is the cited one."""
        title_ok = self.title >= TITLE_MATCH or self.in_entry >= TITLE_IN_ENTRY
        if not title_ok:
            return False
        authors_ok = self.authors is None or self.authors > 0
        year_ok = self.year_gap is None or self.year_gap <= 1
        return authors_ok or year_ok

    @property
    def different(self) -> bool:
        """Every signal disagrees: the found work is not the cited one."""
        return (
            self.title < TITLE_ABSENT
            and self.in_entry < TITLE_ABSENT
            and not self.mentioned
            and (self.authors is None or self.authors == 0)
        )


def compare(reference: Reference, work: Work) -> Comparison:
    title = title_similarity(reference.title, work.title) if reference.title else 0.0
    found_title = fold(clean_title(work.title))
    entry = fold(reference.raw)
    in_entry = 0.0
    if len(found_title.split()) >= MIN_ENTRY_TITLE_WORDS:
        in_entry = float(fuzz.partial_ratio(found_title, entry))
    mentioned = len(found_title.split()) >= 2 and f" {found_title} " in f" {entry} "
    gap = None
    if reference.year is not None and work.year is not None:
        gap = abs(reference.year - work.year)
    overlap = author_overlap(reference.authors, work.authors)
    return Comparison(title, in_entry, overlap, gap, mentioned)


def best_match(reference: Reference, works: Sequence[Work]) -> tuple[Work, Comparison] | None:
    """The found work that is the cited one, preferring the closest title."""
    cited_notice = reference.title is not None and is_notice(reference.title)
    best: tuple[Work, Comparison] | None = None
    for work in works:
        if is_notice(work.title) and not cited_notice:
            continue
        comparison = compare(reference, work)
        if comparison.same and (best is None or comparison.title > best[1].title):
            best = (work, comparison)
    return best
