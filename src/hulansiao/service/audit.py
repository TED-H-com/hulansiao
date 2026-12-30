"""Audit orchestration shared by the CLI, web app and MCP server.

route -> engine (deterministic forensics) -> score -> AuditReport. Adapters (network, LLM,
OCR, clone, page capture) are injected here and reach engines only through core.ports.
"""

from __future__ import annotations

import logging
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from hulansiao.core.assemble import assemble_report
from hulansiao.core.errors import (
    AuditCancelledError,
    AuditTimeoutError,
    HulansiaoError,
    UnsupportedTargetError,
)
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.models import ENGINE_FOR_KIND, AuditReport, EngineId, StageRecord, StageStatus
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
from hulansiao.engines.base import Engine, EngineContext, EngineResult

logger = logging.getLogger(__name__)


def engine_for(engine_id: EngineId) -> Engine:
    """Engines are imported on demand so that one engine's heavy imports never slow another."""
    if engine_id is EngineId.PPTX:
        from hulansiao.engines.pptx_forensics import PptxEngine

        return PptxEngine()
    if engine_id is EngineId.NEWS:
        from hulansiao.engines.news_forensics import NewsEngine

        return NewsEngine()
    raise UnsupportedTargetError(f"no engine is available for {engine_id.value} targets")


@dataclass(frozen=True)
class Adapters:
    """Optional capabilities; an engine degrades to keyless, offline checks without them."""

    fetcher: Fetcher | None = None
    llm: LLMClient | None = None
    ocr: OcrEngine | None = None
    frames: FrameExtractor | None = None
    cloner: RepoCloner | None = None
    capturer: PageCapturer | None = None


class _Deadline:
    """Cancels the audit's token when the time limit passes; engines stop at their next check."""

    def __init__(self, token: CancelToken, seconds: float | None) -> None:
        self.seconds = seconds
        self.expired = False
        self._token = token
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

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()


@dataclass(frozen=True)
class AuditService:
    clock: Clock = field(default_factory=SystemClock)
    limits: Limits = DEFAULT_LIMITS
    options: Mapping[str, str] = field(default_factory=dict)
    adapters: Adapters = field(default_factory=Adapters)
    #: Wall-clock limit for one audit in seconds; None means no limit.
    timeout_s: float | None = None
    #: Where finished reports are kept; None keeps no history.
    history: ReportArchive | None = None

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
        stages = [_stage("route", f"{target.kind.value} via {target.locator.value}", tick)]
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
    ) -> AuditReport:
        started_at = started_at or self.clock.now()
        records = list(stages or [])
        engine_id = ENGINE_FOR_KIND[target.kind]
        engine = engine_for(engine_id)
        token = cancel or CancelToken()
        deadline = _Deadline(token, self.timeout_s)
        try:
            result, records = self._analyze(
                engine, engine_id, target, token=token, progress=progress, records=records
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
        report = assemble_report(
            target=target,
            engine=engine_id,
            title=result.title,
            findings=result.findings,
            labels=result.labels,
            started_at=started_at,
            finished_at=self.clock.now(),
            stages=records,
            media=result.media,
            notices=result.notices,
            sha256=result.target_sha256,
            size=result.target_size,
        )
        return self._archive(report)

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
        engine: Engine,
        engine_id: EngineId,
        target: Target,
        *,
        token: CancelToken,
        progress: ProgressSink | None,
        records: list[StageRecord],
    ) -> tuple[EngineResult, list[StageRecord]]:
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
                frames=self.adapters.frames,
                cloner=self.adapters.cloner,
                capturer=self.adapters.capturer,
                options=self.options,
            )
            tick = time.perf_counter()
            result = engine.analyze(target, ctx)
        records = [
            *records,
            _stage(engine_id.value, f"{len(result.findings)} findings", tick),
            *result.stages,
        ]
        return result, records


def _stage(
    name: str, detail: str, tick: float, status: StageStatus = StageStatus.RAN
) -> StageRecord:
    return StageRecord(
        name=name,
        status=status,
        detail=detail,
        duration_ms=round((time.perf_counter() - tick) * 1000, 2),
    )
