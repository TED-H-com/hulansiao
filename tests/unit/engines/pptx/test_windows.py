"""Cherry-picked month windows and short samples stretched to a year."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Basis, Finding, FindingTag, ImpactTier, Verdict
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao.engines.pptx_forensics.windows import (
    SHORT_SAMPLE,
    WINDOWS,
    short_sample_findings,
    window_findings,
)
from hulansiao_testkit.decks import SlideSpec, build_deck


def _audit(*specs: SlideSpec) -> list[Finding]:
    deck = read_deck(build_deck(list(specs)))
    facts = extract_facts(deck, today=date(2026, 12, 30))
    return [*window_findings(deck, facts), *short_sample_findings(deck, facts)]


def test_three_overlapping_windows_on_one_slide() -> None:
    (finding,) = _audit(
        SlideSpec(
            "2025 年營運亮點",
            body="2025 年 3–8 月營收成長 85%\n1–9 月來客數 12 萬人次\n1–11 月會員數成長 3.2 倍",
        )
    )
    assert finding.detector == WINDOWS
    assert finding.title == (
        "Slide 1 measures related metrics over 3 different windows: 1–9 月 (Jan–Sep 2025), "
        "1–11 月 (Jan–Nov 2025), 2025 年 3–8 月 (Mar–Aug 2025)"
    )
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.CHERRY_PICKED,
        Basis.DETERMINISTIC,
        0.9,
    )
    assert finding.tags == (FindingTag.CHERRY_PICKED_WINDOW,)
    assert finding.trace == {
        "windows": ["1-9", "1-11", "3-8"],
        "metrics": ["customers", "members", "revenue"],
    }
    assert len(finding.evidence) == 3


def test_two_windows_are_reported_with_less_confidence() -> None:
    (finding,) = _audit(
        SlideSpec("2025 年營運亮點", body="2025 年 3–8 月營收成長 85%\n1–9 月來客數 12 萬人次")
    )
    assert finding.confidence == 0.75


def test_adjacent_or_shared_windows_are_not_cherry_picking() -> None:
    assert not _audit(
        SlideSpec("2025 年營運亮點", body="2025 年 1–6 月營收 1,200 萬元\n7–12 月來客數 12 萬人次")
    )
    assert not _audit(
        SlideSpec(
            "2025 年營運亮點", body="2025 年 1–6 月營收 1,200 萬元\n2025 年 1–6 月毛利 600 萬元"
        )
    )


def test_annualized_short_sample_with_matching_arithmetic() -> None:
    (finding,) = _audit(SlideSpec("快閃店", body="8 天快閃活動營收 96 萬元，年化 4,380 萬元"))
    assert finding.detector == SHORT_SAMPLE
    assert finding.title == "Slide 1 extrapolates 8 days of revenue to a full year"
    assert finding.tags == (FindingTag.SHORT_SAMPLE,)
    assert finding.trace["recomputed"] == "43800000"
    assert finding.trace["arithmetic_matches"] is True
    assert "96萬 × 365 / 8 = 4,380萬, which is the figure shown" in finding.explanation


def test_annualized_figure_that_does_not_follow_from_the_sample() -> None:
    (finding,) = _audit(SlideSpec("快閃店", body="8 天快閃活動營收 96 萬元，年化 5,000 萬元"))
    assert finding.trace["arithmetic_matches"] is False
    assert "would be 4,380萬; the slide shows 5,000萬" in finding.explanation


def test_one_month_times_twelve() -> None:
    (finding,) = _audit(SlideSpec("新店", body="開幕首月營收 120 萬元，年化營收 1,440 萬元"))
    assert finding.title == "Slide 1 extrapolates one month of revenue to a full year"
    assert "120萬 × 12 = 1,440萬" in finding.explanation


def test_change_over_a_few_days() -> None:
    (finding,) = _audit(SlideSpec("活動", body="7 天會員數成長 40%"))
    assert finding.title == "Slide 1 reports a change in members measured over 7 days"
    assert finding.claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert finding.confidence == 0.7
