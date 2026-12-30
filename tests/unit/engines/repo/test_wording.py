"""Counts in finding text agree with their nouns and verbs."""

from __future__ import annotations

import pytest

from hulansiao.engines.repo_forensics.wording import agree, counted


@pytest.mark.parametrize(
    ("n", "noun", "expected"),
    [
        (0, "file", "0 files"),
        (1, "file", "1 file"),
        (2, "file", "2 files"),
        (1, "entry point", "1 entry point"),
        (3, "entry point", "3 entry points"),
    ],
)
def test_counted(n: int, noun: str, expected: str) -> None:
    assert counted(n, noun) == expected


@pytest.mark.parametrize(("n", "expected"), [(0, "were"), (1, "was"), (2, "were")])
def test_agree(n: int, expected: str) -> None:
    assert agree(n, "was", "were") == expected
