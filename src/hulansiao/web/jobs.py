"""Background audit jobs for the web app: bounded worker pool, event log, cancellation.

Each job owns a bounded event log. Worker threads append progress events; SSE and
WebSocket handlers read the log by sequence number, so a client that reconnects resumes
where it left off. Finished jobs are kept (bounded) so their reports can still be fetched,
together with the material the engine prepared, which questions about findings are answered
from; both go when the job is dropped from the list.

A job may carry an LLM client built from the user's own key. The job closes and drops it as
soon as the audit ends, and scrubs the key from the job's error before anyone can read it.
"""

from __future__ import annotations

import secrets
import shutil
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import islice
from pathlib import Path
from typing import Final

from pydantic import JsonValue

from hulansiao.core.errors import AuditCancelledError, BusyError, HulansiaoError
from hulansiao.core.models import AuditReport
from hulansiao.core.ports import CancelToken, ProgressEvent
from hulansiao.core.router import Target
from hulansiao.report.labels import BAND_LABELS
from hulansiao.service.audit import AuditOutcome, PdfMode
from hulansiao.service.byok import OwnKeyLLM
from hulansiao.web.conversations import Conversations

#: Each job keeps its latest progress and final event with their original sequence IDs.
MAX_JOB_EVENTS: Final = 1_024
#: Event types sent to clients; "done", "error" and "cancelled" are terminal.
TERMINAL_EVENTS: Final = frozenset({"done", "error", "cancelled"})


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


FINISHED: Final = frozenset({JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED})


@dataclass(frozen=True)
class JobEvent:
    seq: int
    type: str
    data: dict[str, JsonValue]

    def as_dict(self) -> dict[str, JsonValue]:
        return {"seq": self.seq, "type": self.type, "data": self.data}


@dataclass
class Job:
    id: str
    target: Target
    display: str
    created_at: float
    upload_dir: Path | None = None
    require_review: bool = False
    official_data: bool = False
    pdf_mode: PdfMode = "auto"
    status: JobStatus = JobStatus.QUEUED
    outcome: AuditOutcome | None = field(default=None, repr=False)
    error: dict[str, str] | None = None
    cancel: CancelToken = field(default_factory=CancelToken)
    events: deque[JobEvent] = field(default_factory=lambda: deque(maxlen=MAX_JOB_EVENTS))
    #: The LLM client for the adversarial stage when the user brought their own key; None
    #: means the server's provider (if any). Closed and dropped when the audit ends.
    llm: OwnKeyLLM | None = field(default=None, repr=False)
    conversations: Conversations = field(default_factory=Conversations, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def emit(self, type_: str, data: dict[str, JsonValue]) -> JobEvent:
        with self._lock:
            seq = self.events[-1].seq + 1 if self.events else 0
            event = JobEvent(seq=seq, type=type_, data=data)
            self.events.append(event)
            return event

    def events_after(self, seq: int) -> list[JobEvent]:
        """Return retained events newer than the cursor, including the terminal event."""
        with self._lock:
            if not self.events or seq >= self.events[-1].seq:
                return []
            start = max(0, seq + 1 - self.events[0].seq)
            return list(islice(self.events, start, None))

    def replay_cursor(self, requested: int) -> int | None:
        """None means the reader has already seen the terminal event.

        An oversized cursor on a running job must not skip a future terminal event.
        Read the last event itself, since settling the job precedes emitting it.
        """
        with self._lock:
            if not self.events:
                return -1
            latest = self.events[-1]
            if requested >= latest.seq and latest.type in TERMINAL_EVENTS:
                return None
            return min(requested, latest.seq)

    @property
    def finished(self) -> bool:
        return self.status in FINISHED

    @property
    def report(self) -> AuditReport | None:
        return self.outcome.report if self.outcome is not None else None

    @property
    def kind(self) -> str:
        """The worker determines whether a PDF contains a deck or a paper."""
        if self.target.is_pdf:
            return self.report.target.kind.value if self.report is not None else "pdf"
        return self.target.kind.value

    def begin(self) -> bool:
        """QUEUED -> RUNNING; False when the job was settled (cancelled) before it started."""
        with self._lock:
            if self.status is not JobStatus.QUEUED:
                return False
            self.status = JobStatus.RUNNING
            return True

    def settle(self, status: JobStatus) -> bool:
        """Move to a final status once; False when the job had already finished."""
        with self._lock:
            if self.status in FINISHED:
                return False
            self.status = status
            return True

    def take_resources(self) -> tuple[Path | None, OwnKeyLLM | None]:
        """Exactly one of cancellation, completion and shutdown takes ownership."""
        with self._lock:
            directory, client = self.upload_dir, self.llm
            self.upload_dir, self.llm = None, None
            return directory, client

    def summary(self) -> dict[str, JsonValue]:
        data: dict[str, JsonValue] = {
            "id": self.id,
            "status": self.status.value,
            "display": self.display,
            "kind": self.kind,
            "created_at": self.created_at,
            "require_review": self.require_review,
            "official_data": self.official_data,
            "pdf_mode": self.pdf_mode,
        }
        if self.report is not None:
            data["report_id"] = self.report.id
            data["score"] = self.report.score.value
            data["band"] = self.report.score.band.value
            data["band_label"] = list(BAND_LABELS[self.report.score.band])
            data["findings"] = len(self.report.findings)
            data["title"] = self.report.title
        if self.error is not None:
            data["error"] = dict(self.error)
        return data


class JobProgress:
    """ProgressSink that turns engine progress into job events."""

    def __init__(self, job: Job) -> None:
        self.job = job

    def emit(self, event: ProgressEvent) -> None:
        self.job.emit(
            "progress",
            {"stage": event.stage, "message": event.message, "fraction": event.fraction},
        )


#: Runs one job's audit. A plain report is an outcome without material: its findings
#: cannot be asked about.
Runner = Callable[[Job], AuditOutcome | AuditReport]


class JobManager:
    """Runs audits on a small thread pool and keeps the most recent jobs in memory."""

    def __init__(
        self,
        runner: Runner,
        *,
        max_workers: int = 2,
        max_jobs: int = 200,
        max_queued: int = 32,
        on_done: Callable[[Job], None] | None = None,
    ) -> None:
        self._runner = runner
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="audit")
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._futures: dict[str, Future[None]] = {}
        self._lock = threading.Lock()
        self._max_jobs = max_jobs
        self._max_queued = max_queued
        self._on_done = on_done
        self._closed = False

    def submit(
        self,
        target: Target,
        *,
        display: str,
        upload_dir: Path | None = None,
        llm: OwnKeyLLM | None = None,
        require_review: bool = False,
        official_data: bool = False,
        pdf_mode: PdfMode = "auto",
    ) -> Job:
        """Queue an audit. The job takes over `upload_dir` and `llm` and releases both when
        the audit ends; when this raises, they are still the caller's to release."""
        with self._lock:
            if self._closed:
                raise BusyError("the server is shutting down", hint="Retry in a moment.")
            pending = sum(1 for job in self._jobs.values() if not job.finished)
            if pending >= self._max_queued:
                raise BusyError(
                    f"{pending} audits are already queued or running",
                    hint="Wait for one to finish, or cancel one, then retry.",
                )
            job = Job(
                id=f"job_{secrets.token_urlsafe(12)}",
                target=target,
                display=display,
                created_at=time.time(),
                upload_dir=upload_dir,
                llm=llm,
                require_review=require_review,
                official_data=official_data,
                pdf_mode=pdf_mode,
            )
            job.emit("queued", {"display": display, "kind": job.kind})
            # A cancelled work item can remain queued behind a slow worker even after
            # eviction. It must not retain the job, its pasted text or any user data.
            # The worker resolves the ID under this lock once submission succeeds.
            future = self._executor.submit(self._run, job.id)
            self._jobs[job.id] = job
            self._futures[job.id] = future
            self._evict_locked()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def recent(self) -> list[Job]:
        """Jobs newest first."""
        with self._lock:
            return list(reversed(self._jobs.values()))

    def find_report(self, report_id: str) -> Job | None:
        """The newest kept job that produced the report with this id."""
        with self._lock:
            for job in reversed(self._jobs.values()):
                if job.report is not None and job.report.id == report_id:
                    return job
        return None

    def cancel(self, job_id: str, reason: str = "cancelled by user") -> bool:
        job = self.get(job_id)
        if job is None or job.finished:
            return False
        job.cancel.cancel(reason)
        future = self._futures.get(job_id)
        if future is not None and future.cancel():
            self._finish(job, JobStatus.CANCELLED, "cancelled", {"reason": reason})
            self._cleanup(job)
        return True

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self, reason: str = "server shutting down") -> None:
        """Refuse new jobs and cancel queued and running ones without waiting.

        Called from the signal handler so that open event streams reach a terminal event
        and the HTTP server can drain its connections quickly.
        """
        with self._lock:
            self._closed = True
            jobs = list(self._jobs.values())
        for job in jobs:
            if not job.finished:
                self.cancel(job.id, reason)

    def shutdown(self, timeout_s: float = 10.0) -> None:
        """close(), then wait up to timeout_s for the jobs to end and release what the ended
        ones hold. A job still running after that keeps its upload directory and its own LLM
        client until its audit ends and releases them itself: closing the client under it
        would turn the cancel into a crash of its LLM stage."""
        self.close()
        with self._lock:
            jobs = list(self._jobs.values())
            futures = dict(self._futures)
        wait(list(futures.values()), timeout=timeout_s)
        self._executor.shutdown(wait=False, cancel_futures=True)
        for job in jobs:
            future = futures.get(job.id)
            if future is None or future.done():
                self._cleanup(job)

    # ------------------------------------------------------------------ internals

    def _run(self, job_id: str) -> None:
        job = self.get(job_id)
        if job is None:
            return
        try:
            if job.cancel.cancelled or not job.begin():
                reason = job.cancel.reason or "cancelled"
                self._finish(job, JobStatus.CANCELLED, "cancelled", {"reason": reason})
                return
            job.emit("started", {"display": job.display})
            try:
                result = self._runner(job)
            except AuditCancelledError as exc:
                self._finish(job, JobStatus.CANCELLED, "cancelled", {"reason": exc.message})
            except HulansiaoError as exc:
                job.error = self._scrubbed(job, exc.to_dict())
                self._finish(job, JobStatus.FAILED, "error", dict(job.error))
            except Exception as exc:  # noqa: BLE001 - a crashed audit must not kill the worker
                job.error = {
                    "code": "internal_error",
                    "message": f"unexpected {type(exc).__name__} while auditing",
                    "hint": "Run the same target with `hulansiao check` to see the full error.",
                }
                self._finish(job, JobStatus.FAILED, "error", dict(job.error))
            else:
                outcome = result if isinstance(result, AuditOutcome) else AuditOutcome(result)
                report = outcome.report
                job.outcome = outcome
                self._finish(
                    job,
                    JobStatus.DONE,
                    "done",
                    {
                        "report_id": report.id,
                        "kind": job.kind,
                        "score": report.score.value,
                        "band": report.score.band.value,
                        "findings": len(report.findings),
                        "title": report.title,
                    },
                )
        finally:
            self._cleanup(job)

    def _finish(self, job: Job, status: JobStatus, event: str, data: dict[str, JsonValue]) -> None:
        if not job.settle(status):
            return
        job.emit(event, data)
        if status is JobStatus.DONE and self._on_done is not None:
            self._on_done(job)

    @staticmethod
    def _scrubbed(job: Job, error: dict[str, str]) -> dict[str, str]:
        own = job.llm
        if own is None:
            return error
        return {name: own.scrub(text) for name, text in error.items()}

    def _cleanup(self, job: Job) -> None:
        directory, own = job.take_resources()
        try:
            if directory is not None:
                shutil.rmtree(directory, ignore_errors=True)
        finally:
            if own is not None:
                own.close()

    def _evict_locked(self) -> None:
        while len(self._jobs) > self._max_jobs:
            for job_id, job in self._jobs.items():
                if job.finished:
                    del self._jobs[job_id]
                    self._futures.pop(job_id, None)
                    break
            else:
                return
