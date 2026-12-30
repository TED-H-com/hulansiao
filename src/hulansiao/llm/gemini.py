"""Google Gemini API adapter (generativelanguage.googleapis.com, v1beta) over raw HTTP.

* POST {base}/v1beta/models/{model}:generateContent; streaming uses
  ``:streamGenerateContent?alt=sse``. The key travels in the ``x-goog-api-key`` header,
  never in the URL.
* ``systemInstruction`` carries the system prompt; ``contents[].parts`` carry text and
  ``inlineData`` images; assistant turns use the role ``model``.
* Structured output: ``generationConfig.responseMimeType: application/json`` with the JSON
  Schema in ``generationConfig.responseJsonSchema``. No ``temperature``: current models ignore
  it and the documentation recommends leaving it out.
* Parts flagged ``thought: true`` are reasoning summaries and are skipped.
* ``promptFeedback.blockReason`` or a blocking ``finishReason`` raise LLMRefusalError.
* Errors use the Google RPC shape ``{"error": {"code", "message", "status", "details"}}``;
  a 400 whose ErrorInfo reason is API_KEY_INVALID is a key problem, and a RetryInfo detail
  gives the delay before a retry.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Final
from urllib.parse import quote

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

INFO: Final = ProviderInfo("gemini", "Gemini", "GEMINI_API_KEY")
_BLOCKED_FINISH: Final = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "PROHIBITED_CONTENT",
        "BLOCKLIST",
        "SPII",
        "IMAGE_SAFETY",
        "LANGUAGE",
    }
)
_FINISH: Final = {"STOP": "stop", "MAX_TOKENS": "length"}
_DURATION: Final = re.compile(r"^\s*(\d+(?:\.\d+)?)s\s*$")


def _duration_s(value: str) -> float | None:
    match = _DURATION.match(value)
    return float(match.group(1)) if match else None


def error_detail(status: int, body: object) -> ErrorDetail:
    """Message, RPC status and retry delay from a Google RPC error body."""
    del status
    first = as_dict(body[0]) if isinstance(body, list) and body else as_dict(body)
    error = as_dict(first.get("error"))
    message = as_str(error.get("message")) or (body if isinstance(body, str) else "")
    code = as_str(error.get("status"))
    retry_after: float | None = None
    for item in (as_dict(detail) for detail in as_list(error.get("details"))):
        kind = as_str(item.get("@type"))
        if kind.endswith("google.rpc.ErrorInfo") and item.get("reason") == "API_KEY_INVALID":
            code = "API_KEY_INVALID"
        elif kind.endswith("google.rpc.RetryInfo"):
            retry_after = _duration_s(as_str(item.get("retryDelay")))
    return ErrorDetail(message=message, code=code, retry_after_s=retry_after)


def _parts(message: LLMMessage) -> list[dict[str, object]]:
    parts: list[dict[str, object]] = [
        {"inlineData": {"mimeType": image.mime, "data": image.data_b64}} for image in message.images
    ]
    if message.text or not parts:
        parts.append({"text": message.text})
    return parts


class GeminiClient:
    """LLMClient for the Gemini API."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None,
        base_url: str = "https://generativelanguage.googleapis.com",
        options: HttpOptions | None = None,
    ) -> None:
        self.provider = INFO.name
        self.model = model
        self._base = base_url.rstrip("/")
        self._model_path = quote(model.removeprefix("models/"), safe="-._")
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
                self._url("generateContent"), self._headers(stream=False), self._payload(request)
            )
        )
        text, finish = self._read(data)
        if not as_list(data.get("candidates")):
            raise self._http.bad_response("the response has no candidates")
        usage = as_dict(data.get("usageMetadata"))
        return LLMResponse(
            text=text,
            provider=self.provider,
            model=as_str(data.get("modelVersion")) or self.model,
            usage=LLMUsage(
                input_tokens=as_int(usage.get("promptTokenCount")),
                output_tokens=as_int(usage.get("candidatesTokenCount"))
                + as_int(usage.get("thoughtsTokenCount")),
            ),
            finish_reason=_FINISH.get(finish, finish.lower()),
        )

    def stream(self, request: LLMRequest) -> Iterator[str]:
        url = self._url("streamGenerateContent") + "?alt=sse"
        payload = self._payload(request)
        with self._http.post_stream(url, self._headers(stream=True), payload) as response:
            finished = False
            for event in iter_sse(self._http.lines(response)):
                text, finish = self._read(self._http.event_json(event.data))
                if text:
                    yield text
                finished = finished or bool(finish)
            if not finished:
                raise self._http.bad_response("the stream ended without a finishReason")

    # ------------------------------------------------------------------ helpers

    def _url(self, method: str) -> str:
        return f"{self._base}/v1beta/models/{self._model_path}:{method}"

    def _headers(self, *, stream: bool) -> dict[str, str]:
        return {
            "x-goog-api-key": self._key.reveal(),
            "accept": "text/event-stream" if stream else "application/json",
        }

    @staticmethod
    def _payload(request: LLMRequest) -> dict[str, object]:
        config: dict[str, object] = {"maxOutputTokens": request.max_tokens}
        if request.json_schema is not None:
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = dict(request.json_schema)
        payload: dict[str, object] = {
            "contents": [
                {
                    "role": "model" if message.role == "assistant" else "user",
                    "parts": _parts(message),
                }
                for message in request.messages
            ],
            "generationConfig": config,
        }
        if request.system:
            payload["systemInstruction"] = {"parts": [{"text": request.system}]}
        return payload

    def _read(self, data: dict[str, object]) -> tuple[str, str]:
        """Text and finishReason of one response (or stream chunk); raises on blocks."""
        if "error" in data:
            raise self._in_band(data)
        candidates = as_list(data.get("candidates"))
        blocked = as_str(as_dict(data.get("promptFeedback")).get("blockReason"))
        if blocked and not candidates:
            raise self._http.refused(f"promptFeedback.blockReason {blocked}")
        if not candidates:
            return "", ""
        candidate = as_dict(candidates[0])
        parts = (as_dict(part) for part in as_list(as_dict(candidate.get("content")).get("parts")))
        text = "".join(as_str(part.get("text")) for part in parts if not part.get("thought"))
        finish = as_str(candidate.get("finishReason"))
        if finish in _BLOCKED_FINISH:
            raise self._http.refused(f"finishReason {finish}")
        return text, finish

    def _in_band(self, data: dict[str, object]) -> LLMError:
        code = as_dict(data.get("error")).get("code")
        status = code if isinstance(code, int) and 400 <= code <= 599 else 500
        return self._http.fail(status, error_detail(status, data), in_band=True)
