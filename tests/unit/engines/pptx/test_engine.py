"""The engine runs every detector as a progress stage and hands the facts to the LLM stage."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.core.errors import AuditCancelledError
from hulansiao.core.models import ReportLabel, StageStatus
from hulansiao.core.ports import CancelToken, FixedClock, ProgressEvent
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics.engine import DETECTORS
from hulansiao_testkit.decks import SlideSpec, build_deck

CLOCK = FixedClock(datetime(2026, 12, 30, 12, tzinfo=UTC))
DECK = build_deck(
    [
        SlideSpec(
            "2025 年營運成果",
            body="2025 年營收 NT$3,800 萬\n零負債經營",
            notes="經會計師核算的營收為 2,950 萬元。負債合計 2,100 萬元。",
        ),
        SlideSpec("團隊", body="We like hiking"),
    ]
)


class Recorder:
    def __init__(self, cancel_at: str | None = None, token: CancelToken | None = None) -> None:
        self.events: list[ProgressEvent] = []
        self.cancel_at = cancel_at
        self.token = token

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)
        if self.token is not None and event.stage == self.cancel_at:
            self.token.cancel("stopped by test")


def test_every_detector_is_a_progress_stage(tmp_path: Path) -> None:
    recorder = Recorder()
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK, progress=recorder)
    result = PptxEngine().analyze_bytes(DECK, "deck.pptx", ctx)
    stages = [e.stage for e in recorder.events]
    assert stages == ["pptx.read", "pptx.facts", *(stage for stage, _, _ in DETECTORS)]
    assert [s.name for s in result.stages] == stages[2:]
    assert all(s.status is StageStatus.RAN for s in result.stages)
    details = {s.name: s.detail for s in result.stages}
    assert details["pptx.slide_notes"] == "2 findings"
    assert details["pptx.proportion"] == "0 findings"
    fractions = [e.fraction for e in recorder.events if e.fraction is not None]
    assert fractions == sorted(fractions)
    assert fractions[-1] == pytest.approx(0.95)
    assert ReportLabel.FINANCIAL_DECK in result.labels
    titles = [f.title for f in result.findings if f.detector == "pptx.slide_notes"]
    assert titles == [
        "Slide 1 and its notes disagree on revenue: 3,800萬 vs 2,950萬",
        'Slide 1 says "零負債"; its notes record debt',
    ]


def test_pdf_skips_package_checks_and_reports_them_in_order(tmp_path: Path) -> None:
    recorder = Recorder()
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK, progress=recorder)
    pages = PdfPages("pitch.pdf", "b" * 64, 450, lines=(("Investor deck",),), page_count=1)
    result = PptxEngine().analyze_pdf(pages, ctx)
    assert [s.name for s in result.stages] == [stage for stage, _, _ in DETECTORS]
    skipped = [s for s in result.stages if s.status is StageStatus.SKIPPED]
    assert {s.name for s in skipped} == {
        "pptx.hidden",
        "pptx.ghosts",
        "pptx.slide_notes",
        "pptx.embedded",
        "pptx.crop",
        "pptx.comments",
    }
    assert all("original PPTX" in s.detail for s in skipped)
    ran = [s.name for s in result.stages if s.status is StageStatus.RAN]
    assert [e.stage for e in recorder.events] == ["pptx.facts", *ran]
    assert recorder.events[-1].fraction == pytest.approx(0.95)


def test_notices_and_material_include_the_facts(tmp_path: Path) -> None:
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK)
    result = PptxEngine().analyze_bytes(DECK, "deck.pptx", ctx)
    assert result.notices[1] == (
        "Read 3 figures (1 shown on slides, tables or charts; 2 only in notes, comments or "
        "embedded workbooks)."
    )
    assert any(n.startswith("File metadata: ") for n in result.notices)
    assert result.material is not None
    documents = {d.doc_id: d for d in result.material.documents}
    assert {"slide-1", "notes-1", "slide-2", "facts"} <= set(documents)
    facts = documents["facts"].text
    assert "notes (not shown) | revenue | actual | 2025 | 2,950 萬元" in facts
    assert result.material.persona == "vc_due_diligence"


def test_cancellation_between_detectors(tmp_path: Path) -> None:
    token = CancelToken()
    recorder = Recorder(cancel_at="pptx.facts", token=token)
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK, progress=recorder, cancel=token)
    with pytest.raises(AuditCancelledError, match="stopped by test"):
        PptxEngine().analyze_bytes(DECK, "deck.pptx", ctx)
    assert [e.stage for e in recorder.events] == ["pptx.read", "pptx.facts"]
