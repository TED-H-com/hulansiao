"""In-browser entry point for documents, plain text and checked OCR transcripts.

The project site runs these deterministic engines in a Pyodide Web Worker without
sockets, threads, subprocesses, server or CLI libraries. The adversarial LLM stage
needs a provider and a network, so it is skipped and the report says so.
"""

from __future__ import annotations

import json
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Final

from hulansiao.core.assemble import assemble_report
from hulansiao.core.errors import HulansiaoError
from hulansiao.core.limits import DEFAULT_LIMITS, MB
from hulansiao.core.models import AuditReport, EngineId, StageRecord, StageStatus, TargetKind
from hulansiao.core.ports import Clock, NullProgress, ProgressEvent, ProgressSink, SystemClock
from hulansiao.core.router import OFFICE_SUFFIXES, TEXT_SUFFIXES, LocatorKind, Target
from hulansiao.core.text import counted
from hulansiao.engines.base import EngineContext
from hulansiao.engines.claim_queries import Suggestion, inventory, suggestions
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.social_guru import SocialGuruEngine
from hulansiao.report.html import render_html
from hulansiao.report.markdown import render_markdown

__all__ = ["MAX_DECK_BYTES", "MAX_TEXT_BYTES", "audit_pptx"]

#: The largest deck the in-browser checker accepts. The engine enforces it through its
#: limits, and the site build copies it into the page so both refuse the same files.
MAX_DECK_BYTES: Final = 50 * MB
MAX_TEXT_BYTES: Final = MB
_LIMITS: Final = replace(DEFAULT_LIMITS, max_input_bytes=MAX_DECK_BYTES)
_TEXT_LIMITS: Final = replace(_LIMITS, max_input_bytes=MAX_TEXT_BYTES)

#: Stage name the page shows while the reports are rendered, after the engine's own stages.
RENDER_STAGE: Final = "report.render"
_LLM_STAGE: Final = "adversarial_llm"
_LLM_NOTICE: Final = (
    "No adversarial LLM review: the in-browser checker runs local deterministic checks only."
)

#: Called with a stage name and the fraction done (0-1), or None when it is not known.
ProgressCallback = Callable[[str, float | None], object]


@dataclass(frozen=True)
class _CallbackProgress:
    """Forwards the engine's progress events to a plain callable (a JavaScript function)."""

    callback: ProgressCallback

    def emit(self, event: ProgressEvent) -> None:
        self.callback(event.stage, event.fraction)


def audit_pptx(
    data: bytes | bytearray | memoryview,
    name: str,
    *,
    clock: Clock | None = None,
    progress: ProgressCallback | None = None,
) -> dict[str, str]:
    """Audit a presentation, document or text in memory. The historical name is public.

    Returns {"status": "ok", "json", "html", "markdown"} plus "suggestions"
    (a JSON array of local review candidates), or
    {"status": "error", "code", "message", "hint"} when the engine refuses the input.
    Any other exception is a bug and propagates.
    """
    try:
        report, candidates = _audit(bytes(data), name, clock or SystemClock(), progress)
    except HulansiaoError as error:
        return {
            "status": "error",
            "code": error.code,
            "message": error.message,
            "hint": error.hint or "",
        }
    if progress is not None:
        progress(RENDER_STAGE, None)
    return {
        "status": "ok",
        "suggestions": json.dumps([asdict(item) for item in candidates], ensure_ascii=False),
        "json": report.model_dump_json(indent=2),
        "html": render_html(report),
        "markdown": render_markdown(report),
    }


def _audit(
    data: bytes, name: str, clock: Clock, progress: ProgressCallback | None
) -> tuple[AuditReport, list[Suggestion]]:
    started = clock.now()
    suffix = Path(name).suffix.lower()
    is_text = suffix in TEXT_SUFFIXES or suffix in OFFICE_SUFFIXES
    kind = TargetKind.SOCIAL if is_text else TargetKind.PPTX
    engine = EngineId.SOCIAL if is_text else EngineId.PPTX
    target = Target(raw=name, kind=kind, locator=LocatorKind.LOCAL_FILE, display_name=name)
    with tempfile.TemporaryDirectory(prefix="hulansiao-") as workdir:
        sink: ProgressSink = NullProgress() if progress is None else _CallbackProgress(progress)
        limits = _TEXT_LIMITS if suffix in TEXT_SUFFIXES else _LIMITS
        ctx = EngineContext(workdir=Path(workdir), clock=clock, limits=limits, progress=sink)
        tick = time.perf_counter()
        if is_text:
            result = SocialGuruEngine().analyze(target, ctx, data=data)
        else:
            result = PptxEngine().analyze_bytes(data, name, ctx)
        elapsed_ms = round((time.perf_counter() - tick) * 1000, 2)
    stages = [
        StageRecord(
            name=engine.value,
            status=StageStatus.RAN,
            detail=counted(len(result.findings), "finding"),
            duration_ms=elapsed_ms,
        ),
        *result.stages,
        StageRecord(
            name=_LLM_STAGE, status=StageStatus.SKIPPED, detail="not available in the browser"
        ),
    ]
    report = assemble_report(
        target=target,
        engine=engine,
        title=result.title,
        findings=result.findings,
        inventory=inventory(result, result.findings),
        labels=result.labels,
        verifications=result.verifications,
        started_at=started,
        finished_at=clock.now(),
        stages=stages,
        media=result.media,
        notices=[*result.notices, _LLM_NOTICE],
        sha256=result.target_sha256,
        size=result.target_size,
    )
    return report, suggestions(result.material)
