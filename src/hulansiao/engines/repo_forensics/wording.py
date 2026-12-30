"""Counts in finding text: "1 file" but "3 files", and the verb forms that agree with them."""

from __future__ import annotations


def counted(n: int, noun: str) -> str:
    """The count followed by the noun in the matching number: counted(1, "file") is "1 file"."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def agree(n: int, singular: str, plural: str) -> str:
    """The form that agrees with a count of n: agree(1, "was", "were") is "was"."""
    return singular if n == 1 else plural
