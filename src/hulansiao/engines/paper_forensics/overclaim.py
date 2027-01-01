"""Overclaims: strong wording about the paper's own results against what the paper reports.

Sentences in the paper's own voice that claim superiority ("state-of-the-art", "outperforms",
"best result"), statistical significance ("significantly", 顯著) or priority
("the first to", 首創) are checked against an inventory of the whole text: is any baseline or
comparison described, is variance reported (standard deviation, confidence interval, error
bars) or are results averaged over several runs, does the paper admit to a single run, is a
statistical test named next to its p-values. Each gap is listed in the finding. These are
heuristics over the paper's own text and are reported as probabilistic.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.core.text import Sentence, truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.paper_forensics.pdftext import PaperText

DETECTOR: Final = "paper.overclaim"
MAX_FINDINGS: Final = 8
BASE_CONFIDENCE: Final = 0.4
STEP: Final = 0.1
MAX_CONFIDENCE: Final = 0.75
PRIORITY_CONFIDENCE: Final = 0.35

GAP_BASELINE: Final = "no baseline or comparison is described"
GAP_ABLATION: Final = "no ablation study is reported"
GAP_VARIANCE: Final = (
    "no variance (standard deviation, confidence interval or error bars) is reported"
)
GAP_SINGLE_RUN: Final = "the paper states that results come from a single run"
GAP_P_WITHOUT_TEST: Final = "a p-value is given without naming the statistical test"
GAP_NO_TEST: Final = "no statistical test is named"
GAP_PRIORITY: Final = (
    "priority cannot be checked from the paper itself, which has no related-work section"
)
_SHORT: Final = {
    GAP_BASELINE: "no baseline",
    GAP_ABLATION: "no ablation",
    GAP_VARIANCE: "no variance",
    GAP_SINGLE_RUN: "single run",
    GAP_P_WITHOUT_TEST: "p-value without test",
    GAP_NO_TEST: "no statistical test",
    GAP_PRIORITY: "priority unchecked",
}


class Cue(StrEnum):
    SUPERIORITY = "superiority"
    SIGNIFICANCE = "significance"
    PRIORITY = "priority"


_CUES: Final = {
    Cue.SUPERIORITY: re.compile(
        r"\bstate[- ]of[- ]the[- ]art\b|\bSOTA\b|\boutperform\w*|\bsurpass\w*|"
        r"\bbest (?:result|performance|accuracy|score|model)s?\b|\bsuperior to\b|"
        r"\bnew (?:state|record)\b|\bunprecedented\b|\bby a (?:large|wide) margin\b|"
        r"領先|優於|超越|最佳|最先進",
        re.IGNORECASE,
    ),
    # A bare p-value bound supplies context via _P_VALUE. The study's chosen alpha
    # and any multiple-testing correction cannot be inferred from the bound alone.
    Cue.SIGNIFICANCE: re.compile(r"\b(?:statistically )?significant(?:ly)?\b|顯著", re.IGNORECASE),
    Cue.PRIORITY: re.compile(
        r"\b(?:the|our) first (?:to|time|work|method|study|approach|model|system|framework)\b|"
        r"\bfor the first time\b|\bfirst[- ]ever\b|\bpioneer\w*|\bgroundbreaking\b|"
        r"首創|首次|首個|第一個",
        re.IGNORECASE,
    ),
}
_NEGATED: Final = re.compile(
    r"\b(?:in|non-?)significant\b|"
    r"\b(?:not|no|nor|never|without|neither)\b(?:\W+\w+){0,2}?\W+"
    r"(?:significant|state|outperform|best|first)|"
    r"不顯著|未顯著|並未",
    re.IGNORECASE,
)
_OWN_VOICE: Final = re.compile(
    r"\b(?:we|our|ours|this (?:paper|work|study|article)|the proposed)\b|本研究|本文|我們",
    re.IGNORECASE,
)
_HEDGE: Final = re.compile(
    r"\b(?:may|might|could|possibly|potentially|suggests?|appears? to|likely)\b|可能",
    re.IGNORECASE,
)
_MARKER: Final = re.compile(r"\[\d{1,4}(?:\s*[-–,;]\s*\d{1,4})*\]|\([A-Z][^()]{0,80}\d{4}[a-z]?\)")
_NUMBER: Final = re.compile(r"\d")

_VARIANCE: Final = re.compile(
    r"±|\+/-|\bstd\.?\b|\bs\.d\.|standard (?:deviation|error)|\bSEM\b|confidence interval|"
    r"\b\d{2}\s?% CI\b|\bCIs?\b|error bars?|interquartile|標準差|信賴區間|誤差範圍",
)
_MULTI_RUN: Final = re.compile(
    r"\b(?:\d+|two|three|four|five|six|seven|eight|nine|ten|several|multiple)\s+"
    r"(?:random |different |independent )?(?:seeds|runs|trials|repetitions|restarts)\b|"
    r"\baverag\w* (?:over|across) \d+|\bmean (?:of|over) \d+|\bindependent runs\b",
    re.IGNORECASE,
)
_SINGLE_RUN: Final = re.compile(
    r"\b(?:a single|one|only one) (?:training |random |experimental )?(?:run|seed|trial)\b|"
    r"\bsingle[- ](?:run|seed)\b|\bonly once\b|單次",
    re.IGNORECASE,
)
_BASELINE: Final = re.compile(
    r"\bbaselines?\b|\bcompar(?:e|ed|ing|ison)\b|\bversus\b|\bvs\.?(?=\s)|對照|基準",
    re.IGNORECASE,
)
_ABLATION: Final = re.compile(r"\bablat\w*|消融", re.IGNORECASE)
_TEST: Final = re.compile(
    r"\bt-?test\b|student'?s t\b|\bwilcoxon\b|mann[- ]whitney|chi[- ]?squared?|χ2|\banova\b|"
    r"\bbootstrap\w*|permutation test|mcnemar|kruskal|signed[- ]rank|bonferroni|"
    r"fisher'?s exact|\bz-test\b|檢定",
    re.IGNORECASE,
)
_P_VALUE: Final = re.compile(r"\bp\s*[<=≤]\s*0?\.\d+|\bp-?values?\b", re.IGNORECASE)


@dataclass(frozen=True)
class Inventory:
    """What the paper reports about its own experiments (outside the reference list)."""

    baseline: bool
    variance: bool
    multi_run: bool
    single_run: Sentence | None
    ablation: bool
    test: bool
    p_value: Sentence | None
    related_work: bool


def inventory(sentences: Sequence[Sentence], section_names: Sequence[str]) -> Inventory:
    def first(pattern: re.Pattern[str]) -> Sentence | None:
        return next((s for s in sentences if pattern.search(s.text)), None)

    return Inventory(
        baseline=first(_BASELINE) is not None,
        variance=first(_VARIANCE) is not None,
        multi_run=first(_MULTI_RUN) is not None,
        single_run=first(_SINGLE_RUN),
        ablation=first(_ABLATION) is not None,
        test=first(_TEST) is not None,
        p_value=first(_P_VALUE),
        related_work=any(
            name in ("related work", "background", "literature review") for name in section_names
        ),
    )


def gaps(cues: set[Cue], found: Inventory) -> list[str]:
    """What the paper does not report that the claim's wording would need."""
    missing: list[str] = []
    if Cue.SUPERIORITY in cues:
        if not found.baseline:
            missing.append(GAP_BASELINE)
        if not found.ablation:
            missing.append(GAP_ABLATION)
    if cues & {Cue.SUPERIORITY, Cue.SIGNIFICANCE}:
        if not (found.variance or found.multi_run):
            missing.append(GAP_VARIANCE)
        if found.single_run is not None:
            missing.append(GAP_SINGLE_RUN)
    if Cue.SIGNIFICANCE in cues and not found.test:
        missing.append(GAP_P_WITHOUT_TEST if found.p_value is not None else GAP_NO_TEST)
    return missing


@dataclass(frozen=True)
class Claim:
    sentence: Sentence
    cues: frozenset[Cue]
    missing: tuple[str, ...]
    impact: ImpactTier
    confidence: float


def find_claims(
    paper: PaperText,
    sentences: Sequence[Sentence],
    found: Inventory,
    core_spans: Sequence[tuple[int, int]],
) -> list[Claim]:
    claims: list[Claim] = []
    for sentence in sentences:
        text = sentence.text
        cues = {cue for cue, pattern in _CUES.items() if pattern.search(text)}
        if not cues or _MARKER.search(text) or _NEGATED.search(text):
            continue
        core = any(start <= sentence.start < end for start, end in core_spans)
        if not (core or _OWN_VOICE.search(text) or _NUMBER.search(text)):
            continue
        missing = gaps(cues, found)
        hedged = bool(_HEDGE.search(text))
        if missing:
            confidence = min(MAX_CONFIDENCE, BASE_CONFIDENCE + STEP * len(missing))
        elif cues == {Cue.PRIORITY} and not found.related_work:
            missing = [GAP_PRIORITY]
            confidence = PRIORITY_CONFIDENCE
        else:
            continue
        if hedged:
            confidence -= STEP
        if core:
            impact = ImpactTier.CORE_THESIS
        elif _NUMBER.search(text):
            impact = ImpactTier.QUANTITATIVE_METRIC
        else:
            impact = ImpactTier.SUPPORTING_DETAIL
        claims.append(
            Claim(sentence, frozenset(cues), tuple(missing), impact, round(confidence, 3))
        )
    rank = {
        ImpactTier.CORE_THESIS: 0,
        ImpactTier.QUANTITATIVE_METRIC: 1,
        ImpactTier.SUPPORTING_DETAIL: 2,
    }
    claims.sort(key=lambda c: (rank.get(c.impact, 3), -c.confidence, c.sentence.start))
    return claims[:MAX_FINDINGS]


def overclaim_findings(
    paper: PaperText, claims: Sequence[Claim], found: Inventory
) -> list[Finding]:
    findings: list[Finding] = []
    for claim in claims:
        sentence = claim.sentence
        page = paper.page_at(sentence.start)
        kinds = " and ".join(sorted(cue.value for cue in claim.cues))
        short = list(dict.fromkeys(_SHORT[item] for item in claim.missing))
        evidence: list[EvidenceAnchor] = [paper.anchor(sentence.start, sentence.end)]
        evidence.extend(
            paper.anchor(support.start, support.end)
            for support in (found.single_run, found.p_value)
            if support is not None
            and support.start != sentence.start
            and _cites_gap(support, found, claim)
        )
        explanation = (
            f'On page {page} the paper states: "{truncate(sentence.text, 300)}". This is a '
            f"{kinds} claim, but {'; '.join(claim.missing)}. Wording this strong needs that "
            "support in the paper; a reviewer should check the results section."
        )
        findings.append(
            make_finding(
                engine=EngineId.PAPER,
                detector=DETECTOR,
                title=f"{kinds.capitalize()} claim on page {page}: {', '.join(short)}",
                claim_text=truncate(sentence.text, 400),
                impact=claim.impact,
                verdict=Verdict.UNVERIFIED_BOAST,
                basis=Basis.PROBABILISTIC,
                confidence=claim.confidence,
                explanation=explanation,
                evidence=evidence,
                claim_anchors=[paper.anchor(sentence.start, sentence.end)],
                tags=[FindingTag.OVERCLAIM],
                trace=_trace(claim),
                key=f"{sentence.start}:{sentence.text[:120]}",
            )
        )
    return findings


def _trace(claim: Claim) -> dict[str, JsonValue]:
    cues: list[JsonValue] = [cue.value for cue in sorted(claim.cues)]
    missing: list[JsonValue] = list(claim.missing)
    return {"cues": cues, "missing": missing}


def _cites_gap(support: Sentence, found: Inventory, claim: Claim) -> bool:
    """Only anchor the single-run or p-value sentence when the finding lists that gap."""
    if support is found.single_run:
        return GAP_SINGLE_RUN in claim.missing
    return GAP_P_WITHOUT_TEST in claim.missing
