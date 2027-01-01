"""JobManager: lifecycle events, cancellation, failures, limits, eviction and shutdown."""

from __future__ import annotations

import gc
import logging
import threading
import time
import weakref
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.core.errors import BusyError, InputError
from hulansiao.core.models import AuditReport
from hulansiao.core.ports import FixedClock, ProgressEvent
from hulansiao.core.router import Target, route
from hulansiao.service.audit import AuditOutcome, AuditService
from hulansiao.service.byok import own_key_llm
from hulansiao.service.config import load_settings
from hulansiao.web.jobs import (
    MAX_JOB_EVENTS,
    TERMINAL_EVENTS,
    Job,
    JobManager,
    JobProgress,
    JobStatus,
)
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.llm_server import LoopbackProvider

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
TEXT: Target = route("A fictional guru says one AI agent replaced forty engineers overnight.")


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> AuditReport:
    path = tmp_path_factory.mktemp("deck") / "deck.pptx"
    path.write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    return AuditService(clock=FixedClock(AT)).audit(str(path))


def wait_until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.01)


def terminal(job: Job) -> str:
    """Wait for the job's terminal event and return its type."""
    wait_until(lambda: bool(job.events) and job.events[-1].type in TERMINAL_EVENTS)
    return job.events[-1].type


def blocking(started: threading.Event | None = None) -> Callable[[Job], AuditReport]:
    """A runner that waits until its job is cancelled, like an engine checking its token."""

    def run(job: Job) -> AuditReport:
        if started is not None:
            started.set()
        job.cancel._event.wait(10)
        job.cancel.raise_if_cancelled()
        raise AssertionError("blocking runner was never cancelled")

    return run


def test_job_runs_and_records_events(report: AuditReport) -> None:
    finished: list[str] = []

    def run(job: Job) -> AuditReport:
        JobProgress(job).emit(ProgressEvent(stage="pptx", message="reading slides", fraction=0.5))
        return report

    manager = JobManager(run, on_done=lambda job: finished.append(job.id))
    job = manager.submit(TEXT, display="post")
    assert terminal(job) == "done"
    assert [e.type for e in job.events] == ["queued", "started", "progress", "done"]
    assert [e.seq for e in job.events] == [0, 1, 2, 3]
    assert job.events[2].data == {"stage": "pptx", "message": "reading slides", "fraction": 0.5}
    summary = job.summary()
    assert summary["status"] == "done"
    assert summary["score"] == report.score.value
    assert summary["findings"] == len(report.findings)
    assert summary["kind"] == TEXT.kind.value
    assert finished == [job.id]
    assert [e.seq for e in job.events_after(1)] == [2, 3]
    assert job.events_after(3) == []
    manager.shutdown()


def test_cancel_running_job_is_cooperative() -> None:
    started = threading.Event()
    manager = JobManager(blocking(started))
    job = manager.submit(TEXT, display="post")
    assert started.wait(5)
    assert manager.cancel(job.id)
    assert terminal(job) == "cancelled"
    assert job.status is JobStatus.CANCELLED
    assert "cancelled by user" in str(job.events[-1].data["reason"])
    assert not manager.cancel(job.id), "a finished job cannot be cancelled again"
    assert not manager.cancel("job_missing")
    manager.shutdown()


def test_cancel_queued_job_never_runs_and_removes_its_upload(tmp_path: Path) -> None:
    started = threading.Event()
    calls: list[str] = []
    gate = blocking(started)

    def run(job: Job) -> AuditReport:
        calls.append(job.id)
        return gate(job)

    manager = JobManager(run, max_workers=1)
    first = manager.submit(TEXT, display="first")
    assert started.wait(5)
    upload = tmp_path / "upload"
    upload.mkdir()
    (upload / "deck.pptx").write_bytes(b"PK")
    queued = manager.submit(TEXT, display="second", upload_dir=upload)
    assert queued.status is JobStatus.QUEUED
    assert manager.cancel(queued.id)
    assert queued.summary()["status"] == "cancelled"
    assert [e.type for e in queued.events] == ["queued", "cancelled"]
    assert not upload.exists()
    manager.cancel(first.id)
    assert terminal(first) == "cancelled"
    assert calls == [first.id]
    manager.shutdown()


def test_failures_become_error_events_without_internals() -> None:
    def refuse(job: Job) -> AuditReport:
        raise InputError("slides are missing", hint="Export the full deck.")

    def crash(job: Job) -> AuditReport:
        raise RuntimeError("/private/path/secret.txt exploded")

    for runner, code, message in (
        (refuse, "input_error", "slides are missing"),
        (crash, "internal_error", "unexpected RuntimeError while auditing"),
    ):
        manager = JobManager(runner)
        job = manager.submit(TEXT, display="post")
        assert terminal(job) == "error"
        data = job.events[-1].data
        assert data["code"] == code
        assert data["message"] == message
        assert "/private" not in str(data)
        assert job.status is JobStatus.FAILED
        assert job.summary()["error"] == data
        manager.shutdown()


def test_queue_limit_and_closed_manager_refuse_work() -> None:
    started = threading.Event()
    manager = JobManager(blocking(started), max_workers=1, max_queued=2)
    running = manager.submit(TEXT, display="one")
    queued = manager.submit(TEXT, display="two")
    with pytest.raises(BusyError, match="2 audits are already queued or running"):
        manager.submit(TEXT, display="three")
    assert started.wait(5)
    manager.close()
    assert manager.closed
    with pytest.raises(BusyError, match="shutting down"):
        manager.submit(TEXT, display="four")
    assert terminal(running) == "cancelled"
    assert terminal(queued) == "cancelled"
    assert "server shutting down" in str(running.events[-1].data["reason"])
    manager.shutdown()


def test_shutdown_cancels_running_jobs_and_removes_uploads(tmp_path: Path) -> None:
    started = threading.Event()
    manager = JobManager(blocking(started))
    upload = tmp_path / "upload"
    upload.mkdir()
    job = manager.submit(TEXT, display="post", upload_dir=upload)
    assert started.wait(5)
    tick = time.monotonic()
    manager.shutdown(timeout_s=5)
    assert time.monotonic() - tick < 5
    assert job.status is JobStatus.CANCELLED
    assert not upload.exists()


@pytest.mark.sockets
def test_shutdown_ends_a_job_waiting_for_its_own_llm(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    deck = tmp_path / "fictional-deck.pptx"
    deck.write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    service = AuditService(clock=FixedClock(AT))

    def run(job: Job) -> AuditOutcome:
        assert job.llm is not None
        own = service.with_llm(job.llm)
        return own.audit_outcome(job.target, progress=JobProgress(job), cancel=job.cancel)

    caplog.set_level(logging.WARNING)
    with LoopbackProvider() as provider:
        settings = load_settings(
            {
                "HULANSIAO_HOME": str(tmp_path / "home"),
                "HULANSIAO_OLLAMA_BASE_URL": provider.url,
                "HULANSIAO_OFFLINE": "1",
            }
        )
        llm = own_key_llm(settings, "ollama", model="fictional-thinker-1")
        manager = JobManager(run)
        job = manager.submit(route(str(deck)), display="deck", llm=llm)
        assert provider.requested.wait(60), "the job never reached its LLM stage"
        tick = time.monotonic()
        manager.shutdown(timeout_s=5)
        took = time.monotonic() - tick
        assert provider.hung_up.wait(5), "the provider's connection stayed open"
    assert took < 5, "shutdown waited its whole timeout for the job"
    assert job.status is JobStatus.CANCELLED
    assert job.events[-1].data == {"reason": "audit cancelled: server shutting down"}
    assert job.llm is None, "the job's own client was not released"
    assert [record.getMessage() for record in caplog.records] == []


def test_eviction_keeps_the_most_recent_jobs(report: AuditReport) -> None:
    manager = JobManager(lambda job: report, max_jobs=3)
    ids = []
    for index in range(5):
        job = manager.submit(TEXT, display=f"post {index}")
        terminal(job)
        ids.append(job.id)
    assert [job.id for job in manager.recent()] == ids[:1:-1]
    assert manager.get(ids[0]) is None
    manager.shutdown()


def test_settle_and_begin_happen_once() -> None:
    job = Job(id="job_x", target=TEXT, display="post", created_at=0.0)
    assert job.begin()
    assert not job.begin()
    assert job.settle(JobStatus.DONE)
    assert not job.settle(JobStatus.FAILED)
    assert job.status is JobStatus.DONE
    assert job.finished


def test_shutdown_does_not_delete_a_reused_upload_path(tmp_path: Path, report: AuditReport) -> None:
    directory = tmp_path / "upload"
    directory.mkdir()
    manager = JobManager(lambda job: report)
    try:
        job = manager.submit(TEXT, display="first", upload_dir=directory)
        assert terminal(job) == "done"
        wait_until(lambda: not directory.exists())
        assert job.upload_dir is None
        directory.mkdir()
        (directory / "different.txt").write_text("new owner")
    finally:
        manager.shutdown()
    assert (directory / "different.txt").read_text() == "new owner"


def test_cancelled_queue_entries_do_not_retain_evicted_jobs() -> None:
    started = threading.Event()
    manager = JobManager(blocking(started), max_workers=1, max_jobs=2)
    try:
        manager.submit(TEXT, display="active")
        assert started.wait(5)
        job = manager.submit(TEXT, display="queued")
        reference = weakref.ref(job)
        assert manager.cancel(job.id)
        manager.submit(TEXT, display="replace")
        del job
        gc.collect()
        assert reference() is None
    finally:
        manager.shutdown()


def test_replay_is_bounded_monotonic_and_does_not_skip_terminal_event() -> None:
    job = Job(id="job_x", target=TEXT, display="post", created_at=0)
    for _ in range(MAX_JOB_EVENTS + 2):
        job.emit("progress", {})
    assert len(job.events) == MAX_JOB_EVENTS
    assert job.events_after(-1)[0].seq == 2
    assert job.settle(JobStatus.DONE)
    cursor = job.replay_cursor(100_000)
    assert cursor == MAX_JOB_EVENTS + 1
    done = job.emit("done", {})
    assert job.events_after(cursor) == [done]
    assert job.replay_cursor(done.seq) is None
    assert len(job.events) == MAX_JOB_EVENTS
