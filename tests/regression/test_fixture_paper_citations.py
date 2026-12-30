"""Fixture 4: an invented reference and a misquoted one are both caught, with evidence.

The committed PDF is audited through AuditService against the Local Mock Upstream's
scholarly routes, in process (no sockets): reference [1] has a DOI that no index knows and a
title no index holds; reference [2] (arXiv:1706.03762) is cited for the opposite of its
abstract; reference [3] exists and is cited correctly.
"""

from __future__ import annotations

import pytest

from hulansiao.core.models import (
    AuditReport,
    Basis,
    ExternalSourceAnchor,
    Finding,
    FindingTag,
    ReportLabel,
    TextSpanAnchor,
    Verdict,
    VetoFloorRule,
)
from hulansiao.core.ports import FixedClock
from hulansiao.service.audit import Adapters, AuditService
from hulansiao_testkit.pdfs import (
    AUDIT_TIME,
    FIXTURE_PATH,
    HALLUCINATED_DOI,
    LAUNDERING_SENTENCE,
    MockUpstreamFetcher,
    citation_fixture_paper,
    scholarly_options,
)


@pytest.fixture(scope="module")
def report() -> AuditReport:
    clock = FixedClock(AUDIT_TIME)
    service = AuditService(
        clock=clock,
        options=scholarly_options(),
        adapters=Adapters(fetcher=MockUpstreamFetcher(clock)),
    )
    return service.audit(str(FIXTURE_PATH))


def _one(report: AuditReport, detector: str) -> Finding:
    (finding,) = [f for f in report.findings if f.detector == detector]
    return finding


def test_committed_fixture_matches_the_generator() -> None:
    assert FIXTURE_PATH.read_bytes() == citation_fixture_paper()


def test_invented_reference_is_caught(report: AuditReport) -> None:
    finding = _one(report, "paper.reference_existence")
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert finding.basis is Basis.EXTERNAL_LOOKUP
    assert finding.confidence == 0.95
    assert finding.confirmed
    assert FindingTag.HALLUCINATED_REFERENCE in finding.tags
    assert (
        f"[1] gives DOI {HALLUCINATED_DOI}, which is not found in Crossref, OpenAlex or "
        "Semantic Scholar as of 2026-12-30." in finding.explanation
    )
    entry = finding.evidence[0]
    assert isinstance(entry, TextSpanAnchor)
    assert entry.document == "paper.pdf"
    assert entry.page == 2
    assert entry.quote.startswith("[1] M. Lindqvist and R. Okafor")
    lookups = [a for a in finding.evidence if isinstance(a, ExternalSourceAnchor)]
    doi_lookups = [a for a in lookups if HALLUCINATED_DOI in a.url]
    assert [(a.source, a.status) for a in doi_lookups] == [
        ("crossref", 404),
        ("openalex", 404),
        ("semantic_scholar", 404),
    ]
    assert all(a.retrieved_at == AUDIT_TIME for a in lookups)
    citing = [a for a in finding.evidence[1:] if isinstance(a, TextSpanAnchor)]
    assert [a.page for a in citing] == [1]


def test_misquoted_reference_is_caught(report: AuditReport) -> None:
    finding = _one(report, "paper.citation_laundering")
    assert finding.verdict is Verdict.CONTRADICTED_BY_SOURCE
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence <= 0.8
    assert finding.tags == (FindingTag.CITATION_LAUNDERING,)
    citing, abstract = finding.evidence
    assert isinstance(citing, TextSpanAnchor)
    assert citing.page == 1
    assert citing.quote == LAUNDERING_SENTENCE
    assert isinstance(abstract, ExternalSourceAnchor)
    assert abstract.source == "arxiv"
    assert abstract.status == 200
    assert abstract.quote is not None
    assert "dispensing with recurrence and convolutions entirely" in abstract.quote


def test_correct_reference_is_verified(report: AuditReport) -> None:
    found = _one(report, "paper.references_found")
    assert found.verdict is Verdict.VERIFIED
    assert found.title == "2 of 3 references found in scholarly indexes"
    support = _one(report, "paper.citation_support")
    assert "[3]" in support.explanation


def test_report_label_and_floor(report: AuditReport) -> None:
    assert report.labels == (ReportLabel.HALLUCINATED_CITATIONS,)
    assert report.score.value >= 70
    assert [floor.rule for floor in report.score.floors] == [VetoFloorRule.FABRICATION_FLOOR]
    probabilistic = [f for f in report.findings if f.basis is Basis.PROBABILISTIC]
    assert all(not f.confirmed for f in probabilistic)
