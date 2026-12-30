"""Impact-weighted Hulan score with veto floors.

score_raw = 100 * sum(w_i * c_i * f_i) / sum(w_i * c_i)

w_i  impact weight of the claim tier (CORE_THESIS 5.0 ... BACKGROUND_TRIVIA 0.2)
c_i  calibrated confidence of the finding (0..1)
f_i  verdict factor (VERIFIED 0.0 ... FABRICATED_OR_ANACHRONISM 1.0)

Verified claims stay in the denominator, so a deck full of checked-and-true numbers scores
low, while a single core lie is not washed out by trivia (trivia weighs 0.2, a core claim 5.0).
Veto floors then lift the score when proof is confirmed (non-probabilistic basis, c >= 0.9):

* any confirmed FABRICATED_OR_ANACHRONISM finding  -> score >= 70
* financial deck with a confirmed CRITICAL_OMISSION and a confirmed
  SLIDE_NOTES_CONTRADICTION finding                -> score >= 65
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Final

from hulansiao.core.models import (
    IMPACT_WEIGHTS,
    SEVERITY_RANK,
    Finding,
    FindingTag,
    HulanScore,
    ImpactTier,
    ReportLabel,
    ScoreBand,
    ScoreContribution,
    Severity,
    Verdict,
    VetoFloor,
    VetoFloorRule,
)

VERDICT_FACTORS: Final[dict[Verdict, float]] = {
    Verdict.VERIFIED: 0.0,
    Verdict.UNVERIFIED_BOAST: 0.55,
    Verdict.CHERRY_PICKED: 0.75,
    Verdict.INTERNAL_CONTRADICTION: 0.9,
    Verdict.CONTRADICTED_BY_SOURCE: 0.9,
    Verdict.FABRICATED_OR_ANACHRONISM: 1.0,
}

FABRICATION_FLOOR: Final = 70.0
FINANCIAL_OMISSION_FLOOR: Final = 65.0

#: Below this total weighted mass the report says "insufficient evidence" instead of a band.
MIN_SCORABLE_MASS: Final = 0.5


def severity_for(
    verdict: Verdict, impact: ImpactTier, confidence: float, tags: Iterable[FindingTag] = ()
) -> Severity:
    """Deterministic severity so that every engine ranks findings the same way."""
    if verdict is Verdict.VERIFIED:
        return Severity.INFO
    tag_set = set(tags)
    heavy = impact in (ImpactTier.CORE_THESIS, ImpactTier.QUANTITATIVE_METRIC)
    if FindingTag.CRITICAL_OMISSION in tag_set and confidence >= 0.7:
        return Severity.CRITICAL
    if verdict is Verdict.FABRICATED_OR_ANACHRONISM:
        level = Severity.CRITICAL if heavy and confidence >= 0.7 else Severity.HIGH
    elif verdict in (
        Verdict.INTERNAL_CONTRADICTION,
        Verdict.CONTRADICTED_BY_SOURCE,
        Verdict.CHERRY_PICKED,
    ):
        level = Severity.HIGH if heavy else Severity.MEDIUM
    else:
        level = Severity.MEDIUM if heavy else Severity.LOW
    if impact is ImpactTier.BACKGROUND_TRIVIA:
        level = Severity.LOW
    if confidence < 0.5:
        level = _downgrade(level)
    return level


def _downgrade(level: Severity) -> Severity:
    order = (Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM, Severity.LOW)
    index = order.index(level)
    return order[min(index + 1, len(order) - 1)]


def band_for(value: float, total_weight: float) -> ScoreBand:
    if total_weight < MIN_SCORABLE_MASS:
        return ScoreBand.INSUFFICIENT
    if value < 20:
        return ScoreBand.SOLID
    if value < 40:
        return ScoreBand.MOSTLY_SOLID
    if value < 60:
        return ScoreBand.MIXED
    if value < 80:
        return ScoreBand.HYPE
    return ScoreBand.PURE_HULANSIAO


def compute_score(findings: Sequence[Finding], labels: Iterable[ReportLabel] = ()) -> HulanScore:
    contributions: list[ScoreContribution] = []
    total_mass = 0.0
    hulan_mass = 0.0
    for finding in findings:
        weight = IMPACT_WEIGHTS[finding.claim.impact]
        factor = VERDICT_FACTORS[finding.verdict]
        mass = weight * finding.confidence
        h_mass = mass * factor
        total_mass += mass
        hulan_mass += h_mass
        contributions.append(
            ScoreContribution(
                finding_id=finding.id,
                impact_weight=weight,
                confidence=finding.confidence,
                verdict_factor=factor,
                weighted_mass=round(mass, 6),
                hulan_mass=round(h_mass, 6),
            )
        )
    raw = 100.0 * hulan_mass / total_mass if total_mass > 0 else 0.0
    raw = _clamp(raw)

    floors = _floors(findings, set(labels))
    value = max([raw, *(f.floor for f in floors)])
    value = round(_clamp(value), 1)
    return HulanScore(
        value=value,
        raw=round(raw, 1),
        band=band_for(value, total_mass),
        floors=tuple(floors),
        contributions=tuple(contributions),
        total_weight=round(total_mass, 6),
    )


def _floors(findings: Sequence[Finding], labels: set[ReportLabel]) -> list[VetoFloor]:
    floors: list[VetoFloor] = []
    fabricated = [
        f.id for f in findings if f.verdict is Verdict.FABRICATED_OR_ANACHRONISM and f.confirmed
    ]
    if fabricated:
        floors.append(
            VetoFloor(
                rule=VetoFloorRule.FABRICATION_FLOOR,
                floor=FABRICATION_FLOOR,
                triggered_by=tuple(fabricated),
            )
        )
    if ReportLabel.FINANCIAL_DECK in labels:
        omissions = [
            f.id
            for f in findings
            if FindingTag.CRITICAL_OMISSION in f.tags
            and f.confirmed
            and f.verdict is not Verdict.VERIFIED
        ]
        contradictions = [
            f.id
            for f in findings
            if FindingTag.SLIDE_NOTES_CONTRADICTION in f.tags
            and f.confirmed
            and f.verdict is not Verdict.VERIFIED
        ]
        if omissions and contradictions:
            floors.append(
                VetoFloor(
                    rule=VetoFloorRule.FINANCIAL_OMISSION_FLOOR,
                    floor=FINANCIAL_OMISSION_FLOOR,
                    triggered_by=tuple(dict.fromkeys([*omissions, *contradictions])),
                )
            )
    return floors


def rank_findings(findings: Iterable[Finding], score: HulanScore) -> tuple[Finding, ...]:
    """Severity first, then share of the score, then detector id for a stable order."""
    mass = {c.finding_id: c.hulan_mass for c in score.contributions}
    return tuple(
        sorted(
            findings,
            key=lambda f: (-SEVERITY_RANK[f.severity], -mass.get(f.id, 0.0), f.detector, f.id),
        )
    )


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))
