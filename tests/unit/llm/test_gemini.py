"""Gemini adapter: request shape, response and stream parsing, blocks and RPC errors."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from hulansiao.core.ports import LLMImage, LLMMessage, LLMRequest
from hulansiao.llm.base import HttpOptions
from hulansiao.llm.errors import (
    LLMAuthError,
    LLMRefusalError,
    LLMResponseError,
    LLMUnavailableError,
)
from hulansiao.llm.gemini import GeminiClient

Handler = Callable[[httpx.Request], httpx.Response]
Options = Callable[[Handler], HttpOptions]

KEY = "test-key-gemini-0004"
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


def _client(
    handler: Handler, options: Options, model: str = "gemini-3.5-flash-lite"
) -> GeminiClient:
    return GeminiClient(
        model=model, api_key=KEY, base_url="https://gemini.test", options=options(handler)
    )


def _request(*, schema: bool = True) -> LLMRequest:
    return LLMRequest(
        system="Be neutral.",
        messages=(
            LLMMessage("user", "Audit this.", images=(LLMImage("image/webp", "aGVsbG8="),)),
            LLMMessage("assistant", "Earlier answer."),
            LLMMessage("user", "Again."),
        ),
        max_tokens=2000,
        json_schema=SCHEMA if schema else None,
    )


def _capture(response: Callable[[], httpx.Response]) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response()

    return handler, seen


def _answer(*parts: dict[str, object], finish: str = "STOP") -> dict[str, object]:
    return {
        "candidates": [
            {"content": {"role": "model", "parts": list(parts)}, "finishReason": finish, "index": 0}
        ],
        "usageMetadata": {
            "promptTokenCount": 50,
            "candidatesTokenCount": 8,
            "thoughtsTokenCount": 12,
            "totalTokenCount": 70,
        },
        "modelVersion": "gemini-3.5-flash-lite",
    }


def _sse(*chunks: dict[str, object]) -> httpx.Response:
    body = "".join(f"data: {json.dumps(chunk)}\r\n\r\n" for chunk in chunks)
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def test_request_shape_with_key_in_header_only(options: Options) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=_answer({"text": "{}"})))
    _client(handler, options, model="models/gemini-3.5-flash-lite").complete(_request())
    (request,) = seen
    assert (
        str(request.url)
        == "https://gemini.test/v1beta/models/gemini-3.5-flash-lite:generateContent"
    )
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)
    body = json.loads(request.content)
    assert body["systemInstruction"] == {"parts": [{"text": "Be neutral."}]}
    assert body["contents"] == [
        {
            "role": "user",
            "parts": [
                {"inlineData": {"mimeType": "image/webp", "data": "aGVsbG8="}},
                {"text": "Audit this."},
            ],
        },
        {"role": "model", "parts": [{"text": "Earlier answer."}]},
        {"role": "user", "parts": [{"text": "Again."}]},
    ]
    assert body["generationConfig"] == {
        "maxOutputTokens": 2000,
        "responseMimeType": "application/json",
        "responseJsonSchema": SCHEMA,
    }


def test_free_text_requests_have_no_json_settings(options: Options) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=_answer({"text": "hi"})))
    _client(handler, options).complete(_request(schema=False))
    assert json.loads(seen[0].content)["generationConfig"] == {"maxOutputTokens": 2000}


def test_response_skips_thought_parts_and_counts_thinking_tokens(options: Options) -> None:
    body = _answer(
        {"text": "pondering", "thought": True}, {"text": '{"answer": '}, {"text": '"ok"}'}
    )
    handler, _ = _capture(lambda: httpx.Response(200, json=body))
    response = _client(handler, options).complete(_request())
    assert response.text == '{"answer": "ok"}'
    assert (response.usage.input_tokens, response.usage.output_tokens) == (50, 20)
    assert response.finish_reason == "stop"
    assert response.provider == "gemini"


def test_max_tokens_finish_maps_to_length(options: Options) -> None:
    handler, _ = _capture(
        lambda: httpx.Response(200, json=_answer({"text": "{"}, finish="MAX_TOKENS"))
    )
    assert _client(handler, options).complete(_request()).finish_reason == "length"


def test_prompt_block_raises_refusal(options: Options) -> None:
    blocked = {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}
    handler, _ = _capture(lambda: httpx.Response(200, json=blocked))
    with pytest.raises(LLMRefusalError) as caught:
        _client(handler, options).complete(_request())
    assert "PROHIBITED_CONTENT" in caught.value.message


def test_safety_finish_raises_refusal(options: Options) -> None:
    handler, _ = _capture(lambda: httpx.Response(200, json=_answer(finish="SAFETY")))
    with pytest.raises(LLMRefusalError):
        _client(handler, options).complete(_request())


def test_no_candidates_is_a_response_error(options: Options) -> None:
    handler, _ = _capture(lambda: httpx.Response(200, json={"usageMetadata": {}}))
    with pytest.raises(LLMResponseError):
        _client(handler, options).complete(_request())


def test_invalid_key_400_is_an_auth_error(options: Options, sleeps: list[float]) -> None:
    error = {
        "error": {
            "code": 400,
            "message": "API key not valid. Please pass a valid API key.",
            "status": "INVALID_ARGUMENT",
            "details": [
                {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}
            ],
        }
    }
    handler, seen = _capture(lambda: httpx.Response(400, json=error))
    with pytest.raises(LLMAuthError) as caught:
        _client(handler, options).complete(_request())
    assert "GEMINI_API_KEY" in caught.value.hint
    assert len(seen) == 1
    assert sleeps == []


def test_resource_exhausted_waits_for_the_rpc_retry_delay(
    options: Options, sleeps: list[float]
) -> None:
    error = {
        "error": {
            "code": 429,
            "message": "Resource has been exhausted",
            "status": "RESOURCE_EXHAUSTED",
            "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "3s"}],
        }
    }
    replies = iter(
        [httpx.Response(429, json=error), httpx.Response(200, json=_answer({"text": "{}"}))]
    )
    handler, _ = _capture(lambda: next(replies))
    assert _client(handler, options).complete(_request()).text == "{}"
    assert sleeps == [3.0]


def test_stream_uses_alt_sse_and_yields_text(options: Options) -> None:
    response = _sse(
        {"candidates": [{"content": {"role": "model", "parts": [{"text": "Hel"}]}}]},
        {"candidates": [{"content": {"parts": [{"text": "x", "thought": True}]}}]},
        {"candidates": [{"content": {"parts": [{"text": "lo"}]}, "finishReason": "STOP"}]},
    )
    handler, seen = _capture(lambda: response)
    assert list(_client(handler, options).stream(_request(schema=False))) == ["Hel", "lo"]
    assert seen[0].url.path.endswith(":streamGenerateContent")
    assert seen[0].url.params["alt"] == "sse"
    assert "key" not in seen[0].url.params


def test_stream_without_finish_reason_is_incomplete(options: Options) -> None:
    handler, _ = _capture(lambda: _sse({"candidates": [{"content": {"parts": [{"text": "Hel"}]}}]}))
    with pytest.raises(LLMResponseError):
        list(_client(handler, options).stream(_request()))


def test_stream_error_chunk_raises(options: Options) -> None:
    handler, _ = _capture(
        lambda: _sse({"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})
    )
    with pytest.raises(LLMUnavailableError):
        list(_client(handler, options).stream(_request()))
