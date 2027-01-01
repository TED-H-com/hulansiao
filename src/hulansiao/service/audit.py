"""Audit orchestration shared by the CLI, web app and MCP server.

route -> engine (deterministic forensics) -> adversarial LLM review (when a provider is
configured) -> score -> AuditReport. Adapters (network, LLM, OCR, clone, page capture) are
injected here and reach engines only through core.ports.

The time limit cancels the audit's token, which engines check between steps. The LLM review
also runs inside net.deadline.attempt_deadline, so a request in flight, or the pause before a
retry, ends as soon as the caller cancels or the limit passes, not when the provider answers.
"""

from __future__ import annotations

import logging
import math
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Final, Literal

from hulansiao.core.assemble import assemble_report
from hulansiao.core.errors import (
    AuditCancelledError,
    AuditTimeoutError,
    ConfigError,
    HulansiaoError,
    LLMError,
    UnsupportedTargetError,
)
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.models import (
    ENGINE_FOR_KIND,
    AuditReport,
    EngineId,
    Finding,
    ReviewStatus,
    StageRecord,
    StageStatus,
    TargetKind,
)
from hulansiao.core.options import FACTCHECK_REPORTS, OFFICIAL_DATA
from hulansiao.core.ports import (
    CancellableFetcher,
    CancelToken,
    Clock,
    Fetcher,
    FrameExtractor,
    LLMClient,
    NullProgress,
    OcrEngine,
    PageCapturer,
    ProgressSink,
    RepoCloner,
    ReportArchive,
    SystemClock,
)
from hulansiao.core.router import Target, route
from hulansiao.core.text import counted
from hulansiao.engines import adversarial
from hulansiao.engines.base import (
    AuditMaterial,
    Engine,
    EngineContext,
    EngineResult,
    dedupe,
    read_target_bytes,
)
from hulansiao.engines.claim_queries import inventory
from hulansiao.net.deadline import attempt_deadline
from hulansiao.service.byok import OwnKeyLLM
from hulansiao.vision.pdf_ocr import PdfiumOcr

logger = logging.getLogger(__name__)

#: No LLM request is started with less than this left before the audit time limit: the
#: answer would most likely be cut off, and a paid answer would be thrown away.
LLM_REQUEST_MIN_S: Final = 5.0


def engine_for(engine_id: EngineId) -> Engine:
    """Engines are imported on demand so that one engine's heavy imports never slow another."""
    if engine_id is EngineId.PPTX:
        from hulansiao.engines.pptx_forensics import PptxEngine

        return PptxEngine()
    if engine_id is EngineId.NEWS:
        from hulansiao.engines.news_forensics import NewsEngine

        return NewsEngine()
    if engine_id is EngineId.PAPER:
        from hulansiao.engines.paper_forensics import PaperEngine

        return PaperEngine()
    if engine_id is EngineId.SOCIAL:
        from hulansiao.engines.social_guru import SocialGuruEngine

        return SocialGuruEngine()
    if engine_id is EngineId.REPO:
        from hulansiao.engines.repo_forensics import RepoEngine

        return RepoEngine()
    raise UnsupportedTargetError(f"no engine is available for {engine_id.value} targets")


type _Analysis = Callable[[EngineContext], tuple[Target, EngineResult]]


type PdfMode = Literal["auto", "report", "paper"]


def _analysis_for(target: Target, required_pdf_kind: TargetKind | None, mode: PdfMode) -> _Analysis:
    """Import engines before starting the audit timer. Read files only in the audit context."""
    if mode not in ("auto", "report", "paper"):
        raise ConfigError("Unknown PDF mode. Choose auto, report or paper.")
    if mode != "auto" and (not target.is_pdf or required_pdf_kind is not None):
        raise UnsupportedTargetError(
            "Choose a PDF file or direct PDF URL to override the audit mode.",
            hint="Use auto for other inputs or specialized tools.",
        )
    if not target.is_pdf:
        engine = engine_for(ENGINE_FOR_KIND[target.kind])
        return lambda ctx: (target, engine.analyze(target, ctx))

    from hulansiao.engines.paper_forensics import PaperEngine
    from hulansiao.engines.pdf import read_pages
    from hulansiao.engines.pptx_forensics import PptxEngine
    from hulansiao.engines.pptx_forensics.pdf import is_pdf_deck

    def analyze_pdf(ctx: EngineContext) -> tuple[Target, EngineResult]:
        # Read once, then choose checks before any scholarly lookups or LLM review.
        name = target.display_name
        ctx.step("pdf.load", f"loading {name}", 0.02)
        pages = read_pages(read_target_bytes(target, ctx), name, ctx)
        # A scan or locked file has no content to classify. Let the requested tool
        # explain how to make it readable instead of calling it the wrong kind.
        if mode != "auto":
            kind = TargetKind.PPTX if mode == "report" else TargetKind.PAPER
        elif required_pdf_kind is TargetKind.PPTX and (
            not any(pages.lines) or (pages.scan and len(pages.scan.candidates) == len(pages.lines))
        ):
            kind = TargetKind.PPTX
        else:
            kind = TargetKind.PPTX if is_pdf_deck(pages) else TargetKind.PAPER
        if required_pdf_kind is not None and kind is not required_pdf_kind:
            detected = "a pitch deck" if kind is TargetKind.PPTX else "a paper"
            raise UnsupportedTargetError(
                f"{name} looks like {detected}, which this tool does not check",
                hint="Use audit_target for automatic PDF routing.",
            )
        engine = PptxEngine() if kind is TargetKind.PPTX else PaperEngine()
        result = engine.analyze_pdf(pages, ctx)
        if mode != "auto":
            result = replace(
                result,
                notices=(
                    f"PDF checks selected manually: {mode}. Automatic routing was bypassed.",
                    *result.notices,
                ),
            )
        return replace(target, kind=kind), result

    return analyze_pdf


@dataclass(frozen=True)
class Adapters:
    """Optional capabilities; an engine degrades to keyless, offline checks without them."""

    fetcher: Fetcher | None = None
    llm: LLMClient | None = None
    ocr: OcrEngine | None = None
    frames: FrameExtractor | None = None
    cloner: RepoCloner | None = None
    capturer: PageCapturer | None = None
    keyed_llm: bool = False


class _Deadline:
    """Cancels the audit's token when the time limit passes; engines stop at their next check.

    It is also the cancel of the LLM stage's network operations (net.deadline), which ask it
    before every read: it raises once the caller cancelled or the limit passed."""

    def __init__(self, token: CancelToken, seconds: float | None) -> None:
        self.seconds = seconds
        self.expired = False
        self._token = token
        self._started = time.monotonic()
        #: When the limit passes, on the time.monotonic() clock; math.inf without a limit.
        self.ends_at = math.inf if seconds is None else self._started + seconds
        self._timer: threading.Timer | None = None
        if seconds is not None:
            self._timer = threading.Timer(seconds, self._expire)
            self._timer.daemon = True
            self._timer.name = "hulansiao-deadline"
            self._timer.start()

    def _expire(self) -> None:
        if self._token.cancelled:  # cancelled by the user first: keep that reason
            return
        self.expired = True
        self._token.cancel(f"time limit of {self.seconds:g} s reached")

    def raise_if_cancelled(self) -> None:
        """The token's error once the caller cancelled or the limit passed. The limit is
        checked here as well as by the timer, so a request never outlives it waiting for the
        timer thread."""
        if time.monotonic() >= self.ends_at:
            self._expire()
        self._token.raise_if_cancelled()

    def elapsed(self) -> float:
        return time.monotonic() - self._started

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()


@dataclass(frozen=True)
class AuditOutcome:
    """A finished audit: its report, and the material its engine prepared for an LLM (None
    when the engine prepares none). Questions about the report's findings are answered from
    this material, so it is kept only as long as the caller keeps the outcome."""

    report: AuditReport
    material: AuditMaterial | None = None


@dataclass(frozen=True)
class AuditService:
    clock: Clock = field(default_factory=SystemClock)
    limits: Limits = DEFAULT_LIMITS
    options: Mapping[str, str] = field(default_factory=dict, repr=False)
    adapters: Adapters = field(default_factory=Adapters)
    #: Wall-clock limit for one audit in seconds; None means no limit.
    timeout_s: float | None = None
    #: Where finished reports are kept; None keeps no history.
    history: ReportArchive | None = None
    require_review: bool = False
    pdf_mode: PdfMode = "auto"

    def with_llm(self, llm: LLMClient) -> AuditService:
        """A copy of this service whose adversarial stage uses `llm`; everything else is
        shared, so one audit can run with a client the caller chose for it."""
        keyed = isinstance(llm, OwnKeyLLM) and llm.keyed_review
        return replace(self, adapters=replace(self.adapters, llm=llm, keyed_llm=keyed))

    def audit(
        self,
        raw: str,
        *,
        base_dir: Path | None = None,
        progress: ProgressSink | None = None,
        cancel: CancelToken | None = None,
    ) -> AuditReport:
        started = self.clock.now()
        sink = progress or NullProgress()
        token = cancel or CancelToken()
        tick = time.perf_counter()
        target = route(raw, base_dir=base_dir)
        kind = "PDF" if target.is_pdf else target.kind.value
        stages = [_stage("route", f"{kind} via {target.locator.value}", tick)]
        return self.audit_target(
            target, started_at=started, progress=sink, cancel=token, stages=stages
        )

    def audit_target(
        self,
        target: Target,
        *,
        started_at: datetime | None = None,
        progress: ProgressSink | None = None,
        cancel: CancelToken | None = None,
        stages: list[StageRecord] | None = None,
        required_pdf_kind: TargetKind | None = None,
    ) -> AuditReport:
        return self.audit_outcome(
            target,
            started_at=started_at,
            progress=progress,
            cancel=cancel,
            stages=stages,
            required_pdf_kind=required_pdf_kind,
        ).report

    def audit_outcome(
        self,
        target: Target,
        *,
        started_at: datetime | None = None,
        progress: ProgressSink | None = None,
        cancel: CancelToken | None = None,
        stages: list[StageRecord] | None = None,
        required_pdf_kind: TargetKind | None = None,
    ) -> AuditOutcome:
        """As audit_target, and keep the material the engine prepared for the LLM stage."""
        if self.require_review and not self.adapters.keyed_llm:
            raise ConfigError(
                "Double review requires an online provider and API key.",
                hint="Select a keyed provider with --llm or HULANSIAO_LLM, or supply a web key.",
            )
        started_at = started_at or self.clock.now()
        records = list(stages or [])
        analyze = _analysis_for(target, required_pdf_kind, self.pdf_mode)
        token = cancel or CancelToken()
        deadline = _Deadline(token, self.timeout_s)
        try:
            target, result, second, records = self._analyze(
                analyze,
                token=token,
                deadline=deadline,
                progress=progress,
                records=records,
            )
        except AuditCancelledError as exc:
            if deadline.expired:
                raise AuditTimeoutError(
                    f"the audit was stopped after {self.timeout_s:g} s",
                    hint="Raise the limit with --timeout or HULANSIAO_AUDIT_TIMEOUT "
                    "(0 for none), or audit a smaller target.",
                ) from exc
            raise
        finally:
            deadline.stop()
        findings = dedupe([*result.findings, *second.findings])
        report = assemble_report(
            target=target,
            engine=ENGINE_FOR_KIND[target.kind],
            title=result.title,
            findings=findings,
            inventory=inventory(result, findings),
            labels=result.labels,
            verifications=result.verifications,
            started_at=started_at,
            finished_at=self.clock.now(),
            stages=records,
            media=result.media,
            notices=[*result.notices, *second.notices],
            sha256=result.target_sha256,
            size=result.target_size,
        )
        if self.require_review and report.review_status is not ReviewStatus.DOUBLE_REVIEWED:
            raise LLMError(
                "Double review incomplete. No report was saved.",
                hint="Check provider availability, time budget and readable source text.",
            )
        return AuditOutcome(self._archive(report), result.material)

    def _archive(self, report: AuditReport) -> AuditReport:
        """Save to the history. A failure becomes a notice on the report, not a failed audit."""
        if self.history is None:
            return report
        try:
            self.history.save_report(report)
        except HulansiaoError as exc:
            logger.warning("report %s was not saved to the history: %s", report.id, exc.message)
            note = f"This report was not saved to the audit history: {exc.message}"
            return report.model_copy(update={"notices": (*report.notices, note)})
        return report

    def _analyze(
        self,
        analyze: _Analysis,
        *,
        token: CancelToken,
        deadline: _Deadline,
        progress: ProgressSink | None,
        records: list[StageRecord],
    ) -> tuple[Target, EngineResult, _SecondStage, list[StageRecord]]:
        """The deterministic engine, then the adversarial LLM review of its material."""
        fetcher = self.adapters.fetcher
        if isinstance(fetcher, CancellableFetcher):
            fetcher = fetcher.with_cancel(token)
        with tempfile.TemporaryDirectory(prefix="hulansiao-") as workdir:
            ctx = EngineContext(
                workdir=Path(workdir),
                clock=self.clock,
                limits=self.limits,
                progress=progress or NullProgress(),
                cancel=token,
                fetcher=fetcher,
                llm=self.adapters.llm,
                ocr=self.adapters.ocr,
                pdf_ocr=PdfiumOcr(self.adapters.ocr) if self.adapters.ocr is not None else None,
                frames=self.adapters.frames,
                cloner=self.adapters.cloner,
                capturer=self.adapters.capturer,
                options=self.options,
            )
            tick = time.perf_counter()
            target, result = analyze(ctx)
            if self.options.get(FACTCHECK_REPORTS) == "1" and target.kind in (
                TargetKind.PPTX,
                TargetKind.PAPER,
                TargetKind.SOCIAL,
            ):
                from hulansiao.engines.news_forensics.lookups import check_report

                result = check_report(ctx, result)
            if self.options.get(OFFICIAL_DATA) == "1":
                from hulansiao.engines.disclosures import lookup_disclosures
                from hulansiao.engines.government_stats import lookup_statistics

                for lookup in (lookup_disclosures, lookup_statistics):
                    ctx.cancel.raise_if_cancelled()
                    sources, stage, notes = lookup(ctx, result.material)
                    result = replace(
                        result,
                        sources=(*result.sources, *sources),
                        stages=(*result.stages, stage),
                        notices=(*result.notices, *notes),
                    )
        engine_id = ENGINE_FOR_KIND[target.kind]
        records = [
            *records,
            _stage(engine_id.value, counted(len(result.findings), "finding"), tick),
            *result.stages,
        ]
        second = self._adversarial(result, ctx, engine_id, deadline)
        return target, result, second, [*records, *second.stages]

    def _adversarial(
        self, result: EngineResult, ctx: EngineContext, engine_id: EngineId, deadline: _Deadline
    ) -> _SecondStage:
        """The LLM reviews the engine's material. Only a cancellation by the caller ends the
        audit here; the time limit ends just this stage, and the deterministic report stays.
        Either one also ends a request in flight (attempt_deadline)."""
        tick = time.perf_counter()
        llm = self.adapters.llm
        if llm is None:
            return _SecondStage.skipped(
                tick,
                "no LLM provider configured",
                "No adversarial LLM review: no provider is configured (set HULANSIAO_LLM to "
                "add one).",
            )
        material = result.material
        if result.review_skip_reason:
            reason = result.review_skip_reason
            return _SecondStage.skipped(tick, reason, f"No adversarial LLM review: {reason}.")
        if material is None:
            return _SecondStage.skipped(
                tick,
                f"the {engine_id.value} engine prepares no material for an LLM review",
                f"No adversarial LLM review: the {engine_id.value} engine does not prepare text "
                "for one.",
            )
        if not any(document.quotable and document.text.strip() for document in material.documents):
            return _SecondStage.skipped(
                tick,
                "the audited material has no text",
                "No adversarial LLM review: the audited material has no text to review.",
            )
        stages: list[StageRecord] = []
        passes: list[adversarial.Review] = []
        limit = deadline.seconds

        def stopped(
            detail: str, *notices: str, status: StageStatus = StageStatus.FAILED
        ) -> _SecondStage:
            record = _stage(name, detail, tick, status)
            previous = passes[0].notices if passes else ()
            return _SecondStage((*stages, record), notices=(*previous, *notices))

        # Start each pass from the deterministic material only. Never send a first-pass
        # suggestion back to the model. The request cap and audit deadline cover both.
        for name in (adversarial.STAGE, adversarial.CHALLENGE_STAGE):
            tick = time.perf_counter()
            challenge = name == adversarial.CHALLENGE_STAGE
            label = "challenge" if challenge else "review"
            budget_s: float | None = None
            if limit is not None:
                left = limit - deadline.elapsed()
                budget_s = left - LLM_REQUEST_MIN_S
                if budget_s <= 0:
                    previous = "the first pass" if challenge else "the deterministic checks"
                    return stopped(
                        f"less than {LLM_REQUEST_MIN_S:g} s of the time limit left",
                        f"No adversarial LLM {label}: {previous} left "
                        f"{max(left, 0):.1f} s of the {limit:g} s audit time limit, and no LLM "
                        f"request is started with less than {LLM_REQUEST_MIN_S:g} s left.",
                        status=StageStatus.SKIPPED,
                    )
            try:
                with attempt_deadline(deadline.ends_at, deadline):
                    outcome = adversarial.review(
                        material,
                        result.findings,
                        llm,
                        ctx,
                        engine=engine_id,
                        challenge=challenge,
                        request_limit=adversarial.MAX_REQUESTS // 2,
                        budget_s=budget_s,
                    )
                    deadline.raise_if_cancelled()
            except AuditCancelledError:
                if not deadline.expired or limit is None:
                    raise
                return stopped(
                    f"stopped at the {limit:g} s time limit",
                    f"The adversarial LLM {label} ({llm.provider} {llm.model}) was stopped at the "
                    f"audit time limit of {limit:g} s, so this report has deterministic "
                    "findings only.",
                )
            except HulansiaoError as error:
                hint = f" {_sentence(error.hint)}" if error.hint else ""
                return stopped(
                    f"{error.code}: {error.message}",
                    f"The adversarial LLM {label} ({llm.provider} {llm.model}) did not "
                    "complete, so this report has deterministic findings only: "
                    f"{_sentence(error.message)}{hint}",
                )
            except Exception:  # noqa: BLE001 - a provider bug must not discard local evidence
                # Tracebacks can include credentials echoed by a provider.
                logger.error("the adversarial LLM stage failed: %s", name)  # noqa: TRY400
                return stopped(
                    "unexpected error, see the log",
                    f"The adversarial LLM {label} ({llm.provider} {llm.model}) failed with an "
                    "unexpected error, so this report has deterministic findings only.",
                )
            if not outcome.complete:
                return stopped(
                    outcome.detail,
                    *outcome.notices,
                    f"The adversarial LLM {label} was incomplete. No AI suggestions were scored.",
                )
            stages.append(_stage(name, outcome.detail, tick, keyed_review=self.adapters.keyed_llm))
            passes.append(outcome)
        agreement = adversarial.consensus(passes[0], passes[1])
        return _SecondStage(tuple(stages), agreement.findings, agreement.notices)


@dataclass(frozen=True)
class _SecondStage:
    """Validated results from the two independent LLM passes."""

    stages: tuple[StageRecord, ...]
    findings: tuple[Finding, ...] = ()
    notices: tuple[str, ...] = ()

    @classmethod
    def skipped(cls, tick: float, detail: str, notice: str) -> _SecondStage:
        record = _stage(adversarial.STAGE, detail, tick, StageStatus.SKIPPED)
        return cls((record,), notices=(notice,))


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else f"{text}."


def _stage(
    name: str,
    detail: str,
    tick: float,
    status: StageStatus = StageStatus.RAN,
    *,
    keyed_review: bool = False,
) -> StageRecord:
    return StageRecord(
        name=name,
        status=status,
        detail=detail,
        duration_ms=round((time.perf_counter() - tick) * 1000, 2),
        keyed_review=keyed_review,
    )
