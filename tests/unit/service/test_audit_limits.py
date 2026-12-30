"""Audit time limit: AuditTimeoutError when it passes, user cancellation kept, timer stopped."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from hulansiao.core.errors import AuditCancelledError, AuditTimeoutError
from hulansiao.core.models import EngineId
from hulansiao.core.ports import CancelToken
from hulansiao.core.router import route
from hulansiao.engines.base import EngineContext, EngineResult
from hulansiao.service import audit as audit_module
from hulansiao.service.audit import AuditService
from hulansiao.service.compose import open_runtime
from hulansiao.service.config import DEFAULT_AUDIT_TIMEOUT_S, Settings, load_settings
from hulansiao_testkit.decks import build_deck, numbered


class SlowEngine:
    """Steps until cancelled, like an engine waiting on many slow lookups."""

    engine_id = EngineId.PPTX

    def __init__(self) -> None:
        self.started = threading.Event()

    def analyze(self, target: object, ctx: EngineContext) -> EngineResult:
        self.started.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            ctx.step("lookups", "waiting for a slow source")
            time.sleep(0.01)
        raise AssertionError("the engine was never stopped")


@pytest.fixture
def deck(tmp_path: Path) -> str:
    path = tmp_path / "deck.pptx"
    path.write_bytes(build_deck(numbered(3)))
    return str(path)


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch) -> SlowEngine:
    engine = SlowEngine()
    monkeypatch.setattr(audit_module, "engine_for", lambda engine_id: engine)
    return engine


def test_time_limit_stops_the_audit(slow: SlowEngine, deck: str) -> None:
    started = time.monotonic()
    with pytest.raises(AuditTimeoutError) as caught:
        AuditService(timeout_s=0.2).audit(deck)
    assert 0.2 <= time.monotonic() - started < 5
    assert caught.value.message == "the audit was stopped after 0.2 s"
    assert caught.value.exit_code == 5
    assert caught.value.hint is not None
    assert "HULANSIAO_AUDIT_TIMEOUT" in caught.value.hint


def test_user_cancel_is_not_reported_as_a_timeout(slow: SlowEngine, deck: str) -> None:
    token = CancelToken()
    service = AuditService(timeout_s=0.5)
    errors: list[BaseException] = []

    def run() -> None:
        try:
            service.audit_target(route(deck), cancel=token)
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion below
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    assert slow.started.wait(5)
    token.cancel("cancelled by user")
    worker.join(5)
    time.sleep(0.6)  # past the time limit: the deadline must not rewrite the reason
    assert len(errors) == 1
    assert isinstance(errors[0], AuditCancelledError)
    assert not isinstance(errors[0], AuditTimeoutError)
    assert token.reason == "cancelled by user"


def test_a_finished_audit_stops_its_timer(deck: str) -> None:
    token = CancelToken()
    report = AuditService(timeout_s=0.3).audit(deck, cancel=token)
    assert report.engine is EngineId.PPTX
    time.sleep(0.5)
    assert not token.cancelled
    assert not [t for t in threading.enumerate() if t.name == "hulansiao-deadline"]


def _timeout_for(settings: Settings) -> float | None:
    with open_runtime(settings, history=False, cache=False) as runtime:
        return runtime.service.timeout_s


def test_the_runtime_takes_the_limit_from_settings(tmp_path: Path) -> None:
    home = {"HULANSIAO_HOME": str(tmp_path)}
    assert _timeout_for(load_settings(home)) == DEFAULT_AUDIT_TIMEOUT_S
    assert _timeout_for(load_settings({**home, "HULANSIAO_AUDIT_TIMEOUT": "45"})) == 45.0
    assert _timeout_for(load_settings({**home, "HULANSIAO_AUDIT_TIMEOUT": "none"})) is None
