"""Monthly columns in English must not be read as the whole year they name."""

from __future__ import annotations

from datetime import date

import pytest

from hulansiao.core.models import Finding, Verdict
from hulansiao.engines.pptx_forensics.cross_slide import cross_slide_findings
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao_testkit.decks import SlideSpec, build_deck

FULL_YEAR = SlideSpec("2025 results", body="2025 revenue NT$ 38M")


def _audit(*specs: SlideSpec) -> list[Finding]:
    deck = read_deck(build_deck(list(specs)))
    return cross_slide_findings(deck, extract_facts(deck, today=date(2026, 12, 30)))


@pytest.mark.parametrize(
    ("title", "headers"),
    [
        ("September 2025 investor update", ("Metric", "Sep 2025", "Q3 2025", "Jan–Sep 2025")),
        ("2025 investor update", ("Metric", "Sep", "Q3", "Jan–Sep")),
        ("2025 investor update", ("Metric", "September", "Q3", "Jan–Sep")),
    ],
    ids=["month-and-year", "month-alone", "month-spelled-out"],
)
def test_a_month_column_is_not_compared_with_the_full_year(
    title: str, headers: tuple[str, ...]
) -> None:
    monthly = SlideSpec(title, table=(headers, ("Revenue (NT$ M)", "4.0", "12.0", "30.0")))
    assert _audit(FULL_YEAR, monthly) == []


def test_a_full_year_column_that_differs_is_still_reported() -> None:
    yearly = SlideSpec(
        "Financials", table=(("Metric", "2025", "2024"), ("Revenue (NT$ M)", "30.0", "20.0"))
    )
    (finding,) = _audit(FULL_YEAR, yearly)
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.title == "Slides 1 and 2 give different revenue for 2025: 38 M vs 30 M"
