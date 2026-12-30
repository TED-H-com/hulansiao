"""A loopback stand-in for an LLM provider (or an HTTP proxy in front of one) in socket tests.

`LoopbackProvider` reads every request in full, then sends its canned `answer`, or, without
one, never answers at all, like a provider that is still thinking. Either way it keeps each
connection open until the client hangs up, and records what it saw: the requests, whether a
client hung up after sending one, and how many connections were open at once.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable
from functools import partial
from types import TracebackType
from typing import Final, Self

_HEAD_END: Final = b"\r\n\r\n"
_POLL_S: Final = 0.05
_MAX_HEAD: Final = 64 * 1024


def json_reply(body: bytes, status: str = "200 OK", headers: tuple[str, ...] = ()) -> bytes:
    """A complete HTTP/1.1 response carrying `body` as JSON."""
    lines = [
        f"HTTP/1.1 {status}",
        "Content-Type: application/json",
        f"Content-Length: {len(body)}",
        *headers,
    ]
    return "\r\n".join(lines).encode("ascii") + _HEAD_END + body


class _HungUpError(Exception):
    """The client closed the connection."""


class LoopbackProvider:
    """A provider on 127.0.0.1 that answers every request with `answer`, or never (None)."""

    def __init__(self, answer: bytes | None = None) -> None:
        self.answer = answer
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._listener.settimeout(_POLL_S)
        self.port: int = self._listener.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        #: The request line and headers of each request, in arrival order.
        self.heads: list[str] = []
        #: Set once a request has arrived in full.
        self.requested = threading.Event()
        #: Set once a client closed a connection it had sent a whole request on.
        self.hung_up = threading.Event()
        #: Connections open now, and the most that were open at the same time.
        self.open = 0
        self.most_open = 0
        self._lock = threading.Lock()
        self._closing = threading.Event()
        self._threads: list[threading.Thread] = []

    def __enter__(self) -> Self:
        self._spawn(self._accept)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._closing.set()
        for thread in list(self._threads):
            thread.join(timeout=10)
        self._listener.close()

    def _spawn(self, target: Callable[[], None]) -> None:
        thread = threading.Thread(target=target, daemon=True)
        self._threads.append(thread)
        thread.start()

    def _accept(self) -> None:
        while not self._closing.is_set():
            try:
                conn, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self._lock:
                self.open += 1
                self.most_open = max(self.most_open, self.open)
            self._spawn(partial(self._serve, conn))

    def _serve(self, conn: socket.socket) -> None:
        served = False
        try:
            with conn:
                conn.settimeout(_POLL_S)
                while not self._closing.is_set():
                    self._read_request(conn)
                    served = True
                    if self.answer is not None:
                        conn.sendall(self.answer)
        except _HungUpError:
            if served and not self._closing.is_set():
                self.hung_up.set()
        finally:
            with self._lock:
                self.open -= 1

    def _read_request(self, conn: socket.socket) -> None:
        """Read one whole request (head and Content-Length body) and record it."""
        data = b""
        while _HEAD_END not in data and len(data) <= _MAX_HEAD:
            data += self._receive(conn)
        head, _, body = data.partition(_HEAD_END)
        text = head.decode("latin-1")
        length = 0
        for line in text.split("\r\n")[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "content-length":
                length = int(value.strip())
        while len(body) < length:
            body += self._receive(conn)
        with self._lock:
            self.heads.append(text)
        self.requested.set()

    def _receive(self, conn: socket.socket) -> bytes:
        """The next bytes from the client, however long they take; _HungUpError once it
        closed the connection, or once the server is closing."""
        while not self._closing.is_set():
            try:
                chunk = conn.recv(65536)
            except TimeoutError:
                continue
            except OSError as exc:
                raise _HungUpError from exc
            if not chunk:
                raise _HungUpError
            return chunk
        raise _HungUpError
