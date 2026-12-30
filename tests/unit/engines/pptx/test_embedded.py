"""Charts whose drawn values differ from the workbook embedded behind them."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Basis, Finding, FindingTag, SlideAnchor, TableCellAnchor, Verdict
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.embedded import EMBEDDED, embedded_findings
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao_testkit.decks import ChartSpec, SlideSpec, build_deck

QUARTERS = ("Q1", "Q2", "Q3", "Q4")


def _audit(chart: ChartSpec, body: str = "") -> list[Finding]:
    deck = read_deck(build_deck([SlideSpec("2025 各季營收", body=body, chart_spec=chart)]))
    return embedded_findings(deck, extract_facts(deck, today=date(2026, 12, 30)))


def test_drawn_value_differs_from_the_workbook_cell() -> None:
    chart = ChartSpec("營收（萬元）", QUARTERS, (760, 880, 1050, 980), cached=((3, "1110"),))
    (finding,) = _audit(chart, body="Q4 單季營收 1,110 萬元，創歷史新高")
    assert finding.detector == EMBEDDED
    assert finding.title == (
        "Slide 1: the chart of 營收（萬元） does not match its embedded workbook (1,110萬 vs 980萬)"
    )
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.INTERNAL_CONTRADICTION,
        Basis.DETERMINISTIC,
        0.95,
    )
    drawn, cell, repeated = finding.evidence
    assert isinstance(drawn, SlideAnchor)
    assert drawn.part.startswith("ppt/charts/")
    assert isinstance(cell, TableCellAnchor)
    assert (cell.sheet, cell.cell, cell.value) == ("Sheet1", "B5", "980")
    assert cell.slide_index == 1
    assert isinstance(repeated, SlideAnchor)
    assert repeated.quote == "Q4 單季營收 1,110 萬元，創歷史新高"
    assert "Q4 2025: the chart draws 1110, Sheet1!B5 holds 980" in finding.explanation
    assert finding.trace["chart_values"] == ["11100000"]
    assert finding.trace["workbook_values"] == ["9800000"]
    assert finding.tags == (FindingTag.HIDDEN_CONTENT,)


def test_matching_chart_and_workbook() -> None:
    assert not _audit(ChartSpec("營收（萬元）", QUARTERS, (760, 880, 1050, 980)))


def test_a_cache_value_out_of_range_is_not_compared() -> None:
    chart = ChartSpec("營收（萬元）", QUARTERS, (760, 880, 1050, 980), cached=((3, "1E+400"),))
    assert not _audit(chart)
