"""Shared HTTP machinery for the provider adapters.

* Timeouts: a connect timeout plus a per-read timeout sized for LLM answers, which can take
  minutes when a model reasons before it writes.
* Retries: exponential backoff with jitter on 408/409/429/5xx/529 and on connection or timeout
  failures, honouring Retry-After / retry-after-ms (capped) and x-should-retry, inside an
  overall deadline. A stream is only retried before its body is consumed.
* Errors: every HTTP failure becomes one of the LLMError subclasses in hulansiao.llm.errors,
  with a hint naming the setting to check.
* Key hygiene: keys live in a Secret (repr-safe), travel only in request headers (never in a
  URL), and are scrubbed from every upstream message before it reaches an exception or a log.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Final

import httpx

from hulansiao import __version__
from hulansiao.core.errors import ConfigError, LLMError
from hulansiao.llm.errors import (
    LLMAuthError,
    LLMModelNotFoundError,
    LLMQuotaError,
    LLMRateLimitError,
    LLMRefusalError,
    LLMRequestError,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)

logger = logging.getLogger("hulansiao.llm")

DEFAULT_TIMEOUT_S: Final = 300.0
DEFAULT_CONNECT_TIMEOUT_S: Final = 10.0
RETRYABLE_STATUS: Final = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
#: Provider error codes (lower-cased) meaning the key itself was rejected.
AUTH_CODES: Final = frozenset(
    {
        "authentication_error",
        "permission_error",
        "invalid_api_key",
        "api_key_invalid",
        "unauthenticated",
        "permission_denied",
    }
)
#: Provider error codes meaning the account is out of credit; retrying cannot help.
QUOTA_CODES: Final = frozenset(
    {"billing_error", "insufficient_quota", "credit_balance_exhausted", "insufficient_credits"}
)
REFUSAL_HINT: Final = (
    "The provider declined this material. The deterministic findings are unaffected; review "
    "the material manually or try another provider with HULANSIAO_LLM."
)
_MESSAGE_LIMIT: Final = 300
_MIN_PLAIN_KEY: Final = 8
_MIN_FRAGMENT_KEY: Final = 16
_ERROR_BODY_LIMIT: Final = 64 * 1024
_MASKED_KEY: Final = re.compile(r"[\w.-]*\*{3,}[\w.-]*")
_SPACE: Final = re.compile(r"\s+")
_RANDOM: Final = secrets.SystemRandom()


class Secret:
    """An API key that never shows up in repr(), str(), logs or tracebacks."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('[redacted]')"

    __str__ = __repr__


@dataclass(frozen=True)
class ProviderInfo:
    """Static facts about a provider, used in error messages and hints."""

    name: str
    label: str
    key_env: str | None
    #: How to start a self-hosted server, shown when it cannot be reached.
    start_hint: str = ""
    #: How to install a missing model on a self-hosted server ("{model}" is substituted).
    install_hint: str = ""

    @property
    def model_env(self) -> str:
        return f"HULANSIAO_{self.name.upper()}_MODEL"

    @property
    def base_env(self) -> str:
        return f"HULANSIAO_{self.name.upper()}_BASE_URL"


@dataclass(frozen=True)
class RetryPolicy:
    """How often, and for how long, transient failures are retried."""

    max_attempts: int = 5
    base_delay_s: float = 1.0
    max_delay_s: float = 30.0
    #: A Retry-After longer than this is not waited for; the error is raised instead.
    max_retry_after_s: float = 60.0
    #: No retry starts once this much time has passed since the first attempt.
    deadline_s: float = 600.0

    def backoff(self, retry: int, jitter: float) -> float:
        """Delay before the given retry (1-based): exponential, capped, up to 25 % shorter."""
        delay = min(self.max_delay_s, self.base_delay_s * 2.0 ** (retry - 1))
        return delay * (1.0 - 0.25 * min(max(jitter, 0.0), 1.0))


@dataclass(frozen=True)
class HttpOptions:
    """Transport, timeouts and retry behaviour. Tests inject a transport and a fake sleep."""

    transport: httpx.BaseTransport | None = None
    timeout_s: float = DEFAULT_TIMEOUT_S
    connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    jitter: Callable[[], float] = _RANDOM.random


@dataclass(frozen=True)
class ErrorDetail:
    """What a provider's error body says, as extracted by the provider module."""

    message: str = ""
    code: str = ""
    retry_after_s: float | None = None
    refusal: bool = False
    #: Overrides the status-based retry decision (e.g. 429 insufficient_quota: never retry).
    retryable: bool | None = None


@dataclass(frozen=True)
class SseEvent:
    event: str
    data: str


def secret_or_none(value: str | None) -> Secret | None:
    stripped = (value or "").strip()
    return Secret(stripped) if stripped else None


def require_key(info: ProviderInfo, api_key: str | None) -> Secret:
    key = secret_or_none(api_key)
    if key is None:
        raise ConfigError(
            f"{info.label} needs an API key",
            hint=f"Set {info.key_env} in the environment or in the per-user .env file.",
        )
    return key


def scrub(text: str, key: Secret | None, limit: int = _MESSAGE_LIMIT) -> str:
    """Upstream text made safe for messages and logs: no key, no masked key, bounded length.

    The whole key is always removed (a key shorter than 8 characters only as a whole word, so
    a mistyped one-letter key does not blank out every message). Providers also echo keys
    partly ("sk-...AbC9"), so on keys of 16 or more characters the first 10 and the last 6
    are removed too, but only when they look random (a digit, or upper and lower case):
    a readable fragment such as "stream" also occurs in ordinary error text.
    """
    if key is not None:
        value = key.reveal()
        if len(value) >= _MIN_PLAIN_KEY:
            text = text.replace(value, "[redacted]")
        else:
            text = re.sub(rf"(?<![\w-]){re.escape(value)}(?![\w-])", "[redacted]", text)
        if len(value) >= _MIN_FRAGMENT_KEY:
            for fragment in (value[:10], value[-6:]):
                if _looks_random(fragment):
                    text = text.replace(fragment, "[redacted]")
    text = _SPACE.sub(" ", _MASKED_KEY.sub("[redacted]", text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _looks_random(fragment: str) -> bool:
    mixed_case = any(c.isupper() for c in fragment) and any(c.islower() for c in fragment)
    return mixed_case or any(c.isdigit() for c in fragment)


def safe_url(url: str) -> str:
    """scheme://host[:port]/path, without credentials, query or fragment."""
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return "(invalid URL)"
    port = f":{parsed.port}" if parsed.port is not None else ""
    return f"{parsed.scheme}://{parsed.host}{port}{parsed.path}"


def client_repr(kind: str, model: str, base_url: str, key: Secret | None) -> str:
    state = "set" if key is not None else "not set"
    return f"{kind}(model={model!r}, base_url={safe_url(base_url)!r}, api_key={state})"


def as_dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def retry_after_s(headers: httpx.Headers) -> float | None:
    """Seconds to wait from retry-after-ms or Retry-After (delta seconds or an HTTP date)."""
    millis = headers.get("retry-after-ms", "").strip()
    if millis:
        with suppress(ValueError):
            return max(0.0, float(millis) / 1000.0)
    value = headers.get("retry-after", "").strip()
    if not value:
        return None
    with suppress(ValueError):
        return max(0.0, float(value))
    try:
        when = _aware(parsedate_to_datetime(value))
    except (TypeError, ValueError, IndexError):
        return None
    reference = datetime.now(UTC)
    date_header = headers.get("date", "").strip()
    if date_header:
        with suppress(TypeError, ValueError, IndexError):
            reference = _aware(parsedate_to_datetime(date_header))
    return max(0.0, (when - reference).total_seconds())


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def iter_sse(lines: Iterable[str]) -> Iterator[SseEvent]:
    """Server-sent events from decoded lines; comments and id/retry fields are ignored."""
    event = ""
    data: list[str] = []
    for line in lines:
        if not line:
            if data:
                yield SseEvent(event or "message", "\n".join(data))
            event, data = "", []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if name == "event":
            event = value
        elif name == "data":
            data.append(value)
    if data:
        yield SseEvent(event or "message", "\n".join(data))


def _decode_body(raw: bytes) -> object:
    try:
        value: object = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", errors="replace")
    return value


def _read_capped(response: httpx.Response) -> bytes:
    data = bytearray()
    try:
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) >= _ERROR_BODY_LIMIT:
                break
    except httpx.HTTPError as exc:
        logger.debug("error body unreadable: %s", type(exc).__name__)
    finally:
        response.close()
    return bytes(data[:_ERROR_BODY_LIMIT])


class HttpCaller:
    """POSTs JSON to one provider with retries, error mapping and key scrubbing."""

    def __init__(
        self,
        info: ProviderInfo,
        *,
        model: str,
        key: Secret | None,
        error_detail: Callable[[int, object], ErrorDetail],
        options: HttpOptions | None = None,
    ) -> None:
        self.info = info
        self.model = model
        self._key = key
        self._error_detail = error_detail
        self._options = options or HttpOptions()
        self._client = httpx.Client(
            transport=self._options.transport,
            timeout=httpx.Timeout(self._options.timeout_s, connect=self._options.connect_timeout_s),
            follow_redirects=False,
            headers={"user-agent": f"hulansiao/{__version__}"},
        )

    def close(self) -> None:
        """Close the connection pool; later requests fail."""
        self._client.close()

    # ------------------------------------------------------------------ requests

    def post_json(
        self, url: str, headers: Mapping[str, str], payload: Mapping[str, object]
    ) -> object:
        response = self._send(url, headers, payload, stream=False)
        try:
            data: object = response.json()
        except ValueError as exc:
            raise self.bad_response("the response body is not JSON") from exc
        return data

    @contextmanager
    def post_stream(
        self, url: str, headers: Mapping[str, str], payload: Mapping[str, object]
    ) -> Iterator[httpx.Response]:
        response = self._send(url, headers, payload, stream=True)
        try:
            yield response
        finally:
            response.close()

    def lines(self, response: httpx.Response) -> Iterator[str]:
        """Decoded lines of a streamed body; transport failures become LLM errors."""
        try:
            yield from response.iter_lines()
        except httpx.TimeoutException as exc:
            raise self._timeout(exc) from exc
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc

    def event_json(self, data: str) -> dict[str, object]:
        """One streamed JSON object (an SSE data field or an NDJSON line)."""
        try:
            value: object = json.loads(data)
        except ValueError as exc:
            raise self.bad_response("a streamed chunk is not JSON") from exc
        if not isinstance(value, dict):
            raise self.bad_response("a streamed chunk is not a JSON object")
        return value

    # ------------------------------------------------------------------ errors

    def fail(
        self,
        status: int,
        detail: ErrorDetail,
        *,
        in_band: bool = False,
        retry_after: float | None = None,
    ) -> LLMError:
        """The LLMError for an HTTP status, or for an in-band error (mapped to a status)."""
        info = self.info
        code = detail.code.lower()
        where = "reported an error inside its answer" if in_band else f"answered HTTP {status}"
        text = f"{info.label} ({self.model}) {where}"
        if code:
            text += f" ({code})"
        message = scrub(detail.message, self._key)
        if message:
            text += f": {message}"
        if detail.refusal:
            return LLMRefusalError(text, hint=REFUSAL_HINT)
        if status == 402 or code in QUOTA_CODES:
            return LLMQuotaError(text, hint=self._account_hint())
        if status in (401, 403) or code in AUTH_CODES:
            return LLMAuthError(text, hint=self._auth_hint())
        if status == 404:
            return LLMModelNotFoundError(text, hint=self._model_hint())
        if status == 429:
            if retry_after is not None:
                text += f" (the provider asks to wait {retry_after:.0f} s)"
            return LLMRateLimitError(
                text,
                hint=f"{info.label} is rate limiting this key; wait a minute and retry, or "
                f"choose a model with a higher limit via {info.model_env}.",
            )
        if status in (408, 504):
            return LLMTimeoutError(text, hint=self._slow_hint())
        if status >= 500:
            return LLMUnavailableError(text, hint=self._down_hint())
        return LLMRequestError(
            text,
            hint=f"Check {info.model_env} and {info.base_env}; if they are right, the "
            "material may be too large for this model.",
        )

    def bad_response(self, reason: str) -> LLMResponseError:
        return LLMResponseError(
            f"{self.info.label} ({self.model}) returned an unusable answer: "
            f"{scrub(reason, self._key)}",
            hint=f"Retry, or choose another model with {self.info.model_env}.",
        )

    def refused(self, reason: str) -> LLMRefusalError:
        return LLMRefusalError(
            f"{self.info.label} ({self.model}) declined to process the material: "
            f"{scrub(reason, self._key)}",
            hint=REFUSAL_HINT,
        )

    def _auth_hint(self) -> str:
        info = self.info
        if info.key_env is None:
            return f"{info.label} refused the request; check the server's access settings."
        return (
            f"Check that {info.key_env} holds a valid {info.label} API key with access to "
            f"{self.model}."
        )

    def _account_hint(self) -> str:
        key = self.info.key_env or "this key"
        return (
            f"The {self.info.label} account behind {key} has no credit or quota left; check "
            "its billing settings."
        )

    def _model_hint(self) -> str:
        info = self.info
        if info.install_hint:
            return info.install_hint.replace("{model}", self.model)
        return f"Set {info.model_env} to a model id your {info.label} account can use."

    def _slow_hint(self) -> str:
        return (
            f"{self.info.label} did not answer in time; retry, or choose a faster model via "
            f"{self.info.model_env}."
        )

    def _down_hint(self) -> str:
        info = self.info
        if info.start_hint:
            return info.start_hint
        return (
            f"{info.label} could not be reached or is overloaded; retry later or check "
            f"{info.base_env}."
        )

    def _timeout(self, exc: httpx.TimeoutException) -> LLMTimeoutError:
        what = "connect" if isinstance(exc, httpx.ConnectTimeout) else "read"
        limit = self._options.connect_timeout_s if what == "connect" else self._options.timeout_s
        return LLMTimeoutError(
            f"{self.info.label} ({self.model}) {what} timeout after {limit:.0f} s",
            hint=self._slow_hint(),
        )

    def _unreachable(self, exc: httpx.HTTPError) -> LLMUnavailableError:
        return LLMUnavailableError(
            f"{self.info.label} ({self.model}) connection failed: {type(exc).__name__}: "
            f"{scrub(str(exc), self._key)}",
            hint=self._down_hint(),
        )

    # ------------------------------------------------------------------ retry loop

    def _send(
        self,
        url: str,
        headers: Mapping[str, str],
        payload: Mapping[str, object],
        *,
        stream: bool,
    ) -> httpx.Response:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        merged = {"content-type": "application/json", **headers}
        policy = self._options.retry
        started = self._options.monotonic()
        attempt = 1
        while True:
            error: LLMError
            wait: float | None = None
            retryable = True
            try:
                request = self._client.build_request("POST", url, headers=merged, content=body)
                response = self._client.send(request, stream=stream)
            except (
                httpx.InvalidURL,
                httpx.UnsupportedProtocol,
                httpx.LocalProtocolError,
                httpx.ProxyError,
            ) as exc:
                raise LLMRequestError(
                    f"{self.info.label} ({self.model}) cannot be called at {safe_url(url)}: "
                    f"{type(exc).__name__}",
                    hint=f"Check {self.info.base_env}.",
                ) from exc
            except httpx.TimeoutException as exc:
                error = self._timeout(exc)
            except httpx.TransportError as exc:
                error = self._unreachable(exc)
            else:
                if response.is_success:
                    return response
                error, retryable, wait = self._failure(response)
            delay = self._delay(attempt, wait) if retryable else None
            elapsed = self._options.monotonic() - started
            if (
                delay is None
                or attempt >= policy.max_attempts
                or elapsed + delay > policy.deadline_s
            ):
                raise error
            logger.warning(
                "%s (%s): %s, retry %d of %d in %.1f s",
                self.info.label,
                self.model,
                error.code,
                attempt,
                policy.max_attempts - 1,
                delay,
            )
            self._options.sleep(delay)
            attempt += 1

    def _failure(self, response: httpx.Response) -> tuple[LLMError, bool, float | None]:
        status = response.status_code
        detail = self._error_detail(status, _decode_body(_read_capped(response)))
        if detail.retryable is not None:
            retryable = detail.retryable
        else:
            retryable = status in RETRYABLE_STATUS or status >= 500
        advice = response.headers.get("x-should-retry", "").strip().lower()
        if advice in ("true", "false"):
            retryable = advice == "true"
        if detail.refusal:
            retryable = False
        wait = detail.retry_after_s
        if wait is None:
            wait = retry_after_s(response.headers)
        return self.fail(status, detail, retry_after=wait), retryable, wait

    def _delay(self, attempt: int, wait: float | None) -> float | None:
        policy = self._options.retry
        if wait is not None:
            return wait if wait <= policy.max_retry_after_s else None
        return policy.backoff(attempt, self._options.jitter())
