"""Slide versus speaker notes: the same metric and period stated twice."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hulansiao.core.models import (
    Basis,
    Finding,
    FindingTag,
    ImpactTier,
    ReportLabel,
    Severity,
    SlideAnchor,
    Verdict,
)
from hulansiao.core.ports import FixedClock
from hulansiao.core.scoring import compute_score
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pptx_forensics import PptxEngine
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


# A store, channel, customer or product line in the notes is part of the slide's total.
FINANCIALS_EN = "2025 revenue: NT$12M, gross margin 45%."
FINANCIALS_ZH = "2025 年營收 1,200 萬元，毛利率 45%。"
PARTS = [
    (FINANCIALS_EN, "Online channel revenue in 2025: NT$3M; retail made up the rest."),
    (FINANCIALS_EN, "Revenue from the online channel in 2025: NT$3M."),
    (FINANCIALS_EN, "Our first store generated NT$5M of revenue in 2025."),
    (FINANCIALS_EN, "Our biggest customer contributed NT$2M of 2025 revenue."),
    (FINANCIALS_EN, "Export revenue in 2025: NT$4M."),
    (FINANCIALS_ZH, "其中線上通路 2025 年營收 300 萬元，其餘為門市。"),
    (FINANCIALS_ZH, "其中外銷營收 2025 年為 400 萬元。"),
]


@pytest.mark.parametrize(("body", "notes"), PARTS)
def test_a_part_of_the_total_in_the_notes_is_not_a_confirmed_omission(
    body: str, notes: str
) -> None:
    findings = _audit(SlideSpec("Lanternfield Teas 2025", body=body, notes=notes))
    assert not [f for f in findings if f.confirmed]
    assert not [f for f in findings if FindingTag.CRITICAL_OMISSION in f.tags]


@pytest.mark.parametrize(
    "notes",
    [
        "Export revenue in 2025: NT$4M.",
        "Subscription revenue in 2025 reached NT$4M.",
        "2025 年外銷營收 400 萬元。",
    ],
)
def test_a_smaller_uncorrected_notes_figure_is_reported_for_review(notes: str) -> None:
    body = FINANCIALS_ZH if notes.startswith("2025 年") else FINANCIALS_EN
    (finding,) = _audit(SlideSpec("Lanternfield Teas 2025", body=body, notes=notes))
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.INTERNAL_CONTRADICTION,
        Basis.DETERMINISTIC,
        0.75,
    )
    assert finding.tags == (FindingTag.SLIDE_NOTES_CONTRADICTION,)
    assert finding.claim.impact is ImpactTier.QUANTITATIVE_METRIC
    assert finding.severity is Severity.HIGH
    assert finding.trace["material_omission"] is False
    assert "may be part of the slide figure" in finding.explanation


@pytest.mark.parametrize("notes", [PARTS[0][1], PARTS[4][1]])
def test_an_honest_financial_deck_with_a_part_in_the_notes_keeps_no_floor(
    notes: str, tmp_path: Path
) -> None:
    deck = build_deck(
        [
            SlideSpec("Lanternfield Teas", body="Cold-brew tea for offices"),
            SlideSpec("Financials", body=FINANCIALS_EN, notes=notes),
        ]
    )
    clock = FixedClock(datetime(2026, 12, 30, 12, tzinfo=UTC))
    result = PptxEngine().analyze_bytes(deck, "deck.pptx", EngineContext(tmp_path, clock=clock))
    assert ReportLabel.FINANCIAL_DECK in result.labels
    assert not [f for f in result.findings if f.confirmed]
    assert not compute_score(result.findings, result.labels).floors


def test_a_smaller_notes_figure_stated_as_the_total_is_still_an_omission() -> None:
    (finding,) = _audit(
        SlideSpec("2025 年成果", body="2025 年營收 3,800 萬元", notes="2025 年總營收 2,950 萬元")
    )
    assert finding.confirmed
    assert FindingTag.CRITICAL_OMISSION in finding.tags
    assert "may be part of" not in finding.explanation


TOTAL_ZH = "2025 年營收 3,800 萬元\n毛利率 45%"


@pytest.mark.parametrize(
    ("body", "notes"),
    [
        (TOTAL_ZH, "其中松丘旗艦店 2025 年營收 2,000 萬元，是最重要的據點。"),
        (TOTAL_ZH, "松丘旗艦店：2025 年營收 2,000 萬元"),
        (TOTAL_ZH, "旗艦店河灣店 2025 年營收 1,500 萬元，占全公司四成。"),
        (TOTAL_ZH, "電商通路在 2025 年的營收為 1,200 萬元。"),
        (TOTAL_ZH, "其中外銷營收 2025 年為 400 萬元。"),
        ("2025 revenue NT$ 38M", "Of the 2025 revenue, the online channel contributed NT$ 12M."),
        (FINANCIALS_EN, "Online channel revenue in 2025: NT$3M; retail made up the rest."),
        (FINANCIALS_EN, "Revenue from the online channel in 2025: NT$3M."),
        (FINANCIALS_EN, "Our biggest customer contributed NT$2M of 2025 revenue."),
    ],
)
def test_a_store_or_channel_figure_in_the_notes_is_not_compared_with_the_total(
    body: str, notes: str
) -> None:
    assert not _audit(SlideSpec("2025 年營運成果", body=body, notes=notes))


def test_the_same_store_on_the_slide_and_in_the_notes_is_still_compared() -> None:
    (finding,) = _audit(
        SlideSpec(
            "2025 年營運成果",
            body="松丘旗艦店 2025 年營收 2,000 萬元",
            notes="松丘旗艦店 2025 年實際營收 1,600 萬元",
        )
    )
    assert (
        finding.title
        == "Slide 1 and its notes disagree on revenue (松丘旗艦店): 2,000萬 vs 1,600萬"
    )
    assert finding.confirmed
