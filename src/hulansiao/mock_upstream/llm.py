"""Wire-compatible LLM endpoints for the Local Mock Upstream.

Each provider has its own path prefix and speaks that provider's documented wire format, so
the adapters in hulansiao.llm run unchanged against it (HULANSIAO_MOCK_UPSTREAM=<url>):

* ``/anthropic``: POST /v1/messages; SSE from message_start to message_stop, with a thinking
  block and a ping before the text.
* ``/openai``: POST /v1/chat/completions; SSE chunks, a usage chunk when
  ``stream_options.include_usage`` is set, then ``data: [DONE]``.
* ``/openrouter``: the OpenAI shape plus ``: OPENROUTER PROCESSING`` comments, OpenRouter's
  error bodies and its looser parameters (``max_tokens``, ``temperature``).
* ``/gemini``: POST /v1beta/models/{model}:generateContent and :streamGenerateContent
  (SSE with ``alt=sse``, otherwise one JSON array of chunks).
* ``/ollama``: POST /api/chat; one object, or NDJSON lines ending with ``done: true``.

Answers are deterministic. The mock reads the documents tagged in the prompt the way the
adversarial stage sends them (``<audited_document_<hex> id="..." title="...">`` up to the
matching closing tag; an untagged prompt counts as one document), picks sentences that contain
a number or a superlative, and quotes them verbatim. With a JSON schema it fills the schema by
property name (``quote``, ``doc_id``, ``title``, ``explanation``, ``confidence``, enums);
without one it answers in prose.

Any non-empty key is accepted; a missing key gets the provider's real authentication error.
Model names inject faults (substring match, so ``openai/mock-slow`` works too):

* ``mock-429-once`` / ``mock-500-once``: the first request per provider and model gets the
  provider's rate-limit / server error (Retry-After 0 where the provider sends one);
* ``mock-slow``: the answer starts after ``app.state.slow_s`` seconds;
* ``mock-bad-json``: a structured answer cut off halfway, so it is not valid JSON;
* ``mock-missing``: the provider's unknown-model error;
* ``mock-refusal``: the provider's refusal or safety-block shape.

``<data_dir>/llm/<model>.txt`` replaces the generated answer text verbatim (characters of the
model name outside ``A-Za-z0-9._-`` become ``_``), for scripted replies.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Protocol

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import BaseRoute, Route

from hulansiao.core.text import split_sentences

RATE_LIMIT_ONCE: Final = "mock-429-once"
SERVER_ERROR_ONCE: Final = "mock-500-once"
SLOW: Final = "mock-slow"
BAD_JSON: Final = "mock-bad-json"
MISSING: Final = "mock-missing"
REFUSAL: Final = "mock-refusal"

#: Seconds a mock-slow model waits when the app state does not set ``slow_s``.
DEFAULT_SLOW_S: Final = 2.0
#: Confidence reported for every quoted sentence.
MOCK_CONFIDENCE: Final = 0.55
#: Sentences quoted per answer.
MAX_PICKS: Final = 4

Schema = Mapping[str, object]

_MIN_QUOTE: Final = 8
_MAX_QUOTE: Final = 400
_PIECE: Final = 24  # characters per streamed delta
_THOUGHT_TOKENS: Final = 8  # reasoning tokens Gemini reports for every answer
_DOCUMENT: Final = re.compile(
    r"<(?P<tag>audited_document_[0-9a-f]+)(?P<attrs>[^>]*)>\n?(?P<body>.*?)\n?</(?P=tag)>",
    re.DOTALL,
)
_ATTRIBUTE: Final = re.compile(r'(\w+)="([^"]*)"')
_DIGIT: Final = re.compile(r"\d")
_SUPERLATIVE: Final = re.compile(
    r"(?i)\b(?:best|fastest|largest|biggest|first|leading|only|unique|unmatched|unprecedented"
    r"|revolutionary|guaranteed|world-class|most|top|record)\b|#1|最|第一|唯一|領先|首創|頂尖|保證"
)
_SAFE_NAME: Final = re.compile(r"[^A-Za-z0-9._-]")
_ENUM_PREFERENCE: Final = ("UNVERIFIED_BOAST", "issue")
#: Schema used for JSON mode without a schema (OpenAI json_object, Ollama format "json").
_JSON_MODE: Final[Schema] = {
    "type": "object",
    "properties": {
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"doc_id": {"type": "string"}, "quote": {"type": "string"}},
            },
        }
    },
}
_TITLE: Final = "Statement needs a source"
_EXPLANATION: Final = (
    "The material states this without a source, and no other document in the material "
    "corroborates it. Flag for human review."
)
_THINKING: Final = "Listing the statements in the tagged documents that need a source."
_REFUSAL_TEXT: Final = "I'm sorry, but I can't help with that request."
_SSE_HEADERS: Final = {"cache-control": "no-cache"}


# --------------------------------------------------------------------------- answers


@dataclass(frozen=True)
class Document:
    doc_id: str
    title: str
    text: str


@dataclass(frozen=True)
class Pick:
    doc_id: str
    quote: str


@dataclass(frozen=True)
class Call:
    """One parsed request, whatever the provider."""

    model: str
    prompt: str
    schema: Schema | None
    stream: bool
    rid: str
    include_usage: bool = False
    sse: bool = True


@dataclass(frozen=True)
class Answer:
    text: str
    input_tokens: int
    output_tokens: int


def documents(prompt: str) -> list[Document]:
    """Read quotable blocks only. Fall back to plain text only for an untagged prompt."""
    found: list[Document] = []
    tagged = False
    for match in _DOCUMENT.finditer(prompt):
        tagged = True
        attrs = {key: html.unescape(value) for key, value in _ATTRIBUTE.findall(match["attrs"])}
        if attrs.get("quotable") != "false":
            found.append(Document(attrs.get("id", ""), attrs.get("title", ""), match["body"]))
    return found if tagged else [Document("", "", prompt)]


def picks(prompt: str, limit: int = MAX_PICKS) -> list[Pick]:
    """Sentences with a number or a superlative, verbatim and in document order."""
    chosen: list[Pick] = []
    seen: set[str] = set()
    for document in documents(prompt):
        for line in document.text.splitlines():
            for sentence in split_sentences(line):
                quote = sentence.text
                if quote in seen or not _MIN_QUOTE <= len(quote) <= _MAX_QUOTE:
                    continue
                if _DIGIT.search(quote) or _SUPERLATIVE.search(quote):
                    seen.add(quote)
                    chosen.append(Pick(document.doc_id, quote))
                    if len(chosen) == limit:
                        return chosen
    return chosen


def fill(schema: Schema, chosen: Sequence[Pick], pick: Pick | None = None) -> object:
    """A value matching ``schema``: one array item per picked sentence, fields set by name."""
    for key in ("anyOf", "oneOf"):
        options = [_dict(option) for option in _list(schema.get(key))]
        usable = [option for option in options if _kind(option) != "null"]
        if usable:
            return fill(usable[0], chosen, pick)
    values = _list(schema.get("enum"))
    if values:
        return _enum(values, pick)
    kind = _kind(schema)
    if kind == "object":
        properties = _dict(schema.get("properties"))
        return {name: _field(name, _dict(sub), chosen, pick) for name, sub in properties.items()}
    if kind == "array":
        if pick is not None:
            return []
        return [fill(_dict(schema.get("items")), chosen, each) for each in chosen]
    return {"string": "", "number": 0, "integer": 0, "boolean": False}.get(kind)


def prose(chosen: Sequence[Pick]) -> str:
    """The free-text answer: the picked sentences, each with its document id."""
    if not chosen:
        return "The material has no sentence with a number or a superlative to check."
    lines = ["These statements need a source before they can be relied on:"]
    lines.extend(
        f'- "{pick.quote}"' + (f" ({pick.doc_id})" if pick.doc_id else "") for pick in chosen
    )
    lines.append("Flag them for human review.")
    return "\n".join(lines)


def compose(call: Call, data_dir: Path | None) -> Answer:
    """The answer to a call: a scripted reply, structured JSON or prose."""
    text = scripted(call.model, data_dir)
    if text is None:
        chosen = picks(call.prompt)
        if call.schema is None:
            text = prose(chosen)
        else:
            text = json.dumps(fill(call.schema, chosen), ensure_ascii=False)
            if BAD_JSON in call.model:
                text = text[: max(1, len(text) // 2)]
    return Answer(text, _tokens(call.prompt), _tokens(text))


def scripted(model: str, data_dir: Path | None) -> str | None:
    """The scripted reply for a model, when the data directory has one."""
    if data_dir is None:
        return None
    path = data_dir / "llm" / f"{_SAFE_NAME.sub('_', model)}.txt"
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _field(name: str, schema: Schema, chosen: Sequence[Pick], pick: Pick | None) -> object:
    if pick is not None and not _list(schema.get("enum")):
        kind = _kind(schema)
        key = name.lower()
        if kind == "string":
            return _text_field(key, pick)
        if kind == "number" and key == "confidence":
            return MOCK_CONFIDENCE
    return fill(schema, chosen, pick)


def _text_field(key: str, pick: Pick) -> str:
    if key in ("quote", "evidence_quote"):
        return pick.quote
    if key in ("doc_id", "document_id", "document"):
        return pick.doc_id
    if key == "title":
        return _TITLE
    if key in ("explanation", "reason", "rationale"):
        return _EXPLANATION
    return ""


def _enum(values: Sequence[object], pick: Pick | None) -> object:
    preferred = list(_ENUM_PREFERENCE)
    if pick is not None:
        preferred.append(
            "QUANTITATIVE_METRIC" if _DIGIT.search(pick.quote) else "SUPPORTING_DETAIL"
        )
    return next((value for value in preferred if value in values), values[0])


def _kind(schema: Schema) -> str:
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((item for item in kind if item != "null"), "null")
    if isinstance(kind, str):
        return kind
    return "object" if "properties" in schema else ""


def _tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def _pieces(text: str) -> list[str]:
    return [text[i : i + _PIECE] for i in range(0, len(text), _PIECE)]


def _dict(value: object) -> dict[str, object]:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


def _list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _message_text(messages: Sequence[object]) -> str:
    """Text of the user turns: string content or ``{"type": "text"}`` blocks."""
    texts: list[str] = []
    for message in (_dict(item) for item in messages):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            texts.append(content)
            continue
        texts.extend(
            _str(block.get("text"))
            for block in (_dict(part) for part in _list(content))
            if block.get("type") == "text"
        )
    return "\n".join(texts)


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _created() -> int:
    return int(datetime.now(UTC).timestamp())


def _sse(data: object, event: str | None = None) -> str:
    head = f"event: {event}\n" if event else ""
    return f"{head}data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _event(kind: str, **fields: object) -> str:
    """One Anthropic SSE event, whose event name repeats the payload type."""
    return _sse({"type": kind, **fields}, kind)


async def _emit(chunks: Sequence[str]) -> AsyncIterator[str]:
    for chunk in chunks:
        yield chunk


def _event_stream(chunks: Sequence[str]) -> StreamingResponse:
    return StreamingResponse(
        _emit(chunks), media_type="text/event-stream", headers=dict(_SSE_HEADERS)
    )


# --------------------------------------------------------------------------- dialects


class Dialect(Protocol):
    """One provider's wire format."""

    name: str

    def denied(self, request: Request) -> Response | None: ...

    def parse(self, request: Request, body: dict[str, object], rid: str) -> Call | Response: ...

    def bad_request(self, message: str) -> Response: ...

    def missing(self, model: str) -> Response: ...

    def rate_limited(self) -> Response: ...

    def server_error(self) -> Response: ...

    def refusal(self, call: Call) -> Response: ...

    def complete(self, call: Call, answer: Answer) -> Response: ...

    def stream(self, call: Call, answer: Answer) -> Response: ...


class Anthropic:
    """Messages API, anthropic-version 2026-10-21."""

    name = "anthropic"

    def denied(self, request: Request) -> Response | None:
        if not request.headers.get("x-api-key", "").strip():
            return self._error(401, "authentication_error", "x-api-key header is required")
        if not request.headers.get("anthropic-version", "").strip():
            return self.bad_request("anthropic-version: header is required")
        return None

    def parse(self, request: Request, body: dict[str, object], rid: str) -> Call | Response:
        del request
        model = _str(body.get("model"))
        max_tokens = body.get("max_tokens")
        messages = _list(body.get("messages"))
        if not model:
            return self.bad_request("model: Field required")
        if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens < 1:
            return self.bad_request("max_tokens: Field required (an integer >= 1)")
        if not messages:
            return self.bad_request("messages: at least one message is required")
        for name in ("temperature", "top_p", "top_k"):
            if name in body:
                return self.bad_request(f"{name}: sampling parameters are not supported")
        output = _dict(_dict(body.get("output_config")).get("format"))
        schema = _dict(output.get("schema")) if output.get("type") == "json_schema" else None
        return Call(model, _message_text(messages), schema, body.get("stream") is True, rid)

    def bad_request(self, message: str) -> Response:
        return self._error(400, "invalid_request_error", message)

    def missing(self, model: str) -> Response:
        return self._error(404, "not_found_error", f"model: {model}")

    def rate_limited(self) -> Response:
        return self._error(
            429,
            "rate_limit_error",
            "Number of requests has exceeded your rate limit.",
            {"retry-after": "0", "anthropic-ratelimit-requests-remaining": "0"},
        )

    def server_error(self) -> Response:
        return self._error(500, "api_error", "Internal server error")

    def refusal(self, call: Call) -> Response:
        details = {
            "type": "refusal",
            "category": "mock",
            "explanation": "The mock upstream refuses requests to this model.",
        }
        message = self._message(call, Answer("", _tokens(call.prompt), 1), content=[])
        if not call.stream:
            return JSONResponse({**message, "stop_reason": "refusal", "stop_details": details})
        return _event_stream(
            [
                _event("message_start", message={**message, "stop_reason": None}),
                _event(
                    "message_delta",
                    delta={"stop_reason": "refusal", "stop_details": details},
                    usage={"output_tokens": 1},
                ),
                _event("message_stop"),
            ]
        )

    def complete(self, call: Call, answer: Answer) -> Response:
        content: list[object] = [
            {"type": "thinking", "thinking": _THINKING, "signature": f"mock-{call.rid}"},
            {"type": "text", "text": answer.text},
        ]
        return JSONResponse(self._message(call, answer, content=content), headers=self._ids(call))

    def stream(self, call: Call, answer: Answer) -> Response:
        start = self._message(call, Answer("", answer.input_tokens, 1), content=[])
        thinking = {"type": "thinking", "thinking": "", "signature": ""}
        signature = {"type": "signature_delta", "signature": f"mock-{call.rid}"}
        chunks = [
            _event("message_start", message={**start, "stop_reason": None}),
            _event("content_block_start", index=0, content_block=thinking),
            _event(
                "content_block_delta",
                index=0,
                delta={"type": "thinking_delta", "thinking": _THINKING},
            ),
            _event("content_block_delta", index=0, delta=signature),
            _event("content_block_stop", index=0),
            _event("content_block_start", index=1, content_block={"type": "text", "text": ""}),
            _event("ping"),
            *(
                _event("content_block_delta", index=1, delta={"type": "text_delta", "text": piece})
                for piece in _pieces(answer.text)
            ),
            _event("content_block_stop", index=1),
            _event(
                "message_delta",
                delta={"stop_reason": "end_turn", "stop_sequence": None},
                usage={"output_tokens": answer.output_tokens},
            ),
            _event("message_stop"),
        ]
        return _event_stream(chunks)

    @staticmethod
    def _message(call: Call, answer: Answer, *, content: list[object]) -> dict[str, object]:
        return {
            "id": f"msg_mock{call.rid}",
            "type": "message",
            "role": "assistant",
            "model": call.model,
            "content": content,
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {
                "input_tokens": answer.input_tokens,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "output_tokens": answer.output_tokens,
            },
        }

    @staticmethod
    def _ids(call: Call) -> dict[str, str]:
        return {"request-id": f"req_mock{call.rid}"}

    @staticmethod
    def _error(
        status: int, kind: str, message: str, headers: Mapping[str, str] | None = None
    ) -> Response:
        body = {"type": "error", "error": {"type": kind, "message": message}}
        return JSONResponse({**body, "request_id": "req_mock"}, status, headers=headers)


class OpenAI:
    """Chat Completions as current OpenAI reasoning models accept it."""

    name = "openai"

    def denied(self, request: Request) -> Response | None:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            return None
        return self._unauthenticated()

    def parse(self, request: Request, body: dict[str, object], rid: str) -> Call | Response:
        del request
        model = _str(body.get("model"))
        messages = _list(body.get("messages"))
        if not model:
            return self.bad_request("you must provide a model parameter")
        if not messages:
            return self.bad_request("'messages' must contain at least one message")
        problem = self._check(body)
        if problem is not None:
            return problem
        response_format = _dict(body.get("response_format"))
        schema: Schema | None = None
        if response_format.get("type") == "json_schema":
            spec = _dict(response_format.get("json_schema"))
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", _str(spec.get("name"))):
                return self.bad_request("response_format.json_schema.name is missing or invalid")
            schema = _dict(spec.get("schema"))
        elif response_format.get("type") == "json_object":
            schema = _JSON_MODE
        return Call(
            model,
            _message_text(messages),
            schema,
            body.get("stream") is True,
            rid,
            include_usage=_dict(body.get("stream_options")).get("include_usage") is True,
        )

    def bad_request(self, message: str) -> Response:
        return self._error(400, message, kind="invalid_request_error")

    def missing(self, model: str) -> Response:
        return self._error(
            404,
            f"The model `{model}` does not exist or you do not have access to it.",
            kind="invalid_request_error",
            code="model_not_found",
        )

    def rate_limited(self) -> Response:
        return self._error(
            429,
            "Rate limit reached for requests. Please try again shortly.",
            kind="requests",
            code="rate_limit_exceeded",
            headers={"retry-after": "0", "x-ratelimit-remaining-requests": "0"},
        )

    def server_error(self) -> Response:
        return self._error(
            500, "The server had an error while processing your request.", kind="server_error"
        )

    def refusal(self, call: Call) -> Response:
        answer = Answer("", _tokens(call.prompt), _tokens(_REFUSAL_TEXT))
        if not call.stream:
            return JSONResponse(self._completion(call, answer, refusal=_REFUSAL_TEXT))
        deltas: list[dict[str, object]] = [{"role": "assistant", "content": None, "refusal": ""}]
        deltas += [{"refusal": piece} for piece in _pieces(_REFUSAL_TEXT)]
        return self._chunked(call, answer, deltas)

    def complete(self, call: Call, answer: Answer) -> Response:
        return JSONResponse(self._completion(call, answer), headers=self._ids(call))

    def stream(self, call: Call, answer: Answer) -> Response:
        deltas: list[dict[str, object]] = [{"role": "assistant", "content": "", "refusal": None}]
        deltas += [{"content": piece} for piece in _pieces(answer.text)]
        return self._chunked(call, answer, deltas)

    # ------------------------------------------------------------------ hooks for OpenRouter

    def _unauthenticated(self) -> Response:
        return self._error(
            401,
            "You didn't provide an API key. You need to provide your API key in an "
            "Authorization header using Bearer auth (i.e. Authorization: Bearer YOUR_KEY).",
            kind="invalid_request_error",
        )

    def _check(self, body: dict[str, object]) -> Response | None:
        """Reject the parameters current reasoning models reject."""
        if "max_tokens" in body:
            return self._error(
                400,
                "Unsupported parameter: 'max_tokens' is not supported with this model. "
                "Use 'max_completion_tokens' instead.",
                kind="invalid_request_error",
                code="unsupported_parameter",
                param="max_tokens",
            )
        temperature = body.get("temperature")
        if temperature is not None and temperature != 1:
            return self._error(
                400,
                f"Unsupported value: 'temperature' does not support {temperature} with this "
                "model. Only the default (1) value is supported.",
                kind="invalid_request_error",
                code="unsupported_value",
                param="temperature",
            )
        return None

    def _completion(
        self, call: Call, answer: Answer, *, refusal: str | None = None
    ) -> dict[str, object]:
        message: dict[str, object] = {
            "role": "assistant",
            "content": None if refusal else answer.text,
            "refusal": refusal,
            "annotations": [],
        }
        return {
            "id": f"chatcmpl-mock{call.rid}",
            "object": "chat.completion",
            "created": _created(),
            "model": call.model,
            "choices": [
                {"index": 0, "message": message, "logprobs": None, "finish_reason": "stop"}
            ],
            "usage": self._usage(answer),
            "system_fingerprint": "fp_mock",
        }

    def _prelude(self) -> list[str]:
        return []

    def _error(
        self,
        status: int,
        message: str,
        *,
        kind: str,
        code: str | None = None,
        param: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        error = {"message": message, "type": kind, "param": param, "code": code}
        return JSONResponse({"error": error}, status, headers=headers)

    # ------------------------------------------------------------------ helpers

    def _chunked(
        self, call: Call, answer: Answer, deltas: Sequence[dict[str, object]]
    ) -> StreamingResponse:
        def chunk(choices: list[object], usage: object = None) -> str:
            body = {
                "id": f"chatcmpl-mock{call.rid}",
                "object": "chat.completion.chunk",
                "created": _created(),
                "model": call.model,
                "system_fingerprint": "fp_mock",
                "choices": choices,
            }
            if call.include_usage:
                body["usage"] = usage
            return _sse(body)

        chunks = self._prelude()
        chunks.extend(
            chunk([{"index": 0, "delta": delta, "logprobs": None, "finish_reason": None}])
            for delta in deltas
        )
        chunks.append(chunk([{"index": 0, "delta": {}, "logprobs": None, "finish_reason": "stop"}]))
        if call.include_usage:
            chunks.append(chunk([], self._usage(answer)))
        chunks.append("data: [DONE]\n\n")
        return _event_stream(chunks)

    @staticmethod
    def _usage(answer: Answer) -> dict[str, object]:
        return {
            "prompt_tokens": answer.input_tokens,
            "completion_tokens": answer.output_tokens,
            "total_tokens": answer.input_tokens + answer.output_tokens,
        }

    @staticmethod
    def _ids(call: Call) -> dict[str, str]:
        return {"x-request-id": f"req_mock{call.rid}"}


class OpenRouter(OpenAI):
    """OpenRouter's OpenAI-compatible endpoint, with its own errors and stream comments."""

    name = "openrouter"

    def missing(self, model: str) -> Response:
        return self._error(400, f"{model} is not a valid model ID", kind="")

    def rate_limited(self) -> Response:
        return self._error(429, "Rate limit exceeded", kind="", headers={"retry-after": "0"})

    def server_error(self) -> Response:
        return self._error(500, "Internal Server Error", kind="")

    def refusal(self, call: Call) -> Response:
        return JSONResponse(
            {
                "error": {
                    "code": 403,
                    "message": f"{call.model} requires moderation; the input was flagged",
                    "metadata": {
                        "reasons": ["mock-refusal"],
                        "flagged_input": call.prompt[:100],
                        "provider_name": "Mock",
                        "model_slug": call.model,
                    },
                }
            },
            403,
        )

    def _unauthenticated(self) -> Response:
        return self._error(401, "No auth credentials found", kind="")

    def _check(self, body: dict[str, object]) -> Response | None:
        del body
        return None

    def _completion(
        self, call: Call, answer: Answer, *, refusal: str | None = None
    ) -> dict[str, object]:
        body = super()._completion(call, answer, refusal=refusal)
        body["id"] = f"gen-mock{call.rid}"
        body["provider"] = "Mock"
        for choice in _list(body.get("choices")):
            if isinstance(choice, dict):
                choice["native_finish_reason"] = "stop"
        return body

    def _prelude(self) -> list[str]:
        return [": OPENROUTER PROCESSING\n\n"]

    def _error(
        self,
        status: int,
        message: str,
        *,
        kind: str,
        code: str | None = None,
        param: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        del kind, code, param
        return JSONResponse(
            {"error": {"code": status, "message": message}}, status, headers=headers
        )


class Gemini:
    """Gemini API v1beta generateContent and streamGenerateContent."""

    name = "gemini"

    def denied(self, request: Request) -> Response | None:
        key = request.headers.get("x-goog-api-key", "") or request.query_params.get("key", "")
        if key.strip():
            return None
        return self._error(
            403,
            "PERMISSION_DENIED",
            "Method doesn't allow unregistered callers (callers without established identity). "
            "Please use API Key or other form of API consumer identity to call this API.",
        )

    def parse(self, request: Request, body: dict[str, object], rid: str) -> Call | Response:
        target = _str(request.path_params.get("target"))
        model, _, method = target.rpartition(":")
        if not model or method not in ("generateContent", "streamGenerateContent"):
            return self._error(404, "NOT_FOUND", f"Method not found: {target}")
        contents = _list(body.get("contents"))
        if not contents:
            return self.bad_request("* GenerateContentRequest.contents: contents is not specified")
        config = _dict(body.get("generationConfig"))
        raw_schema = config.get("responseJsonSchema", config.get("responseSchema"))
        json_mime = config.get("responseMimeType") == "application/json"
        if raw_schema is not None and not json_mime:
            return self.bad_request(
                "* GenerateContentRequest.generation_config.response_mime_type: "
                "a response schema needs responseMimeType application/json"
            )
        schema = (
            _dict(raw_schema) if raw_schema is not None else (_JSON_MODE if json_mime else None)
        )
        return Call(
            model.removeprefix("models/"),
            self._prompt(contents),
            schema,
            method == "streamGenerateContent",
            rid,
            sse=request.query_params.get("alt") == "sse",
        )

    def bad_request(self, message: str) -> Response:
        return self._error(400, "INVALID_ARGUMENT", message)

    def missing(self, model: str) -> Response:
        return self._error(
            404,
            "NOT_FOUND",
            f"models/{model} is not found for API version v1beta, or is not supported for "
            "generateContent. Call ListModels to see the list of available models and their "
            "supported methods.",
        )

    def rate_limited(self) -> Response:
        return self._error(
            429,
            "RESOURCE_EXHAUSTED",
            "Resource has been exhausted (e.g. check quota).",
            [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "0s"}],
        )

    def server_error(self) -> Response:
        return self._error(
            500, "INTERNAL", "An internal error has occurred. Please retry or report the issue."
        )

    def refusal(self, call: Call) -> Response:
        prompt_tokens = _tokens(call.prompt)
        blocked = {
            "promptFeedback": {"blockReason": "SAFETY"},
            "usageMetadata": {"promptTokenCount": prompt_tokens, "totalTokenCount": prompt_tokens},
            "modelVersion": call.model,
            "responseId": f"mock{call.rid}",
        }
        return self._chunks(call, [blocked]) if call.stream else JSONResponse(blocked)

    def complete(self, call: Call, answer: Answer) -> Response:
        return JSONResponse(self._chunk(call, answer, answer.text, final=True))

    def stream(self, call: Call, answer: Answer) -> Response:
        pieces = _pieces(answer.text) or [""]
        chunks = [
            self._chunk(call, answer, piece, final=index == len(pieces) - 1)
            for index, piece in enumerate(pieces)
        ]
        return self._chunks(call, chunks)

    @staticmethod
    def _prompt(contents: Sequence[object]) -> str:
        texts: list[str] = []
        for content in (_dict(item) for item in contents):
            if content.get("role") != "model":
                texts.extend(_str(_dict(part).get("text")) for part in _list(content.get("parts")))
        return "\n".join(text for text in texts if text)

    @staticmethod
    def _chunk(call: Call, answer: Answer, text: str, *, final: bool) -> dict[str, object]:
        candidate: dict[str, object] = {
            "content": {"parts": [{"text": text}], "role": "model"},
            "index": 0,
        }
        usage: dict[str, object] = {
            "promptTokenCount": answer.input_tokens,
            "totalTokenCount": answer.input_tokens,
        }
        if final:
            candidate["finishReason"] = "STOP"
            usage = {
                "promptTokenCount": answer.input_tokens,
                "candidatesTokenCount": answer.output_tokens,
                "thoughtsTokenCount": _THOUGHT_TOKENS,
                "totalTokenCount": answer.input_tokens + answer.output_tokens + _THOUGHT_TOKENS,
            }
        return {
            "candidates": [candidate],
            "usageMetadata": usage,
            "modelVersion": call.model,
            "responseId": f"mock{call.rid}",
        }

    @staticmethod
    def _chunks(call: Call, chunks: Sequence[dict[str, object]]) -> Response:
        if not call.sse:
            return JSONResponse(list(chunks))
        return _event_stream(
            [f"data: {json.dumps(chunk, ensure_ascii=False)}\r\n\r\n" for chunk in chunks]
        )

    @staticmethod
    def _error(
        status: int, rpc_status: str, message: str, details: list[object] | None = None
    ) -> Response:
        error: dict[str, object] = {"code": status, "message": message, "status": rpc_status}
        if details:
            error["details"] = details
        return JSONResponse({"error": error}, status)


class Ollama:
    """Ollama /api/chat (keyless)."""

    name = "ollama"

    def denied(self, request: Request) -> Response | None:
        del request
        return None

    def parse(self, request: Request, body: dict[str, object], rid: str) -> Call | Response:
        del request
        model = _str(body.get("model"))
        if not model:
            return self.bad_request("model is required")
        messages = _list(body.get("messages"))
        output = body.get("format")
        schema: Schema | None = _dict(output) if isinstance(output, dict) else None
        if output == "json":
            schema = _JSON_MODE
        # Ollama streams unless the request says "stream": false.
        return Call(model, _message_text(messages), schema, body.get("stream") is not False, rid)

    def bad_request(self, message: str) -> Response:
        return JSONResponse({"error": message}, 400)

    def missing(self, model: str) -> Response:
        return JSONResponse({"error": f'model "{model}" not found, try pulling it first'}, 404)

    def rate_limited(self) -> Response:
        return JSONResponse({"error": "too many requests"}, 429, headers={"retry-after": "0"})

    def server_error(self) -> Response:
        return JSONResponse({"error": "an error was encountered while running the model"}, 500)

    def refusal(self, call: Call) -> Response:
        answer = Answer(_REFUSAL_TEXT, _tokens(call.prompt), _tokens(_REFUSAL_TEXT))
        return self.stream(call, answer) if call.stream else self.complete(call, answer)

    def complete(self, call: Call, answer: Answer) -> Response:
        return JSONResponse(self._line(call, answer, answer.text, done=True))

    def stream(self, call: Call, answer: Answer) -> Response:
        lines = [self._line(call, answer, piece, done=False) for piece in _pieces(answer.text)]
        lines.append(self._line(call, answer, "", done=True))
        return StreamingResponse(
            _emit([json.dumps(line, ensure_ascii=False) + "\n" for line in lines]),
            media_type="application/x-ndjson",
        )

    @staticmethod
    def _line(call: Call, answer: Answer, text: str, *, done: bool) -> dict[str, object]:
        line: dict[str, object] = {
            "model": call.model,
            "created_at": _now(),
            "message": {"role": "assistant", "content": text},
            "done": done,
        }
        if done:
            line.update(
                {
                    "done_reason": "stop",
                    "total_duration": 0,
                    "load_duration": 0,
                    "prompt_eval_count": answer.input_tokens,
                    "prompt_eval_duration": 0,
                    "eval_count": answer.output_tokens,
                    "eval_duration": 0,
                }
            )
        return line


# --------------------------------------------------------------------------- routes


class MockLLM:
    """The five providers' endpoints; the *-once fault memory belongs to one instance."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._failed: set[tuple[str, str, str]] = set()

    def endpoint(self, dialect: Dialect) -> Callable[[Request], Awaitable[Response]]:
        async def handle(request: Request) -> Response:
            return await self._handle(dialect, request)

        return handle

    def _first(self, dialect: Dialect, model: str, fault: str) -> bool:
        key = (dialect.name, model, fault)
        with self._lock:
            if key in self._failed:
                return False
            self._failed.add(key)
            return True

    async def _handle(self, dialect: Dialect, request: Request) -> Response:
        denied = dialect.denied(request)
        if denied is not None:
            return denied
        raw = await request.body()
        try:
            body = json.loads(raw)
        except ValueError:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
            return dialect.bad_request("the request body is not valid JSON")
        if not isinstance(body, dict):
            return dialect.bad_request("the request body must be a JSON object")
        call = dialect.parse(request, body, hashlib.sha256(raw).hexdigest()[:24])
        if isinstance(call, Response):
            return call
        model = call.model
        if MISSING in model:
            return dialect.missing(model)
        if RATE_LIMIT_ONCE in model and self._first(dialect, model, RATE_LIMIT_ONCE):
            return dialect.rate_limited()
        if SERVER_ERROR_ONCE in model and self._first(dialect, model, SERVER_ERROR_ONCE):
            return dialect.server_error()
        if SLOW in model:
            slow_s: float = getattr(request.app.state, "slow_s", DEFAULT_SLOW_S)
            await asyncio.sleep(slow_s)
        if REFUSAL in model:
            return dialect.refusal(call)
        data_dir: Path | None = getattr(request.app.state, "data_dir", None)
        answer = compose(call, data_dir)
        return dialect.stream(call, answer) if call.stream else dialect.complete(call, answer)


def routes() -> list[BaseRoute]:
    """POST endpoints of the five providers, each under its own prefix."""
    mock = MockLLM()
    return [
        Route("/anthropic/v1/messages", mock.endpoint(Anthropic()), methods=["POST"]),
        Route("/openai/v1/chat/completions", mock.endpoint(OpenAI()), methods=["POST"]),
        Route("/openrouter/v1/chat/completions", mock.endpoint(OpenRouter()), methods=["POST"]),
        Route("/gemini/v1beta/models/{target}", mock.endpoint(Gemini()), methods=["POST"]),
        Route("/ollama/api/chat", mock.endpoint(Ollama()), methods=["POST"]),
    ]
