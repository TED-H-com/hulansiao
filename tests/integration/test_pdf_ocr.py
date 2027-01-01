"""OCR for complete and mixed scans is a local reading aid, never trusted evidence."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter

from hulansiao.core.models import ReviewStatus, StageStatus, TargetKind
from hulansiao.core.options import FACTCHECK_REPORTS
from hulansiao.core.ports import LLMRequest, LLMResponse, OcrToken
from hulansiao.core.router import route
from hulansiao.service.audit import Adapters, AuditService
from hulansiao.service.compose import open_runtime
from hulansiao.service.config import load_settings
from hulansiao_testkit.news import AsgiFetcher
from hulansiao_testkit.pdfs import image_only_pdf, text_pdf

UNCERTAIN = "共100名學員參加測驗，75人及格，及格率為20%。"


@dataclass
class ScanReader:
    name: str = "fake"
    calls: int = 0

    def read(self, image_png: bytes) -> list[OcrToken]:
        self.calls += 1
        if self.calls == 2:
            return []
        if self.calls == 3:
            raise ValueError("sensitive backend details")
        return [
            OcrToken(UNCERTAIN, (10, 10, 60, 30), 0.81),
            OcrToken("12 of 50 participants (24%)", (10, 50, 60, 30), 0.92),
        ]


@dataclass
class UnusedLLM:
    provider: str = "fake"
    model: str = "fake-model"
    calls: int = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse('{"issues":[]}', self.provider, self.model)

    def stream(self, request: LLMRequest) -> Iterator[str]:
        raise AssertionError(f"unexpected question: {request.max_tokens}")


@pytest.mark.parametrize("kind", [TargetKind.PAPER, TargetKind.PPTX])
def test_ocr_gives_anchored_recheck_leads_without_asserting_or_sending_them(
    tmp_path: Path,
    kind: TargetKind,
) -> None:
    path = tmp_path / "scanned.pdf"
    path.write_bytes(image_only_pdf(8))
    ocr = ScanReader()
    llm = UnusedLLM()
    fetcher = AsgiFetcher()
    service = AuditService(
        adapters=Adapters(ocr=ocr, llm=llm, keyed_llm=True, fetcher=fetcher),
        options={FACTCHECK_REPORTS: "1"},
    )
    outcome = service.audit_outcome(route(str(path)), required_pdf_kind=kind)
    report = outcome.report
    assert ocr.calls == 6
    assert not llm.calls
    assert not fetcher.calls
    assert report.review_status == ReviewStatus.PRELIMINARY
    assert not report.findings
    assert not report.verifications
    assert report.inventory.pages_total == 8
    assert report.inventory.pages_readable == 0
    assert not report.inventory.entries
    assert UNCERTAIN not in repr(outcome.material)
    stages = {s.name: s for s in report.stages}
    assert stages["pdf.ocr"].status == StageStatus.RAN
    assert stages["pdf.ocr.page.1"].detail.startswith(UNCERTAIN)
    assert "pdf.ocr.page.2" not in stages
    assert "pdf.ocr.page.4" in stages
    notices = "\n".join(report.notices)
    assert "Unverified OCR, PDF page 1" in notices
    assert "75 ÷ 100 × 100 ≈ 75%" in notices
    assert "12 ÷ 50 × 100 ≈ 24%" in notices
    assert "PDF page 2: no legible text" in notices
    assert "PDF page 3: page rendering or recognition failed" in notices
    assert "sensitive backend" not in notices
    assert "2 more pages starting at PDF page 7" in notices


def test_mixed_deck_keeps_selectable_evidence_separate(tmp_path: Path) -> None:
    path = tmp_path / "mixed.pdf"
    path.write_bytes(
        text_pdf(
            [
                ["Investor presentation", "12 of 50 participants (60%)"],
                [],
                ["12 of 50 participants (24%)"],
            ]
        )
    )
    ocr = ScanReader()
    service = AuditService(adapters=Adapters(ocr=ocr))
    outcome = service.audit_outcome(route(str(path)))
    report = outcome.report
    assert ocr.calls == 1
    assert any(s.name == "pdf.ocr.page.2" for s in report.stages)
    assert len(report.findings) == 1
    assert len(report.verifications) == 1
    assert report.inventory.pages_total == 3
    assert report.inventory.pages_readable == 2
    assert UNCERTAIN not in repr(outcome.material)
    assert UNCERTAIN not in repr(report.inventory)
    assert getattr(report.findings[0].evidence[0], "page", None) == 1
    assert getattr(report.verifications[0].evidence[0], "page", None) == 3


def test_unreadable_scan_is_reported_even_with_ocr(tmp_path: Path) -> None:
    path = tmp_path / "blank.pdf"
    path.write_bytes(image_only_pdf(1))
    report = AuditService(adapters=Adapters(ocr=ScanReader(calls=1))).audit(str(path))
    (stage,) = [s for s in report.stages if s.name == "pdf.ocr"]
    assert stage.status == StageStatus.FAILED
    assert "0 of 1" in stage.detail
    assert not report.findings
    assert not report.verifications


@pytest.mark.ocr
def test_installed_ocr_runs_from_the_native_service(tmp_path: Path) -> None:
    pytest.importorskip("rapidocr")
    path = tmp_path / "demo.pdf"
    image = Image.new("RGB", (900, 180), "white")
    ImageDraw.Draw(image).text(
        (40, 40), "Orchard sales 2026", font=ImageFont.load_default(size=62), fill="black"
    )
    image.save(path, format="PDF", resolution=144)
    settings = load_settings(env={"HULANSIAO_OFFLINE": "1", "HULANSIAO_HOME": str(tmp_path)})
    with open_runtime(settings, history=False, cache=False) as runtime:
        report = runtime.service.audit(str(path))
    (excerpt,) = [s for s in report.stages if s.name == "pdf.ocr.page.1"]
    assert "orchard" in excerpt.detail.lower()
    assert "2026" in excerpt.detail
    assert report.review_status == ReviewStatus.PRELIMINARY
    assert not report.findings


def test_unavailable_ocr_cannot_upgrade_an_incomplete_deck_to_double_review(tmp_path: Path) -> None:
    path = tmp_path / "partial.pdf"
    path.write_bytes(text_pdf([["Investor presentation"], ["Page 2"]]))
    llm = UnusedLLM()
    report = AuditService(adapters=Adapters(llm=llm, keyed_llm=True)).audit(str(path))
    assert report.review_status == ReviewStatus.PRELIMINARY
    assert not llm.calls
    (stage,) = [s for s in report.stages if s.name == "pdf.ocr"]
    assert stage.status == StageStatus.SKIPPED
    assert "hulansiao[ocr]" in stage.detail


def test_short_text_stamp_does_not_hide_an_underlying_scan(tmp_path: Path) -> None:
    path = tmp_path / "stamped.pdf"
    writer = PdfWriter(clone_from=PdfReader(BytesIO(image_only_pdf(1))))
    stamp = PdfReader(BytesIO(text_pdf([["DRAFT"]])))
    writer.pages[0].merge_page(stamp.pages[0])
    writer.write(path)
    report = AuditService(adapters=Adapters(ocr=ScanReader())).audit(str(path))
    assert any(s.name == "pdf.ocr.page.1" for s in report.stages)
    assert not report.findings
