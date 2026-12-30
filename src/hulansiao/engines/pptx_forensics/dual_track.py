"""Slide versus speaker notes: two versions of the same number (the dual-track deck).

Speaker notes travel with the file but are not shown to the audience. When a slide states one
value for a metric and period and its own notes state another, or when the slide says 零負債
and the notes list loans, the reader of the slide is not given the figure the presenter has.
Numbers are compared arithmetically after both are parsed from the deck; a difference within
the rounding of the stated figures is not reported. A smaller notes figure that the notes do
not present as the corrected or total one may be a part of the slide figure (a store, channel
or product line), so it is reported for review but never as a confirmed omission.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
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
from hulansiao.engines.pptx_forensics.deck import Deck, Slide
from hulansiao.engines.pptx_forensics.facts import (
    SHOWN,
    Aspect,
    AssertionMention,
    Channel,
    Fact,
    FactTable,
    Mention,
    Modality,
    Status,
    decimal_text,
    format_value,
    plain_number,
    rounded,
    slide_name,
    where,
)
from hulansiao.engines.pptx_forensics.lexicon import DENIALS, Assertion, Cue, Metric

DUAL_TRACK: Final = "pptx.slide_notes"

#: Metrics where a less favourable figure in the notes is a material omission.
CORE_METRICS: Final = frozenset(
    {
        Metric.REVENUE,
        Metric.GMV,
        Metric.NET_INCOME,
        Metric.GROSS_PROFIT,
        Metric.EBITDA,
        Metric.DEBT,
        Metric.CASH,
        Metric.CASH_FLOW,
    }
)
#: Metrics where the higher figure is the less favourable one.
HIGHER_IS_WORSE: Final = frozenset({Metric.DEBT})
#: A notes figure this much less favourable than the slide is a material omission.
MATERIAL_SHARE: Final = Decimal("0.10")
#: Highest confidence for a notes figure that may only be a part of the slide figure.
PART_CONFIDENCE: Final = 0.75
#: Cues with which the notes present their figure as the corrected or the total one.
_RESTATED: Final = frozenset({Cue.CORRECTION, Cue.TOTAL})

_DENIED: Final = {
    Assertion.DEBT_FREE: "debt",
    Assertion.PROFITABLE: "losses",
    Assertion.NO_LOSS: "losses",
    Assertion.NO_CLOSURE: "store closures",
}


def representative(group: Sequence[Fact]) -> Fact | None:
    """The figure a group stands for: a corrected or total figure first, else a unique one."""
    for cue in (Cue.CORRECTION, Cue.TOTAL):
        cued = [f for f in group if cue in f.cues]
        if cued:
            group = cued
            break
    first = group[0] if group else None
    if first is None or any(not first.same_value(other) for other in group[1:]):
        return None
    return first


def dual_track_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    by_slide: dict[int, list[Fact]] = defaultdict(list)
    for fact in facts.facts:
        by_slide[fact.slide_index].append(fact)
    findings: list[Finding] = []
    for slide in deck.slides:
        slide_facts = [f for f in by_slide[slide.index] if f.channel in SHOWN]
        notes_facts = [f for f in by_slide[slide.index] if f.channel is Channel.NOTES]
        findings.extend(_numeric(deck, slide, slide_facts, notes_facts))
        findings.extend(_denials(deck, slide, facts, notes_facts))
    return findings


def _numeric(
    deck: Deck, slide: Slide, slide_facts: list[Fact], notes_facts: list[Fact]
) -> list[Finding]:
    if not slide_facts or not notes_facts:
        return []
    groups: dict[tuple[object, ...], tuple[list[Fact], list[Fact]]] = defaultdict(lambda: ([], []))
    for fact in [*slide_facts, *notes_facts]:
        if fact.aspect is Aspect.RELATIVE or "annualized" in fact.qualifiers:
            continue
        key = (fact.subject, fact.modality, fact.period_key)
        groups[key][1 if fact.channel is Channel.NOTES else 0].append(fact)
    findings: list[Finding] = []
    for on_slide, in_notes in groups.values():
        if not on_slide or not in_notes:
            continue
        shown, noted = representative(on_slide), representative(in_notes)
        if shown is None or noted is None or not shown.comparable(noted):
            continue
        if shown.same_value(noted):
            continue
        findings.append(_numeric_finding(deck, slide, shown, noted))
    return findings


def _maybe_part(shown: Fact, noted: Fact) -> bool:
    """A smaller notes figure that the notes do not present as the corrected or total one.

    It may be one store, channel, customer or product line of the slide figure, named in words
    the vocabulary does not know ("Export revenue"), so it is not a confirmed contradiction.
    """
    return abs(noted.value) < abs(shown.value) and not noted.cues & _RESTATED


def _numeric_finding(deck: Deck, slide: Slide, shown: Fact, noted: Fact) -> Finding:
    difference = noted.value - shown.value
    base = abs(shown.value) or abs(noted.value) or Decimal(1)
    share = abs(difference) / base
    worse = difference > 0 if shown.metric in HIGHER_IS_WORSE else difference < 0
    part = _maybe_part(shown, noted)
    omission = shown.metric in CORE_METRICS and worse and share >= MATERIAL_SHARE and not part
    if shown.period is None:
        confidence = 0.75
        when = "with no period stated on either"
    else:
        inherited = shown.period.inherited or (noted.period is not None and noted.period.inherited)
        confidence = 0.9 if inherited else 0.95
        when = f"for {shown.when}"
    if part:
        confidence = min(confidence, PART_CONFIDENCE)
    tags = [FindingTag.SLIDE_NOTES_CONTRADICTION]
    if omission:
        tags.append(FindingTag.CRITICAL_OMISSION)
    if part:
        reading = (
            " The notes figure is smaller and is not presented as a corrected or total figure, "
            "so it may be part of the slide figure (one store, channel, customer or product line)."
        )
    elif Cue.CORRECTION in noted.cues:
        reading = " The notes present their figure as the corrected or audited one."
    else:
        reading = ""
    metric = shown.label
    return make_finding(
        engine=EngineId.PPTX,
        detector=DUAL_TRACK,
        title=f"Slide {slide.index} and its notes disagree on {metric}: "
        f"{shown.shows()} vs {noted.shows()}",
        claim_text=shown.context,
        impact=ImpactTier.CORE_THESIS if omission else ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=confidence,
        explanation=(
            f"{where(deck, shown).capitalize()} states {shown.raw} for {metric} {when}. "
            f"{where(deck, noted).capitalize()} state {noted.raw} for the same metric and "
            f"period.{reading} The "
            f"two differ by {format_value(abs(difference), shown)} "
            f"({plain_number(share * 100, 1)}% of the slide figure). Speaker notes are not shown "
            "to the audience; ask which figure is correct before relying on the slide."
        ),
        evidence=[shown.anchor, noted.anchor],
        claim_anchors=[shown.anchor],
        tags=tags,
        trace={
            "metric": shown.metric.value,
            "period": shown.when,
            "slide_value": decimal_text(shown.value),
            "notes_value": decimal_text(noted.value),
            "difference": decimal_text(difference),
            "relative_difference": float(rounded(share, 4)),
            "material_omission": omission,
        },
        key=f"{slide.part}|{shown.metric.value}|{shown.when}|{sorted(shown.qualifiers)}",
    )


def _denials(deck: Deck, slide: Slide, facts: FactTable, notes_facts: list[Fact]) -> list[Finding]:
    claims = [
        a
        for a in facts.assertions
        if a.slide_index == slide.index and a.channel in SHOWN and a.assertion in _DENIED
    ]
    findings: list[Finding] = []
    for claim in claims:
        numeric, lexical = _disclosures(claim, facts, notes_facts)
        if numeric is not None:
            disclosure = _Disclosure(
                f"{numeric.raw} ({numeric.label})",
                numeric.context,
                numeric.anchor,
                Basis.DETERMINISTIC,
                0.9,
                decimal_text(numeric.value),
            )
        elif lexical is not None:
            disclosure = _Disclosure(
                f'"{lexical.term}"', lexical.text, lexical.anchor, Basis.PROBABILISTIC, 0.75, None
            )
        else:
            continue
        findings.append(_denial_finding(deck, slide, claim, disclosure))
    return findings


@dataclass(frozen=True)
class _Disclosure:
    what: str
    quoted: str
    anchor: SlideAnchor | TableCellAnchor
    basis: Basis
    confidence: float
    value: str | None


def _disclosures(
    claim: AssertionMention, facts: FactTable, notes_facts: list[Fact]
) -> tuple[Fact | None, Mention | None]:
    """The notes figure (or failing that, the notes wording) that the slide's claim denies."""
    actual = [f for f in notes_facts if f.modality is Modality.ACTUAL and f.aspect is Aspect.LEVEL]
    contradicting = DENIALS.get(claim.assertion, frozenset())
    lexical: list[Mention] = [
        a
        for a in facts.assertions
        if a.slide_index == claim.slide_index
        and a.channel is Channel.NOTES
        and a.assertion in contradicting
    ]
    numeric: list[Fact] = []
    if claim.assertion is Assertion.DEBT_FREE:
        numeric = [f for f in actual if f.metric is Metric.DEBT and f.value > 0]
    elif claim.assertion in {Assertion.PROFITABLE, Assertion.NO_LOSS}:
        numeric = [f for f in actual if f.metric is Metric.NET_INCOME and f.value < 0]
    elif claim.assertion is Assertion.NO_CLOSURE:
        numeric = [f for f in notes_facts if f.metric is Metric.STORES and Cue.CLOSING in f.cues]
        lexical = [
            s
            for s in facts.statuses
            if s.slide_index == claim.slide_index
            and s.channel is Channel.NOTES
            and s.status in {Status.CLOSING, Status.CLOSED}
        ]
    chosen: Fact | None = None
    if numeric:
        totals = [f for f in numeric if Cue.TOTAL in f.cues]
        chosen = max(totals or numeric, key=lambda f: abs(f.value))
    return chosen, (lexical[0] if lexical else None)


def _denial_finding(
    deck: Deck, slide: Slide, claim: AssertionMention, disclosure: _Disclosure
) -> Finding:
    name = slide_name(deck, slide.index)
    topic = _DENIED[claim.assertion]
    return make_finding(
        engine=EngineId.PPTX,
        detector=DUAL_TRACK,
        title=f'Slide {slide.index} says "{claim.term}"; its notes record {topic}',
        claim_text=claim.text,
        impact=ImpactTier.CORE_THESIS,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=disclosure.basis,
        confidence=disclosure.confidence,
        explanation=(
            f'{name.capitalize()} states "{claim.text}". The speaker notes of the same slide '
            f'record {disclosure.what}: "{disclosure.quoted}". The notes are not shown to the '
            f"audience, so the slide omits {topic} recorded in the file. Ask for the figures "
            "behind the notes before relying on the slide."
        ),
        evidence=[claim.anchor, disclosure.anchor],
        claim_anchors=[claim.anchor],
        tags=[FindingTag.SLIDE_NOTES_CONTRADICTION, FindingTag.CRITICAL_OMISSION],
        trace={
            "assertion": claim.assertion.value,
            "slide_term": claim.term,
            "notes_value": disclosure.value,
        },
        key=f"{slide.part}|{claim.assertion.value}",
    )
