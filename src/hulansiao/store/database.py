"""SQLite plumbing for the store: one locked connection, WAL, forward migrations, clear errors.

The store is one SQLite file in the hulansiao data directory (Settings.db_path). A single
connection is shared by every thread behind a lock; other processes coordinate through SQLite's
own file locking and are waited for up to the busy timeout. Every sqlite3 failure surfaces as a
HulansiaoError that names the file (never its full path) and says what to do about it.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from hulansiao.core.errors import BusyError, HulansiaoError, StoreError

_DAMAGED: Final = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})
_LOCKED: Final = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})
_NO_ACCESS: Final = frozenset(
    {sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_AUTH}
)
_ACCESS_HINT: Final = (
    "Check that the hulansiao data directory is writable, or set HULANSIAO_HOME to another one."
)

_VERSION_TABLE: Final = (
    "CREATE TABLE IF NOT EXISTS schema_version ("
    "id INTEGER PRIMARY KEY CHECK (id = 1), "
    "version INTEGER NOT NULL CHECK (version >= 0))"
)
_SET_VERSION: Final = (
    "INSERT INTO schema_version (id, version) VALUES (1, ?) "
    "ON CONFLICT (id) DO UPDATE SET version = excluded.version"
)


@dataclass(frozen=True)
class Migration:
    """One forward schema step, applied in the same transaction as its version bump."""

    version: int
    description: str
    statements: tuple[str, ...]


class Database:
    """A migrated SQLite file behind a lock; use `transaction()` for every statement."""

    def __init__(self, connection: sqlite3.Connection, name: str) -> None:
        self._connection: sqlite3.Connection | None = connection
        self._lock = threading.RLock()
        self.name = name
        self.schema_version = 0

    @classmethod
    def open(
        cls, path: Path, *, migrations: Sequence[Migration], busy_timeout_s: float = 5.0
    ) -> Database:
        """Create the file if needed (directory 0700, file 0600), configure it and migrate it."""
        _prepare_file(path)
        try:
            connection = sqlite3.connect(
                path, timeout=busy_timeout_s, isolation_level=None, check_same_thread=False
            )
        except sqlite3.Error as exc:
            raise translate(exc, path.name) from exc
        database = cls(connection, path.name)
        try:
            database._configure(busy_timeout_s)
            database._migrate(migrations)
        except BaseException:
            connection.close()
            raise
        return database

    @contextlib.contextmanager
    def transaction(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        """BEGIN (IMMEDIATE for writes) ... COMMIT under the lock; any error rolls back."""
        with self._guarded() as connection:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield connection
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    with contextlib.suppress(sqlite3.Error):
                        connection.execute("ROLLBACK")
                raise

    def reclaim(self) -> None:
        """Hand pages freed by deletions back to the file system."""
        with self._guarded() as connection:
            connection.execute("PRAGMA incremental_vacuum").fetchall()

    def size_bytes(self) -> int:
        """Size of the main database file (pages in use plus free pages), without the WAL."""
        with self._guarded() as connection:
            pages = connection.execute("PRAGMA page_count").fetchone()[0]
            page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        return int(pages) * int(page_size)

    def close(self) -> None:
        with self._lock:
            connection, self._connection = self._connection, None
            if connection is None:
                return
            with contextlib.suppress(sqlite3.Error):
                connection.execute("PRAGMA optimize")
            connection.close()

    @contextlib.contextmanager
    def _guarded(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise HulansiaoError(f"{self.name} is closed")
            try:
                yield connection
            except (sqlite3.ProgrammingError, sqlite3.InterfaceError):
                raise  # API misuse is a bug in hulansiao, not a problem with the file
            except sqlite3.Error as exc:
                raise translate(exc, self.name) from exc

    def _configure(self, busy_timeout_s: float) -> None:
        with self._guarded() as connection:
            connection.execute("PRAGMA trusted_schema = OFF")
            connection.execute("PRAGMA foreign_keys = ON")
            if connection.execute("PRAGMA page_count").fetchone()[0] == 0:
                # Only a brand-new file can switch; it lets purges shrink the file later.
                connection.execute("PRAGMA auto_vacuum = INCREMENTAL")
            # Use only one waiting budget for this transition. All later
            # operations use the original timeout. An open failure closes it.
            timeout_ms = int(connection.execute("PRAGMA busy_timeout").fetchone()[0])
            connection.execute("PRAGMA busy_timeout = 0")
        # Switching the initial journal mode can bypass SQLite's busy handler
        # when multiple new connections hold read locks. Release the statement
        # before retrying. Never replay a migration or a report write.
        deadline = time.monotonic() + busy_timeout_s
        delay = 0.005
        while True:
            try:
                with self._guarded() as connection:
                    connection.execute("PRAGMA journal_mode = WAL").fetchone()
                break
            except BusyError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(delay, remaining))
                delay = min(delay * 2, 0.1)
        with self._guarded() as connection:
            connection.execute(f"PRAGMA busy_timeout = {timeout_ms}")
            connection.execute("PRAGMA synchronous = NORMAL")

    def _migrate(self, migrations: Sequence[Migration]) -> None:
        latest = len(migrations)
        if [migration.version for migration in migrations] != list(range(1, latest + 1)):
            raise ValueError("migrations must be numbered 1, 2, 3, ... without gaps")
        with self._guarded() as connection:
            current = _version(connection)
        if current != latest:
            with self.transaction(write=True) as connection:
                connection.execute(_VERSION_TABLE)
                current = _version(connection)
                if current > latest:
                    raise StoreError(
                        f"{self.name} was written by a newer hulansiao "
                        f"(schema {current}; this version knows up to {latest})",
                        hint="Upgrade hulansiao, or set HULANSIAO_HOME to another directory.",
                    )
                for migration in migrations[current:]:
                    for statement in migration.statements:
                        connection.execute(statement)
                    connection.execute(_SET_VERSION, (migration.version,))
        self.schema_version = latest


def _version(connection: sqlite3.Connection) -> int:
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if exists is None:
        return 0
    row = connection.execute("SELECT version FROM schema_version WHERE id = 1").fetchone()
    return 0 if row is None else int(row[0])


def _prepare_file(path: Path) -> None:
    """Create the data directory (0700 when hulansiao creates it) and the file (0600)."""
    try:
        try:
            path.parent.mkdir(mode=0o700, parents=True)
        except FileExistsError:
            pass  # an existing directory keeps the permissions its owner chose
        else:
            path.parent.chmod(0o700)  # mkdir() filters the mode through the umask
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return
    except OSError as exc:
        raise StoreError(
            f"cannot create {path.name} in the hulansiao data directory ({exc.strerror})",
            hint=_ACCESS_HINT,
        ) from exc
    os.close(descriptor)


def translate(exc: sqlite3.Error, name: str) -> HulansiaoError:
    """A HulansiaoError that says what went wrong with the database file `name`."""
    code = getattr(exc, "sqlite_errorcode", None)
    label = getattr(exc, "sqlite_errorname", None) or type(exc).__name__
    primary = code & 0xFF if isinstance(code, int) else None
    if primary in _DAMAGED:
        return StoreError(
            f"{name} is damaged or is not a hulansiao database ({label})",
            hint=f"Move {name} out of the hulansiao data directory to start an empty store, "
            "or set HULANSIAO_HOME to another directory.",
        )
    if primary in _LOCKED:
        return BusyError(
            f"{name} is locked by another hulansiao process ({label})",
            hint="Wait for the other audit to finish, then try again.",
        )
    if primary in _NO_ACCESS:
        return StoreError(f"{name} cannot be opened for writing ({label})", hint=_ACCESS_HINT)
    if primary == sqlite3.SQLITE_FULL:
        return StoreError(
            f"the disk holding {name} is full",
            hint="Free disk space, or purge the HTTP response cache.",
        )
    if primary == sqlite3.SQLITE_IOERR:
        return StoreError(f"reading or writing {name} failed ({label})", hint=_ACCESS_HINT)
    return StoreError(f"the audit store {name} failed ({label}: {exc})")


def timestamp(moment: datetime) -> str:
    """UTC ISO-8601 with microseconds: sorts as text in time order."""
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat(timespec="microseconds")


def parse_timestamp(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
