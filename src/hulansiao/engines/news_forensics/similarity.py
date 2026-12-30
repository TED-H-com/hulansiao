"""Lexical similarity for aligning headline clauses, body sentences and fact-check texts.

Chinese has no spaces, so CJK runs are compared as character bigrams; Latin text is compared
as lightly stemmed word tokens without stop words. Mixed text yields both kinds of feature.
Scores are set overlaps (containment, Dice), so they are deterministic and explainable.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

_CJK: Final = "㐀-䶿一-鿿豈-﫿"
_TOKEN: Final = re.compile(rf"[{_CJK}]+|[a-z][a-z'’-]*|[0-9]+(?:\.[0-9]+)?")
_STOP_WORDS: Final = """a an the and or but of to in on at for from by with as is are was were
    be been being it its this that these those there their they he she his her we our you your i
    not no will would has have had do does did than then so such into over about after before
    also just more most very can said says say up out new"""
_STOP: Final = frozenset(_STOP_WORDS.split())


def _stem(word: str) -> str:
    """Crude English stem: plural, -ing and -ed endings and a final e are removed."""
    word = word.strip("'’-").removesuffix("'s").removesuffix("’s")
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 4 and word.endswith(("sses", "xes", "ches", "shes", "zes")):
        word = word[:-2]
    elif len(word) > 5 and word.endswith("ing"):
        word = word[:-3]
    elif len(word) > 4 and word.endswith("ed"):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def features(text: str, *, numbers: bool = True) -> frozenset[str]:
    """Comparison features: CJK bigrams (single CJK characters stay unigrams) and word stems."""
    norm = unicodedata.normalize("NFKC", text).casefold()
    out: set[str] = set()
    for token in _TOKEN.findall(norm):
        first = token[0]
        if "㐀" <= first <= "﫿":
            if len(token) == 1:
                out.add(token)
            else:
                out.update(token[i : i + 2] for i in range(len(token) - 1))
        elif first.isdigit():
            if numbers:
                out.add(token)
        elif token not in _STOP:
            out.add(_stem(token))
    return frozenset(out)


def containment(part: frozenset[str], whole: frozenset[str]) -> float:
    """Share of `part` features found in `whole` (0 when `part` is empty)."""
    if not part:
        return 0.0
    return len(part & whole) / len(part)


def dice(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


def match_score(a: str, b: str) -> float:
    """Symmetric match strength: mean of Dice and the overlap coefficient."""
    fa, fb = features(a), features(b)
    if not fa or not fb:
        return 0.0
    overlap = len(fa & fb) / min(len(fa), len(fb))
    return (dice(fa, fb) + overlap) / 2


def cjk_ratio(text: str) -> float:
    """Share of CJK characters among the letters of `text`."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    cjk = sum(1 for c in letters if "㐀" <= c <= "﫿")
    return cjk / len(letters)
