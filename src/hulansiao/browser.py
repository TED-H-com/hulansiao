"""In-browser entry point for documents, plain text and checked OCR transcripts.

The project site runs these deterministic engines in a Pyodide Web Worker without
sockets, threads, subprocesses, server or CLI libraries. The adversarial LLM stage
needs a provider and a network, so it is skipped and the report says so.
"""

from __future__ import annotations

import codecs
import json
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Final

from hulansiao.core.assemble import assemble_report
from hulansiao.core.errors import HulansiaoError, InputError, LimitExceededError
from hulansiao.core.ids import sha256_hex
from hulansiao.core.limits import DEFAULT_LIMITS, MB
from hulansiao.core.models import AuditReport, EngineId, StageRecord, StageStatus, TargetKind
from hulansiao.core.ports import Clock, NullProgress, ProgressEvent, ProgressSink, SystemClock
from hulansiao.core.router import LocatorKind, Target
from hulansiao.core.text import counted
from hulansiao.engines.base import EngineContext
from hulansiao.engines.claim_queries import Suggestion, inventory, suggestions
from hulansiao.engines.office_text import extract_office_text
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.social_guru import SocialGuruEngine
from hulansiao.engines.social_guru.bundle import Post
from hulansiao.report.html import render_html
from hulansiao.report.markdown import render_markdown

__all__ = ["MAX_DECK_BYTES", "MAX_TEXT_BYTES", "audit_pptx"]

#: The largest deck the in-browser checker accepts. The engine enforces it through its
#: limits, and the site build copies it into the page so both refuse the same files.
MAX_DECK_BYTES: Final = 50 * MB
MAX_TEXT_BYTES: Final = MB
_LIMITS: Final = replace(DEFAULT_LIMITS, max_input_bytes=MAX_DECK_BYTES)
_TEXT_SUFFIXES: Final = frozenset({".txt", ".md", ".markdown", ".csv", ".tsv"})
_OFFICE_SUFFIXES: Final = frozenset({".docx", ".xlsx"})
_CONTROL_CHARS: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_ENCODING_HINT: Final = "Save the text as UTF-8 or UTF-16 with a byte-order mark."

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


def _decode_text(data: bytes) -> tuple[str, tuple[str, ...]]:
    """Preserve exact line endings and offsets. Never insert replacement characters."""
    if len(data) > MAX_TEXT_BYTES:
        raise LimitExceededError(f"Text input exceeds the limit of {MAX_TEXT_BYTES} bytes.")
    if data.startswith((codecs.BOM_UTF32_BE, codecs.BOM_UTF32_LE)):
        raise InputError("UTF-32 text is unsupported.", hint=_ENCODING_HINT)
    encoding = "utf-8"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    elif data.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        if encoding != "utf-8":
            raise InputError(f"Invalid {encoding} text.", hint=_ENCODING_HINT) from exc
        # Without a BOM, try a reversible Big5 interpretation containing Han text.
        try:
            text = data.decode("big5")
            if text.encode("big5") != data or not re.search(r"[\u3400-\u9fff]", text):
                raise InputError("Ambiguous text encoding.", hint=_ENCODING_HINT) from exc
        except UnicodeError as invalid:
            raise InputError("Cannot decode the text.", hint=_ENCODING_HINT) from invalid
        encoding = "big5"
    if not text.strip():
        raise InputError("The file contains no readable text.")
    if _CONTROL_CHARS.search(text) or text.lstrip().startswith(("%PDF-", "GIF87a", "GIF89a")):
        raise InputError("This appears to be a binary file.", hint=_ENCODING_HINT)
    notice = (
        f"Plain text review ({encoding}). Markdown, CSV and TSV are read as written. "
        "No formatting, table structure or formulas are evaluated."
    )
    return text, (notice,)


def _audit(
    data: bytes, name: str, clock: Clock, progress: ProgressCallback | None
) -> tuple[AuditReport, list[Suggestion]]:
    started = clock.now()
    suffix = Path(name).suffix.lower()
    is_text = suffix in _TEXT_SUFFIXES or suffix in _OFFICE_SUFFIXES
    kind = TargetKind.SOCIAL if is_text else TargetKind.PPTX
    engine = EngineId.SOCIAL if is_text else EngineId.PPTX
    target = Target(raw=name, kind=kind, locator=LocatorKind.LOCAL_FILE, display_name=name)
    with tempfile.TemporaryDirectory(prefix="hulansiao-") as workdir:
        sink: ProgressSink = NullProgress() if progress is None else _CallbackProgress(progress)
        ctx = EngineContext(workdir=Path(workdir), clock=clock, limits=_LIMITS, progress=sink)
        tick = time.perf_counter()
        if is_text:
            ctx.step("social.load", f"loading {target.display_name}", 0.05)
            locations = None
            if suffix in _OFFICE_SUFFIXES:
                text, notices, locations = extract_office_text(
                    data, name, limits=replace(_LIMITS, text_max_chars=MAX_TEXT_BYTES)
                )
            else:
                text, notices = _decode_text(data)
            # Never interpret the document's contents as a URL, file path or bundle.
            post = Post(
                text=text,
                source=f"text from {target.display_name}",
                sha256=sha256_hex(data),
                size=len(data),
                notices=notices,
            )
            result = SocialGuruEngine().analyze_post(post, target, ctx)
            if locations is not None:
                result = locations.annotate(result)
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
