"""The adversarial LLM stage against a provider that takes a request and never answers: a
cancel, the audit time limit and the pause before a retry all end the request in flight."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from hulansiao.core.errors import AuditCancelledError
from hulansiao.core.models import AuditReport, StageStatus
from hulansiao.core.ports import CancelToken
from hulansiao.engines import adversarial
from hulansiao.service import audit as audit_module
from hulansiao.service.adapters import ClosableLLM, build_llm
from hulansiao.service.audit import Adapters, AuditService
from hulansiao.service.config import load_settings
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.llm_server import LoopbackProvider, json_reply

pytestmark = pytest.mark.sockets

#: Generous bound for a cancel or a limit to take effect on a heavily loaded machine.
PROMPT_S = 5.0


class Background[T]:
    """Runs `work` on a daemon thread and keeps its result or its error."""

    def __init__(self, work: Callable[[], T]) -> None:
        self._work = work
        self._result: T | None = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            self._result = self._work()
        except BaseException as exc:  # noqa: BLE001 - kept for the test to inspect
            self._error = exc

    def outcome(self, timeout: float) -> tuple[T | None, BaseException | None]:
        self._thread.join(timeout)
        assert not self._thread.is_alive(), f"still running after {timeout:g} s"
        return self._result, self._error


@pytest.fixture
def deck(tmp_path: Path) -> str:
    path = tmp_path / "fictional-deck.pptx"
    path.write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    return str(path)


@pytest.fixture
def ollama(tmp_path: Path) -> Iterator[Callable[[LoopbackProvider], ClosableLLM]]:
    """The production client for an Ollama at the loopback provider's address."""
    clients: list[ClosableLLM] = []

    def build(provider: LoopbackProvider) -> ClosableLLM:
        settings = load_settings(
            {
                "HULANSIAO_HOME": str(tmp_path / "home"),
                "HULANSIAO_LLM": "ollama",
                "HULANSIAO_OLLAMA_BASE_URL": provider.url,
                "HULANSIAO_OLLAMA_MODEL": "fictional-thinker-1",
                "HULANSIAO_OFFLINE": "1",
            }
        )
        client = build_llm(settings)
        assert client is not None
        clients.append(client)
        return client

    yield build
    for client in clients:
        client.close()


def llm_stage(report: AuditReport) -> tuple[StageStatus, str]:
    (stage,) = [stage for stage in report.stages if stage.name == adversarial.STAGE]
    return stage.status, stage.detail


def test_a_cancel_ends_the_request_in_flight_and_closes_its_connection(
    deck: str, ollama: Callable[[LoopbackProvider], ClosableLLM]
) -> None:
    token = CancelToken()
    with LoopbackProvider() as provider:
        service = AuditService(adapters=Adapters(llm=ollama(provider)))
        run = Background(lambda: service.audit(deck, cancel=token))
        assert provider.requested.wait(60), "the LLM stage never asked the provider"
        token.cancel("cancelled by user")
        _, error = run.outcome(PROMPT_S)
        assert provider.hung_up.wait(PROMPT_S), "the provider's connection stayed open"
    assert isinstance(error, AuditCancelledError)
    assert error.message == "audit cancelled: cancelled by user"


def test_the_time_limit_ends_the_request_in_flight_and_keeps_the_report(
    deck: str,
    ollama: Callable[[LoopbackProvider], ClosableLLM],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A request may start with half a second left, so a short limit still reaches the LLM.
    monkeypatch.setattr(audit_module, "LLM_REQUEST_MIN_S", 0.5)
    limit = 4.0
    with LoopbackProvider() as provider:
        service = AuditService(adapters=Adapters(llm=ollama(provider)), timeout_s=limit)
        tick = time.monotonic()
        run = Background(lambda: service.audit(deck))
        report, error = run.outcome(limit + PROMPT_S)
        took = time.monotonic() - tick
        assert provider.hung_up.wait(PROMPT_S), "the provider's connection stayed open"
    assert error is None
    assert report is not None
    assert took < limit + PROMPT_S
    assert llm_stage(report) == (StageStatus.FAILED, "stopped at the 4 s time limit")
    assert [finding.detector for finding in report.findings] == ["pptx.pagination"]
    assert any("stopped at the audit time limit of 4 s" in notice for notice in report.notices)


def test_a_cancel_ends_the_pause_before_a_retry(
    deck: str,
    ollama: Callable[[LoopbackProvider], ClosableLLM],
    caplog: pytest.LogCaptureFixture,
) -> None:
    busy = json_reply(
        b'{"error": "the fictional provider is overloaded"}',
        status="503 Service Unavailable",
        headers=("Retry-After: 30",),
    )
    token = CancelToken()
    with LoopbackProvider(busy) as provider:
        service = AuditService(adapters=Adapters(llm=ollama(provider)))
        run = Background(lambda: service.audit(deck, cancel=token))
        deadline = time.monotonic() + 60
        while "retry 1 of 4 in 30.0 s" not in caplog.text:
            assert time.monotonic() < deadline, "the client never paused before a retry"
            time.sleep(0.02)
        token.cancel("cancelled by user")
        _, error = run.outcome(PROMPT_S)
    assert isinstance(error, AuditCancelledError)
    assert len(provider.heads) == 1, "a retry was sent after the cancel"
