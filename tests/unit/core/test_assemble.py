"""Report assembly and the shared engine helpers using local files and a fake fetcher."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import hulansiao
from hulansiao.core.assemble import assemble_report
from hulansiao.core.errors import InputError, LimitExceededError, UpstreamError
from hulansiao.core.limits import Limits
from hulansiao.core.models import (
    Basis,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    ReportLabel,
    ScoreBand,
    Severity,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.ports import FetchResult, FixedClock
from hulansiao.core.router import route
from hulansiao.core.scoring import severity_for
from hulansiao.engines.base import EngineContext, dedupe, make_finding, read_target_bytes

CLOCK = FixedClock(datetime(2026, 1, 2, 12, tzinfo=UTC))
URL = "https://example.org/report.pdf"


def _finding(
    confidence: float,
    *,
    key: str = "sales",
    claim: str = "Sales tripled",
    verdict: Verdict = Verdict.FABRICATED_OR_ANACHRONISM,
    tags: tuple[FindingTag, ...] = (),
) -> Finding:
    return make_finding(
        engine=EngineId.SOCIAL,
        detector="growth",
        title="Annual sales",
        key=key,
        claim_text=claim,
        impact=ImpactTier.CORE_THESIS,
        verdict=verdict,
        basis=Basis.DETERMINISTIC,
        confidence=confidence,
        explanation="Compared the post with the annual figures.",
        evidence=[TextSpanAnchor(document="post", start=0, end=len(claim), quote=claim)],
        tags=tags,
    )


def test_assemble_scores_ranks_and_stamps_report() -> None:
    checked = _finding(1, key="verified", verdict=Verdict.VERIFIED)
    lie = _finding(1)
    label = ReportLabel.VAPORWARE
    start = CLOCK.now()
    finish = start + timedelta(seconds=2)
    report = assemble_report(
        target=route("Sales tripled last year"),
        engine=EngineId.SOCIAL,
        title="Annual sales",
        findings=[checked, lie],
        labels=[label, label],
        notices=["No chart", "No source", "No chart"],
        started_at=start,
        finished_at=finish,
    )
    assert report.score.raw == 50
    assert report.score.value == 70
    assert report.score.band is ScoreBand.HYPE
    assert report.findings == (lie, checked)
    assert report.labels == (label,)
    assert report.notices == ("No chart", "No source")
    assert report.tool_version == hulansiao.__version__
    assert report.started_at == start
    assert report.finished_at == finish


@pytest.mark.parametrize("labels", [(), (ReportLabel.INSUFFICIENT_EVIDENCE,)])
def test_insufficient_evidence_label_appears_once(labels: tuple[ReportLabel, ...]) -> None:
    report = assemble_report(
        target=route(URL),
        engine=EngineId.PAPER,
        title="Paper",
        findings=[],
        labels=labels,
        started_at=CLOCK.now(),
        finished_at=CLOCK.now(),
    )
    assert report.score.band is ScoreBand.INSUFFICIENT
    assert report.labels == (ReportLabel.INSUFFICIENT_EVIDENCE,)
    assert report.target.raw == URL


@pytest.mark.parametrize(("length", "suffix"), [(200, ""), (201, "…")])
def test_report_inline_target_preview(length: int, suffix: str) -> None:
    report = assemble_report(
        target=route("a" * length),
        engine=EngineId.SOCIAL,
        title="Post",
        findings=[],
        labels=[],
        started_at=CLOCK.now(),
        finished_at=CLOCK.now(),
    )
    assert report.target.raw == "a" * 200 + suffix


@pytest.mark.parametrize(
    ("confidence", "expected"),
    [
        (-0.1, 0.0),
        (1.2, 1.0),
        (0.7634, 0.763),
        (0.5128, 0.513),
        pytest.param(0.6999, 0.7, id="round-to-critical"),
    ],
)
def test_make_finding_confidence_and_severity(confidence: float, expected: float) -> None:
    finding = _finding(confidence)
    assert finding.confidence == expected
    assert finding.severity is severity_for(
        finding.verdict, finding.claim.impact, finding.confidence, finding.tags
    )


def test_make_finding_passes_distinct_tags_to_severity_rule() -> None:
    omission = FindingTag.CRITICAL_OMISSION
    short = FindingTag.SHORT_SAMPLE
    finding = _finding(0.8, verdict=Verdict.UNVERIFIED_BOAST, tags=(short, omission, short))
    assert finding.tags == (short, omission)
    assert finding.severity is Severity.CRITICAL


def test_finding_id_uses_explicit_key_even_when_claim_changes() -> None:
    original = _finding(1)
    assert original.id == _finding(0.6, claim="Sales grew 3x").id
    assert original.id != _finding(1, key="costs").id


def test_dedupe_preserves_first_finding_per_id_in_input_order() -> None:
    first = _finding(0.6)
    other = _finding(0.9, key="another")
    later = _finding(1)
    assert dedupe([first, other, later, other]) == (first, other)


class _FakeFetcher:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self.body = body

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        assert url == URL
        return FetchResult(url, self.status, {}, self.body, CLOCK.now())

    def post(
        self,
        url: str,
        *,
        json_body: object,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        pytest.fail(f"Unexpected POST to {url}")


def test_read_local_file_at_and_above_limit(tmp_path: Path) -> None:
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK, limits=Limits(max_input_bytes=5))
    path = tmp_path / "report.pdf"
    path.write_bytes(b"%PDF-")
    target = route(str(path))
    assert read_target_bytes(target, ctx) == b"%PDF-"
    path.write_bytes(b"%PDF-1")
    with pytest.raises(LimitExceededError):
        read_target_bytes(target, ctx)


def test_url_requires_fetcher(tmp_path: Path) -> None:
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK)
    with pytest.raises(InputError, match="network access"):
        read_target_bytes(route(URL), ctx)


def test_read_url_returns_response_body(tmp_path: Path) -> None:
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK, fetcher=_FakeFetcher(200, b"%PDF-1.7"))
    assert read_target_bytes(route(URL), ctx) == b"%PDF-1.7"


def test_url_response_above_input_limit(tmp_path: Path) -> None:
    ctx = EngineContext(
        workdir=tmp_path,
        clock=CLOCK,
        limits=Limits(max_input_bytes=5),
        fetcher=_FakeFetcher(200, b"%PDF-1"),
    )
    with pytest.raises(LimitExceededError):
        read_target_bytes(route(URL), ctx)


def test_url_http_error(tmp_path: Path) -> None:
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK, fetcher=_FakeFetcher(404, b"missing"))
    with pytest.raises(UpstreamError, match="HTTP 404"):
        read_target_bytes(route(URL), ctx)


def test_only_probabilistic_findings_carry_an_interpretation_notice() -> None:
    finding = _finding(0.6, verdict=Verdict.INTERNAL_CONTRADICTION).model_copy(
        update={"basis": Basis.PROBABILISTIC}
    )
    report = assemble_report(
        target=route("Sales tripled last year"),
        engine=EngineId.SOCIAL,
        title="Annual sales",
        findings=[finding],
        labels=[],
        started_at=CLOCK.now(),
        finished_at=CLOCK.now(),
    )
    assert report.score.value == 90
    assert report.score.floors == ()
    assert any(n.startswith("All findings are probabilistic") for n in report.notices)


@pytest.mark.parametrize(("wrong", "expected"), [(0, 0), (1, 9), (10, 90)])
def test_verified_equations_count_towards_audited_mass(wrong: int, expected: int) -> None:
    from hulansiao.report.html import render_html
    from hulansiao.report.markdown import render_markdown
    from hulansiao.report.summary import summarize
    from hulansiao.web.view import report_view

    errors = [
        _finding(0.9, key=str(i), verdict=Verdict.INTERNAL_CONTRADICTION) for i in range(wrong)
    ]
    correct = [_finding(0.9, key=str(i), verdict=Verdict.VERIFIED) for i in range(wrong, 10)]
    report = assemble_report(
        target=route(URL),
        engine=EngineId.SOCIAL,
        title="Figures",
        findings=errors,
        verifications=correct,
        labels=[],
        started_at=CLOCK.now(),
        finished_at=CLOCK.now(),
    )
    assert report.score.value == expected
    assert len(report.score.contributions) == 10
    assert len(report.findings) == wrong
    assert report.verifications == tuple(correct)
    for view in (summarize(report), report_view(report)):
        rows = view["verifications"]
        assert isinstance(rows, list)
        assert len(rows) == 10 - wrong
    for body in (render_html(report), render_markdown(report)):
        assert ("算式相符" in body) == bool(correct)
    if errors:
        with pytest.raises(ValueError, match="verified evidence"):
            type(report).model_validate({**report.model_dump(), "verifications": errors})


@pytest.mark.parametrize("operation", ["citation_label", "cross_page"])
def test_structural_matches_do_not_dilute_a_discrepancy(operation: str) -> None:
    matches = [
        _finding(0.9, key=f"label{i}", verdict=Verdict.VERIFIED).model_copy(
            update={"trace": {"operation": operation}}
        )
        for i in range(100)
    ]
    report = assemble_report(
        target=route(URL),
        engine=EngineId.SOCIAL,
        title="Figures",
        findings=[_finding(0.9, key="error", verdict=Verdict.INTERNAL_CONTRADICTION)],
        verifications=matches,
        labels=[],
        started_at=CLOCK.now(),
        finished_at=CLOCK.now(),
    )
    assert len(report.verifications) == 100
    assert len(report.score.contributions) == 1
    assert report.score.value == 90
    assert any("unscored" in message for message in report.notices)
