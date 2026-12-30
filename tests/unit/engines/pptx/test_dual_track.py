"""Slide versus speaker notes: the same metric and period stated twice."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Basis, Finding, FindingTag, ImpactTier, SlideAnchor, Verdict
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.dual_track import (
    DUAL_TRACK,
    dual_track_findings,
    representative,
)
from hulansiao.engines.pptx_forensics.facts import Channel, extract_facts
from hulansiao_testkit.decks import SlideSpec, build_deck


def _audit(*specs: SlideSpec) -> list[Finding]:
    deck = read_deck(build_deck(list(specs)))
    return dual_track_findings(deck, extract_facts(deck, today=date(2026, 12, 30)))


def test_notes_revenue_below_the_slide_is_a_material_omission() -> None:
    (finding,) = _audit(
        SlideSpec(
            "2025 年營運成果",
            body="2025 年營收 NT$3,800 萬",
            notes="2025 年經會計師核算的營收為 2,950 萬元。",
        )
    )
    assert finding.detector == DUAL_TRACK
    assert finding.title == "Slide 1 and its notes disagree on revenue: 3,800萬 vs 2,950萬"
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.INTERNAL_CONTRADICTION,
        Basis.DETERMINISTIC,
        0.95,
    )
    assert finding.claim.impact is ImpactTier.CORE_THESIS
    assert finding.claim.text == "2025 年營收 NT$3,800 萬"
    assert set(finding.tags) == {
        FindingTag.SLIDE_NOTES_CONTRADICTION,
        FindingTag.CRITICAL_OMISSION,
    }
    slide, notes = finding.evidence
    assert isinstance(slide, SlideAnchor)
    assert isinstance(notes, SlideAnchor)
    assert slide.part == "ppt/slides/slide1.xml"
    assert notes.part.startswith("ppt/notesSlides/")
    assert notes.quote == "2025 年經會計師核算的營收為 2,950 萬元。"
    assert finding.trace["slide_value"] == "38000000"
    assert finding.trace["notes_value"] == "29500000"
    assert finding.trace["difference"] == "-8500000"
    assert finding.trace["material_omission"] is True
    assert "corrected or audited" in finding.explanation
    assert "850萬 (22.4% of the slide figure)" in finding.explanation


def test_same_figure_within_rounding_is_not_reported() -> None:
    assert not _audit(
        SlideSpec("2025 年營運成果", body="2025 年營收 3,800 萬", notes="營收約 3,800 萬元")
    )


def test_more_favourable_notes_figure_is_a_plain_contradiction() -> None:
    (finding,) = _audit(
        SlideSpec("2025 年營運成果", body="2025 年營收 3,800 萬", notes="營收 4,100 萬元")
    )
    assert finding.tags == (FindingTag.SLIDE_NOTES_CONTRADICTION,)
    assert finding.claim.impact is ImpactTier.QUANTITATIVE_METRIC
    assert finding.confidence == 0.9  # the notes inherit the year from the slide title


def test_figures_without_any_period_get_lower_confidence() -> None:
    (finding,) = _audit(SlideSpec("營運成果", body="營收 3,800 萬", notes="營收 3,000 萬元"))
    assert finding.confidence == 0.75
    assert "with no period stated on either" in finding.explanation


def test_higher_debt_in_the_notes_is_the_less_favourable_figure() -> None:
    (finding,) = _audit(
        SlideSpec("2025 財務", body="2025 年負債 500 萬元", notes="2025 年負債合計 2,100 萬元")
    )
    assert FindingTag.CRITICAL_OMISSION in finding.tags
    assert finding.trace["metric"] == "debt"


def test_debt_free_slide_with_loans_in_the_notes() -> None:
    (finding,) = _audit(
        SlideSpec("財務", body="零負債經營", notes="銀行貸款 1,500 萬元，負債合計 2,100 萬元")
    )
    assert finding.title == 'Slide 1 says "零負債"; its notes record debt'
    assert (finding.basis, finding.confidence) == (Basis.DETERMINISTIC, 0.9)
    assert finding.trace["notes_value"] == "21000000"
    assert finding.claim.text == "零負債經營"
    claim, disclosure = finding.evidence
    assert isinstance(claim, SlideAnchor)
    assert isinstance(disclosure, SlideAnchor)
    assert claim.quote == "零負債經營"
    assert disclosure.quote == "銀行貸款 1,500 萬元，負債合計 2,100 萬元"


def test_notes_wording_alone_is_probabilistic() -> None:
    (finding,) = _audit(SlideSpec("財務", body="零負債經營", notes="目前仍有負債，正在協商"))
    assert (finding.basis, finding.confidence) == (Basis.PROBABILISTIC, 0.75)
    assert finding.trace["notes_value"] is None


def test_profit_and_closure_claims_are_checked_against_the_notes() -> None:
    (loss,) = _audit(SlideSpec("2025 獲利", body="已獲利", notes="2025 年淨利 -320 萬元"))
    assert loss.title == 'Slide 1 says "已獲利"; its notes record losses'
    assert loss.trace["notes_value"] == "-3200000"
    (closing,) = _audit(SlideSpec("展店", body="目前無關店計畫", notes="2026 年預計關閉 1 家門市"))
    assert closing.title == 'Slide 1 says "無關店"; its notes record store closures'
    (named,) = _audit(
        SlideSpec("展店", body="目前無關店計畫", notes="河灣店預計 2026/03 關閉"),
        SlideSpec("門市", table=(("門市", "狀態"), ("松丘本店", "營運中"), ("河灣店", "營運中"))),
    )
    assert named.basis is Basis.PROBABILISTIC


def test_unrelated_notes_and_other_slides_are_ignored() -> None:
    assert not _audit(SlideSpec("財務", body="零負債經營", notes="我們很重視財務紀律"))
    assert not _audit(
        SlideSpec("2025 年營運成果", body="2025 年營收 3,800 萬"),
        SlideSpec("備註", notes="2025 年營收 2,950 萬元"),
    )


def test_representative_prefers_corrected_figures() -> None:
    deck = read_deck(
        build_deck(
            [
                SlideSpec(
                    "2025",
                    notes="營收 3,800 萬元。經會計師核算的營收為 2,950 萬元。營收 3,100 萬元",
                )
            ]
        )
    )
    facts = extract_facts(deck, today=date(2026, 12, 30))
    noted = [f for f in facts.facts if f.channel is Channel.NOTES]
    assert len(noted) == 3
    chosen = representative(noted)
    assert chosen is not None
    assert chosen.raw == "2,950 萬元"
    plain = [f for f in noted if f is not chosen]
    assert representative(plain) is None
    assert representative([]) is None


def test_figures_far_apart_in_magnitude_are_still_compared() -> None:
    (finding,) = _audit(
        SlideSpec(
            "2025 成果",
            body="2025 年營收 0.00000000000000000001 萬元",
            notes="2025 年營收 900,000,000,000 萬元",
        )
    )
    assert finding.trace["relative_difference"] == 9e31
    assert "(9.000e+33% of the slide figure)" in finding.explanation
