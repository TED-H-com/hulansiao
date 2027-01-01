"""A dedicated SQLite budget for the public demo. No text, keys or reports are stored."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from secrets import token_hex

from hulansiao.core.ports import Clock, SystemClock


class QuotaExhaustedError(Exception):
    """One of the UTC daily budgets has no remaining calls."""


class DemoBusyError(Exception):
    """The shared demo is at its in-flight limit."""


@dataclass(frozen=True)
class Balance:
    remaining: int
    resets_at: datetime


def _bucket(peer: str, day: str) -> bytes:
    """Use one bucket for a v6 /64, IPv4 aliases or an unidentifiable peer.

    A daily digest limits linkage across days. Treat the digest as pseudonymous data.
    Never use a request header here. The caller passes the transport peer.
    """
    try:
        address = ip_address(peer)
    except ValueError:
        key = b"unknown"
    else:
        if isinstance(address, IPv6Address):
            key = address.ipv4_mapped.packed if address.ipv4_mapped else address.packed[:8]
        else:
            key = address.packed
    return hashlib.sha256(day.encode("ascii") + key).digest()


@dataclass(frozen=True)
class QuotaLimits:
    daily: int
    per_client: int
    concurrent: int


@dataclass(frozen=True)
class QuotaState:
    """Aggregate operator view. No peer identifiers or ticket references."""

    day: str
    spent: int
    used: int
    remaining: int
    in_flight: int
    ceiling: QuotaLimits
    limits: QuotaLimits
    paused: bool
    revision: int


class QuotaConflictError(Exception):
    """A stale dashboard cannot reset unseen spend or supersede another operator."""


@dataclass(frozen=True)
class DemoBudget:
    """One reservation covers two bounded inference attempts, including failed requests.

    Serialize admission across processes, never holding the transaction during inference.
    A lease frees a slot after a crash. An active call keeps its slot across midnight.
    Runtime limits can tighten the hard ceilings. A reset clears only the soft counters.
    """

    path: Path
    daily: int = 24
    per_client: int = 3
    concurrent: int = 2
    clock: Clock = field(default_factory=SystemClock)

    def __post_init__(self) -> None:
        if min(self.daily, self.per_client, self.concurrent) < 1:
            raise ValueError("Demo limits must be positive")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._transaction(write=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS reservations ("
                "ticket TEXT PRIMARY KEY, day TEXT NOT NULL, bucket BLOB NOT NULL, "
                "active_until REAL NOT NULL, credited INTEGER NOT NULL DEFAULT 0)"
            )
            # Preserve all reservations from before soft limits were introduced.
            if "credited" not in {row[1] for row in db.execute("PRAGMA table_info(reservations)")}:
                db.execute(
                    "ALTER TABLE reservations ADD COLUMN credited INTEGER NOT NULL DEFAULT 0"
                )
            db.execute(
                "CREATE TABLE IF NOT EXISTS quota_policy ("
                "id INTEGER PRIMARY KEY CHECK (id=1), daily INTEGER, per_client INTEGER, "
                "concurrent INTEGER, paused INTEGER DEFAULT 0, revision INTEGER DEFAULT 0)"
            )
            db.execute("INSERT OR IGNORE INTO quota_policy(id) VALUES (1)")

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def _snapshot(
        self, db: sqlite3.Connection, now: datetime, bucket: bytes | None = None
    ) -> tuple[QuotaState, Balance]:
        day = now.date().isoformat()
        daily, per_client, concurrent, paused, revision = db.execute(
            "SELECT daily, per_client, concurrent, paused, revision FROM quota_policy WHERE id=1"
        ).fetchone()
        ceiling = QuotaLimits(self.daily, self.per_client, self.concurrent)
        limits = QuotaLimits(
            min(self.daily, daily or self.daily),
            min(self.per_client, per_client or self.per_client),
            min(self.concurrent, concurrent or self.concurrent),
        )
        spent, used, client_spent, client_used, active = db.execute(
            "SELECT count(CASE WHEN day=:day THEN 1 END), "
            "count(CASE WHEN day=:day AND credited=0 THEN 1 END), "
            "count(CASE WHEN day=:day AND bucket=:bucket THEN 1 END), "
            "count(CASE WHEN day=:day AND bucket=:bucket AND credited=0 THEN 1 END), "
            "count(CASE WHEN active_until>:now THEN 1 END) FROM reservations",
            {"day": day, "bucket": bucket, "now": now.timestamp()},
        ).fetchone()
        remaining = 0 if paused else max(0, min(self.daily - spent, limits.daily - used))
        peer = min(remaining, self.per_client - client_spent, limits.per_client - client_used)
        return (
            QuotaState(
                day, spent, used, remaining, active, ceiling, limits, bool(paused), revision
            ),
            Balance(
                max(0, peer),
                datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=UTC),
            ),
        )

    def status(self, peer: str) -> Balance:
        with self._transaction() as db:
            now = self.clock.now().astimezone(UTC)
            return self._snapshot(db, now, _bucket(peer, now.date().isoformat()))[1]

    def overview(self) -> QuotaState:
        with self._transaction() as db:
            return self._snapshot(db, self.clock.now().astimezone(UTC))[0]

    def configure(self, revision: int, limits: QuotaLimits, *, paused: bool) -> QuotaState:
        if not (
            1 <= limits.daily <= self.daily
            and 1 <= limits.per_client <= self.per_client
            and 1 <= limits.concurrent <= self.concurrent
        ):
            raise ValueError("Outside process limits")
        with self._transaction(write=True) as db:
            changed = db.execute(
                "UPDATE quota_policy SET daily=?, per_client=?, concurrent=?, paused=?, "
                "revision=revision+1 WHERE id=1 AND revision=?",
                (limits.daily, limits.per_client, limits.concurrent, paused, revision),
            )
            if not changed.rowcount:
                raise QuotaConflictError
            return self._snapshot(db, self.clock.now().astimezone(UTC))[0]

    def reset(self, revision: int, *, day: str, spent: int) -> QuotaState:
        with self._transaction(write=True) as db:
            now = self.clock.now().astimezone(UTC)
            state = self._snapshot(db, now)[0]
            if state.in_flight or (state.revision, state.day, state.spent) != (
                revision,
                day,
                spent,
            ):
                raise QuotaConflictError
            db.execute("UPDATE reservations SET credited=1 WHERE day=?", (day,))
            db.execute("UPDATE quota_policy SET revision=revision+1 WHERE id=1")
            return self._snapshot(db, now)[0]

    @contextmanager
    def reserve(self, peer: str, *, lease_s: float) -> Iterator[Balance]:
        """Charge before any provider call. Never refund an ambiguous upstream failure."""
        ticket = token_hex(16)
        with self._transaction(write=True) as db:
            now = self.clock.now().astimezone(UTC)
            day = now.date().isoformat()
            bucket = _bucket(peer, day)
            db.execute(
                "DELETE FROM reservations WHERE day < ? AND active_until <= ?",
                (day, now.timestamp()),
            )
            state, balance = self._snapshot(db, now, bucket)
            if not balance.remaining:
                raise QuotaExhaustedError
            if state.in_flight >= state.limits.concurrent:
                raise DemoBusyError
            db.execute(
                "INSERT INTO reservations(ticket, day, bucket, active_until) VALUES (?, ?, ?, ?)",
                (ticket, day, bucket, now.timestamp() + lease_s),
            )
        try:
            yield Balance(balance.remaining - 1, balance.resets_at)
        finally:
            with self._transaction(write=True) as db:
                db.execute("UPDATE reservations SET active_until = 0 WHERE ticket = ?", (ticket,))
