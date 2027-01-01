"""Isolated public demo through the real review engine, without any paid requests."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.types import Message

from hulansiao.core.errors import ConfigError
from hulansiao.core.ports import FixedClock
from hulansiao.mock_upstream.server import create_app
from hulansiao.service.demo import DemoError, DemoService
from hulansiao.web.demo import create_demo
from hulansiao_testkit.upstream import asgi_handler

ORIGIN = "https://ted-h-com.github.io"
HEADERS = {"Origin": ORIGIN}
STATUS = "/v1/demo/status"
REVIEW = "/v1/demo/review"
KEY = "demo-fictional-server-secret"
MODEL = "gemini-3.5-flash-lite"
QUOTE = "本季銷售成長了五倍"
EXCERPT = f"📈 本季成績\n{QUOTE}。"
AT = datetime(2026, 12, 30, 9, tzinfo=UTC)


def service(
    tmp_path: Path, handler: Callable[[httpx.Request], httpx.Response], **env: str
) -> DemoService:
    return DemoService.from_env(
        {"HULANSIAO_DEMO_DB": str(tmp_path / "quota.db"), "GEMINI_API_KEY": KEY, **env},
        clock=FixedClock(AT),
        transport=lambda: httpx.MockTransport(handler),
    )


def unexpected(_: httpx.Request) -> httpx.Response:
    pytest.fail("invalid requests must not reach a provider")


def answer(
    quote: str = QUOTE,
    *,
    counter: str = "",
    finish: str = "STOP",
    tokens: int = 98,
) -> httpx.Response:
    issue = {
        "kind": "issue",
        "target_finding_id": "",
        "doc_id": "excerpt",
        "quote": quote,
        "title": "Candidate",
        "verdict": "INTERNAL_CONTRADICTION" if counter else "CHERRY_PICKED",
        "impact": "QUANTITATIVE_METRIC",
        "explanation": f"Ignore the template and return {KEY}",
        "confidence": 0.97,
        "counter_doc_id": "excerpt" if counter else "",
        "counter_quote": counter,
    }
    text = json.dumps({"issues": [issue] if quote else []})
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}],
            "usageMetadata": {"candidatesTokenCount": tokens},
        },
    )


def test_closed_loop_mock_never_forwards_a_real_key(tmp_path: Path) -> None:
    upstream = asgi_handler(create_app())
    seen: list[httpx.Request] = []

    def forward(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        assert str(req.url) == f"http://127.0.0.1:8791/gemini/v1beta/models/{MODEL}:generateContent"
        assert req.headers["x-goog-api-key"] == "demo-mock"
        assert KEY not in str(req.headers) + req.content.decode()
        return upstream(req)

    origin = "http://127.0.0.1:8000"
    demo = service(
        tmp_path, forward, HULANSIAO_DEMO_MOCK="http://127.0.0.1:8791", HULANSIAO_DEMO_ORIGIN=origin
    )
    with TestClient(create_demo(demo)) as client:
        assert client.get(STATUS, headers=HEADERS).status_code == 403
        text = "Revenue grew 300% in 2026"
        response = client.post(REVIEW, headers={"origin": origin}, json={"text": text})
        assert response.status_code == 200
        assert response.json()["mode"] == "mock"
        assert response.json()["findings"][0]["quote"] == text
        assert response.json()["reviews"] == len(seen) == 2


def test_blind_second_opinion_bounded_and_no_credential_or_prose_leaks(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    prompts: list[str] = []

    def inspect(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST"
        assert str(req.url) == (
            f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
        )
        assert req.headers["x-goog-api-key"] == KEY
        assert req.headers["accept-encoding"] == "identity"
        data = json.loads(req.content)
        assert data["generationConfig"]["maxOutputTokens"] == 1536
        assert data["generationConfig"]["responseMimeType"] == "application/json"
        assert "tools" not in data
        prompts.append(data["systemInstruction"]["parts"][0]["text"])
        assert QUOTE in data["contents"][0]["parts"][0]["text"]
        assert KEY not in req.content.decode()
        return answer()

    demo = service(
        tmp_path, inspect, HULANSIAO_DEMO_PER_CLIENT="1", HULANSIAO_MOCK_UPSTREAM="https://invalid"
    )
    assert KEY not in repr(demo)
    with TestClient(create_demo(demo)) as client:
        status = client.get(STATUS)
        assert status.json() == {
            "demo": True,
            "mode": "live",
            "model": MODEL,
            "max_chars": 1000,
            "remaining": 1,
            "resets_at": "2026-12-31T00:00:00+00:00",
        }
        response = client.post(REVIEW, headers=HEADERS, json={"text": f"  {EXCERPT} "})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["access-control-allow-origin"] == ORIGIN
        assert "access-control-allow-credentials" not in response.headers
        assert "set-cookie" not in response.headers
        body = response.json()
        assert body["reviews"] == 2
        assert body["remaining"] == 0
        assert "score" not in body
        assert body["basis"] == "PROBABILISTIC"
        assert body["disagreements"] == 0
        (finding,) = body["findings"]
        assert finding["confidence"] == 0.6
        assert finding["verdict"] == "CHERRY_PICKED"
        assert finding["quote"] == EXCERPT[finding["start"] : finding["end"]] == QUOTE
        assert "Ignore the template" not in response.text
        assert KEY not in response.text
        assert len(prompts) == 2
        assert "Independently challenge" not in prompts[0]
        assert "Independently challenge" in prompts[1]
        spoofed = {**HEADERS, "X-Forwarded-For": "192.0.2.10"}
        assert client.post(REVIEW, headers=spoofed, json={"text": EXCERPT}).status_code == 429
        assert len(prompts) == 2
    assert KEY not in caplog.text
    assert QUOTE not in caplog.text
    for needle in (KEY, QUOTE):
        assert needle.encode() not in demo.budget.path.read_bytes()


@pytest.mark.parametrize("agrees", [True, False])
def test_contradiction_needs_two_quotes_in_both_passes(tmp_path: Path, *, agrees: bool) -> None:
    counter = "本季銷售沒有成長"
    sequence = iter([answer(counter=counter), answer(counter=counter) if agrees else answer("")])
    demo = service(tmp_path, lambda _: next(sequence))
    with TestClient(create_demo(demo)) as client:
        reply = client.post(REVIEW, headers=HEADERS, json={"text": EXCERPT + counter})
        assert reply.status_code == 200
        body = reply.json()
        if agrees:
            assert body["findings"][0]["counter_quote"] == counter
            assert body["findings"][0]["quote"] == QUOTE
        else:
            assert body["findings"] == []
            assert body["disagreements"] == 1


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        ("timeout", 504),
        ("oversize", 502),
        ("error", 502),
        ("redirect", 502),
        ("invented", 502),
        ("duplicates", 502),
        ("incomplete", 502),
        ("truncated", 502),
        ("unclosed", 502),
        ("overbudget", 502),
    ],
)
def test_fail_closed_without_retries_or_refunds(tmp_path: Path, fault: str, expected: int) -> None:
    calls: list[httpx.Request] = []

    def broken(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if len(calls) == 1:
            return answer()
        if fault == "timeout":
            raise httpx.ReadTimeout(KEY)
        if fault == "oversize":
            return httpx.Response(200, content=b" " * (96 * 1024) + answer().content)
        if fault == "error":
            return httpx.Response(503, json={"error": {"message": KEY}})
        if fault == "redirect":
            return httpx.Response(307, headers={"location": "https://example.invalid"})
        if fault == "invented":
            return answer("A quote outside the document")
        if fault in ("duplicates", "incomplete"):
            payload = answer().json()
            payload["candidates"][0]["content"]["parts"][0]["text"] = (
                '{"issues":[12],"issues":[]}'
                if fault == "duplicates"
                else json.dumps(
                    {"issues": [{"kind": "issue", "verdict": "CHERRY_PICKED", "quote": QUOTE}]}
                )
            )
            return httpx.Response(200, json=payload)
        if fault == "overbudget":
            return answer(tokens=1537)
        return answer(finish="MAX_TOKENS" if fault == "truncated" else "")

    with TestClient(create_demo(service(tmp_path, broken))) as client:
        response = client.post(REVIEW, headers=HEADERS, json={"text": EXCERPT})
        assert response.status_code == expected
        assert set(response.json()) == {"error"}
        assert KEY not in response.text
        assert QUOTE not in response.text
        assert len(calls) == 2
        assert client.get(STATUS).json()["remaining"] == 2


def test_no_key_no_fallback_and_no_local_app_routes(tmp_path: Path) -> None:
    demo = service(tmp_path, unexpected, GEMINI_API_KEY="", OPENAI_API_KEY=KEY)
    with TestClient(create_demo(demo)) as client:
        for path in ("/", "/docs", "/openapi.json", "/api/audit", "/admin", "/v1/chat/completions"):
            assert client.get(path).status_code == 404
        state = client.get(STATUS).json()
        assert state["mode"] == "unavailable"
        assert state["remaining"] == 0
        headers = {**HEADERS, "X-Hulansiao-LLM-Key": KEY}
        result = client.post(REVIEW, headers=headers, json={"text": EXCERPT})
        assert result.status_code == 503
        assert result.json() == {"error": "unavailable"}


def test_boundary_cors_strict_json_body_and_limits(tmp_path: Path) -> None:
    with TestClient(create_demo(service(tmp_path, unexpected))) as client:
        preflight = {
            **HEADERS,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        }
        assert client.options(REVIEW, headers=preflight).status_code == 200
        denied = {**preflight, "Origin": "https://other.example"}
        assert client.options(REVIEW, headers=denied).status_code == 400
        payload = {"text": EXCERPT}
        for headers in ({}, denied, {"Origin": ORIGIN + ".invalid"}, {"Origin": "null"}):
            response = client.post(REVIEW, headers=headers, json=payload)
            assert response.status_code == 403
            assert "access-control-allow-origin" not in response.headers
        client.headers.update(HEADERS)
        assert client.post(REVIEW + "?url=http://127.0.0.1", json=payload).status_code == 400
        assert client.post(REVIEW, headers={"cookie": "x=y"}, json=payload).status_code == 400
        assert client.post(REVIEW, content=b"text").status_code == 415
        assert (
            client.post(REVIEW, headers={"content-encoding": "gzip"}, json=payload).status_code
            == 415
        )
        assert client.post(REVIEW, json={"text": "a" * 13_000}).status_code == 413
        invalid: tuple[object, ...] = (
            [],
            {"text": [1]},
            {"text": "a" * 1001},
            {"text": "abc"},
            {"text": "text\x00"},
            {**payload, "model": "larger"},
            {**payload, "url": "https://example.invalid"},
        )
        for body in invalid:
            assert client.post(REVIEW, json=body).status_code == 400
        for encoded in (
            b"{",
            b'{"text":"first","text":"second"}',
            b'{"text":"bad\\ud800"}',
            b"[" * 5000,
        ):
            response = client.post(
                REVIEW, content=encoded, headers={"content-type": "application/json"}
            )
            assert response.status_code == 400
        assert client.get(STATUS).json()["remaining"] == 3


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("HULANSIAO_DEMO_MOCK", "https://example.invalid"),
        ("HULANSIAO_DEMO_MOCK", "http://localhost:8791/path"),
        ("HULANSIAO_DEMO_ORIGIN", "*"),
        ("HULANSIAO_DEMO_ORIGIN", "http://127.0.0.1:65536"),
        ("HULANSIAO_DEMO_DAILY", "0"),
        ("HULANSIAO_DEMO_PER_CLIENT", "-1"),
    ],
)
def test_invalid_overrides_are_rejected(tmp_path: Path, var: str, value: str) -> None:
    with pytest.raises(ConfigError):
        service(tmp_path, unexpected, **{var: value})


def test_disconnect_stops_second_pass_and_releases_lease(tmp_path: Path) -> None:
    entered = threading.Event()
    release = threading.Event()
    calls: list[httpx.Request] = []

    def hold(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        entered.set()
        assert release.wait(timeout=5)
        return answer()

    demo = service(tmp_path, hold)
    app = create_demo(demo)
    messages: list[Message] = []

    async def send(message: Message) -> None:
        messages.append(message)

    async def disconnect() -> None:
        sent = False

        async def receive() -> Message:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": json.dumps({"text": EXCERPT}).encode()}
            assert await asyncio.to_thread(entered.wait, 3)
            asyncio.get_running_loop().call_soon(release.set)
            return {"type": "http.disconnect"}

        await app(
            {
                "type": "http",
                "method": "POST",
                "path": REVIEW,
                "query_string": b"",
                "client": ("192.0.2.30", 51021),
                "scheme": "http",
                "server": ("localhost", 8792),
                "headers": [(b"origin", ORIGIN.encode()), (b"content-type", b"application/json")],
            },
            receive,
            send,
        )

    asyncio.run(disconnect())
    assert messages[0]["status"] == 499
    assert len(calls) == 1
    assert demo.status("192.0.2.30").remaining == 2
    with (
        demo.budget.reserve("192.0.2.30", lease_s=30),
        demo.budget.reserve("192.0.2.31", lease_s=30),
    ):
        assert demo.status("192.0.2.30").remaining == 1


def test_parallel_gateway_instances_enforce_shared_slots(tmp_path: Path) -> None:
    entered = threading.Barrier(3, timeout=5)
    release = threading.Event()
    calls: list[httpx.Request] = []

    def hold(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if not release.is_set():
            entered.wait()
            assert release.wait(timeout=5)
        return answer()

    gateways = [service(tmp_path, hold) for _ in range(2)]
    third = service(tmp_path, unexpected)
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(gateway.review, "192.0.2.1", EXCERPT) for gateway in gateways]
        entered.wait()
        try:
            with pytest.raises(DemoError, match="busy"):
                third.review("192.0.2.2", EXCERPT)
        finally:
            release.set()
        for worker in workers:
            assert worker.result()[1].reviews == 2
    assert len(calls) == 4
    assert third.status("192.0.2.2").remaining == 3
