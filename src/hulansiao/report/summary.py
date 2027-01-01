"""Compact plain-JSON summary of a report for agents (MCP tools) and scripts.

Findings keep their evidence locations and quotes so an agent can cite them; colours,
media and raw traces stay in the full JSON report.
"""

from __future__ import annotations

from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import AuditReport, Finding
from hulansiao.report.anchors import describe, quote_of
from hulansiao.report.labels import BAND_LABELS

MAX_FINDINGS: Final = 25


def _finding(finding: Finding) -> dict[str, JsonValue]:
    return {
        "id": finding.id,
        "title": finding.title,
        "severity": finding.severity.value,
        "verdict": finding.verdict.value,
        "basis": finding.basis.value,
        "confidence": finding.confidence,
        "detector": finding.detector,
        "claim": finding.claim.text,
        "explanation": finding.explanation,
        "evidence": [{"where": describe(a), "quote": quote_of(a)} for a in finding.evidence],
        "tags": [tag.value for tag in finding.tags],
    }


def summarize(report: AuditReport, *, max_findings: int = MAX_FINDINGS) -> dict[str, JsonValue]:
    band_en, band_zh = BAND_LABELS[report.score.band]
    shown = report.findings[:max_findings]
    return {
        "report_id": report.id,
        "title": report.title,
        "review_status": report.review_status.value,
        "inventory": {
            "entries": [e.model_dump(mode="json") for e in report.inventory.entries[:max_findings]],
            "omitted": max(0, len(report.inventory.entries) - max_findings),
            "truncated": report.inventory.truncated,
            "pages_total": report.inventory.pages_total,
            "pages_readable": report.inventory.pages_readable,
        },
        "target": report.target.display_name,
        "engine": report.engine.value,
        "audited_at": report.finished_at.isoformat(),
        "score": report.score.value,
        "band": report.score.band.value,
        "band_label": f"{band_en} / {band_zh}",
        "labels": [label.value for label in report.labels],
        "floors": [
            {"rule": f.rule.value, "floor": f.floor, "triggered_by": list(f.triggered_by)}
            for f in report.score.floors
        ],
        "findings": [_finding(f) for f in shown],
        "verifications": [_finding(f) for f in report.verifications[:max_findings]],
        "omitted_verifications": max(0, len(report.verifications) - max_findings),
        "omitted_findings": len(report.findings) - len(shown),
        "notices": list(report.notices),
    }
