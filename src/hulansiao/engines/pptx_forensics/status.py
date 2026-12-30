"""Status conflicts: a store counted as operating on one slide and listed for closure on another.

A store that an appendix table marks "預計 2026/03 關閉" but a headline slide lists among the
"營運中門市 2 家" inflates the operating base, and any expansion plan built on that base. Both
statuses are read from the deck (store names from tables and colon lists, statuses from the
closed vocabulary); when the store counts are stated, the plan arithmetic is shown as well.
"""

from __future__ import annotations

from collections import defaultdict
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
from hulansiao.engines.pptx_forensics.facts import (
    SHOWN,
    Aspect,
    Channel,
    Fact,
    FactTable,
    Modality,
    Status,
    StatusMention,
    decimal_text,
    plain_number,
    slide_name,
)
from hulansiao.engines.pptx_forensics.lexicon import Cue, Metric

STATUS: Final = "pptx.status"

_PLACES: Final = {
    Channel.SLIDE: "{slide}",
    Channel.TABLE: "the table on {slide}",
    Channel.CHART: "the chart on {slide}",
    Channel.WORKBOOK: "the workbook behind {slide}",
    Channel.NOTES: "the speaker notes of {slide}",
    Channel.COMMENT: "a comment on {slide}",
}


def _place(deck: Deck, mention: StatusMention) -> str:
    return _PLACES[mention.channel].format(slide=slide_name(deck, mention.slide_index))


def status_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    by_entity: dict[str, list[StatusMention]] = defaultdict(list)
    for mention in facts.statuses:
        by_entity[mention.entity].append(mention)
    findings: list[Finding] = []
    for entity, mentions in by_entity.items():
        ending = [m for m in mentions if m.status in {Status.CLOSING, Status.CLOSED}]
        if not ending:
            continue
        closure = min(ending, key=lambda m: (m.status is not Status.CLOSED, m.slide_index))
        active = [
            m
            for m in mentions
            if m.status is Status.ACTIVE
            and m.visible
            and m.channel in SHOWN
            and m.block != closure.block
        ]
        if not active:
            continue
        counted = min(active, key=lambda m: (m.channel is not Channel.SLIDE, m.slide_index))
        findings.append(_finding(deck, facts, entity, counted, closure))
    return findings


def _store_plan(facts: FactTable, counted: StatusMention) -> tuple[Fact, Fact, Fact] | None:
    """(operating count, new openings, planned total) when operating + new = planned."""
    stores = [f for f in facts.facts if f.metric is Metric.STORES and f.aspect is Aspect.LEVEL]
    operating = next(
        (
            f
            for f in stores
            if f.block == counted.block
            and f.slide_index == counted.slide_index
            and f.modality is Modality.ACTUAL
            and Cue.ACTIVE in f.cues
        ),
        None,
    )
    if operating is None:
        return None
    planned = [f for f in stores if f.shown and f.modality is Modality.TARGET]
    openings = [f for f in planned if "new-unit" in f.qualifiers]
    totals = [f for f in planned if "new-unit" not in f.qualifiers]
    for total in totals:
        for opening in openings:
            if abs(operating.value + opening.value - total.value) <= total.tolerance(opening):
                return operating, opening, total
    return None


def _finding(
    deck: Deck,
    facts: FactTable,
    entity: str,
    counted: StatusMention,
    closure: StatusMention,
) -> Finding:
    closed = closure.status is Status.CLOSED
    state = "closed" if closed else "planned for closure"
    text = (
        f"{_place(deck, counted).capitalize()} counts {entity} as operating "
        f'("{counted.anchor.quote}"), while {_place(deck, closure)} lists it as {state} '
        f'("{closure.anchor.quote}").'
    )
    evidence: list[SlideAnchor | TableCellAnchor] = [counted.anchor, closure.anchor]
    trace: dict[str, JsonValue] = {
        "entity": entity,
        "counted_as": counted.term,
        "listed_as": closure.term,
        "closure_status": closure.status.value,
    }
    plan = _store_plan(facts, counted)
    if plan is not None:
        operating, opening, total = plan
        text += (
            f" The plan of {plain_number(total.value, 0)} stores ({total.when}) equals the "
            f"{plain_number(operating.value, 0)} stores counted as operating plus "
            f"{plain_number(opening.value, 0)} new openings, so it assumes {entity} keeps "
            "operating."
        )
        evidence.extend([operating.anchor, opening.anchor, total.anchor])
        trace.update(
            {
                "operating": decimal_text(operating.value),
                "openings": decimal_text(opening.value),
                "planned_total": decimal_text(total.value),
            }
        )
        text += " Ask which stores will be operating when the plan starts."
    else:
        text += " Ask which stores are operating and which are closing."
    return make_finding(
        engine=EngineId.PPTX,
        detector=STATUS,
        title=f"{entity} is counted as operating on slide {counted.slide_index} but listed as "
        f"{state} on slide {closure.slide_index}",
        claim_text=counted.anchor.quote,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.INTERNAL_CONTRADICTION if closed else Verdict.CHERRY_PICKED,
        basis=Basis.DETERMINISTIC,
        confidence=0.85,
        explanation=text,
        evidence=list(dict.fromkeys(evidence)),
        claim_anchors=[counted.anchor],
        tags=[FindingTag.STATUS_CONFLICT],
        trace=trace,
        key=f"{entity}|{closure.status.value}",
    )
