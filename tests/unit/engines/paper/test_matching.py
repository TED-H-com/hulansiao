"""Matching index records to the references that cite them."""

from __future__ import annotations

import pytest

from hulansiao.engines.paper_forensics.lookup import Service, Work
from hulansiao.engines.paper_forensics.matching import (
    author_overlap,
    best_match,
    clean_title,
    compare,
    fold,
    found_surnames,
    is_notice,
    title_similarity,
)
from hulansiao.engines.paper_forensics.references import Kind, Reference


def _reference(
    title: str | None,
    authors: tuple[str, ...] = ("Marrowfield",),
    year: int | None = 2021,
    raw: str | None = None,
) -> Reference:
    entry = raw or f"{', '.join(authors)}, “{title}”, Fictional Letters, {year}."
    return Reference(
        index=1,
        label="1",
        raw=entry,
        start=0,
        end=len(entry),
        doi=None,
        arxiv_id=None,
        title=title,
        authors=authors,
        year=year,
        kind=Kind.ARTICLE,
        query=entry,
    )


def _work(
    title: str, authors: tuple[str, ...] = ("Ilse Marrowfield",), year: int | None = 2021
) -> Work:
    return Work(
        service=Service.CROSSREF,
        title=title,
        authors=authors,
        year=year,
        doi=None,
        arxiv_id=None,
        venue=None,
        abstract=None,
        landing_url=None,
    )


def test_fold_removes_markup_accents_and_punctuation() -> None:
    assert fold("<i>Über</i>-Gating: A Study!") == "uber gating a study"


def test_clean_title_drops_retraction_prefix_and_markup() -> None:
    assert clean_title("RETRACTED ARTICLE: Gated <b>units</b>  revisited") == (
        "Gated units revisited"
    )


@pytest.mark.parametrize(
    ("title", "notice"),
    [
        ("Retraction notice to: Gated units revisited", True),
        ("Notice of Retraction: Deterministic gains", True),
        ("Correction to: Gated units", True),
        ("Expression of Concern: Tiny corpora", True),
        ("Corrections of gated units in tiny corpora", False),
        ("Gated units revisited", False),
    ],
)
def test_is_notice(title: str, notice: bool) -> None:
    assert is_notice(title) is notice


@pytest.mark.parametrize(
    ("cited", "found", "low"),
    [
        ("Attention is all you need", "Attention Is All You Need", 100.0),
        ("Attentionis all you need", "Attention Is All You Need", 99.0),
        (
            "Gated units remain competitive",
            "Gated units remain competitive: evidence from small translation corpora",
            95.0,
        ),
        ("Über gating für alle", "Uber Gating fur Alle", 100.0),
    ],
)
def test_title_similarity_high(cited: str, found: str, low: float) -> None:
    assert title_similarity(cited, found) >= low


def test_title_similarity_low_for_different_titles() -> None:
    assert title_similarity("Attention is all you need", "Deep residual learning") < 60
    assert title_similarity("", "Anything at all") == 0.0


def test_found_surnames_cover_every_name_form() -> None:
    keys = found_surnames(["Aidan N. Gomez", "Okafor, Ruth", "Anna van der Berg"])
    assert {"gomez", "aidan", "okafor", "vanderberg", "derberg", "berg"} <= keys
    assert "ruth" not in keys


def test_author_overlap() -> None:
    assert author_overlap(("Gomez", "Okafor"), ("Aidan N. Gomez", "Ilse Marrowfield")) == 0.5
    assert author_overlap(("van der Berg",), ("Anna van der Berg",)) == 1.0
    assert author_overlap((), ("Aidan N. Gomez",)) is None
    assert author_overlap(("Gomez",), ()) is None


def test_compare_same_work() -> None:
    comparison = compare(
        _reference("Gated recurrent units remain competitive on small translation corpora"),
        _work("Gated Recurrent Units Remain Competitive on Small Translation Corpora"),
    )
    assert comparison.same
    assert not comparison.different
    assert comparison.year_gap == 0
    assert comparison.authors == 1.0


def test_compare_same_title_but_far_year_and_no_author_is_not_same() -> None:
    comparison = compare(
        _reference("Gated units revisited", ("Okafor",), 2001),
        _work("Gated Units Revisited", ("Ilse Marrowfield",), 2021),
    )
    assert not comparison.same
    assert not comparison.different


def test_compare_different_work() -> None:
    comparison = compare(
        _reference("Recurrent attention is necessary for long-range sequence transduction"),
        _work("A survey of tidal energy in fictional harbours", ("Wendel Brask",), 2015),
    )
    assert comparison.different
    assert not comparison.same


def test_found_title_mentioned_in_entry_is_never_different() -> None:
    raw = (
        "Okafor, R. (2020). Notes on tidal gates. In: Tidal Gates Handbook, Fictional Press. "
        "Reprinted from Wave Models."
    )
    comparison = compare(
        _reference("Notes on tidal gates", ("Okafor",), 2020, raw=raw),
        _work("Wave Models", ("Wendel Brask",), 1999),
    )
    assert comparison.mentioned
    assert not comparison.different


def test_title_found_inside_a_garbled_entry_counts_as_same() -> None:
    raw = (
        "Marrowfield I Gated recurrent units remain competitive on small translation "
        "corpora Fict Workshop 2021"
    )
    comparison = compare(
        _reference(None, ("Marrowfield",), 2021, raw=raw),
        _work("Gated recurrent units remain competitive on small translation corpora"),
    )
    assert comparison.in_entry >= 92
    assert comparison.same


def test_best_match_prefers_the_closest_title_and_skips_notices() -> None:
    reference = _reference("Deterministic gains from synthetic data augmentation in tiny corpora")
    notice = _work("Retraction notice: Deterministic gains from synthetic data augmentation")
    close = _work("Deterministic Gains from Synthetic Data Augmentation in Tiny Corpora")
    near = _work("Deterministic gains from synthetic data augmentation in tiny corpora, part 2")
    found = best_match(reference, [notice, near, close])
    assert found is not None
    assert found[0] is close
    assert best_match(reference, [notice]) is None


def test_best_match_keeps_a_notice_when_the_notice_is_cited() -> None:
    reference = _reference("Retraction notice: Deterministic gains from synthetic data")
    notice = _work("Retraction Notice: Deterministic Gains from Synthetic Data")
    found = best_match(reference, [notice])
    assert found is not None
    assert found[0] is notice
