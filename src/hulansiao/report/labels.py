"""Display labels (English + Traditional Chinese) shared by every renderer."""

from __future__ import annotations

from typing import Final

from hulansiao.core.models import AuditReport, ReviewStatus, ScoreBand, Severity, Verdict

REVIEW_LABELS: Final = {
    ReviewStatus.PRELIMINARY: "初查 · Preliminary",
    ReviewStatus.DOUBLE_REVIEWED: "AI 雙審完成 · Two AI reviews completed",
}

NO_FINDINGS: Final = (
    "These checks produced no findings. The claims remain unverified. "
    "Review the notices for coverage and limitations."
)

BAND_LABELS: Final[dict[ScoreBand, tuple[str, str]]] = {
    ScoreBand.INSUFFICIENT: ("Insufficient evidence", "證據不足"),
    ScoreBand.SOLID: ("Solid", "紮實"),
    ScoreBand.MOSTLY_SOLID: ("Mostly solid", "大致可信"),
    ScoreBand.MIXED: ("Mixed", "虛實參半"),
    ScoreBand.HYPE: ("Hype", "過度炒作"),
    ScoreBand.PURE_HULANSIAO: ("Pure hulansiao", "純唬爛"),
}

SEVERITY_LABELS: Final[dict[Severity, tuple[str, str]]] = {
    Severity.CRITICAL: ("Critical", "致命"),
    Severity.HIGH: ("High", "嚴重"),
    Severity.MEDIUM: ("Medium", "中等"),
    Severity.LOW: ("Low", "輕微"),
    Severity.INFO: ("Info", "資訊"),
}

VERDICT_LABELS: Final[dict[Verdict, tuple[str, str]]] = {
    Verdict.VERIFIED: ("Verified", "查證屬實"),
    Verdict.UNVERIFIED_BOAST: ("Unverified boast", "無從查證的吹噓"),
    Verdict.CHERRY_PICKED: ("Cherry-picked", "選擇性呈現"),
    Verdict.INTERNAL_CONTRADICTION: ("Internal contradiction", "自相矛盾"),
    Verdict.CONTRADICTED_BY_SOURCE: ("Contradicted by source", "與來源矛盾"),
    Verdict.FABRICATED_OR_ANACHRONISM: ("Fabricated or anachronism", "捏造或時空錯置"),
}

BAND_COLORS: Final[dict[ScoreBand, str]] = {
    ScoreBand.INSUFFICIENT: "#6b7280",
    ScoreBand.SOLID: "#15803d",
    ScoreBand.MOSTLY_SOLID: "#4d7c0f",
    ScoreBand.MIXED: "#b45309",
    ScoreBand.HYPE: "#c2410c",
    ScoreBand.PURE_HULANSIAO: "#b91c1c",
}

SEVERITY_COLORS: Final[dict[Severity, str]] = {
    Severity.CRITICAL: "#991b1b",
    Severity.HIGH: "#c2410c",
    Severity.MEDIUM: "#b45309",
    Severity.LOW: "#4b5563",
    Severity.INFO: "#15803d",
}


def score_label(value: float, band: ScoreBand, *, scale: bool = False) -> str:
    """Keep the raw result in JSON, but only present a score with enough evidence."""
    if band is ScoreBand.INSUFFICIENT:
        return "—"
    return f"{value:.0f}/100" if scale else f"{value:.0f}"


def verification_heading(report: AuditReport) -> str:
    if any(
        v.trace.get("operation") in ("cross_page", "citation_label") for v in report.verifications
    ):
        return "Internal matches · 檔內比對吻合"
    return "Arithmetic checked · 算式相符"
