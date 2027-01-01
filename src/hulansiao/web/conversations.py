"""Short-lived continuation tokens for a single live job.

The browser never supplies a transcript. Each successful answer creates a new opaque
snapshot, so concurrent follow-ups cannot accidentally interleave. Evicting a job evicts
all of its snapshots. Nothing here belongs in the report or the history database.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

from hulansiao.core.errors import NotReadyError
from hulansiao.core.text import truncate

MAX_TURNS: Final = 4
MAX_ANSWER_CONTEXT: Final = 2_000
MAX_SNAPSHOTS: Final = 8
CONTEXT_TTL_S: Final = 900
type History = tuple[tuple[str, str], ...]
type Scope = tuple[str, str, str, bool]  # finding, provider, model, per-request key


@dataclass(frozen=True)
class _Snapshot:
    scope: Scope
    expires: float
    history: History = field(repr=False)


class Conversations:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._snapshots: OrderedDict[str, _Snapshot] = OrderedDict()
        self._lock = threading.Lock()
        self._clock = clock

    def _prune(self) -> None:
        now = self._clock()
        while self._snapshots and next(iter(self._snapshots.values())).expires <= now:
            self._snapshots.popitem(last=False)

    def history(self, scope: Scope, conversation_id: str) -> History:
        if conversation_id == "new":
            return ()
        with self._lock:
            self._prune()
            snapshot = self._snapshots.get(conversation_id)
            if snapshot is None or scope != snapshot.scope:
                raise NotReadyError(
                    "This conversation expired or belongs to another finding or provider.",
                    hint="Start a new conversation.",
                )
            return snapshot.history

    def remember(self, scope: Scope, previous: History, question: str, answer: str) -> str:
        history = (*previous, (question, truncate(answer, MAX_ANSWER_CONTEXT)))[-MAX_TURNS:]
        token = secrets.token_urlsafe(24)
        with self._lock:
            self._prune()
            if len(self._snapshots) >= MAX_SNAPSHOTS:
                self._snapshots.popitem(last=False)
            self._snapshots[token] = _Snapshot(scope, self._clock() + CONTEXT_TTL_S, history)
        return token
