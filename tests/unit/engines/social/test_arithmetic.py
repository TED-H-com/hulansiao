"""Pasted text, captions and manually checked excerpts have exact text evidence."""

from pathlib import Path

import pytest

from hulansiao.core.models import EngineId, TextSpanAnchor, Verdict
from hulansiao.engines.equations import DECK_EQUATION_LIMIT
from hulansiao.service.audit import AuditService


@pytest.mark.parametrize("label", ["[OCR excerpt page 1]", "[OCR 摘錄 第 1 頁]"])
def test_checked_excerpt_separates_positive_and_negative_equations(label: str) -> None:
    text = (
        label + "\n以每張580元的價格採購了12張椅子，椅子總價為7,050元。\n"
        "上午場有42人次參加，下午場有57人次參加，兩場合計99人次。"
    )
    report = AuditService().audit(text)
    (bad,) = report.findings
    (good,) = report.verifications
    assert bad.verdict is Verdict.INTERNAL_CONTRADICTION
    assert bad.trace["computed"] == "6960"
    assert good.verdict is Verdict.VERIFIED
    assert good.trace["computed"] == "99"
    for item in (bad, good):
        assert item.detector == "social.arithmetic"
        assert item.engine is EngineId.SOCIAL
        (anchor,) = item.evidence
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.document == "post"
        assert text[anchor.start : anchor.end] == anchor.quote == item.claim.text
    stage = next(s for s in report.stages if s.name == "social.arithmetic")
    assert stage.detail == "1 finding, 1 check matched"


@pytest.mark.parametrize(("share", "total", "agrees"), [(24, 240, True), (60, 225, False)])
def test_each_explicit_equation_counts_once(share: int, total: int, agrees: bool) -> None:
    text = (
        f"12 of 50 participants ({share}%).\n購買3張票，每張80元，總價共計{total}元。\n"
        f"５０人中有１２人（占{share}％）。"
    )
    report = AuditService().audit(text)
    assert not (report.findings if agrees else report.verifications)
    items = report.verifications if agrees else report.findings
    assert sorted(f.detector for f in items) == ["social.arithmetic", "social.proportion"]


def test_tax_or_unspecified_weighting_does_not_establish_an_equation() -> None:
    report = AuditService().audit(
        "每張500元採購5張椅子，含稅總價為2700元。\n12 of 50 participants (60%) after weighting."
    )
    assert not report.findings
    assert not report.verifications


def test_repeated_caption_keeps_first_source(tmp_path: Path) -> None:
    path = tmp_path / "post.json"
    caption = "We bought 12 chairs at $19 each for a total price of $250."
    path.write_text(
        f'{{"post":"Furniture purchases","captions":["{caption}", "{caption}"]}}', encoding="utf-8"
    )
    report = AuditService().audit(str(path))
    (problem,) = report.findings
    (anchor,) = problem.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.document == "caption 1"
    assert anchor.quote == caption
    assert problem.trace["computed"] == "228"


def test_bound_report_and_disclose_skipped_equations() -> None:
    text = "\n".join(
        f"購買{n}張票，每張80元，總價共計{80 * n}元。" for n in range(1, DECK_EQUATION_LIMIT + 3)
    )
    report = AuditService().audit(text)
    assert not report.findings
    assert len(report.verifications) == DECK_EQUATION_LIMIT
    assert any("social.arithmetic reached the limit" in n for n in report.notices)
