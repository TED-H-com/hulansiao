"""Numeric citation markers shared by the document engines."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Final

MAX_RANGE: Final = 50

_NUMERIC = re.compile(r"\[(\d{1,4}(?:\s*[-–,;]\s*\d{1,4})*)\]")
_PAIR = re.compile(r"\d{1,4}\s*[,;]\s*\d{1,4}")
_INTERVAL = re.compile(
    r"(?:\b(?:CI|CrI|confidence interval|credible interval|prediction interval|range)"
    r"|信賴區間|置信区间|可信區間|範圍|范围)\s*(?:[:=：]|of|is|為|为)?\s*$",
    re.IGNORECASE,
)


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


def numbered_markers(text: str) -> Iterator[tuple[re.Match[str], list[int]]]:
    """Return marker offsets and labels, ignoring statistical intervals."""
    for match in _NUMERIC.finditer(text):
        if _PAIR.fullmatch(match[1]) and (
            _INTERVAL.search(text[max(0, match.start() - 64) : match.start()])
            or text[match.end() : match.end() + 4].lstrip().startswith(("%", "％"))
        ):
            continue
        labels = numeric_labels(match.group(1))
        if labels and 0 not in labels:
            yield match, labels
