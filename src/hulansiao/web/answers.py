"""Relays an LLM's answer about one finding to the browser as Server-Sent Events.

Optional evidence precedes token events. A successful done event includes provider, model,
character count and an opt-in continuation token. An error ends the stream without a token.

The provider's stream blocks, so a daemon thread pumps it into an asyncio queue and the event
loop only waits on that queue. When the response ends early (the reader pressed Stop or left,
or the server is shutting down) the relay stops at once and cancels the pump's wait for the
provider (service.interrogation.stoppable); the pump closes the provider's stream and exits.
The answer's slot is freed only then, so MAX_ANSWERS also bounds the provider connections and
threads still open. A one-off client built from the user's own key is closed exactly once
when the pump is done, and the key is scrubbed from every error text.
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

from hulansiao.core.errors import BusyError, HulansiaoError, LimitExceededError
from hulansiao.core.ports import CancelToken
from hulansiao.service.byok import OwnKeyLLM
from hulansiao.service.evidence_tools import EvidenceResult
from hulansiao.service.interrogation import stoppable
from hulansiao.web.conversations import MAX_ANSWER_CONTEXT

logger = logging.getLogger(__name__)

#: Answers relayed at the same time; each one holds a provider connection and a thread.
MAX_ANSWERS: Final = 4
MAX_PENDING_EVENTS: Final = 32
#: An upstream may ignore max_tokens. Bound both the client transcript and the relay.
MAX_ANSWER_CHARS: Final = 128_000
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


def _answer_length(existing: int, piece: str) -> int:
    total = existing + len(piece)
    if total > MAX_ANSWER_CHARS:
        raise LimitExceededError("The answer exceeded the response limit.")
    return total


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
    """One answer on its way from the provider to a reader.

    Its provider stream, its one-off client and its slot are released by stop() when the pump
    never ran, and otherwise by the pump as it exits."""

    def __init__(
        self,
        pieces: Iterator[str | EvidenceResult],
        *,
        provider: str,
        model: str,
        own: OwnKeyLLM | None,
        release: Callable[[], None],
        remember: Callable[[str], str] | None = None,
    ) -> None:
        self._pieces = pieces
        self._provider = provider
        self._model = model
        self._own = own
        self._release = release
        self._remember = remember
        self._stop = CancelToken()
        self._lock = threading.Lock()
        self._released = False
        self._pump_started = False

    async def events(self, closing: Callable[[], bool]) -> AsyncGenerator[str, None]:
        """The SSE stream. The provider is asked when the first event is requested."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Event] = asyncio.Queue()
        # Count callbacks waiting on the event loop as well as queued events. A slow
        # browser must not let the provider fill memory, or block stop() indefinitely.
        pending = threading.BoundedSemaphore(MAX_PENDING_EVENTS)

        def put(event: Event) -> None:
            while not self._stop.cancelled:
                if pending.acquire(timeout=POLL_S):
                    break
            else:
                return
            try:
                loop.call_soon_threadsafe(queue.put_nowait, event)
            except RuntimeError:  # the event loop is gone: nobody is listening any more
                self._stop.cancel("nobody is listening any more")

        if self._stop.cancelled:
            return
        threading.Thread(
            target=self._pump, args=(put,), name="hulansiao-answer", daemon=True
        ).start()
        idle = 0.0
        while True:
            if closing():
                self.stop()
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
            pending.release()
            idle = 0.0
            yield sse(kind, data)
            if kind in {"done", "error"}:
                return

    def stop(self) -> None:
        """End the relay (idempotent). Before the pump runs, the provider's stream and the
        one-off client are closed and the slot is freed right here. Once it runs, its wait for
        the provider is cancelled, and the pump closes both and frees the slot as it exits."""
        with self._lock:
            self._stop.cancel("the reader stopped the answer")
            started = self._pump_started
        if not started:
            self._release_resources()

    # ------------------------------------------------------------------ pump thread

    def _begin(self) -> bool:
        """The pump takes over the stream, the client and the slot; False when stop() came
        first and released them before the provider was asked."""
        with self._lock:
            if self._stop.cancelled:
                return False
            self._pump_started = True
            return True

    def _pump(self, put: Callable[[Event], None]) -> None:
        """Relay the pieces, release the stream, the client and the slot, and only then send
        the last event, so a reader told the answer ended can ask again at once."""
        if not self._begin():
            return
        chars = 0
        retained = ""
        try:
            with stoppable(self._stop):
                for piece in self._pieces:
                    if self._stop.cancelled:
                        return
                    if isinstance(piece, EvidenceResult):
                        put(("evidence", piece.payload()))
                    else:
                        chars = _answer_length(chars, piece)
                        if self._remember and len(retained) <= MAX_ANSWER_CONTEXT:
                            retained += piece[: MAX_ANSWER_CONTEXT + 1 - len(retained)]
                        put(("token", {"text": piece}))
                    self._stop.raise_if_cancelled()
            done: dict[str, JsonValue] = {
                "provider": self._provider,
                "model": self._model,
                "chars": chars,
            }
            if self._remember and retained.strip() and not self._stop.cancelled:
                done["conversation_id"] = self._remember(retained)
            last: Event = ("done", done)
        except HulansiaoError as exc:  # a read cut short by stop() ends with AuditCancelledError
            error: dict[str, JsonValue] = {
                name: self._scrub(text) for name, text in exc.to_dict().items()
            }
            last = ("error", error)
        except Exception as exc:  # noqa: BLE001 - a broken answer must not stop the server
            if not self._stop.cancelled:
                self._log_crash(exc)
            last = (
                "error",
                {
                    "code": "internal_error",
                    "message": f"unexpected {type(exc).__name__} while answering",
                    "hint": "Ask again; if it keeps failing, see the server log.",
                },
            )
        finally:
            self._release_resources()
        if not self._stop.cancelled:
            put(last)

    def _log_crash(self, exc: Exception) -> None:
        """Log an unexpected failure. A user's key could hide in the text of such an error,
        so with one in play only the scrubbed message is logged, without the traceback."""
        message = "an answer failed with an unexpected %s: %s"
        if self._own is None:
            logger.error("an answer failed with an unexpected %s", type(exc).__name__)
        else:
            logger.error(message, type(exc).__name__, self._own.scrub(str(exc)))

    def _scrub(self, text: str) -> str:
        return text if self._own is None else self._own.scrub(text)

    def _release_resources(self) -> None:
        """A failing stream close must not orphan the client, slot or final event."""
        with self._lock:
            if self._released:
                return
            self._released = True
        try:
            for resource in (self._pieces, self._own):
                try:
                    close = getattr(resource, "close", None)
                    if callable(close):
                        close()
                except Exception as exc:  # noqa: BLE001 - third-party cleanup is best effort
                    self._log_crash(exc)
        finally:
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
