"""Audit orchestration shared by the CLI, web app and MCP server.

route -> engine (deterministic forensics) -> score -> AuditReport. Adapters (network, LLM,
OCR, clone, page capture) are injected here and reach engines only through core.ports.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from hulansiao.core.assemble import assemble_report
from hulansiao.core.errors import UnsupportedTargetError
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.models import ENGINE_FOR_KIND, AuditReport, EngineId, StageRecord, StageStatus
from hulansiao.core.ports import (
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
    SystemClock,
)
from hulansiao.core.router import Target, route
from hulansiao.engines.base import Engine, EngineContext


def engine_for(engine_id: EngineId) -> Engine:
    """Engines are imported on demand so that one engine's heavy imports never slow another."""
    if engine_id is EngineId.PPTX:
        from hulansiao.engines.pptx_forensics import PptxEngine

        return PptxEngine()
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


@dataclass(frozen=True)
class AuditService:
    clock: Clock = field(default_factory=SystemClock)
    limits: Limits = DEFAULT_LIMITS
    options: Mapping[str, str] = field(default_factory=dict)
    adapters: Adapters = field(default_factory=Adapters)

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
        with tempfile.TemporaryDirectory(prefix="hulansiao-") as workdir:
            ctx = EngineContext(
                workdir=Path(workdir),
                clock=self.clock,
                limits=self.limits,
                progress=progress or NullProgress(),
                cancel=cancel or CancelToken(),
                fetcher=self.adapters.fetcher,
                llm=self.adapters.llm,
                ocr=self.adapters.ocr,
                frames=self.adapters.frames,
                cloner=self.adapters.cloner,
                capturer=self.adapters.capturer,
                options=self.options,
            )
            tick = time.perf_counter()
            result = engine.analyze(target, ctx)
            records.append(_stage(engine_id.value, f"{len(result.findings)} findings", tick))
            records.extend(result.stages)
        return assemble_report(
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


def _stage(
    name: str, detail: str, tick: float, status: StageStatus = StageStatus.RAN
) -> StageRecord:
    return StageRecord(
        name=name,
        status=status,
        detail=detail,
        duration_ms=round((time.perf_counter() - tick) * 1000, 2),
    )
