"""Metric switch: the same figure called company revenue in one place and GMV in another.

Revenue is what the company books; GMV (system-wide sales, 總銷售額) includes what franchisees
or marketplace sellers book. When one number for one period appears under both names, at
least one label is wrong, and growth or valuation multiples computed on it change meaning.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Final

from hulansiao.core.models import Basis, EngineId, Finding, FindingTag, ImpactTier, Verdict
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck
from hulansiao.engines.pptx_forensics.facts import (
    Aspect,
    Fact,
    FactTable,
    Modality,
    PeriodKey,
    decimal_text,
    where,
)
from hulansiao.engines.pptx_forensics.lexicon import Metric

METRIC_SWITCH: Final = "pptx.metric_switch"


def metric_switch_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    groups: dict[tuple[PeriodKey, str | None], list[Fact]] = defaultdict(list)
    for fact in facts.facts:
        if (
            fact.shown
            and fact.metric in {Metric.REVENUE, Metric.GMV}
            and fact.aspect is Aspect.LEVEL
            and fact.modality is Modality.ACTUAL
            and fact.period is not None
            and fact.period.dated
            and "annualized" not in fact.qualifiers
            and fact.value > 0
        ):
            groups[(fact.period_key, fact.entity)].append(fact)
    findings: list[Finding] = []
    for group in groups.values():
        revenue = [f for f in group if f.metric is Metric.REVENUE and not f.qualifiers]
        gmv = [f for f in group if f.metric is Metric.GMV]
        pair = next(
            (
                (r, g)
                for r in revenue
                for g in gmv
                if r.block != g.block and r.comparable(g) and r.same_value(g)
            ),
            None,
        )
        if pair is not None:
            findings.append(_finding(deck, *pair))
    return findings


def _finding(deck: Deck, revenue: Fact, gmv: Fact) -> Finding:
    return make_finding(
        engine=EngineId.PPTX,
        detector=METRIC_SWITCH,
        title=f"The same {revenue.when} figure ({revenue.shows()}) is labelled revenue on "
        f"slide {revenue.slide_index} and GMV on slide {gmv.slide_index}",
        claim_text=revenue.context,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=0.85,
        explanation=(
            f"{where(deck, revenue).capitalize()} gives revenue of {revenue.raw} for "
            f'{revenue.when} ("{revenue.context}"), and {where(deck, gmv)} gives GMV of '
            f'{gmv.raw} for the same period ("{gmv.context}"). Revenue is what the company '
            "books; GMV also counts sales booked by others, so one figure cannot be both "
            "unless all sales are the company's own. Ask which one the number is before "
            "comparing it with peers or using it for a multiple."
        ),
        evidence=[revenue.anchor, gmv.anchor],
        claim_anchors=[revenue.anchor],
        tags=[FindingTag.METRIC_SWITCH],
        trace={
            "period": revenue.when,
            "revenue": decimal_text(revenue.value),
            "gmv": decimal_text(gmv.value),
        },
        key=f"{revenue.when}|{revenue.entity}|{revenue.value}",
    )
