"""The compact, evidence-keeping summary used by MCP tools."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.core.models import AuditReport
from hulansiao.core.ports import FixedClock
from hulansiao.report.summary import summarize
from hulansiao.service.audit import AuditService
from hulansiao_testkit.decks import SlideSpec, build_deck, numbered

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


@pytest.fixture
def report(tmp_path: Path) -> AuditReport:
    specs = numbered(20, skip=range(16, 20))
    specs[2] = SlideSpec("Roadmap", printed="3", hidden=True, body="Hidden plan")
    path = tmp_path / "deck.pptx"
    path.write_bytes(build_deck(specs, title="Fixture bakery deck"))
    return AuditService(clock=FixedClock(AT)).audit(str(path))


def test_summary_keeps_evidence_and_counts_omitted_findings(report: AuditReport) -> None:
    full = summarize(report)
    assert full["score"] == report.score.value
    assert full["band"] == report.score.band.value
    assert full["audited_at"] == "2026-12-30T09:00:00+00:00"
    findings = full["findings"]
    assert isinstance(findings, list)
    assert len(findings) == len(report.findings) >= 2
    assert full["omitted_findings"] == 0
    for item, finding in zip(findings, report.findings, strict=True):
        assert isinstance(item, dict)
        assert item["detector"] == finding.detector
        evidence = item["evidence"]
        assert isinstance(evidence, list)
        assert len(evidence) == len(finding.evidence)
        assert all(isinstance(e, dict) and e["where"] for e in evidence)
    json.dumps(full)

    short = summarize(report, max_findings=1)
    assert isinstance(short["findings"], list)
    assert len(short["findings"]) == 1
    assert short["omitted_findings"] == len(report.findings) - 1
