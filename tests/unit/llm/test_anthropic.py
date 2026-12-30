"""Anthropic Messages adapter: request shape, response and stream parsing, error mapping."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from hulansiao.core.errors import ConfigError
from hulansiao.core.ports import LLMImage, LLMMessage, LLMRequest
from hulansiao.llm.anthropic import API_VERSION, AnthropicClient
from hulansiao.llm.base import HttpOptions
from hulansiao.llm.errors import (
    LLMAuthError,
    LLMModelNotFoundError,
    LLMRefusalError,
    LLMResponseError,
    LLMUnavailableError,
)

Handler = Callable[[httpx.Request], httpx.Response]
Options = Callable[[Handler], HttpOptions]

KEY = "test-key-anthropic-0001"
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"issues": {"type": "array", "items": {"type": "string"}}},
    "required": ["issues"],
    "additionalProperties": False,
}


def _client(handler: Handler, options: Options) -> AnthropicClient:
    return AnthropicClient(
        model="claude-opus-5-5",
        api_key=KEY,
        base_url="https://api.anthropic.test/",
        options=options(handler),
    )


def _request(*, schema: bool = True) -> LLMRequest:
    return LLMRequest(
        system="Be neutral.",
        messages=(LLMMessage("user", "Audit this.", images=(LLMImage("image/png", "aGVsbG8="),)),),
        max_tokens=16000,
        json_schema=SCHEMA if schema else None,
    )


def _capture(response: Callable[[], httpx.Response]) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response()

    return handler, seen


def _message(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [
            {"type": "thinking", "thinking": "Let me look.", "signature": "c2ln"},
            {"type": "text", "text": '{"issues": '},
            {"type": "text", "text": "[]}"},
        ],
        "stop_reason": "end_turn",
        "usage": {
            "input_tokens": 100,
            "cache_read_input_tokens": 20,
            "cache_creation_input_tokens": 5,
            "output_tokens": 42,
        },
    }
    body.update(overrides)
    return body


def _sse(*events: tuple[str, dict[str, object]]) -> bytes:
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


def _stream_body(*, stop: str = "end_turn", finish: bool = True) -> bytes:
    events: list[tuple[str, dict[str, object]]] = [
        ("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 9}}}),
        (
            "content_block_start",
            {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking"}},
        ),
        ("ping", {"type": "ping"}),
        (
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta"}},
        ),
        (
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta"}},
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "content_block_start",
            {"type": "content_block_start", "index": 1, "content_block": {"type": "text"}},
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "Hel"},
            },
        ),
        ("brand_new_event", {"type": "brand_new_event"}),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "lo"},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 1}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop},
                "usage": {"output_tokens": 3},
            },
        ),
    ]
    if finish:
        events.append(("message_stop", {"type": "message_stop"}))
    return _sse(*events)


def _sse_response(body: bytes) -> httpx.Response:
    return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})


def test_request_carries_version_key_system_images_and_structured_output(
    options: Options,
) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=_message()))
    _client(handler, options).complete(_request())
    (request,) = seen
    assert str(request.url) == "https://api.anthropic.test/v1/messages"
    assert request.headers["x-api-key"] == KEY
    assert request.headers["anthropic-version"] == API_VERSION == "2026-10-21"
    body = json.loads(request.content)
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 16000
    assert body["system"] == "Be neutral."
    assert body["messages"] == [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": "aGVsbG8="},
                },
                {"type": "text", "text": "Audit this."},
            ],
        }
    ]
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}
    assert "temperature" not in body
    assert "stream" not in body


def test_free_text_requests_have_no_output_config_or_empty_system(options: Options) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=_message()))
    request = LLMRequest(system="", messages=(LLMMessage("user", "hi"),))
    _client(handler, options).complete(request)
    body = json.loads(seen[0].content)
    assert "output_config" not in body
    assert "system" not in body
    assert body["messages"][0]["content"] == [{"type": "text", "text": "hi"}]


def test_response_keeps_text_blocks_only_and_counts_cached_input(options: Options) -> None:
    handler, _ = _capture(lambda: httpx.Response(200, json=_message()))
    response = _client(handler, options).complete(_request())
    assert response.text == '{"issues": []}'
    assert response.provider == "anthropic"
    assert response.model == "claude-opus-5-5"
    assert (response.usage.input_tokens, response.usage.output_tokens) == (125, 42)
    assert response.finish_reason == "stop"


def test_max_tokens_stop_maps_to_length(options: Options) -> None:
    handler, _ = _capture(lambda: httpx.Response(200, json=_message(stop_reason="max_tokens")))
    assert _client(handler, options).complete(_request()).finish_reason == "length"


def test_refusal_stop_reason_raises(options: Options) -> None:
    refusal = _message(
        stop_reason="refusal",
        content=[],
        stop_details={"type": "refusal", "category": "cyber", "explanation": "declined"},
    )
    handler, _ = _capture(lambda: httpx.Response(200, json=refusal))
    with pytest.raises(LLMRefusalError) as caught:
        _client(handler, options).complete(_request())
    assert "cyber" in caught.value.message


def test_missing_key_is_a_config_error_naming_the_variable() -> None:
    with pytest.raises(ConfigError) as caught:
        AnthropicClient(model="claude-opus-5-5", api_key=None)
    assert "ANTHROPIC_API_KEY" in caught.value.hint


def test_401_names_the_key_variable_without_echoing_the_key(options: Options) -> None:
    error = {
        "type": "error",
        "error": {"type": "authentication_error", "message": f"invalid x-api-key {KEY}"},
        "request_id": "req_test",
    }
    handler, _ = _capture(lambda: httpx.Response(401, json=error))
    with pytest.raises(LLMAuthError) as caught:
        _client(handler, options).complete(_request())
    assert "ANTHROPIC_API_KEY" in caught.value.hint
    assert KEY not in caught.value.message
    assert "authentication_error" in caught.value.message


def test_404_points_at_the_model_setting(options: Options) -> None:
    error = {"type": "error", "error": {"type": "not_found_error", "message": "model: nope"}}
    handler, _ = _capture(lambda: httpx.Response(404, json=error))
    with pytest.raises(LLMModelNotFoundError) as caught:
        _client(handler, options).complete(_request())
    assert "HULANSIAO_ANTHROPIC_MODEL" in caught.value.hint


def test_stream_yields_text_deltas_and_ignores_thinking_ping_and_unknown_events(
    options: Options,
) -> None:
    handler, seen = _capture(lambda: _sse_response(_stream_body()))
    assert list(_client(handler, options).stream(_request(schema=False))) == ["Hel", "lo"]
    body = json.loads(seen[0].content)
    assert body["stream"] is True
    assert seen[0].headers["accept"] == "text/event-stream"


def test_stream_error_event_raises_the_mapped_error(options: Options) -> None:
    body = _sse(
        ("message_start", {"type": "message_start", "message": {}}),
        (
            "error",
            {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
        ),
    )
    handler, _ = _capture(lambda: _sse_response(body))
    with pytest.raises(LLMUnavailableError) as caught:
        list(_client(handler, options).stream(_request()))
    assert "inside its answer" in caught.value.message


def test_stream_that_stops_early_is_reported(options: Options) -> None:
    handler, _ = _capture(lambda: _sse_response(_stream_body(finish=False)))
    with pytest.raises(LLMResponseError):
        list(_client(handler, options).stream(_request()))


def test_stream_refusal_raises(options: Options) -> None:
    handler, _ = _capture(lambda: _sse_response(_stream_body(stop="refusal")))
    with pytest.raises(LLMRefusalError):
        list(_client(handler, options).stream(_request()))


def test_stream_is_retried_before_its_body_is_read(options: Options, sleeps: list[float]) -> None:
    replies = iter(
        [
            httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error"}}),
            _sse_response(_stream_body()),
        ]
    )
    handler, seen = _capture(lambda: next(replies))
    assert "".join(_client(handler, options).stream(_request())) == "Hello"
    assert len(seen) == 2
    assert sleeps == [1.0]


def test_repr_never_shows_the_key(options: Options) -> None:
    handler, _ = _capture(lambda: httpx.Response(200, json=_message()))
    client = _client(handler, options)
    assert KEY not in repr(client)
    assert "api_key=set" in repr(client)
    assert "claude-opus-5-5" in repr(client)
