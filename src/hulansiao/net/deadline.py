"""Per-attempt deadline and cancel checks on HttpFetcher's own sockets.

httpcore gives each socket operation its own timeout, so a server that keeps sending a little at
a time (one header byte, or one "100 Continue" after another) could hold a request open for as
long as it liked, and a cancelled audit would wait for it. HttpFetcher runs every attempt inside
`attempt_deadline(deadline, cancel)`. The connections of a `DeadlineTransport` then give each
connect, TLS handshake, read and write at most the time left before that deadline and check the
cancel token before each one; they wait for data in short slices, so a cancel also ends a wait
for the server within one slice.
"""

from __future__ import annotations

import math
import ssl
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final

import httpcore
import httpx

from hulansiao.core.ports import CancelToken

#: How often a wait for the network (or a pause between attempts) checks the cancel token.
CANCEL_POLL_S: Final = 0.25


@dataclass(frozen=True)
class _Attempt:
    deadline: float  # on the time.monotonic() clock
    cancel: CancelToken | None

    def left(self, until: float, expired: type[httpcore.TimeoutException]) -> float:
        """Seconds the next socket operation may take, ending at `until` or the deadline,
        whichever comes first. Raises `expired` when that time has come, or the cancel's error."""
        if self.cancel is not None:
            self.cancel.raise_if_cancelled()
        left = min(until, self.deadline) - time.monotonic()
        if left <= 0:
            raise expired("timed out")
        return left


_CURRENT: ContextVar[_Attempt | None] = ContextVar("hulansiao_http_attempt", default=None)


@contextmanager
def attempt_deadline(deadline: float, cancel: CancelToken | None) -> Iterator[None]:
    """Bound the socket operations made in this block by `deadline` (time.monotonic()) and by
    `cancel`. Each thread (each audit) has its own setting."""
    reset = _CURRENT.set(_Attempt(deadline, cancel))
    try:
        yield
    finally:
        _CURRENT.reset(reset)


def _until(timeout: float | None) -> float:
    return math.inf if timeout is None else time.monotonic() + timeout


def _bounded(timeout: float | None, expired: type[httpcore.TimeoutException]) -> float | None:
    """`timeout` for one socket operation, cut to the time left in the current attempt."""
    attempt = _CURRENT.get()
    return timeout if attempt is None else attempt.left(_until(timeout), expired)


class DeadlineTransport(httpx.HTTPTransport):
    """httpx's HTTP/1.1 transport (no proxies, no environment) whose connections honour the
    current attempt's deadline and cancel token."""

    def __init__(self, ssl_context: ssl.SSLContext, limits: httpx.Limits) -> None:
        super().__init__(verify=ssl_context, trust_env=False, limits=limits)
        # The same pool httpx builds, on a network backend that applies the attempt's limits.
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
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
