"""POST /api/audits/{id}/interrogate streams an LLM's answer about one finding, and the relay
behind it stops, releases and scrubs as it should."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from hulansiao.core.errors import BusyError, LLMError, NotReadyError
from hulansiao.core.ports import FixedClock, LLMRequest, LLMResponse
from hulansiao.core.router import route
from hulansiao.llm.base import Secret
from hulansiao.mock_upstream.server import create_app as create_mock_upstream
from hulansiao.service import interrogation
from hulansiao.service.audit import AuditOutcome, AuditService
from hulansiao.service.byok import OwnKeyLLM, own_key_llm
from hulansiao.service.config import DEFAULT_MODELS, Settings, load_settings
from hulansiao.service.interrogation import MAX_QUESTION_CHARS, RUN_AGAIN
from hulansiao.web.answers import MAX_ANSWER_CHARS, MAX_PENDING_EVENTS, Answer, AnswerSlots
from hulansiao.web.app import MAX_QUESTION_BODY, WebConfig, create_app, request_llm
from hulansiao.web.conversations import (
    CONTEXT_TTL_S,
    MAX_ANSWER_CONTEXT,
    MAX_SNAPSHOTS,
    MAX_TURNS,
    Conversations,
)
from hulansiao.web.jobs import Job, Runner
from hulansiao_testkit.decks import claims_deck
from hulansiao_testkit.llm_server import LoopbackProvider
from hulansiao_testkit.upstream import asgi_handler

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
BASE = "http://127.0.0.1:8790"
CSRF = {"X-Hulansiao": "1"}
KEY = "byok-answer-key-fictional-2718"
MODEL = "fictional-model-9"
OWN = {"X-Hulansiao-LLM": "openai", "X-Hulansiao-LLM-Key": KEY, "X-Hulansiao-LLM-Model": MODEL}
MOCK = {"HULANSIAO_MOCK_UPSTREAM": "http://mock.test"}
QUESTION = "Which figures in this deck need a source?"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


@pytest.fixture(scope="module")
def deck() -> bytes:
    return claims_deck()


@pytest.fixture(scope="module")
def outcome(tmp_path_factory: pytest.TempPathFactory, deck: bytes) -> AuditOutcome:
    path = tmp_path_factory.mktemp("deck") / "lumen-deck.pptx"
    path.write_bytes(deck)
    return AuditService(clock=FixedClock(AT)).audit_outcome(route(str(path)))


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "data-home"


@pytest.fixture
def upstream() -> Iterator[respx.MockRouter]:
    """The Local Mock Upstream in process for requests to mock.test; nothing else goes out."""
    with respx.mock(assert_all_called=False) as router:
        router.route(host="mock.test").mock(side_effect=asgi_handler(create_mock_upstream()))
        yield router


def app_for(home: Path, runner: Runner | None = None, /, **env: str) -> FastAPI:
    settings = load_settings(env={"HULANSIAO_HOME": str(home), **env})
    return create_app(WebConfig(settings=settings), runner=runner)


def audited(web: TestClient, deck: bytes) -> dict[str, Any]:
    """Audit the deck without an LLM; the finished job with its report view."""
    files = {"file": ("lumen-deck.pptx", deck, PPTX)}
    job: dict[str, Any] = web.post("/api/audits", files=files, headers=CSRF).json()
    deadline = time.monotonic() + 60
    while (job := web.get(job["links"]["self"]).json())["status"] not in ("done", "failed"):
        assert time.monotonic() < deadline, "the audit never finished"
        time.sleep(0.05)
    assert job["status"] == "done"
    job["view"] = web.get(job["links"]["view"]).json()
    return job


def ask(
    web: TestClient, audit_id: str, body: object, headers: dict[str, str] | None = None
) -> tuple[int, str, str]:
    """POST a question; (status, content type, body)."""
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    sent = {**CSRF, "Content-Type": "application/json", **(headers or {})}
    path = f"/api/audits/{audit_id}/interrogate"
    with web.stream("POST", path, content=content, headers=sent) as response:
        text = "".join(response.iter_text())
        return response.status_code, response.headers.get("content-type", ""), text


def sse_events(body: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for block in body.split("\n\n"):
        lines = [line for line in block.splitlines() if line and not line.startswith(":")]
        fields = dict(line.split(": ", 1) for line in lines)
        if "event" in fields:
            events.append((fields["event"], json.loads(fields["data"])))
    return events


def error_of(body: str) -> dict[str, str]:
    error: dict[str, str] = json.loads(body)["error"]
    return error


def test_an_answer_streams_tokens_then_done(
    deck: bytes, home: Path, upstream: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with TestClient(app_for(home, **MOCK), base_url=BASE) as web:
        job = audited(web, deck)
        finding = job["view"]["findings"][0]["id"]
        question = {"finding_id": finding, "question": QUESTION}
        status, kind, body = ask(web, job["id"], question, OWN)
        by_report = ask(web, job["report_id"], question, OWN)
    assert job["links"]["interrogate"] == f"/api/audits/{job['id']}/interrogate"
    assert status == 200, body
    assert kind.startswith("text/event-stream")
    events = sse_events(body)
    assert {name for name, _ in events[:-1]} == {"token"}
    text = "".join(data["text"] for _, data in events[:-1])
    assert text.startswith("These statements need a source")
    assert '"Monthly orders grew 400% in 2026"' in text
    assert events[-1] == ("done", {"provider": "openai", "model": MODEL, "chars": len(text)})
    assert by_report[0] == 200
    assert sse_events(by_report[2]) == events
    asked = json.loads(upstream.calls.last.request.content)
    assert (asked["model"], asked["stream"]) == (MODEL, True)
    assert QUESTION in json.dumps(asked)
    for seen in (body, caplog.text):
        assert KEY not in seen


def test_the_server_llm_answers_when_no_key_is_brought(
    deck: bytes, home: Path, upstream: respx.MockRouter
) -> None:
    with TestClient(app_for(home, HULANSIAO_LLM="anthropic", **MOCK), base_url=BASE) as web:
        job = audited(web, deck)
        finding = job["view"]["findings"][0]["id"]
        status, _, body = ask(web, job["id"], {"finding_id": finding, "question": QUESTION})
    assert status == 200, body
    done = sse_events(body)[-1]
    assert done[0] == "done"
    assert (done[1]["provider"], done[1]["model"]) == ("anthropic", DEFAULT_MODELS["anthropic"])
    assert upstream.calls.last.request.url.path == "/anthropic/v1/messages"


def test_a_provider_failure_becomes_an_error_event(
    deck: bytes, home: Path, upstream: respx.MockRouter
) -> None:
    refusing = {**OWN, "X-Hulansiao-LLM-Model": "mock-refusal"}
    with TestClient(app_for(home, **MOCK), base_url=BASE) as web:
        job = audited(web, deck)
        finding = job["view"]["findings"][0]["id"]
        status, _, body = ask(
            web, job["id"], {"finding_id": finding, "question": QUESTION}, refusing
        )
    assert status == 200
    ((name, data),) = [event for event in sse_events(body) if event[0] != "token"]
    assert name == "error"
    assert data["code"] == "llm_refused"
    assert set(data) == {"code", "message", "hint"}
    assert KEY not in body


def test_running_and_cancelled_audits_cannot_be_asked_about(home: Path) -> None:
    started = threading.Event()

    def blocking(job: Job) -> AuditOutcome:
        started.set()
        job.cancel._event.wait(10)
        job.cancel.raise_if_cancelled()
        raise AssertionError("the blocking runner was never cancelled")

    question = {"finding_id": "pptx.pagination:000000000000", "question": QUESTION}
    with respx.mock(), TestClient(app_for(home, blocking), base_url=BASE) as web:
        job = web.post("/api/audits", data={"target": "A fictional post."}, headers=CSRF).json()
        assert started.wait(5)
        running = ask(web, job["id"], question, OWN)
        web.delete(job["links"]["self"], headers=CSRF)
        deadline = time.monotonic() + 10
        while web.get(job["links"]["self"]).json()["status"] != "cancelled":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        cancelled = ask(web, job["id"], question, OWN)
    assert running[0] == 409
    assert error_of(running[2])["hint"] == "Wait for the done event, then ask."
    assert cancelled[0] == 409
    assert error_of(cancelled[2])["hint"] == RUN_AGAIN


def test_reports_without_material_point_to_a_new_audit(
    deck: bytes, home: Path, outcome: AuditOutcome
) -> None:
    question = {"finding_id": outcome.report.findings[0].id, "question": QUESTION}
    with respx.mock(), TestClient(app_for(home), base_url=BASE) as web:
        report_id = audited(web, deck)["report_id"]
    with respx.mock(), TestClient(app_for(home), base_url=BASE) as web:
        (saved,) = web.get("/api/history").json()["reports"]
        after_restart = ask(web, saved["id"], question, OWN)
    assert saved["id"] == report_id
    assert after_restart[0] == 409
    error = error_of(after_restart[2])
    assert error["code"] == "not_ready"
    assert error["hint"].endswith(RUN_AGAIN)
    bare: Callable[[Job], Any] = lambda job: outcome.report  # noqa: E731 - a plain report
    with respx.mock(), TestClient(app_for(home, bare), base_url=BASE) as web:
        job = web.post("/api/audits", data={"target": "A fictional post."}, headers=CSRF).json()
        while web.get(job["links"]["self"]).json()["status"] != "done":
            time.sleep(0.02)
        without = ask(web, job["id"], question, OWN)
    assert without[0] == 409
    assert "keeps no material" in error_of(without[2])["message"]


def finished_job(web: TestClient) -> str:
    job = web.post("/api/audits", data={"target": "A fictional post."}, headers=CSRF).json()
    deadline = time.monotonic() + 10
    while web.get(job["links"]["self"]).json()["status"] != "done":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    job_id: str = job["id"]
    return job_id


def test_without_any_llm_the_answer_is_a_conflict_with_a_hint(
    home: Path, outcome: AuditOutcome
) -> None:
    question = {"finding_id": outcome.report.findings[0].id, "question": QUESTION}
    with respx.mock(), TestClient(app_for(home, lambda job: outcome), base_url=BASE) as web:
        status, _, body = ask(web, finished_job(web), question)
    assert status == 409
    error = error_of(body)
    assert error["code"] == "no_llm"
    assert "LLM key button" in error["hint"]
    assert "HULANSIAO_LLM" in error["hint"]


@pytest.mark.parametrize(
    ("body", "status", "message"),
    [
        ({"finding_id": "pptx.unknown:0123456789ab", "question": QUESTION}, 404, "no finding"),
        ({"question": QUESTION}, 400, "finding_id and question strings"),
        ({"finding_id": 7, "question": QUESTION}, 400, "finding_id and question strings"),
        ([1, 2], 400, "finding_id and question strings"),
        (b"not json at all", 400, "finding_id and question strings"),
        (b"x" * (MAX_QUESTION_BODY + 1), 413, "a question is limited to 64 KB"),
    ],
)
def test_malformed_questions_and_unknown_findings_are_refused(
    home: Path, outcome: AuditOutcome, body: object, status: int, message: str
) -> None:
    with respx.mock(), TestClient(app_for(home, lambda job: outcome), base_url=BASE) as web:
        answered = ask(web, finished_job(web), body, OWN)
    assert answered[0] == status
    assert message in error_of(answered[2])["message"]
    assert "pptx.unknown" not in answered[2]


@pytest.mark.parametrize(
    ("question", "message"),
    [
        ("   ", "Ask a question about the finding."),
        ("x" * (MAX_QUESTION_CHARS + 1), f"the limit is {MAX_QUESTION_CHARS}"),
    ],
)
def test_empty_and_over_long_questions_are_refused(
    home: Path, outcome: AuditOutcome, question: str, message: str
) -> None:
    body = {"finding_id": outcome.report.findings[0].id, "question": question}
    with respx.mock(), TestClient(app_for(home, lambda job: outcome), base_url=BASE) as web:
        status, _, text = ask(web, finished_job(web), body, OWN)
    assert status == 400
    assert message in error_of(text)["message"]


def test_bad_own_key_settings_are_refused_without_echo(home: Path, outcome: AuditOutcome) -> None:
    body = {"finding_id": outcome.report.findings[0].id, "question": QUESTION}
    headers = {**OWN, "X-Hulansiao-LLM-Model": "bad model name"}
    with respx.mock(), TestClient(app_for(home, lambda job: outcome), base_url=BASE) as web:
        status, _, text = ask(web, finished_job(web), body, headers)
    assert status == 400
    assert error_of(text)["message"] == "the model name is not usable"
    assert "bad model name" not in text
    assert KEY not in text


# ------------------------------------------------------------------------------ the relay


@dataclass
class FakeClient:
    """Stands in for a provider adapter inside OwnKeyLLM; only close() is used here."""

    provider: str = "openai"
    model: str = "fake-1"
    closed: int = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        raise AssertionError(f"not asked ({request.max_tokens})")

    def stream(self, request: LLMRequest) -> Iterator[str]:
        raise AssertionError(f"not asked ({request.max_tokens})")

    def close(self) -> None:
        self.closed += 1


@dataclass
class Releases:
    count: int = 0

    def __call__(self) -> None:
        self.count += 1


def relay(pieces: Iterator[str], client: FakeClient, releases: Releases) -> Answer:
    own = OwnKeyLLM(client, Secret(KEY))
    return Answer(pieces, provider="openai", model="fake-1", own=own, release=releases)


def collect(answer: Answer, closing: Callable[[], bool] = lambda: False) -> list[str]:
    async def run() -> list[str]:
        return [chunk async for chunk in answer.events(closing)]

    return asyncio.run(run())


def test_stop_before_the_stream_starts_asks_nothing_and_releases_once() -> None:
    asked: list[str] = []

    def pieces() -> Iterator[str]:
        asked.append("sent")
        yield "never"

    client, releases = FakeClient(), Releases()
    answer = relay(pieces(), client, releases)
    answer.stop()
    answer.stop()
    assert collect(answer) == []
    assert (asked, client.closed, releases.count) == ([], 1, 1)


def test_stop_mid_answer_frees_the_slot_once_the_pump_closed_the_stream() -> None:
    gate = threading.Event()
    closed_stream = threading.Event()

    def pieces() -> Iterator[str]:
        try:
            yield "first piece"
            gate.wait(5)
            yield "second piece"
        finally:
            closed_stream.set()

    client = FakeClient()
    #: What was closed when the slot was freed: (the provider's stream, the client).
    freed: list[tuple[bool, int]] = []
    answer = Answer(
        pieces(),
        provider="openai",
        model="fake-1",
        own=OwnKeyLLM(client, Secret(KEY)),
        release=lambda: freed.append((closed_stream.is_set(), client.closed)),
    )

    async def run() -> str:
        events = answer.events(lambda: False)
        first = await events.__anext__()
        answer.stop()
        assert freed == [], "the slot stays taken while the pump still reads the stream"
        gate.set()
        deadline = time.monotonic() + 5
        while not freed:
            assert time.monotonic() < deadline, "the pump never freed the slot"
            await asyncio.sleep(0.01)
        await events.aclose()
        return first

    assert asyncio.run(run()) == 'event: token\ndata: {"text": "first piece"}\n\n'
    assert freed == [(True, 1)]


@pytest.mark.sockets
def test_stop_closes_the_providers_connection_before_the_slot_is_free(
    tmp_path: Path, outcome: AuditOutcome
) -> None:
    #: Who freed the slot, and whether the provider had seen its connection closed by then.
    freed: list[tuple[str, bool]] = []
    with LoopbackProvider() as provider:
        settings = load_settings(
            {
                "HULANSIAO_HOME": str(tmp_path / "home"),
                "HULANSIAO_OLLAMA_BASE_URL": provider.url,
                "HULANSIAO_OFFLINE": "1",
            }
        )
        own = own_key_llm(settings, "ollama", model="fictional-thinker-1")
        finding = outcome.report.findings[0].id
        answer = Answer(
            interrogation.ask(outcome, finding, QUESTION, own),
            provider=own.provider,
            model=own.model,
            own=own,
            release=lambda: freed.append(
                (threading.current_thread().name, provider.hung_up.wait(5))
            ),
        )

        async def stop_once_asked() -> None:
            events = answer.events(lambda: False)
            reader = asyncio.ensure_future(anext(events))
            asked = await asyncio.to_thread(provider.requested.wait, 60)
            reader.cancel()  # the reader pressed Stop: the response ends, then stops the answer
            with contextlib.suppress(asyncio.CancelledError):
                await reader
            await events.aclose()
            answer.stop()
            assert asked, "the provider was never asked"

        asyncio.run(stop_once_asked())
        deadline = time.monotonic() + 10
        while not freed:
            assert time.monotonic() < deadline, "the slot was never freed"
            time.sleep(0.01)
    assert freed == [("hulansiao-answer", True)]


def test_errors_are_scrubbed_of_the_users_key(caplog: pytest.LogCaptureFixture) -> None:
    def refused() -> Iterator[str]:
        yield "partial "
        raise LLMError(f"the provider rejected {KEY}", hint=f"check {KEY}")

    def broken() -> Iterator[str]:
        yield from ()
        raise RuntimeError(f"unexpected echo of {KEY}")

    client = FakeClient()
    first = collect(relay(refused(), client, Releases()))
    second = collect(relay(broken(), client, Releases()))
    assert sse_events("".join(first))[-1] == (
        "error",
        {
            "code": "llm_error",
            "message": "the provider rejected [redacted]",
            "hint": "check [redacted]",
        },
    )
    assert sse_events("".join(second))[-1][1]["code"] == "internal_error"
    assert client.closed == 2
    assert "RuntimeError" in caplog.text
    assert KEY not in caplog.text


def test_the_slot_is_free_once_the_reader_sees_the_answer_end() -> None:
    client, releases = FakeClient(), Releases()
    events = sse_events("".join(collect(relay(iter(["piece"]), client, releases))))
    assert [name for name, _ in events] == ["token", "done"]
    assert (client.closed, releases.count) == (1, 1)


def test_a_closing_server_ends_the_answer() -> None:
    client, releases = FakeClient(), Releases()
    events = sse_events("".join(collect(relay(iter(["piece"]), client, releases), lambda: True)))
    assert events == [
        (
            "error",
            {
                "code": "busy",
                "message": "the server is shutting down",
                "hint": "Ask again once hulansiao serve is running.",
            },
        )
    ]


def test_answer_slots_are_bounded() -> None:
    slots = AnswerSlots(1)
    release = slots.take()
    with pytest.raises(BusyError) as caught:
        slots.take()
    assert caught.value.http_status == 503
    release()
    slots.take()()


def test_sse_tool_and_followup_use_only_history_from_this_finding(
    deck: bytes, home: Path, upstream: respx.MockRouter
) -> None:
    with TestClient(app_for(home, **MOCK), base_url=BASE) as web:
        job = audited(web, deck)
        finding = job["view"]["findings"][0]["id"]
        current = {"finding_id": finding, "question": QUESTION, "conversation_id": "new"}
        status, _, body = ask(web, job["id"], {**current, "tools": True}, OWN)
        assert status == 200
        events = sse_events(body)
        assert events[0][0] == "evidence"
        assert events[0][1]["tool"] == "read_anchors"
        assert events[0][1]["passages"]
        assert events[-1][0] == "done"
        assert len(upstream.calls) == 2
        conversation = events[-1][1]["conversation_id"]
        follow = {
            "finding_id": finding,
            "question": "And which month?",
            "conversation_id": conversation,
        }
        status, _, second = ask(web, job["report_id"], follow, OWN)
        assert status == 200
        assert sse_events(second)[-1][1]["conversation_id"] != conversation
        wire = upstream.calls.last.request.content.decode()
        assert QUESTION in wire
        assert "These statements need a source" in wire
        assert "And which month?" in wire
        assert KEY not in wire
        assert conversation not in wire
        assert conversation not in web.get(job["links"]["self"]).text
        assert QUESTION not in web.get(job["links"]["view"]).text
        assert ask(web, job["id"], {**follow, "finding_id": "other"}, OWN)[0] == 409
        switched = {**OWN, "X-Hulansiao-LLM-Model": "other-model"}
        assert ask(web, job["id"], follow, switched)[0] == 409
        other = audited(web, deck)
        assert ask(web, other["id"], follow, OWN)[0] == 409
        assert len(upstream.calls) == 3


@pytest.mark.parametrize(
    "extra",
    [
        {"history": [{"answer": "private text"}]},
        {"tools": 1},
        {"tools": {"tool": "open"}},
        {"conversation_id": "unknown"},
    ],
)
def test_client_cannot_supply_history_or_tool_arguments(
    outcome: AuditOutcome,
    home: Path,
    extra: dict[str, object],
) -> None:
    with respx.mock(), TestClient(app_for(home, lambda job: outcome), base_url=BASE) as web:
        query = {"finding_id": outcome.report.findings[0].id, "question": QUESTION, **extra}
        status, _, body = ask(web, finished_job(web), query, OWN)
        assert status == 400
        assert "private text" not in body


def test_conversation_windows_expire_and_stay_bounded() -> None:
    now = 0
    memory = Conversations(clock=lambda: now)
    scope = ("finding", "fake", "model", False)
    first = memory.remember(scope, (), "first", "answer")
    token = first
    for n in range(MAX_SNAPSHOTS):
        token = memory.remember(scope, memory.history(scope, token), str(n), "x" * 5000)
    with pytest.raises(NotReadyError):
        memory.history(scope, first)
    history = memory.history(scope, token)
    assert len(history) == MAX_TURNS
    assert len(history[0][1]) <= MAX_ANSWER_CONTEXT
    now += CONTEXT_TTL_S
    with pytest.raises(NotReadyError):
        memory.history(scope, token)


def test_slow_reader_backs_up_the_pump_and_stop_discards_partial_answers() -> None:
    closed = threading.Event()
    remembered: list[str] = []
    buffered: list[int] = []

    def pieces() -> Iterator[str]:
        for n in range(10_000):
            buffered.append(n)
            yield "delayed"

    def remember(text: str) -> str:
        remembered.append(text)
        return "stored"

    answer = Answer(
        pieces(),
        provider="fake",
        model="fake-1",
        own=None,
        release=closed.set,
        remember=remember,
    )

    async def consume_one() -> None:
        events = answer.events(lambda: False)
        await anext(events)
        await asyncio.sleep(0.05)
        answer.stop()
        await events.aclose()

    asyncio.run(consume_one())
    assert closed.wait(2)
    assert len(buffered) <= MAX_PENDING_EVENTS + 2
    assert not remembered


def test_cancelled_client_creation_closes_the_late_client(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    finish = threading.Event()
    underlying = FakeClient()

    def delayed(settings: Settings, headers: Headers) -> OwnKeyLLM:
        del settings, headers
        started.set()
        assert finish.wait(5)
        return OwnKeyLLM(underlying, Secret(KEY))

    monkeypatch.setattr("hulansiao.web.app.own_llm", delayed)
    settings = load_settings(env={"HULANSIAO_HOME": str(home)})

    async def cancel_request() -> None:
        task = asyncio.create_task(request_llm(settings, Headers(OWN)))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            finish.set()

    # asyncio.run waits for worker completion, including a worker whose await was cancelled.
    asyncio.run(cancel_request())
    assert underlying.closed == 1


def test_failed_close_preserves_terminal_event_and_releases_slot(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class BadStream(Iterator[str]):
        def __next__(self) -> str:
            raise StopIteration

        def close(self) -> None:
            raise RuntimeError(f"stream cleanup failed {KEY}")

    class BadClient(FakeClient):
        def close(self) -> None:
            super().close()
            raise RuntimeError(f"provider cleanup failed {KEY}")

    client, releases = BadClient(), Releases()
    answer = relay(BadStream(), client, releases)
    events = sse_events("".join(collect(answer)))
    answer.stop()
    assert events[-1][0] == "done"
    assert (client.closed, releases.count) == (1, 1)
    assert KEY not in caplog.text


def test_unbounded_upstream_is_stopped_without_retaining_a_partial_answer() -> None:
    remembered: list[str] = []
    releases = Releases()

    def remember(text: str) -> str:
        remembered.append(text)
        return "unexpected"

    answer = Answer(
        iter(["short", "x" * MAX_ANSWER_CHARS]),
        provider="fake",
        model="test",
        own=None,
        release=releases,
        remember=remember,
    )
    events = sse_events("".join(collect(answer)))
    assert [name for name, _ in events] == ["token", "error"]
    assert events[-1][1]["code"] == "limit_exceeded"
    assert releases.count == 1
    assert not remembered
