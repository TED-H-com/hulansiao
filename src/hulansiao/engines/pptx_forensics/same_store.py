"""Same-store illusion: total growth that comes from opening stores while comparable sales fall.

"營收年增 85%" next to a store count that went from 1 to 2 and a same-store figure of -48%
means the headline growth is the added store, not the business getting better. The detector
needs all three from the deck itself: a positive growth claim, a store count that changed, and
a negative same-store figure for the claim's year; when the revenue levels are stated too it
recomputes how much of the latest year comes from the comparable store and from the added ones.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    SlideAnchor,
    TableCellAnchor,
    Verdict,
)
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck
from hulansiao.engines.pptx_forensics.dual_track import representative
from hulansiao.engines.pptx_forensics.facts import (
    Aspect,
    Fact,
    FactTable,
    Modality,
    PeriodKey,
    decimal_text,
    format_value,
    plain_number,
    rounded,
    slide_name,
    where,
)
from hulansiao.engines.pptx_forensics.lexicon import METRIC_LABELS, Metric

SAME_STORE: Final = "pptx.same_store"
GROWTH_METRICS: Final = frozenset({Metric.REVENUE, Metric.GMV})


def _year(fact: Fact) -> int | None:
    period = fact.period
    if period is None or period.window:
        return None
    return period.year


def _plain(fact: Fact) -> bool:
    """A company-wide figure: no store, segment or cadence attached."""
    return fact.entity is None and not fact.qualifiers


def _when(fact: Fact) -> PeriodKey:
    """The period a figure is stated for: a window as written (Q3, 2022 年第一季), else its year."""
    period = fact.period
    if period is None:
        return (None, None, None, None, None)
    if period.window:
        return period.key
    return (period.year, period.relative, None, None, None)


def same_store_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    actual = [f for f in facts.facts if f.modality is Modality.ACTUAL]
    same_store = [
        f for f in actual if f.metric is Metric.SAME_STORE_SALES and f.aspect is Aspect.CHANGE
    ]
    if not any(f.value < 0 for f in same_store):
        return []
    growth = [
        f
        for f in actual
        if f.shown
        and f.metric in GROWTH_METRICS
        and f.aspect is Aspect.CHANGE
        and f.value > 0
        and _plain(f)
    ]
    stores = [
        f
        for f in actual
        if f.shown and f.metric is Metric.STORES and f.aspect is Aspect.LEVEL and _plain(f)
    ]
    levels = [
        f
        for f in actual
        if f.shown and f.metric in GROWTH_METRICS and f.aspect is Aspect.LEVEL and _plain(f)
    ]
    findings: list[Finding] = []
    reported: set[tuple[Metric, int | None]] = set()
    ranked = sorted(growth, key=lambda f: (_year(f) is None, f.slide_index, f.block))
    for claim in ranked:
        change = _store_change(claim, stores)
        if change is None:
            continue
        before, after = change
        year = _year(claim) or _year(after)
        if (claim.metric, year) in reported:
            continue
        decline = _decline(same_store, claim, year)
        if decline is None:
            continue
        reported.add((claim.metric, year))
        stated = _levels(levels, claim, year)
        findings.append(_finding(deck, claim, (before, after), decline, stated))
    return findings


def _decline(figures: Sequence[Fact], claim: Fact, year: int | None) -> Fact | None:
    """The same-store decline stated for the claim's year, or None when the deck states none.

    Only figures for that year count; a claim without a year is matched only with figures stated
    for the same span (今年, Q3, or no year at all), so a decline from another year or a past
    quarter is never set against this year's growth. A company-wide figure speaks for the
    comparable base before per-store ones; a figure of zero or more among them means the base
    did not shrink.
    """
    if year is not None:
        stated = [f for f in figures if _year(f) == year]
    else:
        stated = [f for f in figures if _when(f) == _when(claim)]
    base = [f for f in stated if f.entity is None] or stated
    if not base or any(f.value >= 0 for f in base):
        return None
    return base[0]


def _store_change(claim: Fact, stores: Sequence[Fact]) -> tuple[Fact, Fact] | None:
    """(before, after) store counts behind a growth claim, or None unless stores were added.

    A paragraph on the claim's slide that states two counts (門市數 1 → 2 家) is tried first,
    the claim's own paragraph and text box before the others; otherwise counts stated for
    consecutive years anywhere in the deck are used.
    """
    paragraphs: dict[SlideAnchor | TableCellAnchor, list[Fact]] = {}
    for store in stores:
        if store.slide_index == claim.slide_index:
            paragraphs.setdefault(store.anchor, []).append(store)
    nearest = sorted(
        paragraphs.items(),
        key=lambda item: (item[0] != claim.anchor, item[1][0].block != claim.block),
    )
    for _, group in nearest:
        pair = _pair(group)
        if pair is not None:
            return pair
    by_year: dict[int, list[Fact]] = {}
    for store in stores:
        year = _year(store)
        if year is not None:
            by_year.setdefault(year, []).append(store)
    years = [_year(claim)] if _year(claim) is not None else sorted(by_year, reverse=True)
    for year in years:
        if year is None or year not in by_year or year - 1 not in by_year:
            continue
        after, before = representative(by_year[year]), representative(by_year[year - 1])
        if after is not None and before is not None and after.value > before.value:
            return before, after
    return None


def _pair(group: Sequence[Fact]) -> tuple[Fact, Fact] | None:
    """Two counts in one paragraph, in year order when the years differ, else as written."""
    values = list(dict.fromkeys(s.value for s in group))
    if len(values) != 2:
        return None
    first = next(s for s in group if s.value == values[0])
    second = next(s for s in group if s.value == values[1])
    first_year, second_year = _year(first), _year(second)
    if first_year is not None and second_year is not None and first_year > second_year:
        first, second = second, first
    return (first, second) if second.value > first.value else None


def _levels(levels: Sequence[Fact], claim: Fact, year: int | None) -> tuple[Fact, Fact] | None:
    if year is None:
        return None
    same = sorted(
        (f for f in levels if f.metric is claim.metric),
        key=lambda f: f.slide_index != claim.slide_index,
    )
    now = representative([f for f in same if _year(f) == year])
    then = representative([f for f in same if _year(f) == year - 1])
    if now is None or then is None or then.value <= 0 or not now.comparable(then):
        return None
    return then, now


def _finding(
    deck: Deck,
    claim: Fact,
    stores: tuple[Fact, Fact],
    decline: Fact,
    levels: tuple[Fact, Fact] | None,
) -> Finding:
    before, after = stores
    metric = METRIC_LABELS[claim.metric]
    counts = f"{plain_number(before.value, 0)} → {plain_number(after.value, 0)}"
    who = f" for {decline.entity}" if decline.entity else ""
    text = (
        f"{where(deck, claim).capitalize()} reports {metric} growth of {claim.raw}. The store "
        f"count went from {plain_number(before.value, 0)} to {plain_number(after.value, 0)} "
        f"({where(deck, after)}), and {where(deck, decline)} reports same-store sales of "
        f"{decline.raw}{who}."
    )
    trace: dict[str, JsonValue] = {
        "growth": decimal_text(claim.value),
        "stores_before": decimal_text(before.value),
        "stores_after": decimal_text(after.value),
        "same_store_change": decimal_text(decline.value),
    }
    evidence = [claim.anchor, before.anchor, after.anchor, decline.anchor]
    confidence = 0.85
    comparable_base = before.value == 1 or decline.entity is None
    if levels is not None and comparable_base and before.value > 0 and after.value > 0:
        then, now = levels
        same_store = then.value * (1 + decline.value / 100)
        added = now.value - same_store
        share = added / now.value * 100 if now.value else Decimal(0)
        per_then, per_now = then.value / before.value, now.value / after.value
        per_change = (per_now / per_then - 1) * 100
        text += (
            f" With {metric} of {then.raw} ({then.when}) and {now.raw} ({now.when}), the "
            f"comparable store base brought in about {format_value(same_store, now)} "
            f"({then.shows()} × (1 {'-' if decline.value < 0 else '+'} "
            f"{plain_number(abs(decline.value), 1)}%)), so about {format_value(added, now)} "
            f"({plain_number(share, 1)}% of {now.when} {metric}) came from the added stores. "
            f"{metric.capitalize()} per store went from {format_value(per_then, now)} to "
            f"{format_value(per_now, now)} ({plain_number(per_change, 1)}%)."
        )
        trace.update(
            {
                "revenue_before": decimal_text(then.value),
                "revenue_after": decimal_text(now.value),
                "same_store_revenue": decimal_text(rounded(same_store)),
                "added_store_revenue": decimal_text(rounded(added)),
                "added_share_percent": float(rounded(share, 1)),
                "per_store_change_percent": float(rounded(per_change, 1)),
            }
        )
        evidence.extend([then.anchor, now.anchor])
        confidence = 0.9
    text += (
        " The headline growth mixes added stores with a comparable base whose sales fell; ask "
        "for like-for-like figures before reading it as growth of the existing business."
    )
    return make_finding(
        engine=EngineId.PPTX,
        detector=SAME_STORE,
        title=f"{slide_name(deck, claim.slide_index).capitalize()}: {metric} up {claim.raw} "
        f"while stores went {counts} and same-store sales were {decline.raw}",
        claim_text=claim.context,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.CHERRY_PICKED,
        basis=Basis.DETERMINISTIC,
        confidence=confidence,
        explanation=text,
        evidence=list(dict.fromkeys(evidence)),
        claim_anchors=[claim.anchor],
        tags=[FindingTag.SAME_STORE_ILLUSION],
        trace=trace,
        key=f"{claim.metric.value}|{_year(claim) or _year(after)}",
    )
