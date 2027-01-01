"""Assemble an AuditReport from engine output: score, rank, label and stamp it."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from hulansiao import __version__
from hulansiao.core.ids import report_id
from hulansiao.core.models import (
    AuditReport,
    Basis,
    ClaimInventory,
    EngineId,
    Finding,
    MediaItem,
    ReportLabel,
    ScoreBand,
    StageRecord,
    TargetInfo,
    review_status,
)
from hulansiao.core.router import Target
from hulansiao.core.scoring import compute_score, rank_findings


def target_info(target: Target, *, sha256: str | None, size: int | None) -> TargetInfo:
    raw = (
        target.raw
        if target.text is None
        else (target.text[:200] + ("…" if len(target.text) > 200 else ""))
    )
    return TargetInfo(
        raw=raw,
        kind=target.kind,
        display_name=target.display_name,
        sha256=sha256,
        size_bytes=size,
    )


def assemble_report(
    *,
    target: Target,
    engine: EngineId,
    title: str,
    findings: Sequence[Finding],
    labels: Sequence[ReportLabel],
    started_at: datetime,
    finished_at: datetime,
    verifications: Sequence[Finding] = (),
    stages: Sequence[StageRecord] = (),
    inventory: ClaimInventory | None = None,
    media: Sequence[MediaItem] = (),
    notices: Sequence[str] = (),
    sha256: str | None = None,
    size: int | None = None,
) -> AuditReport:
    label_list = list(dict.fromkeys(labels))
    # Repeated table values and citation labels check consistency alone. They cannot
    # supply positive score mass or dilute a measured arithmetic discrepancy.
    arithmetic = [
        v for v in verifications if v.trace.get("operation") not in ("citation_label", "cross_page")
    ]
    score = compute_score([*findings, *arithmetic], label_list)
    if len(arithmetic) != len(verifications):
        notices = [
            *notices,
            (
                "Matching citations and repeated values are unscored. "
                "They do not establish the accuracy of the source."
            ),
        ]
    if arithmetic:
        notices = [
            *notices,
            (
                f"{len(arithmetic)} arithmetic checks agree with the figures as printed. "
                "This does not establish that the source figures are true. The score covers "
                "recorded checks only."
            ),
        ]
    if score.band is ScoreBand.INSUFFICIENT and ReportLabel.INSUFFICIENT_EVIDENCE not in label_list:
        label_list.append(ReportLabel.INSUFFICIENT_EVIDENCE)
    if findings and not arithmetic and all(f.basis is Basis.PROBABILISTIC for f in findings):
        notices = [
            *notices,
            (
                "All findings are probabilistic. Review their quoted evidence before drawing "
                "conclusions. The score measures the findings and does not estimate the "
                "probability that the claims are false."
            ),
        ]
    return AuditReport(
        id=report_id(started_at),
        tool_version=__version__,
        engine=engine,
        target=target_info(target, sha256=sha256, size=size),
        title=title,
        started_at=started_at,
        finished_at=finished_at,
        score=score,
        findings=rank_findings(findings, score),
        verifications=tuple(verifications),
        labels=tuple(label_list),
        stages=tuple(stages),
        review_status=review_status(tuple(stages)),
        inventory=inventory or ClaimInventory(),
        media=tuple(media),
        notices=tuple(dict.fromkeys(notices)),
    )
