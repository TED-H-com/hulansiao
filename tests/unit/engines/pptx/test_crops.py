"""Cropped pictures: the full image stays in the file while part of it is hidden."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Basis, Finding, FindingTag, SlideAnchor, Verdict
from hulansiao.engines.pptx_forensics.crops import CROP, crop_findings
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao_testkit.decks import SlideSpec, build_deck


def _audit(spec: SlideSpec) -> list[Finding]:
    deck = read_deck(build_deck([spec]))
    return crop_findings(deck, extract_facts(deck, today=date(2026, 12, 30)))


def test_cropped_chart_screenshot() -> None:
    (finding,) = _audit(SlideSpec("營運", cropped_picture=True, picture_name="營收圖表截圖"))
    assert finding.detector == CROP
    assert finding.title == "Slide 1: picture '營收圖表截圖' is cropped (25% from the left)"
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.CHERRY_PICKED,
        Basis.PROBABILISTIC,
        0.6,
    )
    assert finding.tags == (FindingTag.HIDDEN_CONTENT,)
    (anchor,) = finding.evidence
    assert isinstance(anchor, SlideAnchor)
    assert anchor.xpath is not None
    assert anchor.xpath.endswith("/p:blipFill/a:srcRect")
    assert anchor.quote == "營收圖表截圖: srcRect crops 25% from the left"
    assert finding.trace["crop_left"] == 0.25
    assert finding.trace["data_like"] is True
    assert "ppt/media/" in finding.explanation


def test_other_pictures_count_only_on_slides_with_figures() -> None:
    (weak,) = _audit(SlideSpec("營運", body="2025 年營收 3,800 萬元", cropped_picture=True))
    assert weak.confidence == 0.45
    assert weak.trace["data_like"] is False
    assert not _audit(SlideSpec("團隊", body="We like hiking", cropped_picture=True))
