"""Ollama adapter (a local or self-hosted server, keyless) over raw HTTP.

* POST {base}/api/chat with ``messages`` (the system prompt first), images as raw base64
  strings in ``images``, and ``options.temperature`` / ``options.num_predict`` (output cap).
* Structured output passes the JSON Schema itself as ``format``.
* ``stream: false`` returns one object; streaming is NDJSON, one object per line, ending with
  ``done: true`` and a ``done_reason``. A line carrying ``error`` raises.
* ``message.thinking`` (reasoning models) is skipped; only ``message.content`` is returned.
* A base URL without a scheme (OLLAMA_HOST style, e.g. ``0.0.0.0:11434``) is completed the
  way the Ollama CLI does: ``http://``, port 11434, and 0.0.0.0 dialled as 127.0.0.1.
* An API key, when one is given, is sent as a bearer token (servers behind an auth proxy).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Final

import httpx

from hulansiao.core.errors import LLMError
from hulansiao.core.ports import LLMMessage, LLMRequest, LLMResponse, LLMUsage
from hulansiao.llm.base import (
    ErrorDetail,
    HttpCaller,
    HttpOptions,
    ProviderInfo,
    as_dict,
    as_int,
    as_str,
    client_repr,
    secret_or_none,
)

DEFAULT_PORT: Final = 11434
INFO: Final = ProviderInfo(
    "ollama",
    "Ollama",
    None,
    start_hint="Start Ollama (`ollama serve`) or point HULANSIAO_OLLAMA_BASE_URL (or "
    "OLLAMA_HOST) at a running server.",
    install_hint="Run `ollama pull {model}` on the Ollama host, or set HULANSIAO_OLLAMA_MODEL "
    "to an installed model.",
)


def normalise_base(url: str) -> str:
    """http(s)://host:port for a base URL or an OLLAMA_HOST value such as 0.0.0.0:11434."""
    raw = url.strip().rstrip("/")
    has_scheme = "://" in raw
    try:
        parsed = httpx.URL(raw if has_scheme else f"http://{raw}")
    except httpx.InvalidURL:
        return raw
    host = parsed.host or "127.0.0.1"
    if host == "0.0.0.0":  # noqa: S104 - a bind-all address is dialled as loopback
        host = "127.0.0.1"
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port if parsed.port is not None else (None if has_scheme else DEFAULT_PORT)
    netloc = f"{host}:{port}" if port is not None else host
    return f"{parsed.scheme}://{netloc}{parsed.path.rstrip('/')}"


def error_detail(status: int, body: object) -> ErrorDetail:
    """Message from an ``{"error": "..."}`` body."""
    del status
    message = as_str(as_dict(body).get("error")) or (body if isinstance(body, str) else "")
    return ErrorDetail(message=message)


def _message(message: LLMMessage) -> dict[str, object]:
    entry: dict[str, object] = {"role": message.role, "content": message.text}
    if message.images:
        entry["images"] = [image.data_b64 for image in message.images]
    return entry


class OllamaClient:
    """LLMClient for an Ollama server."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        base_url: str = f"http://127.0.0.1:{DEFAULT_PORT}",
        options: HttpOptions | None = None,
    ) -> None:
        self.provider = INFO.name
        self.model = model
        self._base = normalise_base(base_url)
        self._key = secret_or_none(api_key)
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
            self._http.post_json(self._url(), self._headers(), self._payload(request, stream=False))
        )
        if "error" in data:
            raise self._in_band(data)
        return LLMResponse(
            text=as_str(as_dict(data.get("message")).get("content")),
            provider=self.provider,
            model=as_str(data.get("model")) or self.model,
            usage=LLMUsage(
                input_tokens=as_int(data.get("prompt_eval_count")),
                output_tokens=as_int(data.get("eval_count")),
            ),
            finish_reason=as_str(data.get("done_reason")),
        )

    def stream(self, request: LLMRequest) -> Iterator[str]:
        payload = self._payload(request, stream=True)
        with self._http.post_stream(self._url(), self._headers(), payload) as response:
            done = False
            for line in self._http.lines(response):
                if not line.strip():
                    continue
                data = self._http.event_json(line)
                if "error" in data:
                    raise self._in_band(data)
                text = as_str(as_dict(data.get("message")).get("content"))
                if text:
                    yield text
                if data.get("done") is True:
                    done = True
                    break
            if not done:
                raise self._http.bad_response("the stream ended before done: true")

    # ------------------------------------------------------------------ helpers

    def _url(self) -> str:
        return f"{self._base}/api/chat"

    def _headers(self) -> dict[str, str]:
        headers = {"accept": "application/json"}
        if self._key is not None:
            headers["authorization"] = f"Bearer {self._key.reveal()}"
        return headers

    def _payload(self, request: LLMRequest, *, stream: bool) -> dict[str, object]:
        messages: list[dict[str, object]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.extend(_message(message) for message in request.messages)
        payload: dict[str, object] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "options": {"temperature": request.temperature, "num_predict": request.max_tokens},
        }
        if request.json_schema is not None:
            payload["format"] = dict(request.json_schema)
        return payload

    def _in_band(self, data: dict[str, object]) -> LLMError:
        return self._http.bad_response(f"the server reported: {error_detail(200, data).message}")
