"""Growth checks on pasted text, manually checked scan excerpts and captions."""

from pathlib import Path

import pytest

from hulansiao.core.models import EngineId, TextSpanAnchor, Verdict
from hulansiao.engines.equations import DECK_EQUATION_LIMIT
from hulansiao.service.audit import AuditService


def test_check_changes_in_confirmed_text_with_original_offsets() -> None:
    text = (
        "[OCR 摘錄 第 1 頁]\n營收從１００萬增加至１２０萬，成長率５０％。\n"
        "Orders grew from 300 to 330, up 10%."
    )
    report = AuditService().audit(text)
    (bad,) = report.findings
    (good,) = report.verifications
    assert bad.verdict is Verdict.INTERNAL_CONTRADICTION
    assert bad.trace["computed"] == "20"
    assert bad.trace["stated"] == "50"
    assert bad.claim.text == "從１００萬增加至１２０萬，成長率５０％"
    assert good.verdict is Verdict.VERIFIED
    assert good.trace["computed"] == "10"
    for item in (bad, good):
        assert item.engine is EngineId.SOCIAL
        assert item.detector == "social.change"
        (anchor,) = item.evidence
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.document == "post"
        assert text[anchor.start : anchor.end] == anchor.quote == item.claim.text
    stage = next(s for s in report.stages if s.name == "social.change")
    assert stage.detail == "1 finding, 1 check matched"


def test_caption_direction_uses_the_first_occurrence(tmp_path: Path) -> None:
    path = tmp_path / "post.json"
    caption = "Sales fell from $200 to $300."
    path.write_text(
        f'{{"post":"Store update","captions":["{caption}", "{caption}"]}}', encoding="utf-8"
    )
    (bad,) = AuditService().audit(str(path)).findings
    assert bad.detector == "social.change"
    assert bad.trace["reason"] == "direction"
    (anchor,) = bad.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.document == "caption 1"
    assert caption[anchor.start : anchor.end] == anchor.quote == "fell from $200 to $300"


@pytest.mark.parametrize(
    "text",
    [
        "預估明年營收從100萬元增加至120萬元，成長率50%。",
        "Projected sales rose from $100 to $120, a 50% increase.",
        "營收從2022年的100萬元增至2025年的120萬元，年增率50%。",
        "Revenue grew from US$100 to NT$120, up 50%.",
    ],
)
def test_uncertain_or_noncomparable_changes_do_not_affect_score(text: str) -> None:
    report = AuditService().audit(text)
    assert not report.findings
    assert not report.verifications


def test_growth_and_separate_conflicting_statements() -> None:
    report = AuditService().audit(
        "營收4,800萬元。營收3,900萬元。另有銷量從100件增加至120件，成長率50%。"
    )
    assert sorted(f.detector for f in report.findings) == [
        "social.change",
        "social.internal_contradiction",
    ]


def test_bound_growth_checks_and_report_limit() -> None:
    text = "\n".join(
        f"Group {n} grew from {n} to {2 * n}, up 100%." for n in range(1, DECK_EQUATION_LIMIT + 3)
    )
    report = AuditService().audit(text)
    assert not report.findings
    assert len(report.verifications) == DECK_EQUATION_LIMIT
    assert any("social.change reached the limit" in n for n in report.notices)
