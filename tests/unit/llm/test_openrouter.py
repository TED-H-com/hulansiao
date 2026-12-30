"""OpenRouter adapter: dialect differences from OpenAI and OpenRouter's error shapes."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from hulansiao.core.ports import LLMMessage, LLMRequest
from hulansiao.llm.base import HttpOptions
from hulansiao.llm.errors import LLMQuotaError, LLMRefusalError, LLMUnavailableError
from hulansiao.llm.openrouter import OpenRouterClient

Handler = Callable[[httpx.Request], httpx.Response]
Options = Callable[[Handler], HttpOptions]

KEY = "test-key-openrouter-0003"
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}
COMPLETION = {
    "id": "gen-test",
    "model": "openai/gpt-6-luna",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
}


def _client(handler: Handler, options: Options) -> OpenRouterClient:
    return OpenRouterClient(
        model="openai/gpt-6-luna",
        api_key=KEY,
        base_url="https://openrouter.test/api",
        options=options(handler),
    )


def _request(*, schema: bool) -> LLMRequest:
    return LLMRequest(
        system="Be neutral.",
        messages=(LLMMessage("user", "Audit this."),),
        max_tokens=900,
        temperature=0.2,
        json_schema=SCHEMA if schema else None,
    )


def _capture(response: Callable[[], httpx.Response]) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response()

    return handler, seen


def test_structured_requests_require_parameters_and_omit_temperature(options: Options) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=COMPLETION))
    response = _client(handler, options).complete(_request(schema=True))
    assert response.provider == "openrouter"
    (request,) = seen
    assert str(request.url) == "https://openrouter.test/api/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["x-openrouter-title"] == "hulansiao"
    assert "http-referer" not in request.headers
    body = json.loads(request.content)
    assert body["messages"][0] == {"role": "system", "content": "Be neutral."}
    assert body["max_tokens"] == 900
    assert body["provider"] == {"require_parameters": True}
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert "temperature" not in body


def test_free_text_requests_send_temperature(options: Options) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=COMPLETION))
    _client(handler, options).complete(_request(schema=False))
    body = json.loads(seen[0].content)
    assert body["temperature"] == 0.2
    assert "provider" not in body
    assert "response_format" not in body


def test_402_is_an_empty_account(options: Options, sleeps: list[float]) -> None:
    error = {"error": {"code": 402, "message": "Insufficient credits"}}
    handler, seen = _capture(lambda: httpx.Response(402, json=error))
    with pytest.raises(LLMQuotaError) as caught:
        _client(handler, options).complete(_request(schema=True))
    assert "OPENROUTER_API_KEY" in caught.value.hint
    assert len(seen) == 1
    assert sleeps == []


def test_403_is_a_moderation_block_with_its_reasons(options: Options) -> None:
    error = {
        "error": {
            "code": 403,
            "message": "Input was flagged",
            "metadata": {"reasons": ["harassment"], "flagged_input": "...", "provider_name": "x"},
        }
    }
    handler, seen = _capture(lambda: httpx.Response(403, json=error))
    with pytest.raises(LLMRefusalError) as caught:
        _client(handler, options).complete(_request(schema=True))
    assert "harassment" in caught.value.message
    assert len(seen) == 1


def test_error_body_with_status_200_is_raised(options: Options) -> None:
    body = {"error": {"code": 502, "message": "Upstream provider failed"}}
    handler, _ = _capture(lambda: httpx.Response(200, json=body))
    with pytest.raises(LLMUnavailableError):
        _client(handler, options).complete(_request(schema=True))


def test_stream_skips_processing_comments_and_raises_mid_stream_errors(options: Options) -> None:
    def data(chunk: dict[str, object]) -> str:
        return f"data: {json.dumps(chunk)}\n\n"

    def delta(text: str, finish: str | None = None) -> dict[str, object]:
        return {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}]}

    failure = {"code": "server_error", "message": "Provider disconnected"}
    chunks = [
        ": OPENROUTER PROCESSING\n\n",
        data(delta("par")),
        ": OPENROUTER PROCESSING\n\n",
        data(delta("tial")),
        data({"error": failure, **delta("", "error")}),
    ]
    response = httpx.Response(
        200, content="".join(chunks).encode(), headers={"content-type": "text/event-stream"}
    )
    handler, _ = _capture(lambda: response)
    received: list[str] = []
    with pytest.raises(LLMUnavailableError) as caught:
        received.extend(_client(handler, options).stream(_request(schema=False)))
    assert received == ["par", "tial"]
    assert "Provider disconnected" in caught.value.message
