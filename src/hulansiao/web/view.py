"""UI view model of an AuditReport: labels, colours and anchor descriptions resolved in
Python so the browser code never re-implements report semantics."""

from __future__ import annotations

from pydantic import JsonValue

from hulansiao.core.models import AuditReport, ExternalSourceAnchor, Finding, ImageRegionAnchor
from hulansiao.report.anchors import describe, quote_of
from hulansiao.report.claims import inventory_heading, inventory_line
from hulansiao.report.labels import (
    BAND_COLORS,
    BAND_LABELS,
    SEVERITY_COLORS,
    SEVERITY_LABELS,
    VERDICT_LABELS,
)


def _finding_view(finding: Finding, media: dict[str, tuple[str, int, int]]) -> dict[str, JsonValue]:
    evidence: list[JsonValue] = []
    for anchor in finding.evidence:
        item: dict[str, JsonValue] = {
            "kind": anchor.kind,
            "where": describe(anchor),
            "quote": quote_of(anchor),
        }
        if isinstance(anchor, ImageRegionAnchor) and anchor.image_id in media:
            src, width, height = media[anchor.image_id]
            item["image"] = {
                "src": src,
                "width": width,
                "height": height,
                "bbox": list(anchor.bbox),
            }
        if isinstance(anchor, ExternalSourceAnchor) and anchor.url.startswith(
            ("https://", "http://")
        ):
            item["url"] = anchor.url
        evidence.append(item)
    sev_en, sev_zh = SEVERITY_LABELS[finding.severity]
    ver_en, ver_zh = VERDICT_LABELS[finding.verdict]
    return {
        "id": finding.id,
        "title": finding.title,
        "severity": finding.severity.value,
        "severity_label": [sev_en, sev_zh],
        "severity_color": SEVERITY_COLORS[finding.severity],
        "verdict": finding.verdict.value,
        "verdict_label": [ver_en, ver_zh],
        "basis": finding.basis.value,
        "confidence": finding.confidence,
        "impact": finding.claim.impact.value,
        "detector": finding.detector,
        "claim": finding.claim.text,
        "claim_where": [describe(a) for a in finding.claim.anchors],
        "explanation": finding.explanation,
        "evidence": evidence,
        "tags": [tag.value for tag in finding.tags],
        "trace": finding.trace,
    }


def report_view(report: AuditReport) -> dict[str, JsonValue]:
    band_en, band_zh = BAND_LABELS[report.score.band]
    media = {m.id: (f"data:{m.mime};base64,{m.data_b64}", m.width, m.height) for m in report.media}
    return {
        "id": report.id,
        "title": report.title,
        "review_status": report.review_status.value,
        "inventory_heading": inventory_heading(report.inventory),
        "inventory": [
            {"text": inventory_line(e), "status": e.status} for e in report.inventory.entries
        ],
        "engine": report.engine.value,
        "target": report.target.display_name,
        "finished_at": report.finished_at.isoformat(),
        "score": report.score.value,
        "raw": report.score.raw,
        "band": report.score.band.value,
        "band_label": [band_en, band_zh],
        "band_color": BAND_COLORS[report.score.band],
        "labels": [label.value for label in report.labels],
        "notices": list(report.notices),
        "floors": [
            {"rule": f.rule.value, "floor": f.floor, "triggered_by": list(f.triggered_by)}
            for f in report.score.floors
        ],
        "stages": [
            {"name": s.name, "status": s.status.value, "ms": s.duration_ms, "detail": s.detail}
            for s in report.stages
        ],
        "verifications": [_finding_view(f, media) for f in report.verifications],
        "findings": [_finding_view(f, media) for f in report.findings],
    }
