"""Automatic report recognition, explicit overrides and specialized checks."""

from pathlib import Path

import pytest

from hulansiao.core.errors import UnsupportedTargetError
from hulansiao.core.models import EngineId, TargetKind, TextSpanAnchor
from hulansiao.core.router import route
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics.pdf import is_pdf_deck
from hulansiao.service.audit import AuditService
from hulansiao_testkit.pdfs import text_pdf


@pytest.mark.parametrize(
    ("lines", "landscape", "expected"),
    [
        (
            ("Invoice summary", "We supplied 75 lamps at $4 each for a line total of $310."),
            False,
            True,
        ),
        (("工作室季報", "本季共收到 96 件申請，其中 48 件獲准參展。"), False, True),
        (("Unlabelled", "A cohort of 50 volunteers recorded 30 completions."), True, True),
        (("年度回顧", "研究方法", "本次調查 80 人，其中有 72 人表示滿意。"), True, False),
        (("Annual report", "Abstract", "12 of 50 participants (60%)."), True, False),
        (("Annual report", "12 of 50 participants (60%).", "References"), True, False),
        (("Annual Report", "Keywords: pilot", "12 of 50 participants (60%)."), True, False),
        (("季度報告", "共售出 525 台。"), False, True),
        (("Operating results", "We shipped 920 boxes."), False, True),
        (("Annual performance report", "We processed 510 claims."), False, True),
        (("市集報名", "本季共收到 180 件申請，其中 20 件核准，核准率為 50%。"), False, True),
        (("車輛租賃", "每小時 120 元，租用 4 小時合計 500 元。"), False, True),
        (("Training", "Of 60 recruits, 30 passed, a pass rate of 60%."), False, True),
        (("Parts", "At $14 per filter, the charge for 80 filters came to $1200."), False, True),
        (("Clearing", "Balance of $100."), False, False),
        (("Survey", "Of 10 participants, 50% agreed."), False, False),
        (("A study of profit and sales", "1. Methods", "20 companies", "References"), False, False),
        (("Comparison", "研究方法", "本季 30 家公司營收與利潤成長 50%。"), True, False),
        (("Inventory", "20 packages at $2 each.", "4. References"), False, False),
        (("Anonymous", "Page 1", "Printed in 2025"), True, False),
        (("Annual Report", "2025 edition"), False, False),
    ],
)
def test_report_signals(lines: tuple[str, ...], landscape: bool, expected: bool) -> None:
    pages = PdfPages("n.pdf", "a" * 64, 300, (lines,), 1, int(landscape))
    assert is_pdf_deck(pages) is expected


@pytest.mark.timeout(5)
@pytest.mark.parametrize("digits", ["9" * 40_000, "9,234" * 8_000])
def test_unlabelled_digit_runs_do_not_hide_later_measurements(digits: str) -> None:
    lines = ("Monthly report", digits)
    assert not is_pdf_deck(PdfPages("r.pdf", "b" * 64, 41_000, (lines,), 1))
    with_amount = (*lines, "總收入,12,345.50 元。")
    assert is_pdf_deck(PdfPages("r.pdf", "b" * 64, 41_000, (with_amount,), 1))


def test_portrait_report_uses_operating_checks_by_default(tmp_path: Path) -> None:
    path = tmp_path / "summary.pdf"
    body = "We supplied 75 lamps at $4 each for a line total of $310."
    path.write_bytes(text_pdf([["Quarterly business report", body]]))
    report = AuditService().audit(str(path))
    assert report.engine == EngineId.PPTX
    (finding,) = report.findings
    (anchor,) = finding.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.page == 1
    assert anchor.quote.rstrip(".") == body.rstrip(".")


def test_explicit_pdf_mode_is_local_to_the_service_and_keeps_source_scope(tmp_path: Path) -> None:
    file = tmp_path / "ambiguous.pdf"
    file.write_bytes(text_pdf([["Abstract", "A sample of 10 items was evaluated."]]))
    auto = AuditService()
    manual = AuditService(pdf_mode="report")
    assert auto.audit(str(file)).engine == EngineId.PAPER
    report = manual.audit(str(file))
    assert report.engine == EngineId.PPTX
    assert any("selected manually" in note for note in report.notices)
    assert auto.audit(str(file)).engine == EngineId.PAPER
    with pytest.raises(UnsupportedTargetError):
        manual.audit("This is only a pasted statement.")
    with pytest.raises(UnsupportedTargetError):
        manual.audit_target(route(str(file)), required_pdf_kind=TargetKind.PAPER)
    file.write_bytes(text_pdf([["Investor presentation", "The company raised funds."]]))
    assert AuditService(pdf_mode="paper").audit(str(file)).engine == EngineId.PAPER
