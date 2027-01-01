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
class DemoBudget:
    """One reservation covers two bounded inference attempts, including failed requests.

    Serialize admission across processes, never holding the transaction during inference.
    A lease frees a slot after a crash. An active call keeps its slot across midnight.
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
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS reservations ("
                "ticket TEXT PRIMARY KEY, day TEXT NOT NULL, bucket BLOB NOT NULL, "
                "active_until REAL NOT NULL)"
            )

    def _balance(self, db: sqlite3.Connection, now: datetime, bucket: bytes) -> Balance:
        total, used = db.execute(
            "SELECT count(*), count(CASE WHEN bucket = ? THEN 1 END) "
            "FROM reservations WHERE day = ?",
            (bucket, now.date().isoformat()),
        ).fetchone()
        return Balance(
            max(0, min(self.daily - total, self.per_client - used)),
            datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=UTC),
        )

    def status(self, peer: str) -> Balance:
        now = self.clock.now().astimezone(UTC)
        with closing(sqlite3.connect(self.path, timeout=1)) as db:
            return self._balance(db, now, _bucket(peer, now.date().isoformat()))

    @contextmanager
    def reserve(self, peer: str, *, lease_s: float) -> Iterator[Balance]:
        """Charge before any provider call. Never refund an ambiguous upstream failure."""
        ticket = token_hex(16)
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock.now().astimezone(UTC)
            day = now.date().isoformat()
            bucket = _bucket(peer, day)
            db.execute(
                "DELETE FROM reservations WHERE day < ? AND active_until <= ?",
                (day, now.timestamp()),
            )
            balance = self._balance(db, now, bucket)
            if not balance.remaining:
                raise QuotaExhaustedError
            (in_flight,) = db.execute(
                "SELECT count(*) FROM reservations WHERE active_until > ?", (now.timestamp(),)
            ).fetchone()
            if in_flight >= self.concurrent:
                raise DemoBusyError
            db.execute(
                "INSERT INTO reservations VALUES (?, ?, ?, ?)",
                (ticket, day, bucket, now.timestamp() + lease_s),
            )
        try:
            yield Balance(balance.remaining - 1, balance.resets_at)
        finally:
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                db.execute("UPDATE reservations SET active_until = 0 WHERE ticket = ?", (ticket,))
