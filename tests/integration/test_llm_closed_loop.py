"""Closed loop: each BYOK adapter, through the audit service, against the Local Mock Upstream.

The adapters speak their real wire formats to the mock (in process over ASGI, and once over
TCP), the mock answers with verbatim quotes of the tagged documents, and the adversarial stage
turns those into probabilistic findings next to the deterministic ones.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
import uvicorn
from starlette.applications import Starlette

from hulansiao.core.errors import AuditCancelledError, LLMError
from hulansiao.core.limits import Limits
from hulansiao.core.models import (
    AuditReport,
    Basis,
    EngineId,
    FindingTag,
    SlideAnchor,
    StageRecord,
    StageStatus,
)
from hulansiao.core.ports import (
    CancelToken,
    FixedClock,
    LLMClient,
    LLMRequest,
    LLMResponse,
    ProgressEvent,
)
from hulansiao.core.router import Target
from hulansiao.engines.adversarial import CHALLENGE_STAGE, MAX_CONFIDENCE, STAGE
from hulansiao.engines.base import EngineContext, EngineResult
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.mock_upstream.server import bind, bound_url, create_app
from hulansiao.service import audit as audit_module
from hulansiao.service.adapters import build_llm
from hulansiao.service.audit import LLM_REQUEST_MIN_S, Adapters, AuditService
from hulansiao.service.byok import own_key_llm
from hulansiao.service.compose import open_runtime
from hulansiao.service.config import DEFAULT_MODELS, load_settings
from hulansiao_testkit.decks import SlideSpec, build_deck

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
PROVIDERS = ("anthropic", "openai", "openrouter", "gemini", "ollama")
TRACTION = "Revenue grew 300% in 2026"
LEADER = "We are the leading shelf-robot vendor in Europe"
WINDOW = "Growth compares April 2026 with March 2026, the first two pilot months."
TEAM = "Founded in 2024 by two robotics engineers"
# The printed page numbers jump from 2 to 6, so the deterministic engine has a finding too.
SLIDES = (
    SlideSpec(
        "Brightwater Robotics",
        body="Shelf-stocking robots for neighbourhood grocers",
        printed="1",
    ),
    SlideSpec("Traction", body=f"{TRACTION}\n{LEADER}", notes=WINDOW, printed="2"),
    SlideSpec("Team", body=TEAM, printed="6"),
)
SOURCES = (TRACTION, LEADER, WINDOW, TEAM)


class AsgiBridge(httpx.BaseTransport):
    """Serves a sync httpx client from an ASGI app in process (ASGITransport is async only)."""

    def __init__(self, app: Starlette) -> None:
        self._transport = httpx.ASGITransport(app=app)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def send() -> httpx.Response:
            response = await self._transport.handle_async_request(request)
            content = await response.aread()
            return httpx.Response(response.status_code, headers=response.headers, content=content)

        return asyncio.run(send())


@dataclass
class Canceller:
    """Cancels the audit as soon as the LLM stage reports progress."""

    token: CancelToken
    at: str
    seen: list[str] = field(default_factory=list)

    def emit(self, event: ProgressEvent) -> None:
        self.seen.append(event.stage)
        if event.stage == self.at:
            self.token.cancel("the reader closed the page")


@dataclass
class Broken:
    """An LLM client with a bug: it fails with an unexpected exception."""

    provider: str = "broken"
    model: str = "broken-1"

    def complete(self, request: LLMRequest) -> LLMResponse:
        raise RuntimeError(f"unexpected failure ({len(request.messages)} messages)")

    def stream(self, request: LLMRequest) -> Iterator[str]:
        raise RuntimeError(f"unexpected failure ({len(request.messages)} messages)")


@dataclass
class WithoutMaterial:
    """The pptx engine as an engine that prepares nothing for the LLM stage would behave."""

    engine_id: EngineId = EngineId.PPTX

    def analyze(self, target: Target, ctx: EngineContext) -> EngineResult:
        return replace(PptxEngine().analyze(target, ctx), material=None)


@pytest.fixture
def deck(tmp_path: Path) -> Path:
    path = tmp_path / "brightwater.pptx"
    path.write_bytes(build_deck(SLIDES, title="Brightwater Robotics seed deck"))
    return path


def mock_llm(
    provider: str,
    home: Path,
    transport: httpx.BaseTransport,
    *,
    model: str | None = None,
    mock_url: str = "http://mock.test",
) -> LLMClient:
    """The real adapter for `provider`, configured the way a user would, aimed at the mock."""
    env: Mapping[str, str] = {
        "HULANSIAO_HOME": str(home),
        "HULANSIAO_MOCK_UPSTREAM": mock_url,
        "HULANSIAO_LLM": provider,
        **({f"HULANSIAO_{provider.upper()}_MODEL": model} if model else {}),
    }
    llm = build_llm(load_settings(env=env), transport=transport)
    assert llm is not None
    return llm


def audit(deck: Path, llm: LLMClient | None, *, timeout_s: float | None = None) -> AuditReport:
    service = AuditService(clock=FixedClock(AT), timeout_s=timeout_s, adapters=Adapters(llm=llm))
    return service.audit(str(deck))


def stage(report: AuditReport) -> StageRecord:
    (record,) = [record for record in report.stages if record.name == STAGE]
    return record


def deterministic_ids(report: AuditReport) -> set[str]:
    return {f.id for f in report.findings if FindingTag.LLM_FINDING not in f.tags}


@pytest.mark.parametrize("provider", PROVIDERS)
def test_every_provider_adds_validated_probabilistic_findings(
    provider: str, deck: Path, tmp_path: Path
) -> None:
    llm = mock_llm(provider, tmp_path, AsgiBridge(create_app()))
    report = audit(deck, llm)
    baseline = audit(deck, None)

    record = stage(report)
    assert record.status is StageStatus.RAN
    assert not record.keyed_review
    (challenge,) = [r for r in report.stages if r.name == CHALLENGE_STAGE]
    assert challenge.status is StageStatus.RAN
    assert not challenge.keyed_review
    assert report.review_status.value == "PRELIMINARY"
    assert record.detail.startswith(f"{provider} {DEFAULT_MODELS[provider]} as vc_due_diligence:")
    found = [f for f in report.findings if FindingTag.LLM_FINDING in f.tags]
    assert found
    for finding in found:
        assert finding.basis is Basis.PROBABILISTIC
        assert finding.confidence <= MAX_CONFIDENCE
        assert not finding.confirmed
        assert finding.trace["dual_review"] is True
        assert finding.trace["provider"] == provider
        assert finding.trace["persona"] == "vc_due_diligence"
        quote = getattr(finding.evidence[0], "quote", "")
        assert quote
        assert any(quote in source for source in SOURCES)
        assert finding.explanation.endswith("a human reviewer should confirm it.")
    assert deterministic_ids(report) == deterministic_ids(baseline) != set()
    parts = {
        anchor.slide_index: anchor.part
        for finding in baseline.findings
        for anchor in finding.evidence
        if isinstance(anchor, SlideAnchor)
    }
    (traction,) = [f for f in found if f.claim.text == TRACTION]
    assert traction.evidence == (SlideAnchor(slide_index=2, part=parts[2], quote=TRACTION),)
    floored = {finding_id for floor in report.score.floors for finding_id in floor.triggered_by}
    assert not floored & {f.id for f in found}
    summary = [n for n in report.notices if n.startswith(f"LLM review ({provider} ")]
    assert len(summary) == 1
    assert "LLM findings need human review." in summary[0]


def test_without_a_provider_the_stage_is_skipped_with_a_notice(deck: Path) -> None:
    report = audit(deck, None)
    record = stage(report)
    assert (record.status, record.detail) == (StageStatus.SKIPPED, "no LLM provider configured")
    assert (
        "No adversarial LLM review: no provider is configured (set HULANSIAO_LLM to add one)."
        in report.notices
    )
    assert all(FindingTag.LLM_FINDING not in f.tags for f in report.findings)


def test_an_engine_without_llm_material_skips_the_stage_and_says_so(
    deck: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hulansiao.service.audit.engine_for", lambda engine_id: WithoutMaterial())
    report = audit(deck, mock_llm("anthropic", tmp_path, AsgiBridge(create_app())))
    record = stage(report)
    assert (record.status, record.detail) == (
        StageStatus.SKIPPED,
        "the pptx_forensics engine prepares no material for an LLM review",
    )
    assert (
        "No adversarial LLM review: the pptx_forensics engine does not prepare text for one."
        in report.notices
    )
    assert deterministic_ids(report) == deterministic_ids(audit(deck, None))


def test_material_without_text_skips_the_stage(tmp_path: Path) -> None:
    blank = tmp_path / "blank.pptx"
    blank.write_bytes(build_deck((SlideSpec(""), SlideSpec("")), title="Untitled"))
    report = audit(blank, mock_llm("openai", tmp_path, AsgiBridge(create_app())))
    record = stage(report)
    assert (record.status, record.detail) == (
        StageStatus.SKIPPED,
        "the audited material has no text",
    )
    assert (
        "No adversarial LLM review: the audited material has no text to review." in report.notices
    )
    assert all(FindingTag.LLM_FINDING not in f.tags for f in report.findings)


@pytest.mark.parametrize(
    ("provider", "model", "code"),
    [
        ("openai", "mock-missing", "llm_model_not_found"),
        ("anthropic", "mock-refusal", "llm_refused"),
        ("gemini", "mock-refusal", "llm_refused"),
    ],
)
def test_a_failing_provider_never_fails_the_audit(
    provider: str, model: str, code: str, deck: Path, tmp_path: Path
) -> None:
    llm = mock_llm(provider, tmp_path, AsgiBridge(create_app()), model=model)
    report = audit(deck, llm)
    baseline = audit(deck, None)

    record = stage(report)
    assert record.status is StageStatus.FAILED
    assert record.detail.startswith(f"{code}: ")
    assert deterministic_ids(report) == deterministic_ids(baseline)
    assert all(FindingTag.LLM_FINDING not in f.tags for f in report.findings)
    (notice,) = [n for n in report.notices if n.startswith("The adversarial LLM review")]
    assert notice.startswith(
        f"The adversarial LLM review ({provider} {model}) did not complete, so this report has "
        f"deterministic findings only: {record.detail.split(': ', 1)[1]}"
    )


def test_rate_limits_are_retried_and_bad_json_is_counted(deck: Path, tmp_path: Path) -> None:
    bridge = AsgiBridge(create_app())
    retried = audit(deck, mock_llm("ollama", tmp_path, bridge, model="mock-429-once"))
    assert stage(retried).status is StageStatus.RAN
    assert any(FindingTag.LLM_FINDING in f.tags for f in retried.findings)

    garbled = audit(deck, mock_llm("openai", tmp_path, bridge, model="mock-bad-json"))
    assert stage(garbled).status is StageStatus.FAILED
    assert any("answer not in the requested JSON format (1)" in n for n in garbled.notices)


def test_an_unexpected_error_is_logged_and_recorded(
    deck: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="hulansiao.service"):
        report = audit(deck, Broken())
    record = stage(report)
    assert (record.status, record.detail) == (StageStatus.FAILED, "unexpected error, see the log")
    assert "the adversarial LLM stage failed" in caplog.text
    assert "unexpected failure" not in caplog.text
    assert (
        "The adversarial LLM review (broken broken-1) failed with an unexpected error, so this "
        "report has deterministic findings only." in report.notices
    )


@pytest.mark.parametrize("at", [STAGE, CHALLENGE_STAGE])
def test_cancelling_during_the_llm_stage_cancels_the_audit(
    deck: Path, tmp_path: Path, at: str
) -> None:
    token = CancelToken()
    progress = Canceller(token, at)
    service = AuditService(
        clock=FixedClock(AT),
        adapters=Adapters(llm=mock_llm("anthropic", tmp_path, AsgiBridge(create_app()))),
    )
    with pytest.raises(AuditCancelledError, match="closed the page"):
        service.audit(str(deck), progress=progress, cancel=token)
    assert progress.seen[-1] == at


def test_too_little_time_left_skips_the_stage(deck: Path, tmp_path: Path) -> None:
    llm = mock_llm("gemini", tmp_path, AsgiBridge(create_app()))
    report = audit(deck, llm, timeout_s=LLM_REQUEST_MIN_S - 1)
    record = stage(report)
    assert (record.status, record.detail) == (
        StageStatus.SKIPPED,
        "less than 5 s of the time limit left",
    )
    (notice,) = [n for n in report.notices if n.startswith("No adversarial LLM review")]
    assert notice.startswith("No adversarial LLM review: the deterministic checks left ")
    assert notice.endswith(
        " s of the 4 s audit time limit, and no LLM request is started with less than 5 s left."
    )
    assert deterministic_ids(report) == deterministic_ids(audit(deck, None))


@dataclass
class Slow:
    """An LLM client whose answer arrives after the audit time limit."""

    delay_s: float
    provider: str = "slow"
    model: str = "slow-1"
    calls: int = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        time.sleep(self.delay_s)
        return LLMResponse(text='{"issues": []}', provider=self.provider, model=self.model)

    def stream(self, request: LLMRequest) -> Iterator[str]:
        raise AssertionError(f"the review does not stream ({len(request.messages)} messages)")


def test_a_time_limit_reached_during_a_request_ends_only_the_stage(
    deck: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit_module, "LLM_REQUEST_MIN_S", 0.0)
    plain = audit(deck, None)
    slow = Slow(delay_s=1.6)
    report = audit(deck, slow, timeout_s=0.8)
    assert slow.calls == 1
    record = stage(report)
    assert (record.status, record.detail) == (StageStatus.FAILED, "stopped at the 0.8 s time limit")
    assert (
        "The adversarial LLM review (slow slow-1) was stopped at the audit time limit of 0.8 s, "
        "so this report has deterministic findings only." in report.notices
    )
    assert deterministic_ids(report) == deterministic_ids(plain)
    assert report.score.value == plain.score.value


@pytest.mark.sockets
def test_the_mock_upstream_serves_the_closed_loop_over_tcp(deck: Path, tmp_path: Path) -> None:
    sock = bind("127.0.0.1", 0)
    server = uvicorn.Server(
        uvicorn.Config(create_app(), log_level="warning", lifespan="off", ws="none")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    transport = httpx.HTTPTransport()  # explicit: environment proxies must not apply
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            assert time.monotonic() < deadline, "the mock upstream did not start"
            time.sleep(0.01)
        llm = mock_llm("openrouter", tmp_path, transport, mock_url=bound_url(sock))
        report = audit(deck, llm)
    finally:
        transport.close()
        server.should_exit = True
        thread.join(timeout=30)
        sock.close()
    assert not thread.is_alive()
    assert stage(report).status is StageStatus.RAN
    assert any(FindingTag.LLM_FINDING in f.tags for f in report.findings)


def test_truncated_news_cannot_trigger_a_model_or_headline_accusation(tmp_path: Path) -> None:
    path = tmp_path / "article.html"
    path.write_text(
        "<article><h1>霧港新能源營收達10億元</h1><p>霧港新能源去年營收為5億元。</p>"
        "<p>分析顯示市場規模擴大，年報將於明年公布。</p><p>霧港新能源今年營收達10億元。</p></article>",
        encoding="utf-8",
    )
    service = AuditService(
        clock=FixedClock(AT),
        limits=Limits(text_max_chars=32),
        adapters=Adapters(llm=mock_llm("openai", tmp_path, AsgiBridge(create_app()))),
    )
    report = service.audit(str(path))
    assert report.engine is EngineId.NEWS
    assert not report.findings
    assert stage(report).status is StageStatus.SKIPPED
    assert stage(report).detail == "incomplete article body"


def _openai_answer(*, flagged: bool) -> httpx.Response:
    item = {
        "kind": "issue",
        "verdict": "CHERRY_PICKED",
        "quote": TRACTION,
        "doc_id": "slide-2",
        "impact": "QUANTITATIVE_METRIC",
        "explanation": "The notes only cover two months.",
        "title": "Check dates",
        "confidence": 0.9,
        "counter_doc_id": "",
        "counter_quote": "",
        "target_finding_id": "",
    }
    return _completion(json.dumps({"issues": [item] if flagged else []}))


def _completion(content: str) -> httpx.Response:
    return httpx.Response(
        200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
    )


@pytest.mark.parametrize("request_key", [False, True])
@pytest.mark.parametrize("challenge", ["agrees", "disagrees", "error"])
def test_real_adapters_require_two_successful_keyed_passes(
    deck: Path, tmp_path: Path, request_key: bool, challenge: str
) -> None:
    secret = "fictional-provider-key-7814"
    settings = load_settings(
        env={
            "HULANSIAO_HOME": str(tmp_path),
            "HULANSIAO_OPENAI_BASE_URL": "https://llm.example.org",
            **({} if request_key else {"HULANSIAO_LLM": "openai", "OPENAI_API_KEY": secret}),
        }
    )
    last = (
        httpx.Response(401, json={"error": {"message": "unauthorized"}})
        if challenge == "error"
        else _openai_answer(flagged=challenge == "agrees")
    )
    with (
        respx.mock() as router,
        open_runtime(settings, history=False, cache=False) as runtime,
    ):
        route = router.route(host="llm.example.org").mock(
            side_effect=[_openai_answer(flagged=True), last]
        )
        client = own_key_llm(settings, "openai", key=secret) if request_key else None
        try:
            service = runtime.service.with_llm(client) if client else runtime.service
            report = service.audit(str(deck))
            # A server key cannot make an arbitrary replacement client look authenticated.
            assert not service.with_llm(Broken()).adapters.keyed_llm
        finally:
            if client:
                client.close()

    assert len(route.calls) == 2
    assert all(call.request.headers["authorization"] == f"Bearer {secret}" for call in route.calls)
    assert b"Independently challenge" not in route.calls[0].request.content
    assert b"Independently challenge" in route.calls[1].request.content
    assert secret not in report.model_dump_json()
    assert stage(report).keyed_review
    assert stage(report).status == StageStatus.RAN
    (second,) = [s for s in report.stages if s.name == CHALLENGE_STAGE]
    assert second.keyed_review == (challenge != "error")
    assert report.review_status.value == (
        "DOUBLE_REVIEWED" if challenge != "error" else "PRELIMINARY"
    )
    assert second.status == (StageStatus.FAILED if challenge == "error" else StageStatus.RAN)
    flagged = [f for f in report.findings if FindingTag.LLM_FINDING in f.tags]
    assert len(flagged) == (1 if challenge == "agrees" else 0)
    if challenge == "disagrees":
        assert any("disagreement" in n and TRACTION in n for n in report.notices)
    if challenge != "agrees":
        assert report.score.value == audit(deck, None).score.value


def test_challenge_cannot_start_without_budget(
    deck: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elapsed = iter([0.5, 9.0])
    monkeypatch.setattr(audit_module._Deadline, "elapsed", lambda self: next(elapsed))
    llm = mock_llm("openai", tmp_path, AsgiBridge(create_app()))
    report = audit(deck, llm, timeout_s=10.0)
    assert stage(report).status == StageStatus.RAN
    (second,) = [s for s in report.stages if s.name == CHALLENGE_STAGE]
    assert second.status == StageStatus.SKIPPED
    assert not any(FindingTag.LLM_FINDING in f.tags for f in report.findings)
    assert any("No adversarial LLM challenge" in n for n in report.notices)


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(401, json={"error": {"message": "unauthorized"}}),
        httpx.Response(200, json={"choices": [{"message": {"content": '{"issues":[]}'}}]}),
        _completion('{"issues":[12],"issues":[]}'),
        _completion(
            json.dumps(
                {"issues": [{"kind": "issue", "verdict": "CHERRY_PICKED", "quote": TRACTION}]}
            )
        ),
    ],
)
def test_strict_service_rejects_second_pass_failure_before_history(
    deck: Path, tmp_path: Path, failure: httpx.Response
) -> None:
    settings = load_settings(
        env={
            "HULANSIAO_HOME": str(tmp_path),
            "HULANSIAO_OPENAI_BASE_URL": "https://llm.example.org",
            "HULANSIAO_LLM": "openai",
            "OPENAI_API_KEY": "fictional",
            "HULANSIAO_REQUIRE_REVIEW": "1",
        }
    )
    with respx.mock() as router, open_runtime(settings) as runtime:
        router.route(host="llm.example.org").mock(
            side_effect=[_openai_answer(flagged=True), failure]
        )
        with pytest.raises(LLMError, match="Double review incomplete"):
            runtime.service.audit(str(deck))
        assert runtime.store
        assert not runtime.store.list_reports()
