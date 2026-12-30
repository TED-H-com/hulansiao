"""Ollama adapter: request shape, NDJSON streaming, errors and base URL handling."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from hulansiao.core.ports import LLMImage, LLMMessage, LLMRequest
from hulansiao.llm.base import HttpOptions
from hulansiao.llm.errors import (
    LLMModelNotFoundError,
    LLMResponseError,
    LLMUnavailableError,
)
from hulansiao.llm.ollama import OllamaClient, normalise_base

Handler = Callable[[httpx.Request], httpx.Response]
Options = Callable[[Handler], HttpOptions]

SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


def _client(handler: Handler, options: Options, api_key: str | None = None) -> OllamaClient:
    return OllamaClient(
        model="qwen3.5:9b", api_key=api_key, base_url="127.0.0.1:11434", options=options(handler)
    )


def _request(*, schema: bool = True) -> LLMRequest:
    return LLMRequest(
        system="Be neutral.",
        messages=(LLMMessage("user", "Audit this.", images=(LLMImage("image/png", "aGVsbG8="),)),),
        max_tokens=3000,
        temperature=0.0,
        json_schema=SCHEMA if schema else None,
    )


def _capture(response: Callable[[], httpx.Response]) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response()

    return handler, seen


ANSWER = {
    "model": "qwen3.5:9b",
    "created_at": "2026-12-30T10:00:00Z",
    "message": {"role": "assistant", "content": '{"answer": "ok"}', "thinking": "hmm"},
    "done": True,
    "done_reason": "stop",
    "prompt_eval_count": 61,
    "eval_count": 9,
}


def _ndjson(*objects: dict[str, object]) -> httpx.Response:
    body = "".join(json.dumps(item) + "\n" for item in objects)
    return httpx.Response(
        200, content=body.encode(), headers={"content-type": "application/x-ndjson"}
    )


def test_request_shape_is_keyless_with_format_and_options(options: Options) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=ANSWER))
    response = _client(handler, options).complete(_request())
    (request,) = seen
    assert str(request.url) == "http://127.0.0.1:11434/api/chat"
    assert "authorization" not in request.headers
    body = json.loads(request.content)
    assert body == {
        "model": "qwen3.5:9b",
        "messages": [
            {"role": "system", "content": "Be neutral."},
            {"role": "user", "content": "Audit this.", "images": ["aGVsbG8="]},
        ],
        "stream": False,
        "options": {"temperature": 0.0, "num_predict": 3000},
        "format": SCHEMA,
    }
    assert response.text == '{"answer": "ok"}'
    assert (response.usage.input_tokens, response.usage.output_tokens) == (61, 9)
    assert response.finish_reason == "stop"
    assert response.provider == "ollama"


def test_an_optional_key_is_sent_as_a_bearer_token(options: Options) -> None:
    handler, seen = _capture(lambda: httpx.Response(200, json=ANSWER))
    client = _client(handler, options, api_key="test-key-ollama-0005")
    client.complete(_request())
    assert seen[0].headers["authorization"] == "Bearer test-key-ollama-0005"
    assert "test-key-ollama-0005" not in repr(client)


def test_stream_reads_ndjson_until_done(options: Options) -> None:
    lines = _ndjson(
        {"message": {"role": "assistant", "content": "", "thinking": "plan"}, "done": False},
        {"message": {"role": "assistant", "content": "Hel"}, "done": False},
        {"message": {"role": "assistant", "content": "lo"}, "done": False},
        {"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"},
    )
    handler, seen = _capture(lambda: lines)
    assert list(_client(handler, options).stream(_request(schema=False))) == ["Hel", "lo"]
    assert json.loads(seen[0].content)["stream"] is True


def test_stream_error_line_raises(options: Options) -> None:
    lines = _ndjson(
        {"message": {"role": "assistant", "content": "Hel"}, "done": False},
        {"error": "an error was encountered while running the model"},
    )
    handler, _ = _capture(lambda: lines)
    with pytest.raises(LLMResponseError) as caught:
        list(_client(handler, options).stream(_request()))
    assert "running the model" in caught.value.message


def test_stream_without_done_is_incomplete(options: Options) -> None:
    lines = _ndjson({"message": {"role": "assistant", "content": "Hel"}, "done": False})
    handler, _ = _capture(lambda: lines)
    with pytest.raises(LLMResponseError):
        list(_client(handler, options).stream(_request()))


def test_missing_model_suggests_ollama_pull(options: Options) -> None:
    handler, _ = _capture(
        lambda: httpx.Response(404, json={"error": "model 'qwen3.5:9b' not found"})
    )
    with pytest.raises(LLMModelNotFoundError) as caught:
        _client(handler, options).complete(_request())
    assert "ollama pull qwen3.5:9b" in caught.value.hint


def test_unreachable_server_suggests_starting_ollama(options: Options) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 111] Connection refused", request=request)

    with pytest.raises(LLMUnavailableError) as caught:
        _client(refuse, options).complete(_request())
    assert "ollama serve" in caught.value.hint


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.0.0.0", "http://127.0.0.1:11434"),
        ("0.0.0.0:11500", "http://127.0.0.1:11500"),
        ("ollama.internal.test", "http://ollama.internal.test:11434"),
        ("http://127.0.0.1:11434/", "http://127.0.0.1:11434"),
        ("https://ollama.example.test", "https://ollama.example.test"),
        ("http://[::1]:11434", "http://[::1]:11434"),
    ],
)
def test_base_urls_are_normalised_like_ollama_host(raw: str, expected: str) -> None:
    assert normalise_base(raw) == expected
