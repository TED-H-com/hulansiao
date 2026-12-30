"""Relays an LLM's answer about one finding to the browser as Server-Sent Events.

Events: `token` ({"text"}) for each piece of the answer as the provider streams it, then
`done` ({"provider", "model", "chars"}), or `error` ({"code", "message", "hint"}).

The provider's stream blocks, so a daemon thread pumps it into an asyncio queue and the event
loop only waits on that queue. When the response ends early (the reader pressed Stop or left,
or the server is shutting down) the relay stops at once; the pump thread notices at the next
piece, closes the provider's stream and exits. A one-off client built from the user's own key
is closed exactly once when the pump is done, and the key is scrubbed from every error text.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncGenerator, Callable, Iterator
from typing import Final

from fastapi.responses import StreamingResponse
from pydantic import JsonValue
from starlette.types import Receive, Scope, Send

from hulansiao.core.errors import BusyError, HulansiaoError
from hulansiao.service.byok import OwnKeyLLM

logger = logging.getLogger(__name__)

#: Answers relayed at the same time; each one holds a provider connection and a thread.
MAX_ANSWERS: Final = 4
POLL_S: Final = 0.2
KEEPALIVE_S: Final = 15.0
SHUTTING_DOWN: Final[dict[str, JsonValue]] = {
    "code": "busy",
    "message": "the server is shutting down",
    "hint": "Ask again once hulansiao serve is running.",
}

Event = tuple[str, dict[str, JsonValue]]


def sse(kind: str, data: dict[str, JsonValue]) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class AnswerSlots:
    """Bounds how many answers are relayed at once."""

    def __init__(self, size: int = MAX_ANSWERS) -> None:
        self._size = size
        self._slots = threading.BoundedSemaphore(size)

    def take(self) -> Callable[[], None]:
        """A slot, or BusyError when all are taken; call the returned function exactly once to
        give it back."""
        if not self._slots.acquire(blocking=False):
            raise BusyError(
                f"{self._size} answers are already being written",
                hint="Wait for one to finish, or stop one, then ask again.",
            )
        return self._slots.release


class Answer:
    """One answer on its way from the provider to a reader."""

    def __init__(
        self,
        pieces: Iterator[str],
        *,
        provider: str,
        model: str,
        own: OwnKeyLLM | None,
        release: Callable[[], None],
    ) -> None:
        self._pieces = pieces
        self._provider = provider
        self._model = model
        self._own = own
        self._release = release
        self._stopped = threading.Event()
        self._lock = threading.Lock()
        self._released = False
        self._slot_freed = False
        self._pump_started = False

    async def events(self, closing: Callable[[], bool]) -> AsyncGenerator[str, None]:
        """The SSE stream. The provider is asked when the first event is requested."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Event] = asyncio.Queue()

        def put(event: Event) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, event)
            except RuntimeError:  # the event loop is gone: nobody is listening any more
                self._stopped.set()

        with self._lock:
            if self._stopped.is_set():
                return
            self._pump_started = True
        threading.Thread(
            target=self._pump, args=(put,), name="hulansiao-answer", daemon=True
        ).start()
        idle = 0.0
        while True:
            if closing():
                yield sse("error", dict(SHUTTING_DOWN))
                return
            try:
                kind, data = await asyncio.wait_for(queue.get(), POLL_S)
            except TimeoutError:
                idle += POLL_S
                if idle >= KEEPALIVE_S:
                    idle = 0.0
                    yield ": keepalive\n\n"
                continue
            idle = 0.0
            yield sse(kind, data)
            if kind != "token":
                return

    def stop(self) -> None:
        """End the relay (idempotent). The slot is free at once; the pump, if it runs, closes
        the provider's stream and the one-off client at its next piece."""
        with self._lock:
            self._stopped.set()
            started = self._pump_started
        self._free_slot()
        if not started:
            self._close_pieces()
            self._close_client()

    # ------------------------------------------------------------------ pump thread

    def _pump(self, put: Callable[[Event], None]) -> None:
        chars = 0
        try:
            if self._stopped.is_set():  # stopped before the provider was asked
                return
            for piece in self._pieces:
                if self._stopped.is_set():
                    return
                chars += len(piece)
                put(("token", {"text": piece}))
            if not self._stopped.is_set():
                put(("done", {"provider": self._provider, "model": self._model, "chars": chars}))
        except HulansiaoError as exc:
            if not self._stopped.is_set():
                error: dict[str, JsonValue] = {
                    name: self._scrub(text) for name, text in exc.to_dict().items()
                }
                put(("error", error))
        except Exception as exc:  # noqa: BLE001 - a broken answer must not stop the server
            if not self._stopped.is_set():
                self._log_crash(exc)
                put(
                    (
                        "error",
                        {
                            "code": "internal_error",
                            "message": f"unexpected {type(exc).__name__} while answering",
                            "hint": "Ask again; if it keeps failing, see the server log.",
                        },
                    )
                )
        finally:
            self._close_pieces()
            self._close_client()
            self._free_slot()

    def _log_crash(self, exc: Exception) -> None:
        """Log an unexpected failure. A user's key could hide in the text of such an error,
        so with one in play only the scrubbed message is logged, without the traceback."""
        message = "an answer failed with an unexpected %s: %s"
        if self._own is None:
            logger.error(message, type(exc).__name__, exc, exc_info=exc)
        else:
            logger.error(message, type(exc).__name__, self._own.scrub(str(exc)))

    def _scrub(self, text: str) -> str:
        return text if self._own is None else self._own.scrub(text)

    def _close_pieces(self) -> None:
        close = getattr(self._pieces, "close", None)
        if callable(close):
            close()

    def _close_client(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        if self._own is not None:
            self._own.close()

    def _free_slot(self) -> None:
        with self._lock:
            if self._slot_freed:
                return
            self._slot_freed = True
        self._release()


class AnswerResponse(StreamingResponse):
    """The SSE response for one answer; stops the answer however the response ends."""

    def __init__(self, answer: Answer, closing: Callable[[], bool]) -> None:
        super().__init__(
            answer.events(closing),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self.answer = answer

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.answer.stop()
