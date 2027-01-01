"""Engine contract shared by the five forensic engines.

An engine turns a routed Target into deterministic findings plus the material an optional
adversarial LLM stage may examine. Engines only see ports (core.ports); the service layer
injects network, LLM, OCR and clone adapters. Browser-safe: imports core only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import JsonValue

from hulansiao.core.errors import InputError, LimitExceededError, UpstreamError
from hulansiao.core.ids import finding_id
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.models import (
    Basis,
    Claim,
    ClaimSource,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    MediaItem,
    ReportLabel,
    StageRecord,
    Verdict,
)
from hulansiao.core.ports import (
    CancelToken,
    Clock,
    Fetcher,
    FrameExtractor,
    LLMClient,
    NullProgress,
    OcrEngine,
    PageCapturer,
    PdfOcr,
    ProgressEvent,
    ProgressSink,
    RepoCloner,
    SystemClock,
)
from hulansiao.core.router import Target
from hulansiao.core.scoring import severity_for


@dataclass(frozen=True)
class EngineContext:
    workdir: Path
    clock: Clock = field(default_factory=SystemClock)
    limits: Limits = DEFAULT_LIMITS
    progress: ProgressSink = field(default_factory=NullProgress)
    cancel: CancelToken = field(default_factory=CancelToken)
    fetcher: Fetcher | None = None
    llm: LLMClient | None = None
    ocr: OcrEngine | None = None
    frames: FrameExtractor | None = None
    cloner: RepoCloner | None = None
    capturer: PageCapturer | None = None
    options: Mapping[str, str] = field(default_factory=dict, repr=False)
    pdf_ocr: PdfOcr | None = None

    def step(self, stage: str, message: str, fraction: float | None = None) -> None:
        """Report progress and honour cancellation between steps."""
        self.cancel.raise_if_cancelled()
        self.progress.emit(ProgressEvent(stage=stage, message=message, fraction=fraction))


@dataclass(frozen=True)
class AuditDocument:
    """Source text or derived context. Only source text can substantiate a quote."""

    doc_id: str
    title: str
    text: str
    quotable: bool = True
    #: Physical PDF page starts relative to this excerpt. Earlier pages have negative offsets.
    page_starts: tuple[int, ...] = ()
    #: Hidden slides remain available to the local audit but never to fact-check searches.
    hidden: bool = False


@dataclass(frozen=True)
class AuditMaterial:
    persona: str
    documents: tuple[AuditDocument, ...]
    media: tuple[MediaItem, ...] = ()
    focus: str = ""
    page_count: int | None = None


@dataclass(frozen=True)
class EngineResult:
    title: str
    findings: tuple[Finding, ...]
    labels: tuple[ReportLabel, ...] = ()
    media: tuple[MediaItem, ...] = ()
    notices: tuple[str, ...] = ()
    stages: tuple[StageRecord, ...] = ()
    target_sha256: str | None = None
    target_size: int | None = None
    material: AuditMaterial | None = None
    review_skip_reason: str = ""
    verifications: tuple[Finding, ...] = ()
    sources: tuple[ClaimSource, ...] = ()


class Engine(Protocol):
    engine_id: EngineId

    def analyze(self, target: Target, ctx: EngineContext) -> EngineResult: ...


def make_finding(
    *,
    engine: EngineId,
    detector: str,
    title: str,
    claim_text: str,
    impact: ImpactTier,
    verdict: Verdict,
    basis: Basis,
    confidence: float,
    explanation: str,
    evidence: Sequence[EvidenceAnchor],
    claim_anchors: Sequence[EvidenceAnchor] = (),
    tags: Sequence[FindingTag] = (),
    trace: Mapping[str, JsonValue] | None = None,
    key: str = "",
) -> Finding:
    """Build a Finding with a stable id and the shared severity rule."""
    confidence = round(max(0.0, min(1.0, confidence)), 3)
    return Finding(
        id=finding_id(detector, key or claim_text, title),
        engine=engine,
        detector=detector,
        title=title,
        claim=Claim(text=claim_text, impact=impact, anchors=tuple(claim_anchors)),
        verdict=verdict,
        basis=basis,
        confidence=confidence,
        severity=severity_for(verdict, impact, confidence, tags),
        explanation=explanation,
        evidence=tuple(evidence),
        tags=tuple(dict.fromkeys(tags)),
        trace=dict(trace or {}),
    )


def dedupe(findings: Sequence[Finding]) -> tuple[Finding, ...]:
    """Drop findings with an id already seen (first one wins)."""
    seen: dict[str, Finding] = {}
    for finding in findings:
        seen.setdefault(finding.id, finding)
    return tuple(seen.values())


def read_target_bytes(target: Target, ctx: EngineContext) -> bytes:
    """Bytes of a file or URL target, enforcing the input size limit."""
    limit = ctx.limits.max_input_bytes
    if target.path is not None:
        size = target.path.stat().st_size
        if size > limit:
            raise LimitExceededError(f"{target.display_name} is {size} bytes; the limit is {limit}")
        return target.path.read_bytes()
    if target.url is not None:
        if ctx.fetcher is None:
            raise InputError(
                f"{target.url} needs network access",
                hint="Run without --offline, or download the file and pass its path.",
            )
        result = ctx.fetcher.get(target.url)
        if not result.ok:
            raise UpstreamError(f"{target.url} answered HTTP {result.status}")
        if len(result.body) > limit:
            raise LimitExceededError(f"{target.url} is larger than {limit} bytes")
        return result.body
    raise InputError(f"{target.display_name} is not a file or a URL")
