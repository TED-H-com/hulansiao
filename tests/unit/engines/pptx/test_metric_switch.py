"""Metric switch: one figure labelled company revenue in one place and GMV in another."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Finding, FindingTag
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao.engines.pptx_forensics.metric_switch import METRIC_SWITCH, metric_switch_findings
from hulansiao_testkit.decks import SlideSpec, build_deck


def _audit(*specs: SlideSpec) -> list[Finding]:
    deck = read_deck(build_deck(list(specs)))
    return metric_switch_findings(deck, extract_facts(deck, today=date(2026, 12, 30)))


def test_one_figure_labelled_revenue_and_gmv() -> None:
    (finding,) = _audit(
        SlideSpec("2025 成果", body="2025 年營收 3,800 萬元"),
        SlideSpec("市場地位", body="2025 年 GMV 3,800 萬元"),
    )
    assert finding.detector == METRIC_SWITCH
    assert finding.title == (
        "The same 2025 figure (3,800萬) is labelled revenue on slide 1 and GMV on slide 2"
    )
    assert finding.tags == (FindingTag.METRIC_SWITCH,)
    assert finding.trace == {"period": "2025", "revenue": "38000000", "gmv": "38000000"}


def test_distinct_or_undated_figures_are_not_a_switch() -> None:
    assert not _audit(SlideSpec("2025 成果", body="2025 年營收 3,800 萬元，GMV 3,800 萬元"))
    assert not _audit(
        SlideSpec("2025 成果", body="2025 年營收 3,800 萬元"),
        SlideSpec("市場地位", body="2025 年 GMV 5,200 萬元"),
    )
    assert not _audit(
        SlideSpec("成果", body="營收 3,800 萬元"), SlideSpec("市場地位", body="GMV 3,800 萬元")
    )
