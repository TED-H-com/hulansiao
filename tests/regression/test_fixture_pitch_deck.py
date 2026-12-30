"""Fixture 2: the fictional bakery pitch deck, audited without an LLM.

The committed .pptx must be exactly what `hulansiao_testkit.pitch_deck.build()` produces, and
the deterministic detectors alone must find every planted pattern, and nothing else.
"""

from __future__ import annotations

import time
from collections import Counter
from datetime import UTC, datetime

import pytest

from hulansiao.core.models import (
    Basis,
    Finding,
    FindingTag,
    ReportLabel,
    SlideAnchor,
    TableCellAnchor,
    VetoFloorRule,
)
from hulansiao.core.ports import FixedClock
from hulansiao.core.scoring import FINANCIAL_OMISSION_FLOOR, compute_score
from hulansiao.engines.base import EngineContext, EngineResult
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao_testkit.pitch_deck import AUTHOR, FIXTURE, build

AUDIT_TIME = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
EXPECTED = Counter(
    {
        "pptx.pagination": 1,
        "pptx.slide_notes": 2,
        "pptx.windows": 1,
        "pptx.same_store": 1,
        "pptx.benchmark": 1,
        "pptx.status": 1,
        "pptx.embedded_workbook": 1,
    }
)


@pytest.fixture(scope="module")
def audit(tmp_path_factory: pytest.TempPathFactory) -> tuple[EngineResult, float]:
    ctx = EngineContext(workdir=tmp_path_factory.mktemp("pitch"), clock=FixedClock(AUDIT_TIME))
    assert ctx.llm is None
    started = time.perf_counter()
    result = PptxEngine().analyze_bytes(FIXTURE.read_bytes(), FIXTURE.name, ctx)
    return result, time.perf_counter() - started


def _only(result: EngineResult, detector: str, needle: str = "") -> Finding:
    (finding,) = [f for f in result.findings if f.detector == detector and needle in f.title]
    return finding


def test_committed_fixture_is_reproducible() -> None:
    assert FIXTURE.read_bytes() == build()
    assert build() == build()


def test_every_planted_pattern_is_found_deterministically(
    audit: tuple[EngineResult, float],
) -> None:
    result, elapsed = audit
    assert elapsed < 2.0
    assert Counter(f.detector for f in result.findings) == EXPECTED
    assert all(f.basis is Basis.DETERMINISTIC for f in result.findings)
    assert all(f.evidence for f in result.findings)

    pages = _only(result, "pptx.pagination")
    assert pages.title == "Printed page numbers jump 15 → 20: pages 16–19 missing"

    revenue = _only(result, "pptx.slide_notes", "revenue")
    assert revenue.title == "Slide 5 and its notes disagree on revenue: 3,800萬 vs 2,950萬"
    assert {FindingTag.SLIDE_NOTES_CONTRADICTION, FindingTag.CRITICAL_OMISSION} <= set(revenue.tags)
    assert revenue.confirmed
    notes = [a for a in revenue.evidence if isinstance(a, SlideAnchor)]
    assert notes[1].part.startswith("ppt/notesSlides/")

    debt = _only(result, "pptx.slide_notes", "零負債")
    assert debt.trace["notes_value"] == "21000000"

    windows = _only(result, "pptx.windows")
    assert windows.trace["windows"] == ["1-9", "1-11", "3-8"]
    assert FindingTag.CHERRY_PICKED_WINDOW in windows.tags

    same_store = _only(result, "pptx.same_store")
    assert (same_store.trace["stores_before"], same_store.trace["stores_after"]) == ("1", "2")
    assert same_store.trace["same_store_change"] == "-48"
    assert same_store.trace["growth"] == "85"

    benchmark = _only(result, "pptx.benchmark")
    assert benchmark.trace["ratio"] == 3.2
    assert "3.2x the cited benchmark (320萬 vs 100萬)" in benchmark.title

    status = _only(result, "pptx.status")
    assert status.trace["entity"] == "河灣店"
    assert status.trace["planned_total"] == "6"

    chart = _only(result, "pptx.embedded_workbook")
    cells = [a for a in chart.evidence if isinstance(a, TableCellAnchor)]
    assert [(c.sheet, c.cell, c.value) for c in cells] == [("Sheet1", "B5", "980")]


def test_label_floor_and_score(audit: tuple[EngineResult, float]) -> None:
    result, _ = audit
    assert ReportLabel.FINANCIAL_DECK in result.labels
    score = compute_score(result.findings, result.labels)
    assert [f.rule for f in score.floors] == [VetoFloorRule.FINANCIAL_OMISSION_FLOOR]
    assert score.value >= FINANCIAL_OMISSION_FLOOR
    assert score.value >= 65


def test_notices_and_material_stay_neutral(audit: tuple[EngineResult, float]) -> None:
    result, _ = audit
    assert result.notices[0].startswith("Inspected 18 slides (0 hidden), 1 with speaker notes")
    assert not any(AUTHOR in notice for notice in result.notices)
    assert result.material is not None
    ids = {d.doc_id for d in result.material.documents}
    assert {"slide-5", "notes-5", "facts"} <= ids
