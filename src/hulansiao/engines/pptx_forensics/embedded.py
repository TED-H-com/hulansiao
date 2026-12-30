"""Embedded workbook versus chart: the numbers drawn on the slide are not the ones behind it.

A PowerPoint chart draws from a cache in ppt/charts/chartN.xml and keeps the data it was made
from in an embedded workbook (ppt/embeddings/*.xlsx). Editing the cache or the workbook alone
makes them disagree; opening "Edit Data" in PowerPoint would redraw the chart from the
workbook. Both values are read from the file and compared point by point.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Final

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
from hulansiao.engines.pptx_forensics.facts import (
    Channel,
    Fact,
    FactTable,
    decimal_text,
    format_value,
    slide_name,
)

EMBEDDED: Final = "pptx.embedded_workbook"


def embedded_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    charted: dict[tuple[str, str | None, int | None], Fact] = {}
    cells: dict[tuple[str, str | None, int | None], Fact] = {}
    for fact in facts.facts:
        key = (fact.block, fact.series, fact.point)
        if fact.channel is Channel.CHART:
            charted.setdefault(key, fact)
        elif fact.channel is Channel.WORKBOOK:
            cells.setdefault(key, fact)
    mismatches: dict[tuple[str, str | None], list[tuple[Fact, Fact]]] = defaultdict(list)
    for key, chart_fact in charted.items():
        cell_fact = cells.get(key)
        if cell_fact is not None and not chart_fact.same_value(cell_fact):
            mismatches[(chart_fact.block, chart_fact.series)].append((chart_fact, cell_fact))
    if not mismatches:
        return []
    texts: dict[int, list[Fact]] = defaultdict(list)
    for fact in facts.facts:
        if fact.channel is Channel.SLIDE:
            texts[fact.slide_index].append(fact)
    return [_finding(deck, texts, pairs) for pairs in mismatches.values()]


def _repeated(texts: dict[int, list[Fact]], chart_fact: Fact) -> Fact | None:
    """A figure in the slide text that repeats the chart's drawn value."""
    return next(
        (
            f
            for f in texts.get(chart_fact.slide_index, [])
            if f.metric is chart_fact.metric
            and f.aspect is chart_fact.aspect
            and f.comparable(chart_fact)
            and f.same_value(chart_fact)
            and (
                f.period is None
                or chart_fact.period is None
                or f.period_key == chart_fact.period_key
            )
        ),
        None,
    )


def _finding(deck: Deck, texts: dict[int, list[Fact]], pairs: list[tuple[Fact, Fact]]) -> Finding:
    first_chart, first_cell = pairs[0]
    index = first_chart.slide_index
    name = slide_name(deck, index)
    series = first_chart.series or first_chart.label
    points: list[str] = []
    evidence: list[SlideAnchor | TableCellAnchor] = []
    repeats: list[str] = []
    for chart_fact, cell_fact in pairs:
        category = chart_fact.when if chart_fact.period is not None else f"point {chart_fact.point}"
        cell = cell_fact.anchor
        location = (
            f"{cell.sheet}!{cell.cell}" if isinstance(cell, TableCellAnchor) else "the workbook"
        )
        points.append(
            f"{category}: the chart draws {chart_fact.raw}, {location} holds {cell_fact.raw}"
        )
        evidence.extend([chart_fact.anchor, cell_fact.anchor])
        repeated = _repeated(texts, chart_fact)
        if repeated is not None:
            evidence.append(repeated.anchor)
            repeats.append(f'"{repeated.context}"')
    repeat_text = (
        f" The slide text repeats the drawn figure: {'; '.join(repeats)}." if repeats else ""
    )
    difference = abs(first_chart.value - first_cell.value)
    return make_finding(
        engine=EngineId.PPTX,
        detector=EMBEDDED,
        title=f"Slide {index}: the chart of {series} does not match its embedded workbook "
        f"({first_chart.shows()} vs {first_cell.shows()})",
        claim_text=first_chart.context,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=0.95,
        explanation=(
            f"The chart on {name} ('{series}') draws values that differ from the workbook "
            f"embedded behind it: {'; '.join(points)}.{repeat_text} The first difference is "
            f"{format_value(difference, first_chart)}. PowerPoint redraws a chart from its "
            "workbook when the data is edited, so the two only disagree when one was changed "
            "without the other; ask which figures are correct."
        ),
        evidence=list(dict.fromkeys(evidence)),
        claim_anchors=[first_chart.anchor],
        tags=[FindingTag.HIDDEN_CONTENT],
        trace={
            "chart_part": first_chart.block,
            "series": series,
            "points": len(pairs),
            "chart_values": [decimal_text(c.value) for c, _ in pairs],
            "workbook_values": [decimal_text(w.value) for _, w in pairs],
        },
        key=f"{first_chart.block}|{series}",
    )
