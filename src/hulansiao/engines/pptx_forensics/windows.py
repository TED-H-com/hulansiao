"""Cherry-picked measurement windows and short samples stretched to a year.

Related metrics shown side by side over different, overlapping spans (營收 3–8月, 來客數 1–9月,
會員數 1–11月) cannot be compared with each other or with a year, and each span may have been
chosen because it flatters its metric; metrics that are also given over a common span (9 月, Q3
and 1–9 月 for each) compare like for like. A figure from a few days annualised (8 天營收 96 萬，
年化 4,380 萬) extrapolates a sample that short to a whole year. Both are read from the periods
the deck states; the annualisation arithmetic is recomputed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal
from itertools import combinations, pairwise
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import Basis, EngineId, Finding, FindingTag, ImpactTier, Verdict
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck
from hulansiao.engines.pptx_forensics.facts import (
    Aspect,
    Channel,
    Fact,
    FactPeriod,
    FactTable,
    Modality,
    PeriodKey,
    block_id,
    decimal_text,
    format_value,
    plain_number,
    rounded,
    slide_name,
)
from hulansiao.engines.pptx_forensics.lexicon import METRIC_LABELS, Metric

WINDOWS: Final = "pptx.windows"
SHORT_SAMPLE: Final = "pptx.short_sample"

#: Samples up to this many days are short when they stand in for a year.
SHORT_DAYS: Final = 31
#: Days a monthly figure stands for when it is annualised.
MONTH_DAYS: Final = Decimal("30.4")
_DAYS_IN_YEAR: Final = Decimal(365)


def _month_window(fact: Fact) -> tuple[int, int] | None:
    period = fact.period
    if period is None or period.days is not None or not period.window:
        return None
    if period.start_month is None or period.end_month is None:
        return None
    return period.start_month, period.end_month


def window_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    by_slide: dict[int, list[Fact]] = defaultdict(list)
    for fact in facts.facts:
        if (
            fact.shown
            and fact.channel in {Channel.SLIDE, Channel.TABLE}
            and fact.modality is Modality.ACTUAL
            and _month_window(fact) is not None
        ):
            by_slide[fact.slide_index].append(fact)
    findings: list[Finding] = []
    for index, candidates in sorted(by_slide.items()):
        spans: dict[Metric, dict[PeriodKey, FactPeriod]] = defaultdict(dict)
        for fact in candidates:
            if fact.period is not None:
                spans[fact.metric][fact.period.key] = fact.period
        # Metrics given over a common window (9 月, Q3 and 1–9 月 for each) compare like for like.
        apart = {
            metric
            for a, b in combinations(sorted(spans), 2)
            if _apart(spans[a], spans[b])
            for metric in (a, b)
        }
        if not apart:
            continue
        reported = [f for f in candidates if f.metric in apart]
        findings.append(_window_finding(deck, index, reported, [spans[m] for m in sorted(apart)]))
    return findings


def _apart(first: Mapping[PeriodKey, FactPeriod], second: Mapping[PeriodKey, FactPeriod]) -> bool:
    """Two metrics with no window in common, measured over windows that overlap."""
    if first.keys() & second.keys():
        return False
    return any(_overlap(a, b) for a in first.values() for b in second.values())


def _overlap(first: FactPeriod, second: FactPeriod) -> bool:
    """Both are month spans of the same year that share at least one month."""
    if (first.year, first.relative) != (second.year, second.relative):
        return False
    a1, a2, b1, b2 = first.start_month, first.end_month, second.start_month, second.end_month
    if a1 is None or a2 is None or b1 is None or b2 is None:
        return False
    return a1 <= b2 and b1 <= a2


def _window_finding(
    deck: Deck,
    index: int,
    candidates: list[Fact],
    per_metric: Sequence[Mapping[PeriodKey, FactPeriod]],
) -> Finding:
    name = slide_name(deck, index)
    windows = sorted({w for f in candidates if (w := _month_window(f)) is not None})
    # Metrics given over the same windows count once (營收 and 毛利率 for Q3 and 1–9 月).
    groups = len({frozenset(spans) for spans in per_metric})
    shared = any(a.keys() & b.keys() for a, b in combinations(per_metric, 2))
    spread = (
        "Some of these metrics share no span of months, so they cannot all be compared"
        if shared
        else "Each figure covers a different span of months, so they cannot be compared"
    )
    ordered = sorted(candidates, key=lambda f: (_month_window(f) or (0, 0), f.metric.value))
    spans = [f"{f.label} {f.raw} over {_span(f.period)}" for f in ordered]
    labels = ", ".join(_span(f.period) for f in _first_per_window(ordered))
    evidence = list(dict.fromkeys(f.anchor for f in ordered))
    spans_text: list[JsonValue] = [f"{start}-{end}" for start, end in windows]
    metric_names: list[JsonValue] = []
    metric_names.extend(sorted({f.metric.value for f in ordered}))
    return make_finding(
        engine=EngineId.PPTX,
        detector=WINDOWS,
        title=f"Slide {index} measures related metrics over {len(windows)} different windows: "
        f"{labels}",
        claim_text="; ".join(f.context for f in ordered),
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.CHERRY_PICKED,
        basis=Basis.DETERMINISTIC,
        confidence=0.9 if groups >= 3 else 0.75,
        explanation=(
            f"{name.capitalize()} reports " + "; ".join(spans) + f". {spread} with each other "
            "or with a full year, and a span can be chosen because it flatters its metric. Ask "
            "for the same metrics over one common period."
        ),
        evidence=evidence,
        claim_anchors=evidence[:1],
        tags=[FindingTag.CHERRY_PICKED_WINDOW],
        trace={"windows": spans_text, "metrics": metric_names},
        key=f"{index}|{windows}",
    )


def _first_per_window(facts: list[Fact]) -> list[Fact]:
    seen: dict[tuple[int, int] | None, Fact] = {}
    for fact in facts:
        seen.setdefault(_month_window(fact), fact)
    return list(seen.values())


def _span(period: FactPeriod | None) -> str:
    if period is None:
        return "an unstated period"
    return f"{period.raw.strip()} ({period.label()})" if period.raw.strip() else period.label()


def short_sample_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    findings: list[Finding] = []
    annualized = [f for f in facts.facts if "annualized" in f.qualifiers and f.shown]
    samples = [
        f
        for f in facts.facts
        if f.shown and "annualized" not in f.qualifiers and _sample_days(f) is not None
    ]
    by_block: dict[tuple[int, str], list[Fact]] = defaultdict(list)
    for sample in samples:
        by_block[(sample.slide_index, sample.block)].append(sample)
    previous: dict[str, str] = {}
    for slide in deck.slides:
        if slide.part.startswith("page:"):
            for before, after in pairwise(slide.blocks):
                previous[block_id(slide.part, after.xpath)] = block_id(slide.part, before.xpath)
    for annual in annualized:
        matches = [
            s
            for s in by_block.get((annual.slide_index, annual.block), [])
            if s.metric is annual.metric and s.aspect is Aspect.LEVEL and s.comparable(annual)
        ]
        if matches:
            findings.append(_annualized_finding(deck, matches[0], annual))
        elif annual.block in previous:
            # PDF line breaks can separate a sample from the annualized figure.
            # Require a single comparable amount immediately above and matching math.
            candidates = by_block.get((annual.slide_index, previous[annual.block]), [])
            if len(candidates) != 1:
                continue
            sample = candidates[0]
            if (
                sample.metric is annual.metric
                and sample.aspect is Aspect.LEVEL
                and sample.entity == annual.entity
                and sample.comparable(annual)
            ):
                finding = _annualized_finding(deck, sample, annual)
                if finding.trace["arithmetic_matches"]:
                    findings.append(finding)
    used = {(f.slide_index, f.block) for f in annualized}
    for sample in samples:
        period = sample.period
        daily = period is not None and period.days is not None
        if (
            daily
            and sample.aspect is Aspect.CHANGE
            and (sample.slide_index, sample.block) not in used
        ):
            findings.append(_short_change_finding(deck, sample))
    return findings


def _sample_days(fact: Fact) -> Decimal | None:
    period = fact.period
    if period is not None and period.days is not None and period.days <= SHORT_DAYS:
        return Decimal(period.days)
    if "monthly" in fact.qualifiers:
        return MONTH_DAYS
    return None


def _annualized_finding(deck: Deck, sample: Fact, annual: Fact) -> Finding:
    days = _sample_days(sample) or MONTH_DAYS
    monthly = days == MONTH_DAYS
    expected = sample.value * 12 if monthly else sample.value * _DAYS_IN_YEAR / days
    factor = "× 12" if monthly else f"× 365 / {plain_number(days, 0)}"
    matches = abs(expected - annual.value) <= max(
        annual.precision + sample.precision * (12 if monthly else _DAYS_IN_YEAR / days),
        abs(annual.value) * Decimal("0.01"),
    )
    arithmetic = (
        f"{sample.shows()} {factor} = {format_value(expected, sample)}, which is the figure shown"
        if matches
        else f"{sample.shows()} {factor} would be {format_value(expected, sample)}; the slide "
        f"shows {annual.shows()}"
    )
    span = "one month" if monthly else f"{plain_number(days, 0)} days"
    return make_finding(
        engine=EngineId.PPTX,
        detector=SHORT_SAMPLE,
        title=f"Slide {sample.slide_index} extrapolates {span} of "
        f"{METRIC_LABELS[sample.metric]} to a full year",
        claim_text=annual.context,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.CHERRY_PICKED,
        basis=Basis.DETERMINISTIC,
        confidence=0.85,
        explanation=(
            f"{slide_name(deck, sample.slide_index).capitalize()} states {sample.raw} over "
            f"{span} and an annualised {annual.raw}: {arithmetic}. A sample that short (often a "
            "launch or a promotion) does not show what a full year earns; ask for results over a "
            "longer period."
        ),
        evidence=list(dict.fromkeys([sample.anchor, annual.anchor])),
        claim_anchors=[annual.anchor],
        tags=[FindingTag.SHORT_SAMPLE],
        trace={
            "sample_days": float(days),
            "sample_value": decimal_text(sample.value),
            "annualized_value": decimal_text(annual.value),
            "recomputed": decimal_text(rounded(expected)),
            "arithmetic_matches": matches,
        },
        key=f"{annual.block}|{annual.raw}",
    )


def _short_change_finding(deck: Deck, sample: Fact) -> Finding:
    days = _sample_days(sample) or MONTH_DAYS
    span = "one month" if days == MONTH_DAYS else f"{plain_number(days, 0)} days"
    return make_finding(
        engine=EngineId.PPTX,
        detector=SHORT_SAMPLE,
        title=f"Slide {sample.slide_index} reports a change in "
        f"{METRIC_LABELS[sample.metric]} measured over {span}",
        claim_text=sample.context,
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.CHERRY_PICKED,
        basis=Basis.DETERMINISTIC,
        confidence=0.7,
        explanation=(
            f"{slide_name(deck, sample.slide_index).capitalize()} states {sample.raw} measured "
            f"over {span}. A change over so short a window says little about the trend; ask "
            "for the same measure over a quarter or a year."
        ),
        evidence=[sample.anchor],
        claim_anchors=[sample.anchor],
        tags=[FindingTag.SHORT_SAMPLE],
        trace={"sample_days": float(days), "value": decimal_text(sample.value)},
        key=f"{sample.block}|{sample.raw}",
    )
