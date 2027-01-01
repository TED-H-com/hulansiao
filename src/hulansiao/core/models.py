"""Core data model shared by every engine, entry point and report.

Everything here is immutable (frozen pydantic models) and browser-safe: this module
imports only the standard library and pydantic so that the Pyodide build can load it.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

SCHEMA_VERSION: Final = "1"


#: A UTF-16 surrogate code point. Python strings hold one alone when a file name or an argument
#: was not valid UTF-8 (surrogateescape) or when JSON escaped half a pair; UTF-8 cannot encode it.
_LONE_SURROGATE: Final = re.compile("[\ud800-\udfff]")


def valid_unicode(text: str) -> str:
    """`text` with every lone surrogate replaced by U+FFFD, so that it can be written as UTF-8."""
    if text.isascii() or _LONE_SURROGATE.search(text) is None:
        return text
    return _LONE_SURROGATE.sub("\ufffd", text)


def _valid_unicode_data(value: Any) -> Any:
    if isinstance(value, str):
        return valid_unicode(value)
    if isinstance(value, dict):
        return {_valid_unicode_data(k): _valid_unicode_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_valid_unicode_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_valid_unicode_data(item) for item in value)
    return value


class Frozen(BaseModel):
    """Base class: immutable, rejects unknown fields, holds only text that UTF-8 can encode."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _valid_unicode(cls, data: Any) -> Any:
        """Replace lone surrogates in every string field: a report must always serialise."""
        return _valid_unicode_data(data)


class TargetKind(StrEnum):
    """What the router decided the input is."""

    PPTX = "pptx"
    PAPER = "paper"
    REPO = "repo"
    NEWS = "news"
    SOCIAL = "social"


class EngineId(StrEnum):
    PPTX = "pptx_forensics"
    SOCIAL = "social_guru_forensics"
    REPO = "repo_forensics"
    PAPER = "paper_forensics"
    NEWS = "news_article_forensics"


ENGINE_FOR_KIND: Final[dict[TargetKind, EngineId]] = {
    TargetKind.PPTX: EngineId.PPTX,
    TargetKind.PAPER: EngineId.PAPER,
    TargetKind.REPO: EngineId.REPO,
    TargetKind.NEWS: EngineId.NEWS,
    TargetKind.SOCIAL: EngineId.SOCIAL,
}


class ImpactTier(StrEnum):
    CORE_THESIS = "CORE_THESIS"
    QUANTITATIVE_METRIC = "QUANTITATIVE_METRIC"
    SUPPORTING_DETAIL = "SUPPORTING_DETAIL"
    BACKGROUND_TRIVIA = "BACKGROUND_TRIVIA"


IMPACT_WEIGHTS: Final[dict[ImpactTier, float]] = {
    ImpactTier.CORE_THESIS: 5.0,
    ImpactTier.QUANTITATIVE_METRIC: 3.0,
    ImpactTier.SUPPORTING_DETAIL: 1.0,
    ImpactTier.BACKGROUND_TRIVIA: 0.2,
}


class Verdict(StrEnum):
    VERIFIED = "VERIFIED"
    UNVERIFIED_BOAST = "UNVERIFIED_BOAST"
    CHERRY_PICKED = "CHERRY_PICKED"
    INTERNAL_CONTRADICTION = "INTERNAL_CONTRADICTION"
    #: An outside source the target relies on (cited paper, fact-check, registry) says otherwise.
    CONTRADICTED_BY_SOURCE = "CONTRADICTED_BY_SOURCE"
    FABRICATED_OR_ANACHRONISM = "FABRICATED_OR_ANACHRONISM"


class Basis(StrEnum):
    """How the verdict was reached. Only non-probabilistic bases can confirm a veto floor."""

    DETERMINISTIC = (
        "DETERMINISTIC"  # parsed directly from the artifact: XML, AST, arithmetic, exact text
    )
    REGISTRY = "REGISTRY"  # dated, source-quoted fact from the bundled AI tool registry
    EXTERNAL_LOOKUP = "EXTERNAL_LOOKUP"  # answer from a scholarly / fact-check API, with URL
    PROBABILISTIC = "PROBABILISTIC"  # heuristic, lexical NLI or LLM inference


class Severity(StrEnum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"


SEVERITY_RANK: Final[dict[Severity, int]] = {
    Severity.CRITICAL: 4,
    Severity.HIGH: 3,
    Severity.MEDIUM: 2,
    Severity.LOW: 1,
    Severity.INFO: 0,
}


class FindingTag(StrEnum):
    CRITICAL_OMISSION = "CRITICAL_OMISSION"
    SLIDE_NOTES_CONTRADICTION = "SLIDE_NOTES_CONTRADICTION"
    DELETED_SLIDES = "DELETED_SLIDES"
    HIDDEN_CONTENT = "HIDDEN_CONTENT"
    CHERRY_PICKED_WINDOW = "CHERRY_PICKED_WINDOW"
    SHORT_SAMPLE = "SHORT_SAMPLE"
    METRIC_SWITCH = "METRIC_SWITCH"
    SAME_STORE_ILLUSION = "SAME_STORE_ILLUSION"
    BENCHMARK_INFLATION = "BENCHMARK_INFLATION"
    CROSS_SLIDE_MATH = "CROSS_SLIDE_MATH"
    STATUS_CONFLICT = "STATUS_CONFLICT"
    RETIRED_TOOL = "RETIRED_TOOL"
    CAPABILITY_MISMATCH = "CAPABILITY_MISMATCH"
    SELF_INCRIMINATING_BADGE = "SELF_INCRIMINATING_BADGE"
    PERSONA_MISMATCH = "PERSONA_MISMATCH"
    BOX_STUFFING = "BOX_STUFFING"
    STUCK_ANIMATION = "STUCK_ANIMATION"
    ENGAGEMENT_BAIT = "ENGAGEMENT_BAIT"
    ZERO_ARTIFACT = "ZERO_ARTIFACT"
    STUB_CODE = "STUB_CODE"
    FAKE_DATA = "FAKE_DATA"
    SIMULATED_WORK = "SIMULATED_WORK"
    DEAD_MODULE = "DEAD_MODULE"
    NOOP_HANDLER = "NOOP_HANDLER"
    MOCKED_UNIT_UNDER_TEST = "MOCKED_UNIT_UNDER_TEST"
    DUMMY_CI = "DUMMY_CI"
    HYGIENE = "HYGIENE"
    VAPORWARE = "VAPORWARE"
    HALLUCINATED_REFERENCE = "HALLUCINATED_REFERENCE"
    CITATION_LAUNDERING = "CITATION_LAUNDERING"
    OVERCLAIM = "OVERCLAIM"
    HEADLINE_BODY_MISMATCH = "HEADLINE_BODY_MISMATCH"
    LOW_CREDIBILITY_SOURCE = "LOW_CREDIBILITY_SOURCE"
    FACT_CHECKED_CLAIM = "FACT_CHECKED_CLAIM"
    LLM_FINDING = "LLM_FINDING"


class ReportLabel(StrEnum):
    VAPORWARE = "VAPORWARE"
    FINANCIAL_DECK = "FINANCIAL_DECK"
    HALLUCINATED_CITATIONS = "HALLUCINATED_CITATIONS"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


# --------------------------------------------------------------------------- evidence anchors


class SlideAnchor(Frozen):
    """A quote located in a slide or notes part of a .pptx file."""

    kind: Literal["slide"] = "slide"
    slide_index: int = Field(ge=1, description="Physical 1-based position in p:sldIdLst order")
    part: str = Field(min_length=1, description="Zip part, e.g. ppt/slides/slide7.xml")
    quote: str
    xpath: str | None = None
    printed_number: str | None = None


class FileLinesAnchor(Frozen):
    kind: Literal["file_lines"] = "file_lines"
    path: str = Field(min_length=1)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    quote: str | None = None
    commit: str | None = None

    @model_validator(mode="after")
    def _ordered(self) -> FileLinesAnchor:
        if self.line_end < self.line_start:
            raise ValueError("line_end must be >= line_start")
        return self


class ImageRegionAnchor(Frozen):
    kind: Literal["image_region"] = "image_region"
    image_id: str = Field(min_length=1)
    bbox: tuple[int, int, int, int] = Field(description="x, y, width, height in image pixels")
    quote: str | None = None
    frame_time_s: float | None = Field(default=None, ge=0)

    @field_validator("bbox")
    @classmethod
    def _positive(cls, value: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        x, y, w, h = value
        if x < 0 or y < 0 or w <= 0 or h <= 0:
            raise ValueError("bbox needs x, y >= 0 and positive width and height")
        return value


class TextSpanAnchor(Frozen):
    kind: Literal["text_span"] = "text_span"
    document: str = Field(min_length=1, description="Which text: post, headline, body, abstract...")
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    quote: str = Field(min_length=1)
    page: int | None = Field(default=None, ge=1, description="1-based PDF page, when paged")

    @model_validator(mode="after")
    def _ordered(self) -> TextSpanAnchor:
        if self.end < self.start:
            raise ValueError("end must be >= start")
        return self


class ExternalSourceAnchor(Frozen):
    kind: Literal["external"] = "external"
    url: str = Field(min_length=1)
    source: str = Field(min_length=1, description="crossref, openalex, cofacts, ...")
    retrieved_at: datetime | None = None
    status: int | None = None
    quote: str | None = None


class RegistryAnchor(Frozen):
    kind: Literal["registry"] = "registry"
    entry_id: str = Field(min_length=1)
    field: str = Field(min_length=1)
    as_of: date
    source_url: str = Field(min_length=1)
    quote: str = Field(min_length=1)


class TableCellAnchor(Frozen):
    kind: Literal["table_cell"] = "table_cell"
    part: str = Field(min_length=1)
    sheet: str
    cell: str
    value: str
    slide_index: int | None = Field(default=None, ge=1)


EvidenceAnchor = Annotated[
    SlideAnchor
    | FileLinesAnchor
    | ImageRegionAnchor
    | TextSpanAnchor
    | ExternalSourceAnchor
    | RegistryAnchor
    | TableCellAnchor,
    Field(discriminator="kind"),
]


# --------------------------------------------------------------------------- claims and findings


class Claim(Frozen):
    """A statement made by the audited target, with where it is made."""

    text: str = Field(min_length=1)
    impact: ImpactTier
    anchors: tuple[EvidenceAnchor, ...] = ()


class Finding(Frozen):
    """One verdict on one claim. Every finding carries at least one evidence anchor."""

    id: str = Field(min_length=1)
    engine: EngineId
    detector: str = Field(min_length=1)
    title: str = Field(min_length=1)
    claim: Claim
    verdict: Verdict
    basis: Basis
    confidence: float = Field(ge=0.0, le=1.0)
    severity: Severity
    explanation: str = Field(min_length=1)
    evidence: tuple[EvidenceAnchor, ...]
    tags: tuple[FindingTag, ...] = ()
    trace: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _proof_required(self) -> Finding:
        if not self.evidence:
            raise ValueError(
                f"finding {self.id!r} has no evidence anchor; hulansiao never accuses without proof"
            )
        if self.verdict is Verdict.VERIFIED and self.severity is not Severity.INFO:
            raise ValueError("VERIFIED findings must have INFO severity")
        if self.verdict is not Verdict.VERIFIED and self.severity is Severity.INFO:
            raise ValueError("non-VERIFIED findings cannot have INFO severity")
        return self

    @property
    def confirmed(self) -> bool:
        """Deterministic, registry or lookup proof with high confidence."""
        return self.basis is not Basis.PROBABILISTIC and self.confidence >= CONFIRMED_CONFIDENCE


CONFIRMED_CONFIDENCE: Final = 0.9


# --------------------------------------------------------------------------- score


class ScoreBand(StrEnum):
    INSUFFICIENT = "INSUFFICIENT"
    SOLID = "SOLID"
    MOSTLY_SOLID = "MOSTLY_SOLID"
    MIXED = "MIXED"
    HYPE = "HYPE"
    PURE_HULANSIAO = "PURE_HULANSIAO"


class ScoreContribution(Frozen):
    finding_id: str
    impact_weight: float
    confidence: float
    verdict_factor: float
    weighted_mass: float
    hulan_mass: float


class VetoFloorRule(StrEnum):
    FABRICATION_FLOOR = "FABRICATION_FLOOR"
    FINANCIAL_OMISSION_FLOOR = "FINANCIAL_OMISSION_FLOOR"


class VetoFloor(Frozen):
    rule: VetoFloorRule
    floor: float
    triggered_by: tuple[str, ...]


class HulanScore(Frozen):
    value: float = Field(ge=0.0, le=100.0)
    raw: float = Field(ge=0.0, le=100.0)
    band: ScoreBand
    floors: tuple[VetoFloor, ...] = ()
    contributions: tuple[ScoreContribution, ...] = ()
    total_weight: float = Field(ge=0.0)


# --------------------------------------------------------------------------- report


class TargetInfo(Frozen):
    raw: str
    kind: TargetKind
    display_name: str
    sha256: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)


class StageStatus(StrEnum):
    RAN = "RAN"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"


class StageRecord(Frozen):
    name: str
    status: StageStatus
    detail: str = ""
    duration_ms: float = Field(default=0.0, ge=0.0)
    #: True only after a successful pass with an online, keyed provider.
    keyed_review: bool = False


class ClaimSource(Frozen):
    """A provider's rating of a related statement. Never a verdict on this document."""

    document: str
    start: int = Field(ge=0)
    rating: str
    source: ExternalSourceAnchor


ClaimStatus = Literal[
    "discrepancy",
    "arithmetic_match",
    "citation_match",
    "value_match",
    "review",
    "unresolved",
    "source_match",
    "source_difference",
]


class ClaimEntry(Frozen):
    passage: TextSpanAnchor
    status: ClaimStatus
    finding_ids: tuple[str, ...] = ()
    sources: tuple[ClaimSource, ...] = ()


class ClaimInventory(Frozen):
    entries: tuple[ClaimEntry, ...] = ()
    pages_total: int | None = Field(default=None, ge=0)
    pages_readable: int | None = Field(default=None, ge=0)
    truncated: bool = False


class ReviewStatus(StrEnum):
    PRELIMINARY = "PRELIMINARY"
    DOUBLE_REVIEWED = "DOUBLE_REVIEWED"


def review_status(stages: tuple[StageRecord, ...]) -> ReviewStatus:
    """Only a complete, ordered pair of authenticated passes counts as double review."""
    names = ("adversarial_llm", "adversarial_challenge")
    pair = tuple(s for s in stages if s.name in names)
    if tuple(s.name for s in pair) == names and all(
        s.status is StageStatus.RAN and s.keyed_review for s in pair
    ):
        return ReviewStatus.DOUBLE_REVIEWED
    return ReviewStatus.PRELIMINARY


class MediaItem(Frozen):
    """An image the report can show with highlighted regions (data URI, base64)."""

    id: str
    mime: Literal["image/png", "image/jpeg", "image/webp", "image/gif"]
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    data_b64: str
    caption: str = ""


class AuditReport(Frozen):
    schema_version: Literal["1"] = "1"
    id: str
    tool_version: str
    engine: EngineId
    target: TargetInfo
    title: str
    started_at: datetime
    finished_at: datetime
    score: HulanScore
    findings: tuple[Finding, ...]
    #: Successful arithmetic checks are evidence about the equation only.
    verifications: tuple[Finding, ...] = ()
    labels: tuple[ReportLabel, ...] = ()
    stages: tuple[StageRecord, ...] = ()
    review_status: ReviewStatus = ReviewStatus.PRELIMINARY
    inventory: ClaimInventory = ClaimInventory()
    media: tuple[MediaItem, ...] = ()
    notices: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _unique_ids(self) -> AuditReport:
        if self.review_status != review_status(self.stages):
            raise ValueError("review status must match completed, keyed review stages")
        if any(
            v.verdict is not Verdict.VERIFIED or v.basis is not Basis.DETERMINISTIC
            for v in self.verifications
        ):
            raise ValueError("scored or unscored matches require deterministic, verified evidence")
        items = (*self.findings, *self.verifications)
        ids = [f.id for f in items]
        if len(ids) != len(set(ids)):
            raise ValueError("finding ids must be unique within a report")
        if {key for entry in self.inventory.entries for key in entry.finding_ids}.difference(ids):
            raise ValueError("inventory links must resolve to a finding or arithmetic check")
        media_ids = {m.id for m in self.media}
        for finding in items:
            for anchor in finding.evidence:
                if (
                    isinstance(anchor, ImageRegionAnchor)
                    and media_ids
                    and anchor.image_id not in media_ids
                ):
                    raise ValueError(f"anchor references unknown image {anchor.image_id!r}")
        return self
