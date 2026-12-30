"""OpenAI Chat Completions adapter: request shape, response and stream parsing, errors."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from hulansiao.core.ports import LLMImage, LLMMessage, LLMRequest
from hulansiao.llm.base import HttpOptions
from hulansiao.llm.errors import (
    LLMAuthError,
    LLMQuotaError,
    LLMRateLimitError,
    LLMRefusalError,
    LLMResponseError,
    LLMUnavailableError,
)
from hulansiao.llm.openai import SCHEMA_NAME, OpenAIClient

Handler = Callable[[httpx.Request], httpx.Response]
Options = Callable[[Handler], HttpOptions]

KEY = "test-key-openai-0002"
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


def _client(handler: Handler, options: Options) -> OpenAIClient:
    return OpenAIClient(
        model="gpt-6-luna",
        api_key=KEY,
        base_url="https://api.openai.test",
        options=options(handler),
    )


def _request(*, schema: bool = True, images: bool = False) -> LLMRequest:
    pictures = (LLMImage("image/jpeg", "aGVsbG8="),) if images else ()
    return LLMRequest(
        system="Be neutral.",
        messages=(LLMMessage("user", "Audit this.", images=pictures),),
        max_tokens=4000,
        temperature=0.0,
        json_schema=SCHEMA if schema else None,
    )


def _capture(response: Callable[[], httpx.Response]) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response()

    return handler, seen


def _completion(content: str | None = '{"answer": "ok"}', **message: object) -> dict[str, object]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": "gpt-6-luna",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content, "refusal": None, **message},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 30, "completion_tokens": 7, "total_tokens": 37},
    }


def _chunks(*chunks: dict[str, object], done: bool = True) -> httpx.Response:
    lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
    if done:
        lines.append("data: [DONE]\n\n")
    return httpx.Response(
        200, content="".join(lines).encode(), headers={"content-type": "text/event-stream"}
    )


def _delta(text: str = "", finish: str | None = None, **delta: object) -> dict[str, object]:
    body = {"content": text, **delta} if text else dict(delta)
    return {
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": body, "finish_reason": finish}],
    }


def test_request_uses_developer_role_completion_cap_and_strict_schema(options: Options) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=_completion()))
    _client(handler, options).complete(_request())
    (request,) = seen
    assert str(request.url) == "https://api.openai.test/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["messages"] == [
        {"role": "developer", "content": "Be neutral."},
        {"role": "user", "content": "Audit this."},
    ]
    assert body["max_completion_tokens"] == 4000
    assert "max_tokens" not in body
    assert "temperature" not in body
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": SCHEMA_NAME, "strict": True, "schema": SCHEMA},
    }


def test_images_become_data_url_parts(options: Options) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=_completion()))
    _client(handler, options).complete(_request(images=True))
    user = json.loads(seen[0].content)["messages"][1]
    assert user["content"] == [
        {"type": "text", "text": "Audit this."},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,aGVsbG8="}},
    ]


def test_response_text_usage_and_finish_reason(options: Options) -> None:
    handler, _ = _capture(lambda: httpx.Response(200, json=_completion()))
    response = _client(handler, options).complete(_request())
    assert response.text == '{"answer": "ok"}'
    assert (response.provider, response.model) == ("openai", "gpt-6-luna")
    assert (response.usage.input_tokens, response.usage.output_tokens) == (30, 7)
    assert response.finish_reason == "stop"


def test_refusal_message_raises(options: Options) -> None:
    handler, _ = _capture(
        lambda: httpx.Response(200, json=_completion(None, refusal="I can't help with that."))
    )
    with pytest.raises(LLMRefusalError) as caught:
        _client(handler, options).complete(_request())
    assert "can't help" in caught.value.message


def test_content_filter_finish_raises(options: Options) -> None:
    body = _completion()
    choices = body["choices"]
    assert isinstance(choices, list)
    choices[0]["finish_reason"] = "content_filter"
    handler, _ = _capture(lambda: httpx.Response(200, json=body))
    with pytest.raises(LLMRefusalError):
        _client(handler, options).complete(_request())


def test_empty_choices_are_a_response_error(options: Options) -> None:
    handler, _ = _capture(lambda: httpx.Response(200, json={"choices": []}))
    with pytest.raises(LLMResponseError):
        _client(handler, options).complete(_request())


def test_insufficient_quota_is_not_retried(options: Options, sleeps: list[float]) -> None:
    error = {
        "error": {
            "message": "You exceeded your current quota.",
            "type": "insufficient_quota",
            "param": None,
            "code": "insufficient_quota",
        }
    }
    handler, seen = _capture(lambda: httpx.Response(429, json=error))
    with pytest.raises(LLMQuotaError) as caught:
        _client(handler, options).complete(_request())
    assert len(seen) == 1
    assert sleeps == []
    assert "OPENAI_API_KEY" in caught.value.hint


def test_rate_limits_honour_retry_after_ms(options: Options, sleeps: list[float]) -> None:
    error = {
        "error": {
            "message": "Rate limit reached",
            "type": "requests",
            "code": "rate_limit_exceeded",
        }
    }
    replies = iter(
        [
            httpx.Response(429, json=error, headers={"retry-after-ms": "250"}),
            httpx.Response(429, json=error, headers={"retry-after-ms": "250"}),
            httpx.Response(429, json=error, headers={"retry-after-ms": "250"}),
        ]
    )
    handler, seen = _capture(lambda: next(replies))
    with pytest.raises(LLMRateLimitError):
        _client(handler, options).complete(_request())
    assert sleeps == [0.25, 0.25]
    assert len(seen) == 3


def test_invalid_key_maps_to_auth_error_without_the_key(options: Options) -> None:
    masked = KEY[:8] + "*" * 20 + KEY[-4:]
    error = {
        "error": {
            "message": f"Incorrect API key provided: {masked}.",
            "type": "invalid_request_error",
            "code": "invalid_api_key",
        }
    }
    handler, _ = _capture(lambda: httpx.Response(401, json=error))
    with pytest.raises(LLMAuthError) as caught:
        _client(handler, options).complete(_request())
    assert masked not in caught.value.message
    assert KEY[-4:] not in caught.value.message
    assert "OPENAI_API_KEY" in caught.value.hint


def test_stream_yields_deltas_skips_usage_chunk_and_requests_usage(options: Options) -> None:
    usage_chunk: dict[str, object] = {"choices": [], "usage": {"prompt_tokens": 3}}
    response = _chunks(
        _delta(role="assistant"), _delta("Hel"), _delta("lo"), _delta(finish="stop"), usage_chunk
    )
    handler, seen = _capture(lambda: response)
    assert list(_client(handler, options).stream(_request(schema=False))) == ["Hel", "lo"]
    body = json.loads(seen[0].content)
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}


def test_stream_refusal_deltas_raise(options: Options) -> None:
    handler, _ = _capture(
        lambda: _chunks(_delta(refusal="I can't"), _delta(refusal=" help."), _delta(finish="stop"))
    )
    with pytest.raises(LLMRefusalError) as caught:
        list(_client(handler, options).stream(_request()))
    assert "I can't help." in caught.value.message


def test_stream_error_chunk_raises(options: Options) -> None:
    handler, _ = _capture(
        lambda: _chunks(
            _delta("partial"), {"error": {"message": "server overloaded", "type": "server_error"}}
        )
    )
    stream = _client(handler, options).stream(_request())
    assert next(stream) == "partial"
    with pytest.raises(LLMUnavailableError):
        next(stream)


def test_truncated_stream_is_reported(options: Options) -> None:
    handler, _ = _capture(lambda: _chunks(_delta("partial"), done=False))
    with pytest.raises(LLMResponseError):
        list(_client(handler, options).stream(_request()))


def test_repr_never_shows_the_key(options: Options) -> None:
    handler, _ = _capture(lambda: httpx.Response(200, json=_completion()))
    assert KEY not in repr(_client(handler, options))
