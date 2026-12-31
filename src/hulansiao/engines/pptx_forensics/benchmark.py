"""Benchmark inflation: a target for each new store far above the store the deck cites.

"新店首年目標月營收 320 萬元" next to "對標門市：松丘本店月營收 100 萬元" sets each new unit at
3.2 times the reference the deck itself offers as its basis. The ratio is computed from the two
stated figures (same slide, same metric, same cadence); a ratio the slide states itself
(3.2 倍) is quoted alongside.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection
from decimal import Decimal
from typing import Final

from hulansiao.core.models import Basis, EngineId, Finding, FindingTag, ImpactTier, Verdict
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck
from hulansiao.engines.pptx_forensics.facts import (
    Aspect,
    Fact,
    FactTable,
    Modality,
    decimal_text,
    plain_number,
    rounded,
    slide_name,
)
from hulansiao.engines.pptx_forensics.lexicon import METRIC_LABELS
from hulansiao.engines.pptx_forensics.store_models import model_findings

BENCHMARK: Final = "pptx.benchmark"
#: A unit target at least this multiple of the cited reference is reported.
INFLATION_RATIO: Final = Decimal("1.5")
#: From this multiple on, the gap is large enough for high confidence.
STRONG_RATIO: Final = Decimal(2)
_UNIT_TARGETS: Final = frozenset({"new-unit", "per-unit"})
_CADENCES: Final = frozenset({"monthly", "daily", "annualized"})


def _cadence(fact: Fact) -> frozenset[str]:
    return fact.qualifiers & _CADENCES


def _is_reference(fact: Fact, listed: Collection[str]) -> bool:
    """A benchmark the deck cites, or the actual figure of an existing store the deck lists.

    Stores count when the deck lists them by name (a store table or a list after a colon); a
    store only named in a sentence next to its figure is not taken as the cited reference.
    """
    if fact.aspect is not Aspect.LEVEL or not fact.shown:
        return False
    if fact.modality is Modality.BENCHMARK:
        return True
    return fact.modality is Modality.ACTUAL and fact.entity is not None and fact.entity in listed


_AMOUNT_RANGE = re.compile(
    r"\d\s*(?:[萬億千]元?|元)?\s*(?:至|到|[-–—~～])\s*\d[\d,.]*\s*[萬億千元]"
)


def benchmark_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    by_slide: dict[int, list[Fact]] = defaultdict(list)
    for fact in facts.facts:
        if fact.shown and not _AMOUNT_RANGE.search(fact.context):
            by_slide[fact.slide_index].append(fact)
    listed = frozenset(facts.entities)
    findings: list[Finding] = []
    for index, slide_facts in sorted(by_slide.items()):
        targets = [
            f
            for f in slide_facts
            if f.modality is Modality.TARGET
            and f.aspect is Aspect.LEVEL
            and f.qualifiers & _UNIT_TARGETS
            and f.value > 0
        ]
        references = [f for f in slide_facts if _is_reference(f, listed) and f.value > 0]
        stated = [f for f in slide_facts if f.aspect is Aspect.RELATIVE and f.value > 0]
        for target in targets:
            matches = [
                r
                for r in references
                if r.metric is target.metric
                and _cadence(r) == _cadence(target)
                and r.comparable(target)
            ]
            if not matches:
                continue
            reference = max(matches, key=lambda r: (r.modality is Modality.BENCHMARK, r.value))
            ratio = target.value / reference.value
            if ratio < INFLATION_RATIO:
                continue
            multiple = next((s for s in stated if s.block in {target.block, reference.block}), None)
            findings.append(
                _finding(deck, index, target, reference, ratio=ratio, multiple=multiple)
            )
    findings.extend(model_findings(deck, detector=BENCHMARK, threshold=INFLATION_RATIO))
    return findings


def _finding(
    deck: Deck,
    index: int,
    target: Fact,
    reference: Fact,
    *,
    ratio: Decimal,
    multiple: Fact | None,
) -> Finding:
    name = slide_name(deck, index)
    cited = f"{reference.entity} at {reference.raw}" if reference.entity else reference.raw
    new = "new-unit" in target.qualifiers
    kind = "each new store" if new else "each store"
    unit = "new-store" if new else "per-store"
    measure = " ".join([*sorted(target.qualifiers - _UNIT_TARGETS), METRIC_LABELS[target.metric]])
    times = plain_number(ratio, 2)
    stated = (
        f" The slide itself states a multiple of {multiple.raw}." if multiple is not None else ""
    )
    evidence = [target.anchor, reference.anchor]
    if multiple is not None:
        evidence.append(multiple.anchor)
    return make_finding(
        engine=EngineId.PPTX,
        detector=BENCHMARK,
        title=f"Slide {index}: the {unit} {measure} target is {times}x the cited "
        f"benchmark ({target.shows()} vs {reference.shows()})",
        claim_text=target.context,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.DETERMINISTIC,
        confidence=0.9 if ratio >= STRONG_RATIO else 0.8,
        explanation=(
            f"{name.capitalize()} sets a target of {target.raw} {measure} for {kind} and "
            f'cites {cited} ("{reference.context}") as its reference. The target is {times} '
            f"times the reference ({target.shows()} / {reference.shows()}).{stated} The deck "
            f"does not show what would let {kind} reach that multiple of the reference; ask for "
            "the basis of the target before using it in a forecast."
        ),
        evidence=list(dict.fromkeys(evidence)),
        claim_anchors=[target.anchor],
        tags=[FindingTag.BENCHMARK_INFLATION],
        trace={
            "metric": target.metric.value,
            "target": decimal_text(target.value),
            "reference": decimal_text(reference.value),
            "ratio": float(rounded(ratio, 2)),
            "stated_multiple": decimal_text(multiple.value) if multiple is not None else None,
        },
        key=f"{index}|{target.metric.value}|{target.raw}|{reference.raw}",
    )
