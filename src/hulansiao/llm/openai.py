"""OpenAI Chat Completions adapter over raw HTTP; OpenRouter reuses it with its own dialect.

Wire format per the Chat Completions API reference:

* POST {base}/v1/chat/completions with ``Authorization: Bearer <key>``.
* The system prompt is a ``developer`` message, which replaces ``system`` on current models.
* ``max_completion_tokens`` (``max_tokens`` is deprecated and rejected by reasoning models)
  and no ``temperature``, which current reasoning models reject unless left at the default.
* Structured output: ``response_format: {type: json_schema, json_schema: {name, strict, schema}}``.
* Images are ``image_url`` content parts carrying a base64 ``data:`` URL.
* Streaming is SSE: ``choices[].delta.content`` chunks, a usage-only chunk requested with
  ``stream_options.include_usage``, then ``data: [DONE]``.
* ``message.refusal`` and ``finish_reason: content_filter`` raise LLMRefusalError; a 429 with
  ``insufficient_quota`` is an empty account, so it is not retried.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Final

from hulansiao.core.errors import LLMError
from hulansiao.core.ports import LLMMessage, LLMRequest, LLMResponse, LLMUsage
from hulansiao.llm.base import (
    QUOTA_CODES,
    ErrorDetail,
    HttpCaller,
    HttpOptions,
    ProviderInfo,
    as_dict,
    as_int,
    as_list,
    as_str,
    client_repr,
    iter_sse,
    require_key,
)

#: Name of the structured-output schema (letters, digits, '_' and '-'; at most 64 characters).
SCHEMA_NAME: Final = "hulansiao_response"
#: In-stream error codes or types mapped to the HTTP status they stand for.
_STREAM_ERROR_STATUS: Final = {
    "rate_limit_exceeded": 429,
    "insufficient_quota": 429,
    "server_error": 500,
    "server_is_overloaded": 503,
    "invalid_request_error": 400,
}


@dataclass(frozen=True)
class ChatDialect:
    """The differences between OpenAI-compatible chat endpoints that matter here."""

    info: ProviderInfo
    system_role: str
    max_tokens_field: str
    #: Send LLMRequest.temperature on free-text requests (structured requests never do).
    temperature: bool
    #: Route structured requests only to endpoints that honour every parameter.
    require_parameters: bool
    #: HTTP 403 is a moderation block rather than a key problem.
    moderation_403: bool
    #: Extra request headers; they name the project only, never user data.
    headers: Mapping[str, str] = field(default_factory=dict)


OPENAI: Final = ChatDialect(
    info=ProviderInfo("openai", "OpenAI", "OPENAI_API_KEY"),
    system_role="developer",
    max_tokens_field="max_completion_tokens",
    temperature=False,
    require_parameters=False,
    moderation_403=False,
)


def chat_error_detail(dialect: ChatDialect) -> Callable[[int, object], ErrorDetail]:
    """Parser for ``{"error": {"message", "type", "code", "metadata"}}`` bodies."""

    def detail(status: int, body: object) -> ErrorDetail:
        error = as_dict(as_dict(body).get("error"))
        message = as_str(error.get("message")) or (body if isinstance(body, str) else "")
        raw_code = error.get("code")
        code = raw_code if isinstance(raw_code, str) else as_str(error.get("type"))
        refusal = dialect.moderation_403 and status == 403
        reasons = [
            as_str(reason)
            for reason in as_list(as_dict(error.get("metadata")).get("reasons"))
            if as_str(reason)
        ]
        if refusal and reasons:
            message = f"{message} (flagged: {', '.join(reasons)})"
        return ErrorDetail(
            message=message,
            code=code,
            refusal=refusal,
            retryable=False if code in QUOTA_CODES else None,
        )

    return detail


def _message(message: LLMMessage) -> dict[str, object]:
    if not message.images or message.role != "user":
        return {"role": message.role, "content": message.text}
    parts: list[dict[str, object]] = []
    if message.text:
        parts.append({"type": "text", "text": message.text})
    parts.extend(
        {"type": "image_url", "image_url": {"url": f"data:{image.mime};base64,{image.data_b64}"}}
        for image in message.images
    )
    return {"role": "user", "content": parts}


class OpenAIClient:
    """LLMClient for OpenAI Chat Completions (and, through a dialect, compatible routers)."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None,
        base_url: str = "https://api.openai.com",
        options: HttpOptions | None = None,
        dialect: ChatDialect = OPENAI,
    ) -> None:
        self.provider = dialect.info.name
        self.model = model
        self._dialect = dialect
        self._base = base_url.rstrip("/")
        self._key = require_key(dialect.info, api_key)
        self._detail = chat_error_detail(dialect)
        self._http = HttpCaller(
            dialect.info, model=model, key=self._key, error_detail=self._detail, options=options
        )

    def close(self) -> None:
        """Close the HTTP connections; the client cannot be used afterwards."""
        self._http.close()

    def __repr__(self) -> str:
        return client_repr(type(self).__name__, self.model, self._base, self._key)

    def complete(self, request: LLMRequest) -> LLMResponse:
        data = as_dict(
            self._http.post_json(
                self._url(), self._headers(stream=False), self._payload(request, stream=False)
            )
        )
        choices = as_list(data.get("choices"))
        if "error" in data and not choices:
            raise self._in_band(data)
        if not choices:
            raise self._http.bad_response("the response has no choices")
        choice = as_dict(choices[0])
        message = as_dict(choice.get("message"))
        finish = as_str(choice.get("finish_reason"))
        refusal = as_str(message.get("refusal"))
        if refusal:
            raise self._http.refused(refusal)
        if finish == "content_filter":
            raise self._http.refused("finish_reason content_filter")
        usage = as_dict(data.get("usage"))
        return LLMResponse(
            text=as_str(message.get("content")),
            provider=self.provider,
            model=as_str(data.get("model")) or self.model,
            usage=LLMUsage(
                input_tokens=as_int(usage.get("prompt_tokens")),
                output_tokens=as_int(usage.get("completion_tokens")),
            ),
            finish_reason=finish,
        )

    def stream(self, request: LLMRequest) -> Iterator[str]:
        payload = self._payload(request, stream=True)
        with self._http.post_stream(self._url(), self._headers(stream=True), payload) as response:
            refusal: list[str] = []
            ended = False
            for event in iter_sse(self._http.lines(response)):
                if event.data.strip() == "[DONE]":
                    ended = True
                    break
                data = self._http.event_json(event.data)
                if "error" in data:
                    raise self._in_band(data)
                for choice in (as_dict(item) for item in as_list(data.get("choices"))):
                    delta = as_dict(choice.get("delta"))
                    text = as_str(delta.get("content"))
                    if text:
                        yield text
                    refusal.append(as_str(delta.get("refusal")))
                    finish = as_str(choice.get("finish_reason"))
                    if finish == "content_filter":
                        raise self._http.refused("finish_reason content_filter")
                    ended = ended or bool(finish)
            if any(refusal):
                raise self._http.refused("".join(refusal))
            if not ended:
                raise self._http.bad_response("the stream ended before [DONE]")

    # ------------------------------------------------------------------ helpers

    def _url(self) -> str:
        return f"{self._base}/v1/chat/completions"

    def _headers(self, *, stream: bool) -> dict[str, str]:
        return {
            "authorization": f"Bearer {self._key.reveal()}",
            "accept": "text/event-stream" if stream else "application/json",
            **self._dialect.headers,
        }

    def _payload(self, request: LLMRequest, *, stream: bool) -> dict[str, object]:
        dialect = self._dialect
        messages: list[dict[str, object]] = []
        if request.system:
            messages.append({"role": dialect.system_role, "content": request.system})
        messages.extend(_message(message) for message in request.messages)
        payload: dict[str, object] = {
            "model": self.model,
            "messages": messages,
            dialect.max_tokens_field: request.max_tokens,
        }
        if request.json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": SCHEMA_NAME,
                    "strict": True,
                    "schema": dict(request.json_schema),
                },
            }
            if dialect.require_parameters:
                payload["provider"] = {"require_parameters": True}
        elif dialect.temperature:
            payload["temperature"] = request.temperature
        if stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
        return payload

    def _in_band(self, data: dict[str, object]) -> LLMError:
        error = as_dict(data.get("error"))
        raw_code = error.get("code")
        if isinstance(raw_code, int) and 400 <= raw_code <= 599:
            status = raw_code
        else:
            status = _STREAM_ERROR_STATUS.get(as_str(raw_code) or as_str(error.get("type")), 500)
        return self._http.fail(status, self._detail(status, data), in_band=True)
