"""Impact-weighted scores, veto floors and finding priority."""

import pytest

from hulansiao.core.models import (
    Basis,
    Claim,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    ReportLabel,
    ScoreBand,
    Severity,
    SlideAnchor,
    Verdict,
    VetoFloor,
    VetoFloorRule,
)
from hulansiao.core.scoring import (
    VERDICT_FACTORS,
    band_for,
    compute_score,
    rank_findings,
    severity_for,
)

CORE = ImpactTier.CORE_THESIS
METRIC = ImpactTier.QUANTITATIVE_METRIC
DETAIL = ImpactTier.SUPPORTING_DETAIL
TRIVIA = ImpactTier.BACKGROUND_TRIVIA
FABRICATED = Verdict.FABRICATED_OR_ANACHRONISM
CONTRADICTION = Verdict.INTERNAL_CONTRADICTION
BOAST = Verdict.UNVERIFIED_BOAST
OMISSION = FindingTag.CRITICAL_OMISSION
NOTES = FindingTag.SLIDE_NOTES_CONTRADICTION


def _finding(
    fid: str,
    verdict: Verdict,
    impact: ImpactTier = DETAIL,
    confidence: float = 1.0,
    *,
    basis: Basis = Basis.DETERMINISTIC,
    tags: tuple[FindingTag, ...] = (),
    detector: str = "metrics",
) -> Finding:
    return Finding(
        id=fid,
        engine=EngineId.PPTX,
        detector=detector,
        title=fid,
        claim=Claim(text="Revenue doubled", impact=impact),
        verdict=verdict,
        basis=basis,
        confidence=confidence,
        severity=severity_for(verdict, impact, confidence, tags),
        explanation="Compared with the sales sheet.",
        evidence=(SlideAnchor(slide_index=1, part="ppt/slides/slide1.xml", quote="2x"),),
        tags=tags,
    )


def test_verified_trivia_dilutes_a_core_fabrication() -> None:
    lie = _finding("lie", FABRICATED, CORE)
    checked = _finding("checked", Verdict.VERIFIED, TRIVIA)
    assert compute_score([lie]).raw == 100
    score = compute_score([lie, checked])
    assert score.total_weight == 5.2
    assert score.raw == round(100 * 5 / 5.2, 1)
    assert score.value == score.raw


def test_confidence_weights_both_numerator_and_denominator() -> None:
    score = compute_score(
        [
            _finding("growth", BOAST, CORE, 0.6),
            _finding("window", Verdict.CHERRY_PICKED, METRIC, 0.8),
            _finding("change", CONTRADICTION, DETAIL, 0.5),
            _finding("checked", Verdict.VERIFIED, TRIVIA, 0.5),
        ]
    )
    # Masses are 5 * .6, 3 * .8, 1 * .5 and .2 * .5. Verified contributes only weight.
    assert score.total_weight == 6
    assert score.raw == round(100 * (3 * 0.55 + 2.4 * 0.75 + 0.5 * 0.9) / 6, 1)
    assert [c.hulan_mass for c in score.contributions] == [1.65, 1.8, 0.45, 0.0]


def test_no_findings_gives_zero_and_insufficient_evidence() -> None:
    score = compute_score([])
    assert score.value == score.raw == score.total_weight == 0
    assert score.band is ScoreBand.INSUFFICIENT


@pytest.mark.parametrize(
    ("confidence", "band"), [(0.499, ScoreBand.INSUFFICIENT), (0.5, ScoreBand.MIXED)]
)
def test_minimum_scorable_mass(confidence: float, band: ScoreBand) -> None:
    score = compute_score([_finding("claim", BOAST, DETAIL, confidence)])
    assert score.value == 55
    assert score.band is band


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, ScoreBand.SOLID),
        (19.9, ScoreBand.SOLID),
        (20, ScoreBand.MOSTLY_SOLID),
        (39.9, ScoreBand.MOSTLY_SOLID),
        (40, ScoreBand.MIXED),
        (59.9, ScoreBand.MIXED),
        (60, ScoreBand.HYPE),
        (79.9, ScoreBand.HYPE),
        (80, ScoreBand.PURE_HULANSIAO),
        (100, ScoreBand.PURE_HULANSIAO),
    ],
)
def test_band_boundaries(value: float, expected: ScoreBand) -> None:
    assert band_for(value, total_weight=1) is expected


@pytest.mark.parametrize(
    ("basis", "confidence", "confirmed"),
    [
        (Basis.DETERMINISTIC, 0.9, True),
        (Basis.REGISTRY, 1.0, True),
        (Basis.PROBABILISTIC, 1.0, False),
        (Basis.DETERMINISTIC, 0.89, False),
    ],
)
def test_fabrication_floor(basis: Basis, confidence: float, confirmed: bool) -> None:
    lie = _finding("lie", FABRICATED, confidence=confidence, basis=basis)
    score = compute_score([lie, _finding("checked", Verdict.VERIFIED, CORE)])
    assert score.raw == round(100 * confidence / (confidence + 5), 1)
    if confirmed:
        assert score.value == 70
        assert score.band is ScoreBand.HYPE
        assert score.floors == (
            VetoFloor(rule=VetoFloorRule.FABRICATION_FLOOR, floor=70, triggered_by=("lie",)),
        )
    else:
        assert score.floors == ()
        assert score.value == score.raw


def test_financial_floor_identifies_both_confirmed_findings() -> None:
    score = compute_score(
        [
            _finding("loss", BOAST, tags=(OMISSION,)),
            _finding("notes", CONTRADICTION, tags=(NOTES,)),
            _finding("checked", Verdict.VERIFIED, CORE),
        ],
        [ReportLabel.FINANCIAL_DECK],
    )
    assert score.raw == round(100 * (0.55 + 0.9) / 7, 1)
    assert score.value == 65
    assert score.band is ScoreBand.HYPE
    assert score.floors == (
        VetoFloor(
            rule=VetoFloorRule.FINANCIAL_OMISSION_FLOOR,
            floor=65,
            triggered_by=("loss", "notes"),
        ),
    )


@pytest.mark.parametrize(
    ("financial", "omission", "notes"),
    [
        pytest.param(True, None, 1, id="missing-omission"),
        pytest.param(True, 1, None, id="missing-contradiction"),
        pytest.param(False, 1, 1, id="missing-label"),
        pytest.param(True, 0.89, 1, id="unconfirmed-omission"),
        pytest.param(True, 1, 0.89, id="unconfirmed-contradiction"),
    ],
)
def test_financial_floor_requires_all_ingredients(
    financial: bool, omission: float | None, notes: float | None
) -> None:
    findings = [_finding("checked", Verdict.VERIFIED, CORE)]
    if omission is not None:
        findings.append(_finding("loss", BOAST, confidence=omission, tags=(OMISSION,)))
    if notes is not None:
        findings.append(_finding("notes", CONTRADICTION, confidence=notes, tags=(NOTES,)))
    score = compute_score(findings, [ReportLabel.FINANCIAL_DECK] if financial else [])
    assert score.floors == ()
    assert score.value == score.raw < 65


@pytest.mark.parametrize(
    ("verdict", "impact", "confidence", "tags", "expected"),
    [
        (Verdict.VERIFIED, CORE, 1, (OMISSION,), Severity.INFO),
        (Verdict.VERIFIED, DETAIL, 0.3, (), Severity.INFO),
        (BOAST, DETAIL, 0.7, (OMISSION,), Severity.CRITICAL),
        (BOAST, DETAIL, 0.699, (OMISSION,), Severity.LOW),
        (FABRICATED, CORE, 0.7, (), Severity.CRITICAL),
        (FABRICATED, METRIC, 1, (), Severity.CRITICAL),
        (FABRICATED, CORE, 0.699, (), Severity.HIGH),
        (FABRICATED, DETAIL, 1, (), Severity.HIGH),
        (CONTRADICTION, CORE, 1, (), Severity.HIGH),
        (CONTRADICTION, DETAIL, 1, (), Severity.MEDIUM),
        (Verdict.CONTRADICTED_BY_SOURCE, CORE, 1, (), Severity.HIGH),
        (Verdict.CONTRADICTED_BY_SOURCE, DETAIL, 1, (), Severity.MEDIUM),
        (Verdict.CONTRADICTED_BY_SOURCE, TRIVIA, 1, (), Severity.LOW),
        (Verdict.CHERRY_PICKED, METRIC, 1, (), Severity.HIGH),
        (Verdict.CHERRY_PICKED, DETAIL, 1, (), Severity.MEDIUM),
        (BOAST, METRIC, 1, (), Severity.MEDIUM),
        (BOAST, DETAIL, 1, (), Severity.LOW),
        (FABRICATED, TRIVIA, 1, (), Severity.LOW),
        (CONTRADICTION, TRIVIA, 1, (), Severity.LOW),
        (CONTRADICTION, CORE, 0.5, (), Severity.HIGH),
        (CONTRADICTION, CORE, 0.499, (), Severity.MEDIUM),
        (BOAST, CORE, 0.499, (), Severity.LOW),
        (BOAST, DETAIL, 0.499, (), Severity.LOW),
    ],
)
def test_severity_table(
    verdict: Verdict,
    impact: ImpactTier,
    confidence: float,
    tags: tuple[FindingTag, ...],
    expected: Severity,
) -> None:
    assert severity_for(verdict, impact, confidence, tags) is expected


def test_rank_by_severity_then_hulan_mass_then_detector_then_id() -> None:
    findings = [
        _finding("a", BOAST, METRIC, 0.5, detector="alpha"),
        _finding("b", CONTRADICTION, detector="beta"),
        _finding("d", CONTRADICTION, detector="alpha"),
        _finding("c", CONTRADICTION, detector="alpha"),
        _finding("e", FABRICATED, DETAIL, 0.5, detector="last"),
    ]
    # High severity wins with mass .5. Among medium findings .9 beats 3 * .5 * .55.
    ranked = rank_findings(findings, compute_score(findings))
    assert [f.id for f in ranked] == ["e", "c", "d", "b", "a"]


def test_every_verdict_has_a_factor_and_source_contradiction_never_floors() -> None:
    assert set(VERDICT_FACTORS) == set(Verdict)
    finding = _finding("src", Verdict.CONTRADICTED_BY_SOURCE, CORE, 1.0)
    score = compute_score([finding])
    assert score.value == pytest.approx(90.0)
    assert score.floors == ()
