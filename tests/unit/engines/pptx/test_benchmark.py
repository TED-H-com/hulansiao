"""Benchmark inflation: a per-store target far above the reference the deck cites."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Basis, Finding, FindingTag, ImpactTier, Verdict
from hulansiao.engines.pptx_forensics.benchmark import BENCHMARK, benchmark_findings
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao_testkit.decks import SlideSpec, build_deck

STORES = SlideSpec("門市", table=(("門市", "狀態"), ("松丘本店", "營運中"), ("河灣店", "營運中")))


def _audit(*specs: SlideSpec) -> list[Finding]:
    deck = read_deck(build_deck(list(specs)))
    return benchmark_findings(deck, extract_facts(deck, today=date(2026, 12, 30)))


def test_new_store_target_against_a_named_benchmark_store() -> None:
    (finding,) = _audit(
        SlideSpec(
            "2026 展店計畫",
            body="2026 年預計新開 4 家門市\n新店首年目標月營收 320 萬元\n"
            "對標門市：松丘本店月營收 100 萬元",
        ),
        STORES,
    )
    assert finding.detector == BENCHMARK
    assert finding.title == (
        "Slide 1: the new-store monthly revenue target is 3.2x the cited benchmark (320萬 vs 100萬)"
    )
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.UNVERIFIED_BOAST,
        Basis.DETERMINISTIC,
        0.9,
    )
    assert finding.claim.impact is ImpactTier.QUANTITATIVE_METRIC
    assert finding.tags == (FindingTag.BENCHMARK_INFLATION,)
    assert finding.trace == {
        "metric": "revenue",
        "target": "3200000",
        "reference": "1000000",
        "ratio": 3.2,
        "stated_multiple": None,
    }
    assert "cites 松丘本店 at 100 萬元" in finding.explanation
    assert len(finding.evidence) == 2


def test_a_multiple_stated_on_the_slide_is_quoted() -> None:
    (finding,) = _audit(
        SlideSpec(
            "2026 展店計畫",
            body="新店首年目標月營收 320 萬元，為對標門市的 3.2 倍\n"
            "對標門市：松丘本店月營收 100 萬元",
        )
    )
    assert finding.trace["stated_multiple"] == "3.2"
    assert "The slide itself states a multiple of 3.2 倍." in finding.explanation


def test_industry_average_per_store_reference() -> None:
    (finding,) = _audit(
        SlideSpec("2026 展店計畫", body="單店目標月營收 300 萬元\n業界平均單店月營收 120 萬元")
    )
    assert finding.title.startswith("Slide 1: the per-store monthly revenue target is 2.5x")


def test_smaller_gaps_and_other_cadences() -> None:
    (moderate,) = _audit(
        SlideSpec(
            "2026 展店計畫", body="新店首年目標月營收 180 萬元\n對標門市：松丘本店月營收 100 萬元"
        )
    )
    assert moderate.confidence == 0.8
    assert not _audit(
        SlideSpec(
            "2026 展店計畫", body="新店首年目標月營收 120 萬元\n對標門市：松丘本店月營收 100 萬元"
        )
    )
    assert not _audit(
        SlideSpec(
            "2026 展店計畫", body="新店首年目標月營收 320 萬元\n對標門市：松丘本店年營收 1,200 萬元"
        )
    )
    assert not _audit(
        SlideSpec("2026 展店計畫", body="新店首年目標月營收 320 萬元"),
        SlideSpec("對標", body="對標門市：松丘本店月營收 100 萬元"),
    )


def test_a_vanishing_reference_gives_a_ratio_in_e_notation() -> None:
    (finding,) = _audit(
        SlideSpec(
            "展店計畫",
            body="新店目標月營收 900,000,000 萬\n對標門市月營收 0.00000000000000000001 萬",
        )
    )
    assert "is 9.000e+28x the cited benchmark" in finding.title
    assert finding.trace["ratio"] == 9e28


def test_a_listed_store_is_a_reference_and_a_store_named_in_a_sentence_is_not() -> None:
    body = "松丘本店 2025 年月營收 100 萬元\n新店首年目標月營收 320 萬元"
    (finding,) = _audit(SlideSpec("門市營運", body=body), STORES)
    assert "cites 松丘本店 at 100 萬元" in finding.explanation
    assert not _audit(SlideSpec("門市營運", body=body))
    assert not _audit(
        SlideSpec("門市營運", body="社區小店河灣店月營收 50 萬元；新開旗艦店目標月營收 300 萬元")
    )
