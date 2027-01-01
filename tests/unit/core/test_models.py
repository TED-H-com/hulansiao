"""Validation and JSON contracts for findings and reports."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from hulansiao.core.models import (
    AuditReport,
    Basis,
    Claim,
    EngineId,
    EvidenceAnchor,
    ExternalSourceAnchor,
    FileLinesAnchor,
    Finding,
    HulanScore,
    ImageRegionAnchor,
    ImpactTier,
    MediaItem,
    RegistryAnchor,
    ScoreBand,
    Severity,
    SlideAnchor,
    TableCellAnchor,
    TargetInfo,
    TargetKind,
    TextSpanAnchor,
    Verdict,
    valid_unicode,
)
from hulansiao.core.ports import FixedClock

CLOCK = FixedClock(datetime(2026, 1, 2, 12, tzinfo=UTC))
SLIDE = SlideAnchor(slide_index=1, part="ppt/slides/slide1.xml", quote="Profit doubled")
IMAGE = MediaItem(id="chart", mime="image/png", width=80, height=60, data_b64="YWJj")


def _finding(
    *,
    evidence: tuple[EvidenceAnchor, ...] = (SLIDE,),
    verdict: Verdict = Verdict.VERIFIED,
    severity: Severity = Severity.INFO,
    basis: Basis = Basis.DETERMINISTIC,
    confidence: float = 1.0,
) -> Finding:
    return Finding(
        id="profit:1",
        engine=EngineId.PPTX,
        detector="profit",
        title="Annual profit",
        claim=Claim(text=SLIDE.quote, impact=ImpactTier.QUANTITATIVE_METRIC, anchors=(SLIDE,)),
        verdict=verdict,
        severity=severity,
        basis=basis,
        confidence=confidence,
        explanation="Compared the annual figures.",
        evidence=evidence,
    )


def _report(*findings: Finding) -> AuditReport:
    return AuditReport(
        id="report-1",
        tool_version="1.0",
        engine=EngineId.PPTX,
        target=TargetInfo(raw="deck.pptx", kind=TargetKind.PPTX, display_name="deck"),
        title="Annual results",
        started_at=CLOCK.now(),
        finished_at=CLOCK.now(),
        score=HulanScore(raw=0, value=0, band=ScoreBand.SOLID, total_weight=3),
        findings=findings,
        media=(IMAGE,),
    )


def test_finding_is_frozen() -> None:
    finding = _finding()
    with pytest.raises(ValidationError) as exc:
        finding.__setattr__("title", "Changed")
    assert exc.value.errors()[0]["type"] == "frozen_instance"


def test_finding_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError) as exc:
        Finding.model_validate({**_finding().model_dump(), "extra": "unexpected"})
    assert exc.value.errors()[0]["type"] == "extra_forbidden"


def test_claim_anchor_does_not_replace_finding_evidence() -> None:
    with pytest.raises(ValidationError, match="no evidence anchor"):
        _finding(evidence=())


@pytest.mark.parametrize(
    ("verdict", "severity"),
    [(Verdict.VERIFIED, Severity.LOW), (Verdict.UNVERIFIED_BOAST, Severity.INFO)],
)
def test_only_verified_findings_have_info_severity(verdict: Verdict, severity: Severity) -> None:
    with pytest.raises(ValidationError, match="INFO severity"):
        _finding(verdict=verdict, severity=severity)


@pytest.mark.parametrize(
    ("basis", "confidence", "expected"),
    [
        (Basis.DETERMINISTIC, 0.899, False),
        (Basis.DETERMINISTIC, 0.9, True),
        (Basis.REGISTRY, 0.9, True),
        (Basis.EXTERNAL_LOOKUP, 1.0, True),
        (Basis.PROBABILISTIC, 0.9, False),
        (Basis.PROBABILISTIC, 1.0, False),
    ],
)
def test_confirmation_requires_proof_and_confidence(
    basis: Basis, confidence: float, expected: bool
) -> None:
    assert _finding(basis=basis, confidence=confidence).confirmed is expected


@pytest.mark.parametrize(
    ("kind", "anchor"),
    [
        ("slide", SLIDE),
        ("file_lines", FileLinesAnchor(path="profit.py", line_start=4, line_end=4)),
        ("image_region", ImageRegionAnchor(image_id="chart", bbox=(0, 0, 20, 10))),
        ("text_span", TextSpanAnchor(document="post", start=0, end=6, quote="Profit")),
        (
            "external",
            ExternalSourceAnchor(
                url="https://example.org/report", source="filing", retrieved_at=CLOCK.now()
            ),
        ),
        (
            "registry",
            RegistryAnchor(
                entry_id="annual",
                field="profit",
                as_of=CLOCK.today(),
                source_url="https://example.org/annual",
                quote="2M",
            ),
        ),
        ("table_cell", TableCellAnchor(part="data.xlsx", sheet="Annual", cell="A1", value="2M")),
    ],
)
def test_report_round_trips_evidence(kind: str, anchor: EvidenceAnchor) -> None:
    report = _report(_finding(evidence=(anchor,)))
    restored = AuditReport.model_validate_json(report.model_dump_json())
    (evidence,) = restored.findings[0].evidence
    assert evidence.kind == kind
    assert type(evidence) is type(anchor)
    assert restored == report


def test_file_lines_reject_reversed_range() -> None:
    with pytest.raises(ValidationError, match="line_end"):
        FileLinesAnchor(path="data.py", line_start=3, line_end=2)


def test_text_span_rejects_reversed_range() -> None:
    with pytest.raises(ValidationError, match="end must"):
        TextSpanAnchor(document="post", start=3, end=2, quote="a")


def test_text_span_page_is_one_based() -> None:
    assert TextSpanAnchor(document="paper", start=0, end=1, quote="a", page=1).page == 1
    with pytest.raises(ValidationError, match="page"):
        TextSpanAnchor(document="paper", start=0, end=1, quote="a", page=0)


@pytest.mark.parametrize(
    "bbox",
    [(-1, 0, 1, 1), (0, -1, 1, 1), (0, 0, 0, 1), (0, 0, 1, 0), (0, 0, -1, 1), (0, 0, 1, -1)],
)
def test_image_region_rejects_invalid_bounds(bbox: tuple[int, int, int, int]) -> None:
    with pytest.raises(ValidationError, match="bbox"):
        ImageRegionAnchor(image_id="chart", bbox=bbox)


def test_report_rejects_duplicate_finding_ids() -> None:
    with pytest.raises(ValidationError, match="finding ids must be unique"):
        _report(_finding(), _finding(confidence=0.9))


def test_report_rejects_unknown_image_when_media_present() -> None:
    missing = ImageRegionAnchor(image_id="absent", bbox=(0, 0, 1, 1))
    with pytest.raises(ValidationError, match="unknown image 'absent'"):
        _report(_finding(evidence=(SLIDE, missing)))


def test_lone_surrogates_are_replaced_so_every_report_serialises() -> None:
    # "\udc9b" is how Python holds the byte 0x9b of a file name that is not UTF-8;
    # "\ud83d" is half of a surrogate pair, which JSON can escape on its own.
    target = TargetInfo(raw="deck\udc9b.pptx", kind=TargetKind.PPTX, display_name="deck\udc9b.pptx")
    anchor = SlideAnchor(slide_index=1, part="ppt/slides/slide1.xml", quote="Profit \ud83d up 😀")
    assert target.display_name == "deck\ufffd.pptx"
    assert target.raw == "deck\ufffd.pptx"
    assert anchor.quote == "Profit \ufffd up 😀"
    restored = AuditReport.model_validate_json(
        _report(_finding(evidence=(anchor,))).model_dump_json()
    )
    (evidence,) = restored.findings[0].evidence
    assert isinstance(evidence, SlideAnchor)
    assert evidence.quote == "Profit \ufffd up 😀"
    assert target.model_dump_json().encode("utf-8")
    assert valid_unicode("plain 文字 😀") == "plain 文字 😀"


def test_review_label_cannot_survive_a_missing_or_unkeyed_stage() -> None:
    raw = _report().model_dump(mode="json")
    raw["review_status"] = "DOUBLE_REVIEWED"
    first = {"name": "adversarial_llm", "status": "RAN", "keyed_review": True}
    last = {"name": "adversarial_challenge", "status": "RAN", "keyed_review": True}
    for stages in (
        [],
        [first],
        [last, first],
        [first, last, last],
        [first, {**last, "keyed_review": False}],
        [first, {**last, "status": "FAILED"}],
    ):
        with pytest.raises(ValidationError, match="review status"):
            AuditReport.model_validate({**raw, "stages": stages})
    both = AuditReport.model_validate({**raw, "stages": [first, last]})
    assert AuditReport.model_validate_json(both.model_dump_json()) == both
