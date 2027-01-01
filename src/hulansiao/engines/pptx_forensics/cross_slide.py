"""Cross-slide arithmetic: figures that do not reconcile with each other.

Five checks, all on what the audience sees: the same metric and period stated with different
values on different slides; a stated growth rate that the stated levels do not give; quarters
(halves, months) that do not add up to the stated year; table rows that do not add up to their
total row; and an allocation list (資金用途：展店 60%、工廠 25%…) whose shares do not add up to
100%. Every comparison allows for the rounding of the figures as written.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from typing import Final, Literal

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    SlideAnchor,
    Verdict,
)
from hulansiao.core.numbers import QuantityUnit, normalize_width, parse_quantities
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck, Paragraph, Slide, Table
from hulansiao.engines.pptx_forensics.dual_track import representative
from hulansiao.engines.pptx_forensics.facts import (
    Aspect,
    Channel,
    Fact,
    FactTable,
    Modality,
    block_id,
    decimal_text,
    format_value,
    plain_number,
    rounded,
    slide_name,
    where,
)
from hulansiao.engines.pptx_forensics.lexicon import (
    CUES,
    METRICS,
    RATIO_METRICS,
    Cue,
    Metric,
    has_cue,
)
from hulansiao.engines.pptx_forensics.report_values import ReportValues

CROSS_SLIDE: Final = "pptx.cross_slide"

#: Flows that add up over time and across stores.
ADDITIVE: Final = frozenset(
    {
        Metric.REVENUE,
        Metric.GMV,
        Metric.GROSS_PROFIT,
        Metric.NET_INCOME,
        Metric.EBITDA,
        Metric.CASH_FLOW,
        Metric.ORDERS,
    }
)
#: Stocks that add up across stores but not over time.
COUNTABLE: Final = frozenset({Metric.STORES, Metric.MEMBERS, Metric.HEADCOUNT, Metric.DEBT})
#: Growth rates may differ from the levels by this many percentage points (rounding of "85%").
GROWTH_SLACK: Final = Decimal(1)
_PARTITIONS: Final = (
    tuple((m, m) for m in range(1, 13)),
    ((1, 3), (4, 6), (7, 9), (10, 12)),
    ((1, 6), (7, 12)),
)
_ALLOCATION: Final = re.compile(
    r"用途|分配|配置|運用|allocation|use of (?:funds|proceeds)", re.IGNORECASE
)
_COMPOSITION: Final = re.compile(r"占比|佔比|比重|組成|結構|breakdown|split|mix", re.IGNORECASE)
#: A row label made only of total words (notes such as （萬元） aside) names the total row.
_TOTAL_ROW: Final = re.compile(
    r"(?:全部合計|總合計|合計|總計|總額|總和|總數|總共|共計|合共|加總"
    r"|grand\s*total|overall\s*total|total|overall|combined|altogether)+",
    re.IGNORECASE,
)
#: A row that adds up only part of the table: 門市小計, Stores subtotal, 營收合計, 其中.
_PARTIAL_ROW: Final = re.compile(
    r"小計|其中|合計|總計|總額|總和|總數|總共|共計|合共|加總"
    r"|(?<![a-z])(?:sub[\s-]*total|total|overall|combined|of which)(?![a-z])",
    re.IGNORECASE,
)
#: A row that summarises the others without being one of them: 平均, 月均, median.
_SUMMARY_ROW: Final = re.compile(
    r"平均|均值|中位數|[日週周月季年人店]均|(?<![a-z])(?:average|avg|mean|median)(?![a-z])",
    re.IGNORECASE,
)
_LABEL_NOTE: Final = re.compile(r"[(\[][^)\]]*[)\]]")
_LABEL_FILLER: Final = re.compile(r"[\s:/|｜•·・▶►*\-–—_.,，、【】]+")
_HUNDRED: Final = Decimal(100)
_MOVES: Final = frozenset({Cue.UP.value, Cue.DOWN.value})
_RATIO_TERMS: Final = frozenset(m.value for m in RATIO_METRICS)


def _year_key(fact: Fact) -> tuple[int | None, int | None] | None:
    period = fact.period
    if period is None or not period.dated:
        return None
    return period.year, period.relative


def _full_year(fact: Fact) -> bool:
    period = fact.period
    return period is not None and period.dated and not period.window


def _explicit(*facts: Fact) -> bool:
    return all(f.period is not None and not f.period.inherited for f in facts)


def cross_slide_findings(
    deck: Deck,
    facts: FactTable,
    *,
    include_verified: bool = False,
    notices: list[str] | None = None,
) -> list[Finding]:
    shown = [
        f
        for f in facts.facts
        if f.shown and f.modality is Modality.ACTUAL and "annualized" not in f.qualifiers
    ]
    findings: list[Finding] = []
    readings = ReportValues(deck)
    findings.extend(_conflicts(deck, shown, readings))
    findings.extend(readings.compare(findings, include_verified=include_verified))
    if notices is not None and readings.truncated:
        notices.append("The dated row comparison limit was reached. Some values were not compared.")
    findings.extend(_growth(deck, shown))
    findings.extend(_period_sums(deck, shown))
    findings.extend(_table_totals(deck, shown))
    findings.extend(_allocations(deck))
    return findings


# --------------------------------------------------------------------------- same figure


def _conflicts(deck: Deck, shown: Sequence[Fact], readings: ReportValues) -> list[Finding]:
    groups: dict[tuple[object, ...], dict[int, list[Fact]]] = defaultdict(lambda: defaultdict(list))
    for fact in shown:
        if fact.aspect in {Aspect.LEVEL, Aspect.CHANGE} and _year_key(fact) is not None:
            groups[(fact.subject, fact.period_key, readings.scope(fact))][fact.slide_index].append(
                fact
            )
    findings: list[Finding] = []
    for per_slide in groups.values():
        if len(per_slide) < 2:
            continue
        stated = [(i, representative(group)) for i, group in sorted(per_slide.items())]
        figures = [f for _, f in stated if f is not None]
        if len(figures) < 2 or all(f.value == figures[0].value for f in figures):
            continue
        pair = next(
            (
                (a, b)
                for n, a in enumerate(figures)
                for b in figures[n + 1 :]
                if a.comparable(b) and not a.same_value(b)
            ),
            None,
        )
        if pair is not None and not all(readings.tabulated(f) for f in pair):
            findings.append(_conflict_finding(deck, *pair, scope=readings.scope(pair[0])))
    return findings


def _conflict_finding(deck: Deck, first: Fact, second: Fact, *, scope: str) -> Finding:
    difference = abs(first.value - second.value)
    label = first.label if first.qualifiers or first.entity else scope or first.label
    return make_finding(
        engine=EngineId.PPTX,
        detector=CROSS_SLIDE,
        title=f"Slides {first.slide_index} and {second.slide_index} give different "
        f"{label} for {first.when}: {first.shows()} vs {second.shows()}",
        claim_text=first.context,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=0.9 if _explicit(first, second) else 0.8,
        explanation=(
            f'{where(deck, first).capitalize()} states {first.raw} ("{first.context}") and '
            f'{where(deck, second)} states {second.raw} ("{second.context}") for {label} '
            f"in {first.when}. The two differ by {format_value(difference, first)}, more than "
            "the rounding of either figure. Ask which one is correct."
        ),
        evidence=[first.anchor, second.anchor],
        claim_anchors=[first.anchor],
        tags=[FindingTag.CROSS_SLIDE_MATH],
        trace={
            "metric": first.metric.value,
            "period": first.when,
            "values": [decimal_text(first.value), decimal_text(second.value)],
        },
        key=f"same|{label}|{first.when}",
    )


# --------------------------------------------------------------------------- growth vs levels


def _growth(deck: Deck, shown: Sequence[Fact]) -> list[Finding]:
    levels: dict[tuple[object, ...], list[Fact]] = defaultdict(list)
    for fact in shown:
        if (
            fact.aspect is Aspect.LEVEL
            and _full_year(fact)
            and fact.unit
            in {
                QuantityUnit.CURRENCY,
                QuantityUnit.COUNT,
            }
        ):
            levels[(fact.metric, fact.entity, fact.qualifiers, _year_key(fact))].append(fact)
    findings: list[Finding] = []
    seen: set[tuple[object, ...]] = set()
    for change in shown:
        if (
            change.aspect is not Aspect.CHANGE
            or change.unit is not QuantityUnit.PERCENT
            or not _full_year(change)
            or change.period is None
        ):
            continue
        year = _year_key(change)
        if year is None or year[0] is None:
            continue
        prior = (year[0] - 1, year[1])
        now = representative(
            levels.get((change.metric, change.entity, change.qualifiers, year), [])
        )
        then = representative(
            levels.get((change.metric, change.entity, change.qualifiers, prior), [])
        )
        if now is None or then is None or then.value <= 0 or not now.comparable(then):
            continue
        ratio = now.value / then.value
        computed = (ratio - 1) * _HUNDRED
        # The rounding of each level moves now / then by (dnow + ratio * dthen) / then.
        slack = (
            GROWTH_SLACK
            + change.precision
            + _HUNDRED * (now.precision + abs(ratio) * then.precision) / then.value
        )
        key = (change.metric, change.entity, change.qualifiers, year, change.value)
        if abs(computed - change.value) <= slack or key in seen:
            continue
        seen.add(key)
        findings.append(_growth_finding(deck, change, then, now, computed))
    return findings


def _growth_finding(deck: Deck, change: Fact, then: Fact, now: Fact, computed: Decimal) -> Finding:
    return make_finding(
        engine=EngineId.PPTX,
        detector=CROSS_SLIDE,
        title=f"Slide {change.slide_index} states {change.label} of {change.raw} for "
        f"{change.when}; the stated levels give {plain_number(computed, 1)}%",
        claim_text=change.context,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=0.9 if _explicit(change, then, now) else 0.8,
        explanation=(
            f'{where(deck, change).capitalize()} states {change.raw} ("{change.context}"). '
            f"The deck gives {then.raw} for {then.when} ({where(deck, then)}) and {now.raw} for "
            f"{now.when} ({where(deck, now)}): {now.shows()} / {then.shows()} - 1 = "
            f"{plain_number(computed, 1)}%, not {change.raw}. Ask which figure is correct."
        ),
        evidence=list(dict.fromkeys([change.anchor, then.anchor, now.anchor])),
        claim_anchors=[change.anchor],
        tags=[FindingTag.CROSS_SLIDE_MATH],
        trace={
            "stated_growth": decimal_text(change.value),
            "computed_growth": float(rounded(computed, 2)),
            "level_before": decimal_text(then.value),
            "level_after": decimal_text(now.value),
        },
        key=f"growth|{change.label}|{change.when}|{change.value}",
    )


# --------------------------------------------------------------------------- periods vs year


def _period_sums(deck: Deck, shown: Sequence[Fact]) -> list[Finding]:
    windows: dict[tuple[object, ...], dict[tuple[int, int], list[Fact]]] = defaultdict(
        lambda: defaultdict(list)
    )
    years: dict[tuple[object, ...], list[Fact]] = defaultdict(list)
    for fact in shown:
        if fact.aspect is not Aspect.LEVEL or fact.metric not in ADDITIVE:
            continue
        period, year = fact.period, _year_key(fact)
        if period is None or year is None or period.days is not None:
            continue
        # A chart value of unknown scale is summed only with figures of its own chart.
        scale = None if fact.unit_stated else fact.block
        subject = (fact.metric, fact.entity, fact.qualifiers, year, fact.unit, scale)
        if not period.window:
            years[subject].append(fact)
        elif period.start_month is not None and period.end_month is not None:
            windows[subject][(period.start_month, period.end_month)].append(fact)
    findings: list[Finding] = []
    for measured, spans in windows.items():
        annual = representative(years.get(measured, []))
        if annual is None:
            continue
        for partition in _PARTITIONS:
            if not all(span in spans for span in partition):
                continue
            parts = [representative(spans[span]) for span in partition]
            if any(p is None for p in parts):
                break
            pieces = [p for p in parts if p is not None]
            total = sum((p.value for p in pieces), Decimal(0))
            slack = max(
                sum((p.precision for p in pieces), annual.precision),
                abs(annual.value) * Decimal("0.005"),
            )
            if abs(total - annual.value) > slack:
                findings.append(_sum_finding(deck, annual, pieces, total))
            break
    return findings


def _sum_finding(deck: Deck, annual: Fact, parts: list[Fact], total: Decimal) -> Finding:
    listed = " + ".join(p.shows() for p in parts)
    spans = ", ".join(p.when for p in parts)
    return make_finding(
        engine=EngineId.PPTX,
        detector=CROSS_SLIDE,
        title=f"{annual.label.capitalize()} for {spans} adds up to {format_value(total, annual)}, "
        f"not the {annual.shows()} stated for {annual.when}",
        claim_text=annual.context,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=0.9 if _explicit(annual, *parts) else 0.85,
        explanation=(
            f"{where(deck, annual).capitalize()} states {annual.raw} for {annual.when}. The "
            f"deck's figures for {spans} add up to {listed} = {format_value(total, annual)}, a "
            f"difference of {format_value(abs(total - annual.value), annual)}. Ask which "
            "figures are correct."
        ),
        evidence=list(dict.fromkeys([annual.anchor, *(p.anchor for p in parts)])),
        claim_anchors=[annual.anchor],
        tags=[FindingTag.CROSS_SLIDE_MATH],
        trace={
            "annual": decimal_text(annual.value),
            "parts": [decimal_text(p.value) for p in parts],
            "sum": str(total),
        },
        key=f"sum|{annual.label}|{annual.when}",
    )


# --------------------------------------------------------------------------- table totals


def _tables(deck: Deck) -> dict[tuple[int, str], Table]:
    return {
        (slide.index, block_id(slide.part, block.xpath)): block.table
        for slide in deck.slides
        for block in slide.content_blocks
        if block.table is not None
    }


_RowRole = Literal["total", "partial", "summary", "part"]


def _row_role(label: str) -> _RowRole:
    """What a table row is to the total of its column, read from the row's label.

    Only a label that is nothing but a total word (合計, 總計, Total, 合計（萬元）) names the total
    row, so 總部 or 總經理室 are rows like any other. A subtotal (門市小計, 營收合計, 其中) adds up
    some rows, and an average (平均, 單店, median) summarises them without being one of them.
    """
    text = normalize_width(label)
    if _TOTAL_ROW.fullmatch(_LABEL_FILLER.sub("", _LABEL_NOTE.sub("", text))):
        return "total"
    if _PARTIAL_ROW.search(text):
        return "partial"
    if _SUMMARY_ROW.search(text) or has_cue(text, Cue.PER_UNIT):
        return "summary"
    return "part"


def _table_totals(deck: Deck, shown: Sequence[Fact]) -> list[Finding]:
    tables = _tables(deck)
    columns: dict[tuple[object, ...], list[tuple[Fact, _RowRole]]] = defaultdict(list)
    for fact in shown:
        if fact.channel is not Channel.TABLE or fact.cell is None:
            continue
        table = tables.get((fact.slide_index, fact.block))
        if table is None:
            continue
        role = _row_role(table.label(fact.cell[0], 0))
        subject = (fact.block, fact.cell[1], fact.metric, fact.aspect, fact.unit, fact.period_key)
        columns[subject].append((fact, role))
    findings: list[Finding] = []
    for (_, _, metric, aspect, unit, _), cells in columns.items():
        totals = [f for f, role in cells if role == "total"]
        parts = [f for f, role in cells if role == "part"]
        # A subtotal may stand for rows the table does not show, so its column is not checked.
        if len(totals) != 1 or len(parts) < 2 or any(role == "partial" for _, role in cells):
            continue
        summable = aspect is Aspect.LEVEL and metric in ADDITIVE | COUNTABLE
        shares = aspect is Aspect.SHARE and unit is QuantityUnit.PERCENT
        if not summable and not shares:
            continue
        total = totals[0]
        computed = sum((p.value for p in parts), Decimal(0))
        slack = max(
            sum((p.precision for p in parts), total.precision),
            abs(total.value) * Decimal("0.005"),
        )
        if abs(computed - total.value) > slack:
            findings.append(_total_finding(deck, total, parts, computed))
    return findings


def _total_finding(deck: Deck, total: Fact, parts: list[Fact], computed: Decimal) -> Finding:
    listed = " + ".join(p.shows() for p in parts[:12])
    more = f" + {len(parts) - 12} more" if len(parts) > 12 else ""
    return make_finding(
        engine=EngineId.PPTX,
        detector=CROSS_SLIDE,
        title=f"Slide {total.slide_index}: the table rows add up to "
        f"{format_value(computed, total)}, not the total of {total.shows()}",
        claim_text=total.context,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=0.9,
        explanation=(
            f"In the table on {slide_name(deck, total.slide_index)}, the {total.label} rows add "
            f"up to {listed}{more} = {format_value(computed, total)}, while the total row "
            f"states {total.raw}. Ask which figures are correct."
        ),
        evidence=list(dict.fromkeys([total.anchor, *(p.anchor for p in parts[:12])])),
        claim_anchors=[total.anchor],
        tags=[FindingTag.CROSS_SLIDE_MATH],
        trace={
            "total": decimal_text(total.value),
            "rows": [decimal_text(p.value) for p in parts],
            "sum": str(computed),
        },
        key=f"table|{total.block}|{total.cell}",
    )


# --------------------------------------------------------------------------- allocations


def _allocations(deck: Deck) -> list[Finding]:
    findings: list[Finding] = []
    for slide in deck.slides:
        if slide.hidden:
            continue
        for block in slide.content_blocks:
            consumed: set[int] = set()
            for n, paragraph in enumerate(block.paragraphs):
                if n in consumed:
                    continue
                allocation = _ALLOCATION.search(paragraph.text)
                start = allocation or _COMPOSITION.search(paragraph.text)
                if start is None:
                    continue
                listed = _list_after(block.paragraphs, n, start.end())
                if listed is None:
                    continue
                items, shares = listed
                consumed.update(range(n, n + len(items)))
                if len(shares) < 3:
                    continue
                total = sum((value for value, _ in shares), Decimal(0))
                slack = max(Decimal(1), sum((p for _, p in shares), Decimal(0)))
                over = total > _HUNDRED + slack
                under = allocation is not None and total < _HUNDRED - slack
                if over or under:
                    anchors = [_paragraph_anchor(slide, item) for item in items]
                    findings.append(_allocation_finding(deck, anchors, shares, total))
    return findings


def _list_after(
    paragraphs: Sequence[Paragraph], index: int, start: int
) -> tuple[list[Paragraph], list[tuple[Decimal, Decimal]]] | None:
    """Shares listed after a heading: inline (用途：展店 60%、工廠 25%…) or one per paragraph.

    Items continue while each following paragraph states a share; a paragraph with a ratio
    metric (毛利率 62%) or a movement (成長 30%) ends the list.
    """
    heading = paragraphs[index]
    shares = _listed_shares(heading.text, start)
    if shares is None:
        return None
    items = [heading]
    if len(shares) >= 2:
        return items, shares
    for following in paragraphs[index + 1 :]:
        more = _listed_shares(following.text, 0)
        if not more or _RATIO_TERMS & {hit.label for hit in METRICS.find(following.text)}:
            break
        shares.extend(more)
        items.append(following)
    return items, shares


def _paragraph_anchor(slide: Slide, paragraph: Paragraph) -> SlideAnchor:
    return SlideAnchor(
        slide_index=slide.index,
        part=slide.part,
        quote=truncate(paragraph.text, 300),
        xpath=paragraph.xpath,
        printed_number=slide.printed_number.raw if slide.printed_number else None,
    )


def _listed_shares(text: str, start: int) -> list[tuple[Decimal, Decimal]] | None:
    """Percentages after `start` with half a unit of their last digit as precision.

    None when the percentages describe movements (成長 30%, +12%) rather than shares.
    """
    out: list[tuple[Decimal, Decimal]] = []
    for quantity in parse_quantities(text):
        if quantity.start < start or quantity.unit is not QuantityUnit.PERCENT:
            continue
        raw = normalize_width(quantity.raw).strip()
        cues = CUES.find(text, max(start, quantity.start - 6), quantity.start)
        if raw.startswith(("+", "-")) or any(h.label in _MOVES for h in cues):
            return None
        decimals = len(raw.split(".")[1].rstrip("%").strip()) if "." in raw else 0
        out.append((quantity.value, Decimal(1).scaleb(-decimals) / 2))
    return out


def _allocation_finding(
    deck: Deck,
    anchors: list[SlideAnchor],
    shares: list[tuple[Decimal, Decimal]],
    total: Decimal,
) -> Finding:
    index = anchors[0].slide_index
    text = truncate(" / ".join(a.quote for a in anchors), 300)
    listed = " + ".join(f"{plain_number(v, 2)}%" for v, _ in shares)
    values: list[JsonValue] = []
    values.extend(decimal_text(v) for v, _ in shares)
    return make_finding(
        engine=EngineId.PPTX,
        detector=CROSS_SLIDE,
        title=f"Slide {index}: the listed shares add up to {plain_number(total, 2)}%",
        claim_text=text,
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.PROBABILISTIC,
        confidence=0.7,
        explanation=(
            f'{slide_name(deck, index).capitalize()} lists shares of one whole ("{text}"): '
            f"{listed} = {plain_number(total, 2)}%, not 100%. Reading the list as parts of one "
            "whole is an inference from its wording; ask for the complete breakdown."
        ),
        evidence=anchors,
        claim_anchors=anchors[:1],
        tags=[FindingTag.CROSS_SLIDE_MATH],
        trace={"shares": values, "sum": decimal_text(total)},
        key=f"allocation|{anchors[0].part}|{anchors[0].xpath}",
    )
