"""Same-store illusion: total growth that comes from opening stores while comparable sales fall.

"營收年增 85%" next to a store count that went from 1 to 2 and a same-store figure of -48%
means the headline growth is the added store, not the business getting better. The detector
needs all three from the deck itself: a positive growth claim, a store count that changed, and
a negative same-store figure for the claim's year; when the revenue levels are stated too it
recomputes how much of the latest year comes from the comparable store and from the added ones.
"""

from __future__ import annotations

import re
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
from hulansiao.core.numbers import normalize_width
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck, Slide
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
from hulansiao.engines.pptx_forensics.lexicon import METRIC_LABELS, Cue, Metric, has_cue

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
    findings = [f for slide in deck.slides if (f := _monthly_drop(slide)) is not None]
    actual = [f for f in facts.facts if f.modality is Modality.ACTUAL]
    same_store = [
        f for f in actual if f.metric is Metric.SAME_STORE_SALES and f.aspect is Aspect.CHANGE
    ]
    if not any(f.value < 0 for f in same_store):
        return findings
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


# The notes can state both a combined growth rate and a change in one monthly
# average without giving periods for the latter. Never infer a same-store YoY rate.
_PERCENT = r"\s*\+?(\d{1,5}(?:\.\d{1,4})?)\s*%(?=\s*(?:$|[。.,;、)]))"
_GROWTH = re.compile(r"(?:交易額|營業額|營收)\s*年增率?" + _PERCENT)
_MONTHLY_DROP = re.compile(
    r"月平?均(?:營收|交易額|營業額)?\s*(?:由|從)\s*(\d{1,9}(?:\.\d{1,4})?)\s*萬元?"
    r"\s*(?:降至|降為|跌至)\s*(\d{1,9}(?:\.\d{1,4})?)\s*萬元?"
    r"\s*[,、;]\s*[兩二三四五六七八九十數多\d]{1,3}家?(?:店|門店|門市)合計"
    r"(?:交易額|營業額|營收)?仍?年增率?" + _PERCENT
)


def _store_context(text: str, start: int) -> bool:
    # Require a recent opening and an identifiable store or sales metric. A
    # monthly decline in costs, rent or losses is not evidence of lower sales.
    context = text[:start].rsplit("。", 1)[-1]
    if not re.search(r"開幕|開店|展店|增設", context):
        return False
    if has_cue(context, Cue.TARGET) or re.search(r"尚未|未曾|並未|未開|未展|沒有|假設|若", context):
        return False
    prior, _, subject = context.rpartition(",")
    subject = subject.strip()
    if re.search(r"成本|費用|虧損|租金|支出|人事|毛利|淨利|損失|利潤", subject):
        return False
    return (
        subject.endswith(("店", "門市", "營收", "交易額", "營業額"))
        or bool(re.match(r"月平?均(?:營收|交易額|營業額)", text[start:]))
        or (2 <= len(subject) <= 16 and subject in prior)
    )


def _monthly_drop(slide: Slide) -> Finding | None:
    if slide.hidden or not slide.notes_part or has_cue(slide.title, Cue.TARGET):
        return None
    claims = {}
    for block in slide.content_blocks:
        for p in block.paragraphs:
            if not has_cue(p.text, Cue.TARGET):
                for growth in _GROWTH.finditer(normalize_width(p.text)):
                    if Decimal(growth[1]) > 0:
                        claims[Decimal(growth[1])] = p
    if not claims:
        return None
    for block in slide.notes_content_blocks:
        for p in block.paragraphs:
            text = normalize_width(p.text)
            drop = _MONTHLY_DROP.search(text)
            if not drop or not _store_context(text, drop.start()):
                continue
            before, after, combined = map(Decimal, drop.groups())
            claim = claims.get(combined)
            if claim is None or after >= before:
                continue
            change = (after / before - 1) * 100
            shown = SlideAnchor(
                slide_index=slide.index, part=slide.part, xpath=claim.xpath, quote=claim.text
            )
            note = SlideAnchor(
                slide_index=slide.index, part=slide.notes_part, xpath=p.xpath, quote=p.text
            )
            return make_finding(
                engine=EngineId.PPTX,
                detector=SAME_STORE,
                title=f"Slide {slide.index} reports {combined}% combined growth while the "
                f"notes show a monthly average down {plain_number(-change, 1)}%",
                claim_text=claim.text,
                impact=ImpactTier.QUANTITATIVE_METRIC,
                verdict=Verdict.CHERRY_PICKED,
                basis=Basis.DETERMINISTIC,
                confidence=0.8,
                explanation=(
                    f"The speaker notes describe a store opening and repeat the {combined}% "
                    f"year-over-year growth for the combined stores. They also report a monthly "
                    f"average falling from {before} 萬 to {after} 萬. Both can be true. "
                    "The percentage decline compares these two amounts only. Check the periods "
                    "and request sales for the same stores over matching months."
                ),
                evidence=[shown, note],
                claim_anchors=[shown],
                tags=[FindingTag.SAME_STORE_ILLUSION],
                trace={
                    "growth": decimal_text(combined),
                    "monthly_before": decimal_text(before * 10000),
                    "monthly_after": decimal_text(after * 10000),
                    "monthly_change_percent": float(rounded(change, 1)),
                },
                key=f"monthly|{slide.index}",
            )
    return None
