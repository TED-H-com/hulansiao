"""Local web app: REST + Server-Sent Events + WebSocket over the audit service, and the UI.

Loopback by default. Every request must carry an allowed Host header (DNS-rebinding guard);
state-changing requests must be same-origin and carry `X-Hulansiao: 1` (CSRF guard: the
custom header forces a CORS preflight that this server never approves) and declare a
Content-Length within the upload limit. Uploaded files are written to a private temporary
directory; text input never names a server-side path.

Bring your own key: a request that starts an audit or asks about a finding may name an LLM
provider, an API key and a model in the X-Hulansiao-LLM, X-Hulansiao-LLM-Key and
X-Hulansiao-LLM-Model headers. The key is used for that one request (the audit's adversarial
stage, or the answer) and is never logged, stored or echoed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shutil
import tempfile
import threading
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Final
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, Header, Request, UploadFile, WebSocket
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect

from hulansiao import __version__
from hulansiao.core.errors import (
    BusyError,
    HulansiaoError,
    InputError,
    LimitExceededError,
    NotFoundError,
    NotReadyError,
)
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.models import AuditReport
from hulansiao.core.options import OFFICIAL_DATA
from hulansiao.core.ports import LLMClient
from hulansiao.core.router import Target, route
from hulansiao.report.card import Layout, render_card
from hulansiao.report.html import render_html
from hulansiao.report.labels import BAND_LABELS
from hulansiao.report.markdown import render_markdown
from hulansiao.service.adapters import keyed_provider
from hulansiao.service.audit import AuditOutcome, PdfMode
from hulansiao.service.byok import LLMNotAllowedError, OwnKeyLLM, own_key_llm
from hulansiao.service.compose import Runtime, open_runtime
from hulansiao.service.config import LLM_PROVIDERS, PROVIDER_ENDPOINTS, Settings
from hulansiao.service.interrogation import MAX_QUESTION_CHARS, RUN_AGAIN, NoLLMError, follow_up
from hulansiao.store.audits import AuditStore
from hulansiao.web.answers import Answer, AnswerResponse, AnswerSlots
from hulansiao.web.conversations import Conversations
from hulansiao.web.jobs import (
    TERMINAL_EVENTS,
    Job,
    JobManager,
    JobProgress,
    JobStatus,
    Runner,
)
from hulansiao.web.view import report_view

logger = logging.getLogger(__name__)

DEFAULT_ALLOWED_HOSTS: Final = ("127.0.0.1", "localhost", "::1")
UNSAFE_METHODS: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CSRF_HEADER: Final = "x-hulansiao"
UI_CSP: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
    "connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'self'"
)
REPORT_CSP: Final = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'self'; sandbox"
)
SECURITY_HEADERS: Final = (
    ("x-content-type-options", "nosniff"),
    ("referrer-policy", "no-referrer"),
    ("content-security-policy", UI_CSP),
    ("cache-control", "no-store"),
)
#: Room for multipart framing and the small text fields around an uploaded file.
FORM_OVERHEAD_BYTES: Final = 1024 * 1024
REPORT_FORMATS: Final = ("html", "json", "md")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._\-一-鿿]+")
_URL_PATH = re.compile(r"^https?:/", re.IGNORECASE)
POLL_S: Final = 0.2
KEEPALIVE_S: Final = 15.0
LLM_HEADER: Final = "x-hulansiao-llm"
LLM_KEY_HEADER: Final = "x-hulansiao-llm-key"
LLM_MODEL_HEADER: Final = "x-hulansiao-llm-model"
#: A question about a finding is a small JSON object; anything larger is refused unread.
MAX_QUESTION_BODY: Final = 64 * 1024


@dataclass(frozen=True)
class WebConfig:
    settings: Settings
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    max_workers: int = 2
    limits: Limits = DEFAULT_LIMITS
    #: Save finished reports to the audit history (the SQLite store in the data home).
    history: bool = True


def host_of(header: str) -> str:
    """Host without port; handles bracketed IPv6 ("[::1]:8790" -> "::1")."""
    value = header.strip().lower()
    if value.startswith("["):
        return value[1 : value.find("]")] if "]" in value else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _refuse(message: str, status: int = 403, code: str = "forbidden") -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "hint": ""}}, status)


class SecurityMiddleware:
    """Host allowlist, same-origin + custom header for unsafe requests, a declared request
    size cap, and security headers on every response.

    Pure ASGI (not BaseHTTPMiddleware) so streamed responses such as SSE pass straight
    through and client disconnects stay visible to the endpoint.
    """

    def __init__(self, app: ASGIApp, allowed_hosts: Sequence[str], max_body: int) -> None:
        self.app = app
        self.allowed = frozenset(h.lower().strip("[]") for h in allowed_hosts)
        self.max_body = max_body

    def refusal(self, scope: Scope, headers: Headers) -> JSONResponse | None:
        host_header = headers.get("host", "")
        if host_of(host_header) not in self.allowed:
            return _refuse("invalid Host header")
        websocket = scope["type"] == "websocket"
        if not websocket and scope.get("method") not in UNSAFE_METHODS:
            return None
        origin = headers.get("origin")
        if origin is not None and urlsplit(origin).netloc.lower() != host_header.lower():
            return _refuse("cross-origin request refused")
        if websocket:
            return None
        if headers.get(CSRF_HEADER) != "1":
            return _refuse(f"missing {CSRF_HEADER}: 1 header")
        length = headers.get("content-length")
        if length is None:
            if "transfer-encoding" in headers:
                return _refuse("request bodies must declare Content-Length", 411, "length_required")
            return None
        if not length.isdigit():
            return _refuse("invalid Content-Length", 400, "input_error")
        if int(length) > self.max_body:
            mb = self.max_body // (1024 * 1024)
            return _refuse(f"request is larger than {mb} MB", 413, "limit_exceeded")
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        refusal = self.refusal(scope, Headers(scope=scope))
        if refusal is not None:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008, "reason": "forbidden"})
                return
            await refusal(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await self.app(scope, receive, send)
            return

        async def secured_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS:
                    if name not in headers:
                        headers[name] = value
            await send(message)

        await self.app(scope, receive, secured_send)


def safe_filename(name: str) -> str:
    """A plain file name for an upload: no directories, no leading dots, no odd characters."""
    base = Path(name.replace("\\", "/")).name.strip().lstrip(".")
    cleaned = _SAFE_NAME.sub("_", base)[:120].strip("_")
    return cleaned or "upload.bin"


async def _copy_upload(upload: UploadFile, path: Path, limit: int) -> int:
    size = 0
    with path.open("wb") as handle:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise LimitExceededError(
                    f"upload is larger than {limit // (1024 * 1024)} MB",
                    hint="Audit a smaller file, or run `hulansiao check` locally.",
                )
            handle.write(chunk)
    return size


async def save_upload(upload: UploadFile, limit: int) -> tuple[Path, Path]:
    """Stream an upload into a fresh private directory; returns (directory, file path)."""
    directory = Path(tempfile.mkdtemp(prefix="hulansiao-upload-"))
    path = directory / safe_filename(upload.filename or "upload.bin")
    try:
        size = await _copy_upload(upload, path, limit)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    if size == 0:
        shutil.rmtree(directory, ignore_errors=True)
        raise InputError("the uploaded file is empty")
    return directory, path


class ServiceRunner:
    """Runs jobs through the Runtime that the app's lifespan opens (fetcher, cache, history)."""

    def __init__(self) -> None:
        self.runtime: Runtime | None = None

    def __call__(self, job: Job) -> AuditOutcome:
        runtime = self.runtime
        if runtime is None:
            raise BusyError("the audit service is not running", hint="Restart hulansiao serve.")
        own = job.llm
        service = runtime.service if own is None else runtime.service.with_llm(own)
        # Never mutate configuration shared by concurrent audits.
        options = dict(service.options)
        if job.official_data:
            options[OFFICIAL_DATA] = "1"
        else:
            options.pop(OFFICIAL_DATA, None)
        service = replace(
            service,
            options=options,
            require_review=job.require_review or service.require_review,
            pdf_mode=job.pdf_mode,
        )
        return service.audit_outcome(job.target, progress=JobProgress(job), cancel=job.cancel)


def own_llm(settings: Settings, headers: Headers) -> OwnKeyLLM | None:
    """The client a request brings its own key for, or None when it names no provider.

    The headers are read here rather than declared as endpoint parameters, so that no
    validation error can ever quote them back.
    """
    provider = headers.get(LLM_HEADER, "").strip()
    key = headers.get(LLM_KEY_HEADER)
    model = headers.get(LLM_MODEL_HEADER)
    if not provider:
        if (key or "").strip() or (model or "").strip():
            raise InputError(
                "an LLM key or model was sent without its provider",
                hint="Choose a provider in the LLM key dialog, or forget the key.",
            )
        return None
    return own_key_llm(settings, provider, key=key, model=model)


async def request_llm(settings: Settings, headers: Headers) -> OwnKeyLLM | None:
    """A cancelled await does not stop a worker building a one-off HTTP client.

    Publish the client before checking cancellation and set cancellation before
    checking for a client. OwnKeyLLM.close is thread-safe if both sides see it.
    """
    abandoned = threading.Event()
    client: OwnKeyLLM | None = None

    def build() -> OwnKeyLLM | None:
        nonlocal client
        client = own_llm(settings, headers)
        if abandoned.is_set() and client is not None:
            client.close()
        return client

    try:
        return await asyncio.to_thread(build)
    except asyncio.CancelledError:
        abandoned.set()
        if client is not None:
            client.close()
        raise


async def question_of(request: Request) -> tuple[str, str, str | None, bool]:
    """Read an optional opaque continuation token. Never accept a client transcript."""
    too_large = LimitExceededError(f"a question is limited to {MAX_QUESTION_BODY // 1024} KB")
    if _int_or(request.headers.get("content-length"), 0) > MAX_QUESTION_BODY:
        raise too_large
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_QUESTION_BODY:
            raise too_large
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        data = None
    fields = data if isinstance(data, dict) else {}
    finding_id, question = fields.get("finding_id"), fields.get("question")
    if not isinstance(finding_id, str) or not isinstance(question, str):
        raise InputError(
            "a question needs a JSON body with finding_id and question strings",
            hint='Send {"finding_id": "...", "question": "..."} as application/json.',
        )
    token = fields.get("conversation_id")
    tools = fields.get("tools", False)
    if (
        set(fields) - {"finding_id", "question", "conversation_id", "tools"}
        or not isinstance(tools, bool)
        or (
            token is not None
            and (not isinstance(token, str) or not re.fullmatch(r"new|[A-Za-z0-9_-]{32}", token))
        )
    ):
        raise InputError(
            "Use only finding_id, question, a server conversation_id or 'new', and boolean tools."
        )
    return finding_id, question, token, tools


def _layout(value: str) -> Layout:
    if value == "landscape":
        return "landscape"
    if value == "portrait":
        return "portrait"
    raise InputError(f"unknown card layout {value!r}", hint="Use landscape or portrait.")


def _render(report: AuditReport, fmt: str) -> Response:
    if fmt == "html":
        return Response(
            render_html(report),
            media_type="text/html; charset=utf-8",
            headers={"Content-Security-Policy": REPORT_CSP},
        )
    if fmt == "json":
        return Response(report.model_dump_json(indent=2), media_type="application/json")
    return Response(render_markdown(report), media_type="text/markdown; charset=utf-8")


def _int_or(value: str | None, default: int) -> int:
    if value is None:
        return default
    text = value.strip()
    return int(text) if re.fullmatch(r"-?[0-9]{1,18}", text) else default


def create_app(config: WebConfig, *, runner: Runner | None = None) -> FastAPI:
    """Build the ASGI app. `runner` turns one job into a report; by default the audit service,
    whose fetcher, response cache and history are opened by the lifespan and closed after."""
    service_runner = ServiceRunner()
    owns_runtime = runner is None
    jobs = JobManager(runner or service_runner, max_workers=config.max_workers)
    answer_slots = AnswerSlots()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if owns_runtime:
            runtime = await asyncio.to_thread(
                open_runtime, config.settings, limits=config.limits, history=config.history
            )
            if runtime.store_error is not None:
                logger.warning(
                    "the audit store is unavailable, so reports are not saved and lookups are "
                    "not cached: %s %s",
                    runtime.store_error.message,
                    runtime.store_error.hint,
                )
            service_runner.runtime = runtime
        try:
            yield
        finally:
            await asyncio.to_thread(jobs.shutdown, 10.0)
            if service_runner.runtime is not None:
                service_runner.runtime.close()
                service_runner.runtime = None

    app = FastAPI(
        title="hulansiao",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.jobs = jobs
    app.add_middleware(
        SecurityMiddleware,
        allowed_hosts=config.allowed_hosts,
        max_body=config.limits.max_input_bytes + FORM_OVERHEAD_BYTES,
    )
    static_dir = Path(str(files("hulansiao.web") / "static"))
    index_html = (static_dir / "index.html").read_text(encoding="utf-8")

    @app.exception_handler(HulansiaoError)
    async def hulansiao_error(_: Request, exc: HulansiaoError) -> JSONResponse:
        return JSONResponse({"error": exc.to_dict()}, status_code=exc.http_status)

    def job_or_404(job_id: str) -> Job:
        job = jobs.get(job_id)
        if job is None:
            raise NotFoundError(f"no audit with id {job_id}", hint="It may have expired.")
        return job

    def finished_report(job_id: str) -> AuditReport:
        job = job_or_404(job_id)
        if job.report is None:
            raise NotReadyError(
                f"audit {job_id} is {job.status.value}, not done",
                hint="Wait for the done event.",
            )
        return job.report

    def links(job: Job) -> dict[str, str]:
        base = f"/api/audits/{job.id}"
        return {
            "self": base,
            "events": f"{base}/events",
            "ws": f"{base}/ws",
            "html": f"{base}/report.html",
            "json": f"{base}/report.json",
            "md": f"{base}/report.md",
            "png": f"{base}/card.png",
            "view": f"{base}/view",
            "interrogate": f"{base}/interrogate",
        }

    @app.get("/api/health")
    def health() -> dict[str, object]:
        listed = jobs.recent()
        return {
            "status": "closing" if jobs.closed else "ok",
            "version": __version__,
            "offline": config.settings.offline,
            "history": history_state(),
            "jobs": {
                "running": sum(1 for j in listed if j.status is JobStatus.RUNNING),
                "queued": sum(1 for j in listed if j.status is JobStatus.QUEUED),
            },
        }

    server_keyed = keyed_provider(config.settings.provider(), config.settings)
    online = not config.settings.offline and config.settings.mock_upstream is None
    server_official = online and config.settings.official_data

    @app.get("/api/config")
    def ui_config() -> dict[str, object]:
        settings = config.settings
        return {
            "version": __version__,
            "offline": settings.offline,
            "server_llm": settings.llm_provider,
            "require_review": settings.require_review,
            "server_keyed": server_keyed,
            "review_available": online,
            "scholarly_lookups": online
            and any(
                settings.services.get(name)
                for name in ("crossref", "openalex", "semantic_scholar", "arxiv")
            ),
            "official_data": server_official,
            "official_data_available": online,
            "providers": [
                {
                    "name": name,
                    "model": settings.providers[name].model,
                    "server_key": settings.providers[name].configured,
                    "needs_key": PROVIDER_ENDPOINTS[name][0] is not None,
                }
                for name in LLM_PROVIDERS
                if name in settings.providers
            ],
            "max_upload_mb": config.limits.max_input_bytes // (1024 * 1024),
            "max_question_chars": MAX_QUESTION_CHARS,
        }

    async def submit_audit(
        target: str | None,
        file: UploadFile | None,
        own: OwnKeyLLM | None,
        *,
        require_review: bool,
        official_data: bool,
        pdf_mode: PdfMode,
    ) -> Job:
        if require_review and not (server_keyed if own is None else own.keyed_review):
            hint = (
                "Start the server online without the Local Mock Upstream."
                if not online
                else "Use the LLM key button or configure a server provider with an API key."
            )
            raise LLMNotAllowedError(
                "Full review requires an online provider and API key.", hint=hint
            )
        if file is not None and file.filename:
            upload_dir, saved = await save_upload(file, config.limits.max_input_bytes)
            try:
                routed: Target = route(str(saved))
                return jobs.submit(
                    routed,
                    display=saved.name,
                    upload_dir=upload_dir,
                    llm=own,
                    require_review=require_review,
                    official_data=official_data,
                    pdf_mode=pdf_mode,
                )
            except BaseException:
                # Until a job owns the upload, any failure (not only a clean HulansiaoError)
                # must not leave the uploaded file on disk.
                shutil.rmtree(upload_dir, ignore_errors=True)
                raise
        if target and target.strip():
            routed = route(target, allow_local=False)
            return jobs.submit(
                routed,
                display=routed.display_name,
                llm=own,
                require_review=require_review,
                official_data=official_data,
                pdf_mode=pdf_mode,
            )
        raise InputError(
            "nothing to audit", hint="Paste a URL, DOI, arXiv id or text, or drop a file."
        )

    @app.post("/api/audits", status_code=202)
    async def create_audit(
        request: Request,
        target: Annotated[str | None, Form()] = None,
        file: Annotated[UploadFile | None, File()] = None,
        require_review: Annotated[bool, Form()] = False,
        official_data: Annotated[bool, Form()] = False,
        pdf_mode: Annotated[PdfMode, Form()] = "auto",
    ) -> JSONResponse:
        form = await request.form()
        for name in ("require_review", "official_data", "pdf_mode"):
            if len(form.getlist(name)) > 1:
                raise InputError(f"Send only one {name} value.")
        if form.get("pdf_mode") == "":
            raise InputError("Choose auto, report or paper for pdf_mode.")
        if official_data and not online:
            raise NotReadyError(
                "Taiwan official data checks are unavailable in offline or mock mode.",
                hint="Start an online server or omit official_data.",
            )
        own = await request_llm(config.settings, request.headers)
        try:
            job = await submit_audit(
                target,
                file,
                own,
                require_review=config.settings.require_review or require_review,
                official_data=server_official or official_data,
                pdf_mode=pdf_mode,
            )
        except BaseException:
            if own is not None:
                own.close()
            raise
        return JSONResponse({**job.summary(), "links": links(job)}, status_code=202)

    @app.get("/api/audits")
    def list_audits() -> dict[str, object]:
        return {"audits": [{**job.summary(), "links": links(job)} for job in jobs.recent()]}

    @app.get("/api/audits/{job_id}")
    def get_audit(job_id: str) -> dict[str, object]:
        job = job_or_404(job_id)
        return {**job.summary(), "links": links(job)}

    @app.delete("/api/audits/{job_id}")
    def cancel_audit(job_id: str) -> dict[str, object]:
        job = job_or_404(job_id)
        cancelled = jobs.cancel(job_id)
        return {"id": job.id, "cancelled": cancelled, "status": job.status.value}

    @app.get("/api/audits/{job_id}/events")
    async def audit_events(
        job_id: str,
        request: Request,
        last_event_id: Annotated[str | None, Header()] = None,
    ) -> Response:
        job = job_or_404(job_id)
        after = job.replay_cursor(_int_or(last_event_id, -1))
        if after is None:
            # HTTP 204 also tells EventSource not to retry a completed stream.
            return Response(status_code=204)

        async def stream(last: int) -> AsyncIterator[str]:
            idle = 0.0
            yield "retry: 3000\n\n"
            while True:
                for event in job.events_after(last):
                    last = event.seq
                    payload = json.dumps(event.data, ensure_ascii=False)
                    yield f"id: {event.seq}\nevent: {event.type}\ndata: {payload}\n\n"
                    if event.type in TERMINAL_EVENTS:
                        return
                if await request.is_disconnected():
                    return
                await asyncio.sleep(POLL_S)
                idle += POLL_S
                if idle >= KEEPALIVE_S:
                    idle = 0.0
                    yield ": keepalive\n\n"

        return StreamingResponse(
            stream(after),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.websocket("/api/audits/{job_id}/ws")
    async def audit_socket(websocket: WebSocket, job_id: str) -> None:
        job = jobs.get(job_id)
        await websocket.accept()
        if job is None:
            missing = NotFoundError(f"no audit with id {job_id}")
            await websocket.send_json({"seq": -1, "type": "error", "data": missing.to_dict()})
            await websocket.close(code=1008)
            return

        async def reader() -> None:
            while True:
                try:
                    message = await websocket.receive_json()
                except WebSocketDisconnect:
                    return
                except (ValueError, KeyError, TypeError):
                    continue
                if isinstance(message, dict) and message.get("action") == "cancel":
                    jobs.cancel(job.id, "cancelled by user")

        last = job.replay_cursor(_int_or(websocket.query_params.get("after"), -1))
        if last is None:
            await websocket.close(code=1000)
            return
        reader_task = asyncio.create_task(reader())
        try:
            while not reader_task.done():
                for event in job.events_after(last):
                    last = event.seq
                    await websocket.send_json(event.as_dict())
                    if event.type in TERMINAL_EVENTS:
                        await websocket.close(code=1000)
                        return
                await asyncio.sleep(POLL_S)
        except WebSocketDisconnect:
            return
        finally:
            reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader_task

    # ------------------------------------------------------- questions about a finding

    def answerable(audit_id: str) -> tuple[AuditOutcome, Conversations]:
        """The outcome of a finished audit of this session, by job id or report id."""
        job = jobs.get(audit_id) or jobs.find_report(audit_id)
        if job is None:
            raise NotReadyError(
                "the audited material behind this report is not on the server any more",
                hint="Reports from the audit history, and audits from before the server "
                f"restarted, keep no material to answer from. {RUN_AGAIN}",
            )
        if not job.finished:
            raise NotReadyError(
                f"audit {job.id} is still {job.status.value}",
                hint="Wait for the done event, then ask.",
            )
        if job.outcome is None:
            raise NotReadyError(f"audit {job.id} is {job.status.value}, not done", hint=RUN_AGAIN)
        return job.outcome, job.conversations

    def answering_llm(own: OwnKeyLLM | None) -> LLMClient:
        if own is not None:
            return own
        runtime = service_runner.runtime
        if runtime is None or runtime.llm is None:
            raise NoLLMError(
                "no LLM is available to answer questions",
                hint="Add your own key with the LLM key button, or start hulansiao serve with "
                "HULANSIAO_LLM set.",
            )
        return runtime.llm

    @app.post("/api/audits/{audit_id}/interrogate")
    async def interrogate(audit_id: str, request: Request) -> AnswerResponse:
        """Stream an LLM's answer to a question about one finding (job id or report id)."""
        finding_id, question, token, tools = await question_of(request)
        outcome, conversations = answerable(audit_id)
        own = await request_llm(config.settings, request.headers)
        try:
            llm = answering_llm(own)
            scope = (finding_id, llm.provider, llm.model, own is not None)
            history = conversations.history(scope, token) if token is not None else ()
            pieces = follow_up(outcome, finding_id, question, llm, history=history, tools=tools)
            release = answer_slots.take()
        except BaseException:
            if own is not None:
                own.close()
            raise

        def remember(text: str) -> str:
            asked = question.strip()
            if own is not None:
                asked, text = own.scrub(asked), own.scrub(text)
            return conversations.remember(scope, history, asked, text)

        answer = Answer(
            pieces,
            provider=llm.provider,
            model=llm.model,
            own=own,
            release=release,
            remember=remember if token is not None else None,
        )
        return AnswerResponse(answer, lambda: jobs.closed)

    @app.get("/api/audits/{job_id}/report.{fmt}")
    def audit_report(job_id: str, fmt: str) -> Response:
        if fmt not in REPORT_FORMATS:
            raise InputError(f"unknown report format {fmt!r}", hint="Use html, json or md.")
        return _render(finished_report(job_id), fmt)

    @app.get("/api/audits/{job_id}/view")
    def audit_view(job_id: str) -> JSONResponse:
        return JSONResponse(report_view(finished_report(job_id)))

    @app.get("/api/audits/{job_id}/card.png")
    def audit_card(job_id: str, layout: str = "landscape") -> Response:
        chosen = _layout(layout)
        card = render_card(finished_report(job_id), layout=chosen)
        return Response(card.png, media_type="image/png")

    # --------------------------------------------------------------- audit history

    def history_state() -> str:
        """on, off (--no-history or a custom runner) or unavailable (the store did not open)."""
        runtime = service_runner.runtime
        if runtime is None or not config.history:
            return "off"
        return "unavailable" if runtime.service.history is None else "on"

    def history() -> AuditStore:
        runtime = service_runner.runtime
        if runtime is not None and runtime.store_error is not None and config.history:
            raise runtime.store_error
        if runtime is None or runtime.store is None or runtime.service.history is None:
            raise NotFoundError(
                "this server keeps no audit history",
                hint="Start hulansiao serve without --no-history to keep finished reports.",
            )
        return runtime.store

    def saved_report(report_id: str) -> AuditReport:
        report = history().get_report(report_id)
        if report is None:
            raise NotFoundError(f"no saved report with id {report_id}")
        return report

    def history_links(report_id: str) -> dict[str, str]:
        base = f"/api/history/{report_id}"
        return {
            "self": base,
            "html": f"{base}/report.html",
            "json": f"{base}/report.json",
            "md": f"{base}/report.md",
            "png": f"{base}/card.png",
            "view": f"{base}/view",
            # Answered while the audit that made the report is kept by this server.
            "interrogate": f"/api/audits/{report_id}/interrogate",
        }

    @app.get("/api/history")
    def list_history(
        query: str | None = None, limit: str | None = None, offset: str | None = None
    ) -> dict[str, object]:
        summaries = history().list_reports(
            limit=_int_or(limit, 50), offset=_int_or(offset, 0), query=query or None
        )
        return {
            "reports": [
                {
                    **summary.model_dump(mode="json"),
                    "band_label": list(BAND_LABELS[summary.band]),
                    "links": history_links(summary.id),
                }
                for summary in summaries
            ]
        }

    @app.get("/api/history/{report_id}/report.{fmt}")
    def history_report(report_id: str, fmt: str) -> Response:
        if fmt not in REPORT_FORMATS:
            raise InputError(f"unknown report format {fmt!r}", hint="Use html, json or md.")
        return _render(saved_report(report_id), fmt)

    @app.get("/api/history/{report_id}/view")
    def history_view(report_id: str) -> JSONResponse:
        return JSONResponse(report_view(saved_report(report_id)))

    @app.get("/api/history/{report_id}/card.png")
    def history_card(report_id: str, layout: str = "landscape") -> Response:
        card = render_card(saved_report(report_id), layout=_layout(layout))
        return Response(card.png, media_type="image/png")

    @app.delete("/api/history/{report_id}")
    def delete_history(report_id: str) -> dict[str, object]:
        if not history().delete_report(report_id):
            raise NotFoundError(f"no saved report with id {report_id}")
        return {"id": report_id, "deleted": True}

    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/")
    def index() -> Response:
        return Response(index_html, media_type="text/html; charset=utf-8")

    @app.get("/{target_path:path}")
    def target_route(target_path: str) -> Response:
        """`/<target_url>`: open the UI, which audits the URL found in its own path."""
        if _URL_PATH.match(target_path):
            return Response(index_html, media_type="text/html; charset=utf-8")
        return _refuse(f"no route /{target_path}", 404, "not_found")

    return app
