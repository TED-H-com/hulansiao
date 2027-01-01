"""SSRF-guarded HTTP fetcher: the core.ports.Fetcher port over httpx.

Untrusted URLs (anything that came from audited content or from the user) are vetted by
`DestinationGuard`: http and https only, ports 80 and 443, every resolved address public. The
request then connects to the vetted IP itself while sending the original Host header and
checking TLS (SNI and certificate) against the host name, so a second DNS answer can never
redirect it (DNS rebinding). Redirects are followed by hand, at most `Limits.http_max_redirects`
hops, each hop vetted again; credential headers are dropped once a hop leaves the original
origin. Bodies stream under `Limits.http_max_bytes`, with gzip and deflate inflated under the
same cap. Every attempt has a deadline `Limits.http_timeout_s` after it starts, which the sockets
apply themselves (`net.deadline`): each connect, read and write gets only the time left, so a
server cannot hold a request open by sending its headers slowly, and a cancelled audit stops
waiting for an answer within a quarter second. Environment proxies, .netrc files and cookie
jars are never used.

`trusted=True` is for configured service base URLs, including a loopback Local Mock Upstream:
it skips the destination checks for that origin only, and a redirect to any other origin is
vetted like an untrusted URL. Connect failures and 429/502/503/504 answers are retried with
exponential backoff and jitter, honouring Retry-After up to a cap; a POST is repeated only when
the server cannot have acted on it. Query parameters that look like credentials (key, token,
mailto, ...) are masked in `FetchResult.url`, in log lines and in error messages, so they never
reach a report or the cache table.
"""

from __future__ import annotations

import copy
import email.utils
import hashlib
import json
import logging
import random
import re
import ssl
import time
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Final, Protocol
from urllib.parse import urlencode

import httpx

from hulansiao.core.errors import (
    BlockedDestinationError,
    ConfigError,
    HulansiaoError,
    InputError,
    LimitExceededError,
    NetworkError,
    UpstreamError,
)
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.ports import CancelToken, Clock, FetchResult, SystemClock
from hulansiao.net.deadline import CANCEL_POLL_S, DeadlineTransport, attempt_deadline
from hulansiao.net.guard import Destination, DestinationGuard, IPAddress, ip_literal

logger = logging.getLogger(__name__)

MAX_URL_CHARS: Final = 8192
_DEFAULT_PORTS: Final = {"http": 80, "https": 443}
_REDIRECTS: Final = frozenset({301, 302, 303, 307, 308})
_CACHEABLE_ERRORS: Final = frozenset({404, 410})
#: Methods that may be repeated after the server might already have acted on them.
_IDEMPOTENT: Final = frozenset({"GET", "HEAD"})
#: Answers that say the request was not processed, so even a POST may be sent again.
_NOT_PROCESSED: Final = frozenset({429, 503})
_MAX_ADDRESSES: Final = 3
_ACCEPT_ENCODING: Final = "gzip, deflate"
_GZIP_MAGIC: Final = b"\x1f\x8b"
#: DNS labels after IDNA encoding; underscores occur in real names, so they are accepted.
_HOST_NAME: Final = re.compile(r"(?:[a-z0-9_-]{1,63}\.)*[a-z0-9_-]{1,63}", re.IGNORECASE)
_MAX_HOST_CHARS: Final = 253

#: Request headers the fetcher manages itself; values passed by callers are ignored.
_MANAGED_REQUEST_HEADERS: Final = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
        "accept-encoding",
        "proxy-authorization",
        "proxy-connection",
    }
)
#: Response headers about the connection rather than the resource, plus cookies (never kept).
_DROPPED_RESPONSE_HEADERS: Final = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-connection",
        "transfer-encoding",
        "te",
        "trailer",
        "upgrade",
        "set-cookie",
        "set-cookie2",
    }
)
#: A request header whose name contains one of these is dropped on a cross-origin redirect.
_CREDENTIAL_HEADER_WORDS: Final = ("auth", "cookie", "token", "key", "secret", "session", "pass")
_SECRET_PARAMS: Final = frozenset(
    {
        "key",
        "apikey",
        "api_key",
        "api-key",
        "access_token",
        "token",
        "auth",
        "password",
        "passwd",
        "secret",
        "client_secret",
        "mailto",
        "email",
        "sig",
        "signature",
    }
)
_SECRET_PARAM_SUFFIXES: Final = ("token", "secret", "password", "signature", "credential", "_key")
#: Request headers that select a representation, so they are part of the cache key.
_VARY_HEADERS: Final = ("accept", "accept-language", "content-type")
_CACHE_KEY_VERSION: Final = "hulansiao-http-1"

_CODINGS: Final = {"gzip": 16 + zlib.MAX_WBITS, "x-gzip": 16 + zlib.MAX_WBITS, "deflate": 15}
_RAW_DEFLATE: Final = -zlib.MAX_WBITS

_NETWORK_HINT: Final = "Check the network connection, or set HULANSIAO_OFFLINE=1 to skip lookups."
_BLOCKED_HINT: Final = "Only http and https links to public hosts are fetched for an audit."


class ResponseCache(Protocol):
    """Where fetched responses are kept between audits (AuditStore.http_cache implements it)."""

    def get(self, key: str) -> FetchResult | None: ...

    def put(self, key: str, result: FetchResult, ttl_s: int) -> None: ...


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff with jitter for connect failures and 429/502/503/504 answers."""

    max_attempts: int = 4
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0
    jitter_s: float = 0.25
    max_retry_after_s: float = 30.0
    statuses: frozenset[int] = field(default_factory=lambda: frozenset({429, 502, 503, 504}))

    def backoff(self, attempt: int, uniform: Callable[[float, float], float]) -> float:
        """Seconds to wait after failed attempt number `attempt` (1-based)."""
        delay = min(self.max_delay_s, self.base_delay_s * 2 ** (attempt - 1))
        return delay + (uniform(0.0, self.jitter_s) if self.jitter_s > 0 else 0.0)


class HttpFetcher:
    """core.ports.Fetcher with an SSRF guard, pinned connections, retries, caps and a cache."""

    def __init__(
        self,
        *,
        user_agent: str,
        limits: Limits = DEFAULT_LIMITS,
        offline: bool = False,
        cache: ResponseCache | None = None,
        trusted_origins: Iterable[str] | None = None,
        clock: Clock | None = None,
        guard: DestinationGuard | None = None,
        retry: RetryPolicy | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        uniform: Callable[[float, float], float] | None = None,
        cancel: CancelToken | None = None,
    ) -> None:
        """`trusted_origins` (service base URLs) limits where trusted=True applies; None trusts
        the caller's flag. `transport`, `sleep` and `uniform` exist for tests."""
        agent = user_agent.strip()
        if not agent or any(char in agent for char in "\r\n\0"):
            raise ConfigError("the HTTP User-Agent must be one non-empty line")
        self._user_agent = agent
        self._limits = limits
        self._offline = offline
        self._cache = cache
        self._trusted_origins = (
            None if trusted_origins is None else frozenset(_configured_origins(trusted_origins))
        )
        self._clock: Clock = clock or SystemClock()
        self._guard = guard or DestinationGuard()
        self._retry = retry or RetryPolicy()
        self._max_addresses = _MAX_ADDRESSES
        self._sleep = sleep
        self._uniform = uniform or random.SystemRandom().uniform
        self._cancel = cancel
        self._timeouts = httpx.Timeout(
            limits.http_timeout_s, connect=limits.http_connect_timeout_s
        ).as_dict()
        self._transports = _Transports.create(transport)
        self._owns_transports = True

    def with_cancel(self, cancel: CancelToken) -> HttpFetcher:
        """A fetcher for one audit: same connections, cache and policy, stopping on `cancel`."""
        view = copy.copy(self)
        view._cancel = cancel
        view._owns_transports = False
        return view

    def single_attempt(self) -> HttpFetcher:
        """A view for sensitive calls. Keep cancellation and guards but never replay a request."""
        view = copy.copy(self)
        view._retry = replace(self._retry, max_attempts=1)
        view._max_addresses = 1
        view._limits = replace(self._limits, http_max_redirects=0)
        view._cache = None
        view._owns_transports = False
        return view

    def close(self) -> None:
        """Close pooled connections. Views leave that to their parent."""
        if self._owns_transports:
            self._transports.close()

    def __enter__(self) -> HttpFetcher:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------ Fetcher port

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        return self._fetch(
            "GET", _parse_url(url, params), headers, None, cache_ttl_s=cache_ttl_s, trusted=trusted
        )

    def post(
        self,
        url: str,
        *,
        json_body: object,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        body = json.dumps(json_body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        merged = {"content-type": "application/json"}
        merged.update({name.lower(): value for name, value in (headers or {}).items()})
        return self._fetch(
            "POST",
            _parse_url(url),
            merged,
            body.encode("utf-8"),
            cache_ttl_s=cache_ttl_s,
            trusted=trusted,
        )

    # ------------------------------------------------------------------ pipeline

    def _fetch(
        self,
        method: str,
        url: httpx.URL,
        headers: Mapping[str, str] | None,
        body: bytes | None,
        *,
        cache_ttl_s: int | None,
        trusted: bool,
    ) -> FetchResult:
        self._checkpoint()
        if self._offline:
            raise NetworkError(
                f"offline mode: {redact_url(url)} was not fetched",
                hint="Network access is disabled (HULANSIAO_OFFLINE); unset it to allow lookups.",
            )
        if (
            trusted
            and self._trusted_origins is not None
            and _origin(url) not in self._trusted_origins
        ):
            logger.warning("vetting %s as untrusted: not a configured service", redact_url(url))
            trusted = False
        request_headers = self._request_headers(headers)
        cache = self._cache
        if cache is None or cache_ttl_s is None or cache_ttl_s <= 0:
            return self._follow(method, url, request_headers, body, trusted=trusted)
        key = _cache_key(method, url, body, request_headers, trusted=trusted)
        cached = self._cached(cache, key, cache_ttl_s)
        if cached is not None:
            return cached
        result = self._follow(method, url, request_headers, body, trusted=trusted)
        if 200 <= result.status < 300 or result.status in _CACHEABLE_ERRORS:
            try:
                cache.put(key, result, cache_ttl_s)
            except HulansiaoError as exc:
                logger.warning("response cache unavailable, result not stored: %s", exc.message)
        return result

    def _request_headers(self, headers: Mapping[str, str] | None) -> dict[str, str]:
        merged = {"user-agent": self._user_agent, "accept": "*/*"}
        for name, value in (headers or {}).items():
            lowered = name.strip().lower()
            if lowered not in _MANAGED_REQUEST_HEADERS:
                merged[lowered] = value
        merged["accept-encoding"] = _ACCEPT_ENCODING
        return merged

    def _cached(self, cache: ResponseCache, key: str, ttl_s: int) -> FetchResult | None:
        try:
            hit = cache.get(key)
        except HulansiaoError as exc:
            logger.warning("response cache unavailable, fetching instead: %s", exc.message)
            return None
        if hit is None:
            return None
        age = (_aware(self._clock.now()) - _aware(hit.retrieved_at)).total_seconds()
        return replace(hit, from_cache=True) if age <= ttl_s else None

    def _follow(
        self,
        method: str,
        url: httpx.URL,
        headers: dict[str, str],
        body: bytes | None,
        *,
        trusted: bool,
    ) -> FetchResult:
        origin = _origin(url)
        current = url
        redirects = 0
        while True:
            same_origin = _origin(current) == origin
            if not same_origin:
                headers = {k: v for k, v in headers.items() if not _is_credential_header(k)}
            received = self._exchange(
                method, current, headers, body, trusted=trusted and same_origin
            )
            location = received.headers.get("location") if received.status in _REDIRECTS else None
            if location is None:
                return FetchResult(
                    url=redact_url(current),
                    status=received.status,
                    headers=received.headers,
                    body=received.body,
                    retrieved_at=self._clock.now(),
                )
            if redirects >= self._limits.http_max_redirects:
                raise UpstreamError(
                    f"{redact_url(url)} redirected more than "
                    f"{self._limits.http_max_redirects} times",
                    hint="Open the link in a browser to see where it leads.",
                )
            redirects += 1
            current = _redirect_target(current, location)
            if received.status == 303 or (received.status in (301, 302) and method == "POST"):
                method, body = "GET", None
                headers = {k: v for k, v in headers.items() if k != "content-type"}

    def _exchange(
        self,
        method: str,
        url: httpx.URL,
        headers: Mapping[str, str],
        body: bytes | None,
        *,
        trusted: bool,
    ) -> _Received:
        """One hop: vet the destination once, then send with retries.

        A POST is repeated only when it cannot have been processed: the connection never opened,
        or the server answered 429 or 503."""
        destination = None if trusted else self._guard.vet(_host(url), _port(url))
        idempotent = method in _IDEMPOTENT
        attempt = 1
        while True:
            self._checkpoint()
            try:
                received = self._attempt(method, url, headers, body, destination)
            except _RetryableError as failure:
                repeatable = idempotent or isinstance(failure, _ConnectFailedError)
                if not repeatable or attempt >= self._retry.max_attempts:
                    plural = "" if attempt == 1 else "s"
                    raise NetworkError(
                        f"the request to {_host(url)} failed after {attempt} attempt{plural}: "
                        f"{failure}",
                        hint=_NETWORK_HINT,
                    ) from failure
                delay = self._retry.backoff(attempt, self._uniform)
                reason = str(failure)
            else:
                repeatable = received.status in self._retry.statuses and (
                    idempotent or received.status in _NOT_PROCESSED
                )
                if not repeatable or attempt >= self._retry.max_attempts:
                    return received
                delay = self._retry_delay(received.headers.get("retry-after"), attempt)
                reason = f"HTTP {received.status}"
            logger.info(
                "retrying %s %s in %.2f s after attempt %d of %d (%s)",
                method,
                redact_url(url),
                delay,
                attempt,
                self._retry.max_attempts,
                reason,
            )
            self._pause(delay)
            attempt += 1

    def _attempt(
        self,
        method: str,
        url: httpx.URL,
        headers: Mapping[str, str],
        body: bytes | None,
        destination: Destination | None,
    ) -> _Received:
        deadline = time.monotonic() + self._limits.http_timeout_s
        if destination is None:
            request = self._request(method, url, headers, body, pin=None)
            return self._send(self._transports.pooled, request, url, deadline)
        *others, last = destination.addresses[: self._max_addresses]
        for address in others:
            request = self._request(method, url, headers, body, pin=address)
            try:
                return self._send(self._transports.pinned, request, url, deadline)
            except _ConnectFailedError as failure:
                logger.info("%s via %s: %s; trying the next address", _host(url), address, failure)
        request = self._request(method, url, headers, body, pin=last)
        return self._send(self._transports.pinned, request, url, deadline)

    def _request(
        self,
        method: str,
        url: httpx.URL,
        headers: Mapping[str, str],
        body: bytes | None,
        *,
        pin: IPAddress | None,
    ) -> httpx.Request:
        extensions: dict[str, object] = {"timeout": self._timeouts}
        request_headers = dict(headers)
        target = url
        if pin is not None:
            # Connect to the vetted address; Host and TLS still name the original host.
            target = url.copy_with(host=str(pin))
            request_headers["host"] = _host_header(url)
            if url.scheme == "https" and ip_literal(_host(url)) is None:
                extensions["sni_hostname"] = _host(url)
        return httpx.Request(
            method, target, headers=request_headers, content=body, extensions=extensions
        )

    def _send(
        self,
        transport: httpx.BaseTransport,
        request: httpx.Request,
        url: httpx.URL,
        deadline: float,
    ) -> _Received:
        """One request; its sockets stop at `deadline` (time.monotonic()) or on a cancel, even
        while the server is still sending its headers."""
        with attempt_deadline(deadline, self._cancel):
            try:
                response = transport.handle_request(request)
            except httpx.TransportError as exc:
                raise _transport_failure(exc, _host(url), self._limits) from exc
            try:
                status = response.status_code
                if status in _REDIRECTS and "location" in response.headers:
                    headers = _response_headers(response.headers, decoded=False)
                    return _Received(status, headers, b"")
                body, decoded = self._read_body(response, url, deadline)
                return _Received(status, _response_headers(response.headers, decoded=decoded), body)
            except httpx.TimeoutException as exc:
                raise _unfinished(_host(url), self._limits) from exc
            except httpx.TransportError as exc:
                raise _transport_failure(exc, _host(url), self._limits) from exc
            finally:
                response.close()

    def _read_body(
        self, response: httpx.Response, url: httpx.URL, deadline: float
    ) -> tuple[bytes, bool]:
        """The decoded body, capped at Limits.http_max_bytes, and whether it was inflated."""
        cap = self._limits.http_max_bytes
        host = _host(url)
        declared = response.headers.get("content-length", "").strip()
        if declared.isascii() and declared.isdigit() and int(declared) > cap:
            raise _too_large(host, cap)
        if response.is_stream_consumed:
            # The transport already read (and decoded) the body, as httpx.MockTransport does.
            content = response.content
            if len(content) > cap:
                raise _too_large(host, cap)
            return content, "content-encoding" in response.headers
        sink = _BoundedBody(response.headers.get("content-encoding"), cap=cap, host=host)
        for chunk in response.iter_raw():
            self._checkpoint()
            if time.monotonic() > deadline:
                raise _unfinished(host, self._limits)
            sink.feed(chunk)
        return sink.finish(), sink.decoded

    def _retry_delay(self, retry_after: str | None, attempt: int) -> float:
        wait = _retry_after_seconds(retry_after, self._clock.now())
        if wait is None:
            return self._retry.backoff(attempt, self._uniform)
        return min(wait, self._retry.max_retry_after_s)

    def _pause(self, seconds: float) -> None:
        """Sleep between attempts, in short slices when a cancel token can interrupt it."""
        if self._cancel is None:
            if seconds > 0:
                self._sleep(seconds)
            return
        remaining = seconds
        while remaining > 0:
            self._cancel.raise_if_cancelled()
            step = min(remaining, CANCEL_POLL_S)
            self._sleep(step)
            remaining -= step
        self._cancel.raise_if_cancelled()

    def _checkpoint(self) -> None:
        if self._cancel is not None:
            self._cancel.raise_if_cancelled()


# --------------------------------------------------------------------------- helpers


@dataclass(frozen=True)
class _Received:
    status: int
    headers: dict[str, str]
    body: bytes


class _RetryableError(Exception):
    """An attempt failed in a way that repeating it may fix (the request was not processed)."""


class _ConnectFailedError(_RetryableError):
    """No connection could be opened; another vetted address of the same host may work."""


@dataclass(frozen=True)
class _Transports:
    """Pinned requests never reuse a connection: a pooled connection to a shared IP could
    otherwise carry a request for a host name its TLS session was not verified for."""

    pinned: httpx.BaseTransport
    pooled: httpx.BaseTransport

    @classmethod
    def create(cls, transport: httpx.BaseTransport | None) -> _Transports:
        if transport is not None:
            return cls(pinned=transport, pooled=transport)
        context = httpx.create_ssl_context(trust_env=False)
        return cls(
            pinned=DeadlineTransport(
                context, httpx.Limits(max_connections=32, max_keepalive_connections=0)
            ),
            pooled=DeadlineTransport(
                context, httpx.Limits(max_connections=32, max_keepalive_connections=8)
            ),
        )

    def close(self) -> None:
        self.pinned.close()
        if self.pooled is not self.pinned:
            self.pooled.close()


class _BoundedBody:
    """Collects a response body, inflating gzip or deflate, and stops past `cap` bytes."""

    def __init__(self, content_encoding: str | None, *, cap: int, host: str) -> None:
        codings = [part.strip().lower() for part in (content_encoding or "").split(",")]
        codings = [coding for coding in codings if coding and coding != "identity"]
        if len(codings) > 1 or (codings and codings[0] not in _CODINGS):
            raise UpstreamError(
                f"{host} sent an unsupported content-encoding {content_encoding!r}",
                hint="Only gzip and deflate responses are accepted.",
            )
        self._coding = codings[0] if codings else None
        self._inflater = (
            None if self._coding is None else zlib.decompressobj(_CODINGS[self._coding])
        )
        self._cap = cap
        self._host = host
        self._body = bytearray()
        self._started = False
        self._pending = b""
        self._ignore_rest = False

    @property
    def decoded(self) -> bool:
        return self._coding is not None

    def feed(self, chunk: bytes) -> None:
        if self._inflater is None:
            self._append(chunk)
            return
        data = chunk
        while data and not self._ignore_rest:
            if self._inflater.eof:
                data = self._next_member(data)
                continue
            inflater = self._inflater
            try:
                out = inflater.decompress(data, self._cap - len(self._body) + 1)
            except zlib.error as exc:
                if self._coding == "deflate" and not self._started:
                    # Some servers send raw DEFLATE without the zlib wrapper HTTP asks for.
                    self._inflater = zlib.decompressobj(_RAW_DEFLATE)
                    self._started = True
                    continue
                raise UpstreamError(f"{self._host} sent a corrupt {self._coding} body") from exc
            self._started = True
            self._append(out)
            data = inflater.unconsumed_tail or (inflater.unused_data if inflater.eof else b"")

    def _next_member(self, data: bytes) -> bytes:
        """After a compressed stream ends: start the next gzip member, or ignore what follows."""
        head = self._pending + data
        self._pending = b""
        if self._coding != "deflate":
            if head.startswith(_GZIP_MAGIC):
                self._inflater = zlib.decompressobj(_CODINGS["gzip"])
                return head
            if _GZIP_MAGIC.startswith(head):
                self._pending = head  # the magic number is split across chunks
                return b""
        self._ignore_rest = True  # bytes after the compressed stream carry no content
        return b""

    def finish(self) -> bytes:
        inflater = self._inflater
        if inflater is not None and self._started:
            self._append(inflater.flush())
            if not inflater.eof:
                raise UpstreamError(
                    f"{self._host} sent a truncated {self._coding} body",
                    hint="The connection ended early; try again later.",
                )
        return bytes(self._body)

    def _append(self, data: bytes) -> None:
        if len(self._body) + len(data) > self._cap:
            raise _too_large(self._host, self._cap)
        self._body += data


def _unfinished(host: str, limits: Limits) -> NetworkError:
    return NetworkError(
        f"{host} did not finish sending within {limits.http_timeout_s:g} s", hint=_NETWORK_HINT
    )


def _too_large(host: str, cap: int) -> LimitExceededError:
    return LimitExceededError(
        f"the response from {host} is larger than the {cap:,}-byte download limit",
        hint="Download the file yourself and audit the local copy.",
    )


def _transport_failure(exc: httpx.TransportError, host: str, limits: Limits) -> Exception:
    """Map an httpx transport error to a retryable failure or a final NetworkError."""
    detail = (str(exc) or type(exc).__name__)[:200]
    if _caused_by_tls(exc):
        return NetworkError(
            f"TLS verification with {host} failed ({detail})",
            hint="The server certificate is not valid for this host name, so it was not used.",
        )
    if isinstance(exc, httpx.ConnectTimeout):
        return _ConnectFailedError(
            f"connecting timed out after {limits.http_connect_timeout_s:g} s"
        )
    if isinstance(exc, httpx.ConnectError):
        return _ConnectFailedError(f"connection failed: {detail}")
    if isinstance(exc, httpx.RemoteProtocolError):
        return _RetryableError(f"the server closed the connection: {detail}")
    if isinstance(exc, httpx.TimeoutException):
        return NetworkError(
            f"{host} did not answer within {limits.http_timeout_s:g} s", hint=_NETWORK_HINT
        )
    return NetworkError(
        f"request to {host} failed ({type(exc).__name__}: {detail})", hint=_NETWORK_HINT
    )


def _caused_by_tls(exc: BaseException) -> bool:
    """Whether an ssl.SSLError is among the first few causes of `exc`."""
    chain: list[BaseException] = []
    seen: BaseException | None = exc
    while seen is not None and len(chain) < 8:
        chain.append(seen)
        seen = seen.__cause__ or seen.__context__
    return any(isinstance(item, ssl.SSLError) for item in chain)


def _parse_url(url: str, params: Mapping[str, str] | None = None) -> httpx.URL:
    if len(url) > MAX_URL_CHARS:
        raise LimitExceededError(f"the URL is longer than {MAX_URL_CHARS} characters")
    try:
        parsed = httpx.URL(url.strip())
        if params:
            parsed = parsed.copy_merge_params(dict(params))
    except (httpx.InvalidURL, UnicodeError) as exc:
        # UnicodeError: a lone surrogate (an undecodable byte) cannot be percent-encoded.
        raise InputError(f"not a valid URL ({exc})") from exc
    return _checked(parsed)


def _redirect_target(current: httpx.URL, location: str) -> httpx.URL:
    try:
        target = current.join(location.strip())
    except httpx.InvalidURL as exc:
        raise UpstreamError(f"{redact_url(current)} redirected to an invalid URL") from exc
    return _checked(target)


def _checked(url: httpx.URL) -> httpx.URL:
    """Scheme, host and credential checks that apply to every request, trusted or not."""
    if url.scheme not in _DEFAULT_PORTS:
        raise BlockedDestinationError(
            f"blocked: only http and https URLs are fetched, not {url.scheme or 'relative'} URLs",
            hint=_BLOCKED_HINT,
        )
    # raw_host, never host: host decodes punycode and raises on labels the IDNA rules refuse
    # (xn--53h, xn--a-), although DNS and browsers accept them. Requests use the ASCII form.
    if not url.raw_host:
        raise InputError("the URL has no host name")
    host = _host(url)
    if ip_literal(host) is None and (len(host) > _MAX_HOST_CHARS or not _HOST_NAME.fullmatch(host)):
        raise InputError(f"{host[:80]!r} is not a valid host name")
    if url.userinfo:
        raise BlockedDestinationError(
            "blocked: URLs with embedded credentials (user:password@host) are not fetched",
            hint=_BLOCKED_HINT,
        )
    return url.copy_with(fragment=None)


def _configured_origins(urls: Iterable[str]) -> list[tuple[str, str, int]]:
    origins = []
    for value in urls:
        try:
            origins.append(_origin(_parse_url(value)))
        except HulansiaoError as exc:
            raise ConfigError(f"trusted service URL is not usable: {exc.message}") from exc
    return origins


def _host(url: httpx.URL) -> str:
    return url.raw_host.decode("ascii").rstrip(".")


def _port(url: httpx.URL) -> int:
    return url.port or _DEFAULT_PORTS[url.scheme]


def _origin(url: httpx.URL) -> tuple[str, str, int]:
    return url.scheme, _host(url), _port(url)


def _host_header(url: httpx.URL) -> str:
    host = _host(url)
    if ":" in host:
        host = f"[{host}]"
    return host if url.port is None else f"{host}:{url.port}"


def _is_credential_header(name: str) -> bool:
    return any(word in name for word in _CREDENTIAL_HEADER_WORDS)


def _is_secret_param(name: str) -> bool:
    lowered = name.lower()
    return lowered in _SECRET_PARAMS or lowered.endswith(_SECRET_PARAM_SUFFIXES)


def redact_url(url: httpx.URL) -> str:
    """The URL without its fragment and with credential-like query values masked."""
    pairs = url.params.multi_items()
    if not any(_is_secret_param(name) for name, _ in pairs):
        return str(url.copy_with(fragment=None))
    masked = [(name, "REDACTED" if _is_secret_param(name) else value) for name, value in pairs]
    return str(url.copy_with(query=urlencode(masked).encode("ascii"), fragment=None))


def _response_headers(headers: httpx.Headers, *, decoded: bool) -> dict[str, str]:
    kept: dict[str, str] = {}
    for name, value in headers.multi_items():
        if name in _DROPPED_RESPONSE_HEADERS:
            continue
        if decoded and name in ("content-encoding", "content-length"):
            continue
        kept[name] = f"{kept[name]}, {value}" if name in kept else value
    return kept


def _retry_after_seconds(value: str | None, now: datetime) -> float | None:
    """Retry-After as seconds from `now`: delta-seconds or an HTTP-date; None if unusable."""
    if value is None:
        return None
    text = value.strip()
    if text.isascii() and text.isdigit():
        return float(text)
    try:
        when = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    return max(0.0, (_aware(when) - _aware(now)).total_seconds())


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _cache_key(
    method: str,
    url: httpx.URL,
    body: bytes | None,
    headers: Mapping[str, str],
    *,
    trusted: bool,
) -> str:
    """Stable key from method, URL, body hash, representation headers and trust scope."""
    parts = (
        _CACHE_KEY_VERSION,
        method.upper(),
        str(url),
        hashlib.sha256(body or b"").hexdigest(),
        *(headers.get(name, "") for name in _VARY_HEADERS),
        "trusted" if trusted else "untrusted",
    )
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
