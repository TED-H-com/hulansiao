"""Per-attempt deadline and cancel checks on the sockets of HttpFetcher and the LLM clients.

httpcore gives each socket operation its own timeout, so a server that keeps sending a little at
a time (one header byte, or one "100 Continue" after another) could hold a request open for as
long as it liked, and a cancelled audit would wait for it. HttpFetcher runs every attempt inside
`attempt_deadline(deadline, cancel)`, and the audit runs its LLM stage inside one. The
connections of a `DeadlineTransport` then give each connect, TLS handshake, read and write at
most the time left before that deadline and check the cancel before each one; they wait for data
in short slices, so a cancel also ends a wait for the server within one slice, and `pause` waits
between two attempts the same way. A `DeadlineTransport` reads no environment: the caller passes
the proxy, if any.
"""

from __future__ import annotations

import math
import ssl
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final, Protocol

import httpcore
import httpx

#: How often a wait for the network (or a pause between attempts) checks the cancel token.
CANCEL_POLL_S: Final = 0.25


class Cancellable(Protocol):
    """What an attempt checks before each socket operation: a CancelToken, or anything else
    that raises its own error once the work should stop."""

    def raise_if_cancelled(self) -> None: ...


@dataclass(frozen=True)
class _Attempt:
    deadline: float  # on the time.monotonic() clock
    cancel: Cancellable | None

    def left(self, until: float, expired: type[httpcore.TimeoutException]) -> float:
        """Seconds the next socket operation may take, ending at `until` or the deadline,
        whichever comes first. Raises the cancel's error, or `expired` when that time has come.

        The time is read before the cancel is asked, so a cancel that also stops at the
        deadline (the audit time limit) has its say once the deadline has passed."""
        left = min(until, self.deadline) - time.monotonic()
        if self.cancel is not None:
            self.cancel.raise_if_cancelled()
        if left <= 0:
            raise expired("timed out")
        return left


_CURRENT: ContextVar[_Attempt | None] = ContextVar("hulansiao_http_attempt", default=None)


@contextmanager
def attempt_deadline(deadline: float, cancel: Cancellable | None) -> Iterator[None]:
    """Bound the socket operations made in this block by `deadline` (time.monotonic()) and by
    `cancel`. Each thread (each audit) has its own setting."""
    reset = _CURRENT.set(_Attempt(deadline, cancel))
    try:
        yield
    finally:
        _CURRENT.reset(reset)


def pause(seconds: float) -> None:
    """Wait `seconds` before another attempt. Inside attempt_deadline the wait is checked in
    CANCEL_POLL_S slices and ends with the cancel's error as soon as it is cancelled."""
    attempt = _CURRENT.get()
    cancel = None if attempt is None else attempt.cancel
    if cancel is None:
        time.sleep(seconds)
        return
    end = time.monotonic() + seconds
    while True:
        cancel.raise_if_cancelled()
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(left, CANCEL_POLL_S))


def _until(timeout: float | None) -> float:
    return math.inf if timeout is None else time.monotonic() + timeout


def _bounded(timeout: float | None, expired: type[httpcore.TimeoutException]) -> float | None:
    """`timeout` for one socket operation, cut to the time left in the current attempt."""
    attempt = _CURRENT.get()
    return timeout if attempt is None else attempt.left(_until(timeout), expired)


class DeadlineTransport(httpx.HTTPTransport):
    """httpx's HTTP/1.1 transport (no environment) whose connections honour the current
    attempt's deadline and cancel, directly or through an http:// or https:// `proxy`."""

    def __init__(
        self, ssl_context: ssl.SSLContext, limits: httpx.Limits, proxy: httpx.Proxy | None = None
    ) -> None:
        super().__init__(verify=ssl_context, trust_env=False, limits=limits)
        # The same pool httpx builds, on a network backend that applies the attempt's limits.
        if proxy is None:
            self._pool = httpcore.ConnectionPool(
                ssl_context=ssl_context,
                max_connections=limits.max_connections,
                max_keepalive_connections=limits.max_keepalive_connections,
                keepalive_expiry=limits.keepalive_expiry,
                network_backend=_DeadlineBackend(),
            )
            return
        if proxy.url.scheme not in ("http", "https"):
            raise ValueError(f"a {proxy.url.scheme} proxy is not supported here")
        self._pool = httpcore.HTTPProxy(
            proxy_url=httpcore.URL(
                scheme=proxy.url.raw_scheme,
                host=proxy.url.raw_host,
                port=proxy.url.port,
                target=proxy.url.raw_path,
            ),
            proxy_auth=proxy.raw_auth,
            proxy_headers=proxy.headers.raw,
            ssl_context=ssl_context,
            proxy_ssl_context=proxy.ssl_context,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            network_backend=_DeadlineBackend(),
        )


class _DeadlineBackend(httpcore.NetworkBackend):
    def __init__(self) -> None:
        self._inner = httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        timeout = _bounded(timeout, httpcore.ConnectTimeout)
        stream = self._inner.connect_tcp(host, port, timeout, local_address, socket_options)
        return _DeadlineStream(stream)


class _DeadlineStream(httpcore.NetworkStream):
    def __init__(self, inner: httpcore.NetworkStream) -> None:
        self._inner = inner

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        attempt = _CURRENT.get()
        if attempt is None:
            return self._inner.read(max_bytes, timeout)
        until = _until(timeout)
        while True:
            left = attempt.left(until, httpcore.ReadTimeout)
            step = left if attempt.cancel is None else min(left, CANCEL_POLL_S)
            try:
                return self._inner.read(max_bytes, step)
            except httpcore.ReadTimeout:
                continue  # nothing arrived in this slice; nothing was consumed either

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._inner.write(buffer, _bounded(timeout, httpcore.WriteTimeout))

    def close(self) -> None:
        self._inner.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        try:
            timeout = _bounded(timeout, httpcore.ConnectTimeout)
        except BaseException:
            self._inner.close()  # httpcore closes the stream only when the handshake fails
            raise
        return _DeadlineStream(self._inner.start_tls(ssl_context, server_hostname, timeout))

    def get_extra_info(self, info: str) -> object:
        return self._inner.get_extra_info(info)
