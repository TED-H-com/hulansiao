"""Local Mock Upstream LLM endpoints: deterministic answers, wire framing and faults."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette

from hulansiao.mock_upstream.llm import MOCK_CONFIDENCE, Pick, documents, fill, picks, prose
from hulansiao.mock_upstream.server import create_app

PROVIDERS = ("anthropic", "openai", "openrouter", "gemini", "ollama")
KEYED = ("anthropic", "openai", "openrouter", "gemini")
HEADERS: dict[str, dict[str, str]] = {
    "anthropic": {"x-api-key": "test-key-anthropic-0001", "anthropic-version": "2026-10-21"},
    "openai": {"authorization": "Bearer test-key-openai-0002"},
    "openrouter": {"authorization": "Bearer test-key-openrouter-0003"},
    "gemini": {"x-goog-api-key": "test-key-gemini-0004"},
    "ollama": {},
}
PROMPT = (
    "Review these documents.\n"
    '<audited_document_0a1b2c id="slide-2" title="Slide 2 &amp; growth">\n'
    "Northwind Drones\n"
    "Monthly revenue grew 300% between June and August 2026.\n"
    "We are the leading drone courier in the region.\n"
    "Our team loves flying.\n"
    "</audited_document_0a1b2c>\n"
    '<audited_document_0a1b2c id="notes-2" title="Speaker notes, slide 2">\n'
    "Revenue fell 40% in September 2026.\n"
    "</audited_document_0a1b2c>"
)
QUOTES = [
    ("slide-2", "Monthly revenue grew 300% between June and August 2026."),
    ("slide-2", "We are the leading drone courier in the region."),
    ("notes-2", "Revenue fell 40% in September 2026."),
]
ISSUE: dict[str, object] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["challenge", "issue"]},
        "doc_id": {"type": "string"},
        "quote": {"type": "string"},
        "title": {"type": "string"},
        "verdict": {"type": "string", "enum": ["CHERRY_PICKED", "UNVERIFIED_BOAST"]},
        "impact": {
            "type": "string",
            "enum": ["CORE_THESIS", "QUANTITATIVE_METRIC", "SUPPORTING_DETAIL"],
        },
        "explanation": {"type": "string"},
        "confidence": {"type": "number"},
        "counter_quote": {"type": "string"},
    },
    "required": [
        "kind",
        "doc_id",
        "quote",
        "title",
        "verdict",
        "impact",
        "explanation",
        "confidence",
        "counter_quote",
    ],
    "additionalProperties": False,
}
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"issues": {"type": "array", "items": ISSUE}},
    "required": ["issues"],
    "additionalProperties": False,
}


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


def mock_client(app: Starlette) -> httpx.Client:
    return httpx.Client(transport=AsgiBridge(app), base_url="http://mock.test")


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with mock_client(create_app(slow_s=0.0)) as http:
        yield http


def call(
    client: httpx.Client,
    provider: str,
    *,
    model: str = "model-test",
    stream: bool = False,
    schema: bool = True,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """POST the provider's request for PROMPT the way its adapter sends it."""
    body: dict[str, object]
    if provider == "anthropic":
        path = "/anthropic/v1/messages"
        body = {
            "model": model,
            "max_tokens": 1000,
            "system": "Be neutral.",
            "messages": [{"role": "user", "content": [{"type": "text", "text": PROMPT}]}],
        }
        if schema:
            body["output_config"] = {"format": {"type": "json_schema", "schema": SCHEMA}}
        if stream:
            body["stream"] = True
    elif provider in ("openai", "openrouter"):
        path = f"/{provider}/v1/chat/completions"
        body = {
            "model": model,
            "max_completion_tokens": 1000,
            "messages": [
                {"role": "developer", "content": "Be neutral."},
                {"role": "user", "content": PROMPT},
            ],
        }
        if schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "hulansiao_response", "strict": True, "schema": SCHEMA},
            }
        if stream:
            body.update(stream=True, stream_options={"include_usage": True})
    elif provider == "gemini":
        method = "streamGenerateContent?alt=sse" if stream else "generateContent"
        path = f"/gemini/v1beta/models/{model}:{method}"
        config: dict[str, object] = {"maxOutputTokens": 1000}
        if schema:
            config.update(responseMimeType="application/json", responseJsonSchema=SCHEMA)
        body = {
            "contents": [{"role": "user", "parts": [{"text": PROMPT}]}],
            "generationConfig": config,
            "systemInstruction": {"parts": [{"text": "Be neutral."}]},
        }
    else:
        path = "/ollama/api/chat"
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": "Be neutral."},
                {"role": "user", "content": PROMPT},
            ],
            "stream": stream,
        }
        if schema:
            body["format"] = SCHEMA
    return client.post(path, json=body, headers=HEADERS[provider] if headers is None else headers)


def answer_text(provider: str, data: dict[str, object]) -> str:
    """The answer text of a non-streamed response."""
    payload = json.loads(json.dumps(data))
    if provider == "anthropic":
        return "".join(b["text"] for b in payload["content"] if b["type"] == "text")
    if provider in ("openai", "openrouter"):
        return str(payload["choices"][0]["message"]["content"])
    if provider == "gemini":
        return "".join(p["text"] for p in payload["candidates"][0]["content"]["parts"])
    return str(payload["message"]["content"])


def sse(text: str) -> list[tuple[str, str]]:
    """(event, data) pairs of an SSE body; comment lines become ("comment", text)."""
    events: list[tuple[str, str]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        event, data = "", []
        for line in block.splitlines():
            if line.startswith(":"):
                events.append(("comment", line[1:].strip()))
            elif line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if data:
            events.append((event, "\n".join(data)))
    return events


# --------------------------------------------------------------------------- answers


def test_documents_come_from_nonce_tags_with_unescaped_attributes() -> None:
    found = documents(PROMPT)
    assert [(d.doc_id, d.title) for d in found] == [
        ("slide-2", "Slide 2 & growth"),
        ("notes-2", "Speaker notes, slide 2"),
    ]
    assert found[1].text == "Revenue fell 40% in September 2026."


def test_an_untagged_prompt_is_one_document() -> None:
    (document,) = documents("Sales tripled to 3,000 units in 2026.")
    assert (document.doc_id, document.text) == ("", "Sales tripled to 3,000 units in 2026.")


def test_picks_are_verbatim_sentences_with_numbers_or_superlatives() -> None:
    assert [(p.doc_id, p.quote) for p in picks(PROMPT)] == QUOTES
    assert len(picks(PROMPT, limit=2)) == 2


def test_fill_follows_the_schema_and_sets_fields_by_name() -> None:
    chosen = [Pick(doc_id, quote) for doc_id, quote in QUOTES]
    filled = fill(SCHEMA, chosen)
    assert isinstance(filled, dict)
    issues = filled["issues"]
    assert isinstance(issues, list)
    assert len(issues) == 3
    first, second = issues[0], issues[1]
    assert first["kind"] == "issue"
    assert first["verdict"] == "UNVERIFIED_BOAST"
    assert (first["doc_id"], first["quote"]) == QUOTES[0]
    assert first["impact"] == "QUANTITATIVE_METRIC"
    assert second["impact"] == "SUPPORTING_DETAIL"
    assert first["confidence"] == MOCK_CONFIDENCE
    assert first["counter_quote"] == ""
    assert first["explanation"].endswith("Flag for human review.")


def test_fill_handles_nullable_types_unions_and_scalars() -> None:
    schema: dict[str, object] = {
        "type": "object",
        "properties": {
            "note": {"type": ["string", "null"]},
            "count": {"type": "integer"},
            "flag": {"type": "boolean"},
            "choice": {"anyOf": [{"type": "null"}, {"type": "string", "enum": ["a", "b"]}]},
        },
    }
    assert fill(schema, []) == {"note": "", "count": 0, "flag": False, "choice": "a"}


def test_prose_lists_each_quote_with_its_document() -> None:
    text = prose([Pick("slide-2", QUOTES[0][1])])
    assert f'- "{QUOTES[0][1]}" (slide-2)' in text
    assert "number or a superlative" in prose([])


# --------------------------------------------------------------------------- wire shapes


@pytest.mark.parametrize("provider", PROVIDERS)
def test_structured_answers_quote_the_documents_verbatim(
    client: httpx.Client, provider: str
) -> None:
    response = call(client, provider)
    assert response.status_code == 200
    issues = json.loads(answer_text(provider, response.json()))["issues"]
    assert [(issue["doc_id"], issue["quote"]) for issue in issues] == QUOTES


@pytest.mark.parametrize(
    ("provider", "status", "shape"),
    [
        ("anthropic", 401, "authentication_error"),
        ("openai", 401, "invalid_request_error"),
        ("openrouter", 401, "No auth credentials found"),
        ("gemini", 403, "PERMISSION_DENIED"),
    ],
)
def test_a_missing_key_gets_the_provider_authentication_error(
    client: httpx.Client, provider: str, status: int, shape: str
) -> None:
    headers = {"anthropic-version": "2026-10-21"} if provider == "anthropic" else {}
    response = call(client, provider, headers=headers)
    assert response.status_code == status
    assert shape in response.text


def test_ollama_needs_no_key(client: httpx.Client) -> None:
    assert call(client, "ollama", headers={}).status_code == 200


def test_anthropic_needs_a_version_and_rejects_sampling_parameters(client: httpx.Client) -> None:
    response = call(client, "anthropic", headers={"x-api-key": "test-key-anthropic-0001"})
    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    body = {"model": "m", "max_tokens": 10, "temperature": 0.0, "messages": [{"role": "user"}]}
    response = client.post("/anthropic/v1/messages", json=body, headers=HEADERS["anthropic"])
    assert response.status_code == 400
    assert "temperature" in response.json()["error"]["message"]


def test_openai_rejects_parameters_reasoning_models_reject(client: httpx.Client) -> None:
    messages = [{"role": "user", "content": "hello"}]
    for extra, code in (
        ({"max_tokens": 10}, "unsupported_parameter"),
        ({"temperature": 0.2}, "unsupported_value"),
    ):
        body = {"model": "m", "messages": messages, **extra}
        response = client.post("/openai/v1/chat/completions", json=body, headers=HEADERS["openai"])
        assert response.status_code == 400
        assert response.json()["error"]["code"] == code
        response = client.post(
            "/openrouter/v1/chat/completions", json=body, headers=HEADERS["openrouter"]
        )
        assert response.status_code == 200


def test_gemini_needs_a_json_mime_type_with_a_schema_and_a_known_method(
    client: httpx.Client,
) -> None:
    body = {
        "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
        "generationConfig": {"responseJsonSchema": SCHEMA},
    }
    response = client.post(
        "/gemini/v1beta/models/m:generateContent", json=body, headers=HEADERS["gemini"]
    )
    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"
    response = client.post(
        "/gemini/v1beta/models/m:countTokens", json=body, headers=HEADERS["gemini"]
    )
    assert response.status_code == 404


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_body_that_is_not_json_is_a_provider_shaped_400(
    client: httpx.Client, provider: str
) -> None:
    paths = {
        "anthropic": "/anthropic/v1/messages",
        "openai": "/openai/v1/chat/completions",
        "openrouter": "/openrouter/v1/chat/completions",
        "gemini": "/gemini/v1beta/models/m:generateContent",
        "ollama": "/ollama/api/chat",
    }
    response = client.post(paths[provider], content=b"{not json", headers=HEADERS[provider])
    assert response.status_code == 400
    assert "error" in response.json()


# --------------------------------------------------------------------------- streaming


def test_anthropic_stream_has_the_messages_event_sequence(client: httpx.Client) -> None:
    response = call(client, "anthropic", stream=True, schema=False)
    assert response.headers["content-type"].startswith("text/event-stream")
    events = sse(response.text)
    names = [name for name, _ in events]
    assert names[:7] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "content_block_start",
        "ping",
    ]
    assert names[-3:] == ["content_block_stop", "message_delta", "message_stop"]
    payloads = [json.loads(data) for _, data in events]
    assert all(p["type"] == name for p, name in zip(payloads, names, strict=True))
    assert payloads[1]["content_block"]["type"] == "thinking"
    text = "".join(
        p["delta"]["text"] for p in payloads if p.get("delta", {}).get("type") == "text_delta"
    )
    assert text == prose([Pick(doc_id, quote) for doc_id, quote in QUOTES])
    assert payloads[-2]["delta"]["stop_reason"] == "end_turn"


@pytest.mark.parametrize("provider", ["openai", "openrouter"])
def test_chat_stream_ends_with_a_usage_chunk_and_done(client: httpx.Client, provider: str) -> None:
    events = sse(call(client, provider, stream=True, schema=False).text)
    comments = [data for name, data in events if name == "comment"]
    assert comments == (["OPENROUTER PROCESSING"] if provider == "openrouter" else [])
    data = [data for name, data in events if name != "comment"]
    assert data[-1] == "[DONE]"
    chunks = [json.loads(item) for item in data[:-1]]
    assert chunks[0]["choices"][0]["delta"]["role"] == "assistant"
    assert chunks[-2]["choices"][0]["finish_reason"] == "stop"
    assert chunks[-1]["choices"] == []
    assert chunks[-1]["usage"]["completion_tokens"] > 0
    text = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks[:-1])
    assert text.startswith("These statements need a source")


def test_gemini_streams_sse_with_alt_and_a_json_array_without(client: httpx.Client) -> None:
    response = call(client, "gemini", stream=True)
    assert "\r\n\r\n" in response.text
    chunks = [json.loads(data) for _, data in sse(response.text)]
    assert chunks[-1]["candidates"][0]["finishReason"] == "STOP"
    assert "finishReason" not in chunks[0]["candidates"][0]
    text = "".join(c["candidates"][0]["content"]["parts"][0]["text"] for c in chunks)
    assert json.loads(text)["issues"][0]["quote"] == QUOTES[0][1]
    body = {"contents": [{"role": "user", "parts": [{"text": PROMPT}]}]}
    response = client.post(
        "/gemini/v1beta/models/m:streamGenerateContent", json=body, headers=HEADERS["gemini"]
    )
    array = response.json()
    assert isinstance(array, list)
    assert array[-1]["candidates"][0]["finishReason"] == "STOP"


def test_ollama_streams_ndjson_unless_told_not_to(client: httpx.Client) -> None:
    body = {"model": "m", "messages": [{"role": "user", "content": PROMPT}]}
    response = client.post("/ollama/api/chat", json=body)
    assert response.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in response.text.splitlines()]
    assert [line["done"] for line in lines[-2:]] == [False, True]
    assert lines[-1]["done_reason"] == "stop"
    assert lines[-1]["eval_count"] > 0
    assert "".join(line["message"]["content"] for line in lines).startswith("These statements")


# --------------------------------------------------------------------------- faults


@pytest.mark.parametrize("provider", PROVIDERS)
def test_rate_limit_once_fails_the_first_request_only(client: httpx.Client, provider: str) -> None:
    first = call(client, provider, model="mock-429-once")
    assert first.status_code == 429
    if provider == "gemini":
        details = first.json()["error"]["details"]
        assert details[0]["retryDelay"] == "0s"
    else:
        assert first.headers["retry-after"] == "0"
    assert call(client, provider, model="mock-429-once").status_code == 200
    other = call(client, provider, model="other-mock-429-once")
    assert other.status_code == 429


@pytest.mark.parametrize("provider", PROVIDERS)
def test_server_error_once_fails_the_first_request_only(
    client: httpx.Client, provider: str
) -> None:
    assert call(client, provider, model="mock-500-once").status_code == 500
    assert call(client, provider, model="mock-500-once", stream=True).status_code == 200


def test_fault_memory_belongs_to_one_app() -> None:
    for _ in range(2):
        with mock_client(create_app()) as fresh:
            assert call(fresh, "openai", model="mock-429-once").status_code == 429


@pytest.mark.parametrize(
    ("provider", "status", "text"),
    [
        ("anthropic", 404, "not_found_error"),
        ("openai", 404, "model_not_found"),
        ("openrouter", 400, "is not a valid model ID"),
        ("gemini", 404, "NOT_FOUND"),
        ("ollama", 404, "try pulling it first"),
    ],
)
def test_missing_models_get_the_provider_error(
    client: httpx.Client, provider: str, status: int, text: str
) -> None:
    response = call(client, provider, model="mock-missing")
    assert response.status_code == status
    assert text in response.text


def test_refusals_use_each_provider_shape(client: httpx.Client) -> None:
    anthropic = call(client, "anthropic", model="mock-refusal").json()
    assert anthropic["stop_reason"] == "refusal"
    assert anthropic["stop_details"]["type"] == "refusal"
    streamed = [
        json.loads(data)
        for _, data in sse(call(client, "anthropic", model="mock-refusal", stream=True).text)
    ]
    assert streamed[1]["delta"]["stop_reason"] == "refusal"
    openai = call(client, "openai", model="mock-refusal").json()["choices"][0]["message"]
    assert (openai["content"], bool(openai["refusal"])) == (None, True)
    openrouter = call(client, "openrouter", model="mock-refusal")
    assert openrouter.status_code == 403
    assert openrouter.json()["error"]["metadata"]["reasons"] == ["mock-refusal"]
    gemini = call(client, "gemini", model="mock-refusal").json()
    assert gemini["promptFeedback"]["blockReason"] == "SAFETY"
    assert "candidates" not in gemini
    ollama = call(client, "ollama", model="mock-refusal").json()
    assert ollama["message"]["content"].startswith("I'm sorry")


@pytest.mark.parametrize("provider", PROVIDERS)
def test_bad_json_model_cuts_the_structured_answer(client: httpx.Client, provider: str) -> None:
    text = answer_text(provider, call(client, provider, model="mock-bad-json").json())
    assert text.startswith('{"issues": [')
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)


def test_slow_model_waits_before_answering() -> None:
    with mock_client(create_app(slow_s=0.2)) as slow:
        started = time.perf_counter()
        assert call(slow, "ollama", model="mock-slow").status_code == 200
        assert time.perf_counter() - started >= 0.2


def test_scripted_replies_come_from_the_data_directory(tmp_path: Path) -> None:
    (tmp_path / "llm").mkdir()
    (tmp_path / "llm" / "team_scripted-1.txt").write_text('{"issues": []}', encoding="utf-8")
    with mock_client(create_app(tmp_path)) as scripted:
        response = call(scripted, "openrouter", model="team/scripted-1")
        assert answer_text("openrouter", response.json()) == '{"issues": []}'
        response = call(scripted, "openrouter", model="team/unscripted")
        assert json.loads(answer_text("openrouter", response.json()))["issues"]


def test_only_quotable_documents_can_supply_mock_evidence() -> None:
    derived = (
        '<audited_document_0a1b2c id="facts" quotable="false">\n'
        "Derived value 123.\n</audited_document_0a1b2c>"
    )
    assert picks(derived) == []
    assert picks(derived + PROMPT) == picks(PROMPT)
