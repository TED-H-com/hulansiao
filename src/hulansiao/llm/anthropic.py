"""Anthropic Messages API adapter over raw HTTP (the official SDK is not a dependency).

Wire format per the Messages API reference for ``anthropic-version: 2026-10-21``:

* POST {base}/v1/messages with ``x-api-key`` and ``anthropic-version`` headers.
* The system prompt is the top-level ``system`` field; images are base64 ``image`` content
  blocks placed before the text block of the same message.
* Structured output uses ``output_config.format`` with ``type: json_schema``.
* No ``temperature``: that API version rejects sampling parameters on every model.
* Current models think before they answer, so the response can start with ``thinking``
  blocks; only ``text`` blocks are returned. ``stop_reason: refusal`` raises LLMRefusalError.
* Streaming is SSE: text arrives in ``content_block_delta`` events with ``text_delta``;
  ``ping``, thinking deltas and unknown event types are ignored; ``event: error`` raises.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Final

from hulansiao.core.errors import LLMError
from hulansiao.core.ports import LLMMessage, LLMRequest, LLMResponse, LLMUsage
from hulansiao.llm.base import (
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

API_VERSION: Final = "2026-10-21"
INFO: Final = ProviderInfo("anthropic", "Anthropic", "ANTHROPIC_API_KEY")

#: Error types the Messages API reports (also inside a stream), mapped to their HTTP status.
_ERROR_STATUS: Final = {
    "invalid_request_error": 400,
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "rate_limit_error": 429,
    "api_error": 500,
    "timeout_error": 504,
    "overloaded_error": 529,
}
_FINISH: Final = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
}


def error_detail(status: int, body: object) -> ErrorDetail:
    """Message and type from ``{"type": "error", "error": {"type": ..., "message": ...}}``."""
    del status
    error = as_dict(as_dict(body).get("error"))
    message = as_str(error.get("message")) or (body if isinstance(body, str) else "")
    return ErrorDetail(message=message, code=as_str(error.get("type")))


def _content(message: LLMMessage) -> list[dict[str, object]]:
    blocks: list[dict[str, object]] = [
        {
            "type": "image",
            "source": {"type": "base64", "media_type": image.mime, "data": image.data_b64},
        }
        for image in message.images
    ]
    if message.text or not blocks:
        blocks.append({"type": "text", "text": message.text})
    return blocks


class AnthropicClient:
    """LLMClient for the Anthropic Messages API."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None,
        base_url: str = "https://api.anthropic.com",
        options: HttpOptions | None = None,
    ) -> None:
        self.provider = INFO.name
        self.model = model
        self._base = base_url.rstrip("/")
        self._key = require_key(INFO, api_key)
        self._http = HttpCaller(
            INFO, model=model, key=self._key, error_detail=error_detail, options=options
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
        blocks = [as_dict(block) for block in as_list(data.get("content"))]
        text = "".join(as_str(b.get("text")) for b in blocks if b.get("type") == "text")
        stop = as_str(data.get("stop_reason"))
        if stop == "refusal":
            raise self._http.refused(self._refusal_reason(data))
        usage = as_dict(data.get("usage"))
        return LLMResponse(
            text=text,
            provider=self.provider,
            model=as_str(data.get("model")) or self.model,
            usage=LLMUsage(
                input_tokens=as_int(usage.get("input_tokens"))
                + as_int(usage.get("cache_creation_input_tokens"))
                + as_int(usage.get("cache_read_input_tokens")),
                output_tokens=as_int(usage.get("output_tokens")),
            ),
            finish_reason=_FINISH.get(stop, stop),
        )

    def stream(self, request: LLMRequest) -> Iterator[str]:
        payload = self._payload(request, stream=True)
        with self._http.post_stream(self._url(), self._headers(stream=True), payload) as response:
            stop = ""
            finished = False
            for event in iter_sse(self._http.lines(response)):
                if event.event == "ping":
                    continue
                data = self._http.event_json(event.data)
                kind = as_str(data.get("type")) or event.event
                if kind == "error":
                    raise self._in_band(data)
                if kind == "content_block_start":
                    block = as_dict(data.get("content_block"))
                    if block.get("type") == "text" and as_str(block.get("text")):
                        yield as_str(block.get("text"))
                elif kind == "content_block_delta":
                    delta = as_dict(data.get("delta"))
                    if delta.get("type") == "text_delta" and as_str(delta.get("text")):
                        yield as_str(delta.get("text"))
                elif kind == "message_delta":
                    stop = as_str(as_dict(data.get("delta")).get("stop_reason")) or stop
                    if stop == "refusal":
                        raise self._http.refused(self._refusal_reason(data))
                elif kind == "message_stop":
                    finished = True
                    break
            if not finished:
                raise self._http.bad_response("the stream ended before message_stop")

    # ------------------------------------------------------------------ helpers

    def _url(self) -> str:
        return f"{self._base}/v1/messages"

    def _headers(self, *, stream: bool) -> dict[str, str]:
        return {
            "x-api-key": self._key.reveal(),
            "anthropic-version": API_VERSION,
            "accept": "text/event-stream" if stream else "application/json",
        }

    def _payload(self, request: LLMRequest, *, stream: bool) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": self.model,
            "max_tokens": request.max_tokens,
            "messages": [
                {"role": message.role, "content": _content(message)} for message in request.messages
            ],
        }
        if request.system:
            payload["system"] = request.system
        if request.json_schema is not None:
            payload["output_config"] = {
                "format": {"type": "json_schema", "schema": dict(request.json_schema)}
            }
        if stream:
            payload["stream"] = True
        return payload

    def _in_band(self, data: dict[str, object]) -> LLMError:
        detail = error_detail(0, data)
        status = _ERROR_STATUS.get(detail.code, 500)
        return self._http.fail(status, detail, in_band=True)

    @staticmethod
    def _refusal_reason(data: dict[str, object]) -> str:
        details = as_dict(data.get("stop_details")) or as_dict(
            as_dict(data.get("delta")).get("stop_details")
        )
        category = as_str(details.get("category"))
        explanation = as_str(details.get("explanation"))
        parts = [part for part in (category, explanation) if part]
        return "; ".join(parts) or "stop_reason refusal"
