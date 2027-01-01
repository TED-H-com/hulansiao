"""SQLite plumbing: file permissions, pragmas, migrations, locking and damaged files."""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from hulansiao.core.errors import BusyError, ConfigError, HulansiaoError, StoreError
from hulansiao.core.models import AuditReport
from hulansiao.store.audits import AuditStore
from hulansiao.store.database import (
    Database,
    Migration,
    parse_timestamp,
    timestamp,
    translate,
)
from hulansiao.store.schema import MIGRATIONS

PAGE = 4096


def raw(path: Path) -> closing[sqlite3.Connection]:
    return closing(sqlite3.connect(path, isolation_level=None))


def mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_a_new_store_is_private_wal_and_migrated(store_path: Path) -> None:
    with AuditStore(store_path) as store:
        assert store.stats().schema_version == 1
    assert mode(store_path.parent) == 0o700
    assert mode(store_path) == 0o600
    with raw(store_path) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert connection.execute("PRAGMA auto_vacuum").fetchone() == (2,)
        assert connection.execute("SELECT id, version FROM schema_version").fetchall() == [(1, 1)]
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
    assert tables == [("audits",), ("http_cache",), ("schema_version",)]


def test_an_existing_directory_keeps_its_permissions(tmp_path: Path) -> None:
    tmp_path.chmod(0o750)
    with AuditStore(tmp_path / "hulansiao.sqlite3"):
        pass
    assert mode(tmp_path) == 0o750


def test_reopening_keeps_the_data_and_the_version(store_path: Path, report: AuditReport) -> None:
    with AuditStore(store_path) as store:
        store.save_report(report)
    with AuditStore(store_path) as store:
        assert store.get_report(report.id) == report
        assert store.stats().schema_version == 1
    with raw(store_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM schema_version").fetchone() == (1,)


def test_a_forward_migration_upgrades_an_existing_file(
    store_path: Path, report: AuditReport
) -> None:
    with AuditStore(store_path) as store:
        store.save_report(report)
    pins = Migration(
        version=2,
        description="pinned reports and notes",
        statements=(
            "ALTER TABLE audits ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0",
            "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL)",
        ),
    )
    database = Database.open(store_path, migrations=(*MIGRATIONS, pins))
    try:
        assert database.schema_version == 2
        with database.transaction(write=False) as connection:
            assert connection.execute("SELECT id, pinned FROM audits").fetchall() == [
                (report.id, 0)
            ]
            assert connection.execute("SELECT COUNT(*) FROM notes").fetchone() == (0,)
    finally:
        database.close()
    with pytest.raises(ConfigError, match=r"newer hulansiao \(schema 2; .* up to 1\)") as info:
        AuditStore(store_path)
    assert "Upgrade hulansiao" in info.value.hint


def test_a_failing_migration_leaves_the_file_as_it_was(store_path: Path) -> None:
    with AuditStore(store_path):
        pass
    broken = Migration(
        version=2,
        description="broken",
        statements=("CREATE TABLE half_done (x INTEGER)", "THIS IS NOT SQL"),
    )
    with pytest.raises(HulansiaoError, match="SQLITE_ERROR"):
        Database.open(store_path, migrations=(*MIGRATIONS, broken))
    with raw(store_path) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (1,)
        assert (
            connection.execute("SELECT name FROM sqlite_master WHERE name = 'half_done'").fetchone()
            is None
        )
    with AuditStore(store_path) as store:
        assert store.stats().schema_version == 1


def test_migrations_must_be_numbered_without_gaps(store_path: Path) -> None:
    gap = Migration(version=3, description="gap", statements=("SELECT 1",))
    with pytest.raises(ValueError, match="without gaps"):
        Database.open(store_path, migrations=(*MIGRATIONS, gap))


def test_a_file_that_is_not_a_database(store_path: Path) -> None:
    store_path.parent.mkdir()
    store_path.write_bytes(b"this is a fictional spreadsheet, not SQLite\n" * 200)
    with pytest.raises(ConfigError) as info:
        AuditStore(store_path)
    message = info.value.message
    assert message == (
        "hulansiao.sqlite3 is damaged or is not a hulansiao database (SQLITE_NOTADB)"
    )
    assert "Move hulansiao.sqlite3 out of the hulansiao data directory" in info.value.hint
    assert str(store_path.parent) not in message + info.value.hint


def test_overwritten_pages_are_reported_as_damage(store_path: Path, report: AuditReport) -> None:
    with AuditStore(store_path) as store:
        for number in range(20):
            store.save_report(report.model_copy(update={"id": f"R{number:025d}"}))
    for suffix in ("-wal", "-shm"):
        store_path.with_name(store_path.name + suffix).unlink(missing_ok=True)
    data = store_path.read_bytes()
    assert len(data) > 4 * PAGE
    store_path.write_bytes(data[:PAGE] + b"\xff" * (len(data) - PAGE))

    def open_and_list() -> None:
        with AuditStore(store_path) as store:
            store.list_reports()

    with pytest.raises(ConfigError, match=r"damaged .*\(SQLITE_CORRUPT"):
        open_and_list()


def test_a_held_write_lock_is_waited_for_then_reported(
    store_path: Path, report: AuditReport
) -> None:
    with AuditStore(store_path, busy_timeout_s=0.05) as store, raw(store_path) as other:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(BusyError, match="locked by another hulansiao process") as info:
            store.save_report(report)
        assert info.value.http_status == 503
        assert store.list_reports() == []  # WAL readers are not blocked by the writer
        other.execute("ROLLBACK")
        store.save_report(report)
        assert store.stats().reports == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_an_unwritable_data_directory(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        with pytest.raises(ConfigError, match=r"cannot create hulansiao\.sqlite3") as info:
            AuditStore(locked / "data" / "hulansiao.sqlite3")
        assert "HULANSIAO_HOME" in info.value.hint
    finally:
        locked.chmod(0o700)


def test_a_directory_where_the_file_belongs(store_path: Path) -> None:
    store_path.mkdir(parents=True)
    with pytest.raises(ConfigError) as info:
        AuditStore(store_path)
    assert info.value.message == "hulansiao.sqlite3 cannot be opened for writing (SQLITE_CANTOPEN)"


def test_a_closed_store_refuses_work(store_path: Path) -> None:
    store = AuditStore(store_path)
    store.close()
    store.close()
    with pytest.raises(HulansiaoError, match=r"hulansiao\.sqlite3 is closed"):
        store.list_reports()


def test_a_statement_that_ends_the_transaction_itself(store_path: Path) -> None:
    database = Database.open(store_path, migrations=MIGRATIONS)
    try:
        with (
            pytest.raises(HulansiaoError, match="SQLITE_CONSTRAINT_PRIMARYKEY") as info,
            database.transaction(write=True) as connection,
        ):
            connection.execute("INSERT OR ROLLBACK INTO schema_version (id, version) VALUES (1, 7)")
        assert isinstance(info.value.__cause__, sqlite3.IntegrityError)
        with database.transaction(write=False) as connection:
            assert connection.execute("SELECT version FROM schema_version").fetchone() == (1,)
    finally:
        database.close()


def test_api_misuse_is_not_reported_as_a_file_problem(store_path: Path) -> None:
    database = Database.open(store_path, migrations=MIGRATIONS)
    try:
        with (
            pytest.raises(sqlite3.ProgrammingError, match="bindings"),
            database.transaction(write=True) as connection,
        ):
            connection.execute("DELETE FROM audits WHERE id = ?", ())
        with database.transaction(write=True) as connection:  # the failed one was rolled back
            assert connection.execute("SELECT COUNT(*) FROM audits").fetchone() == (0,)
    finally:
        database.close()


def _sqlite_error(code: int, name: str) -> sqlite3.OperationalError:
    error = sqlite3.OperationalError("fictional failure")
    error.sqlite_errorcode = code
    error.sqlite_errorname = name
    return error


@pytest.mark.parametrize(
    ("error", "kind", "message"),
    [
        (_sqlite_error(13, "SQLITE_FULL"), StoreError, "the disk holding x.db is full"),
        (
            _sqlite_error(10 | (3 << 8), "SQLITE_IOERR_WRITE"),
            StoreError,
            r"reading or writing x.db failed \(SQLITE_IOERR_WRITE\)",
        ),
        (_sqlite_error(8, "SQLITE_READONLY"), StoreError, "cannot be opened for writing"),
        (_sqlite_error(14, "SQLITE_CANTOPEN"), StoreError, "cannot be opened for writing"),
        (_sqlite_error(6, "SQLITE_LOCKED"), BusyError, "locked by another"),
        (_sqlite_error(11, "SQLITE_CORRUPT"), StoreError, "damaged"),
        (_sqlite_error(1, "SQLITE_ERROR"), StoreError, r"failed \(SQLITE_ERROR: fictional"),
        (sqlite3.OperationalError("no code"), StoreError, r"failed \(OperationalError"),
    ],
)
def test_sqlite_failures_are_translated(
    error: sqlite3.Error, kind: type[HulansiaoError], message: str
) -> None:
    translated = translate(error, "x.db")
    assert type(translated) is kind
    assert re.search(message, translated.message), translated.message


def test_timestamps_sort_as_text_and_round_trip() -> None:
    taipei = timezone(timedelta(hours=8))
    moments = [
        datetime(2026, 12, 30, 9, 0, tzinfo=UTC),
        datetime(2026, 12, 30, 18, 0, 0, 1, tzinfo=taipei),
        datetime(2026, 12, 30, 10, 0),
    ]
    stamps = [timestamp(moment) for moment in moments]
    assert stamps == [
        "2026-12-30T09:00:00.000000+00:00",
        "2026-12-30T10:00:00.000001+00:00",
        "2026-12-30T10:00:00.000000+00:00",
    ]
    assert sorted(stamps) == [stamps[0], stamps[2], stamps[1]]
    assert parse_timestamp(stamps[1]) == moments[1]
    assert parse_timestamp("2026-12-30T10:00:00") == datetime(2026, 12, 30, 10, 0, tzinfo=UTC)


def test_store_errors_are_config_errors_with_their_own_code() -> None:
    error = translate(_sqlite_error(11, "SQLITE_CORRUPT"), "x.db")
    assert isinstance(error, ConfigError)
    assert (error.code, error.exit_code, error.http_status) == ("store_error", 3, 500)


@pytest.mark.parametrize("timeout", [0.0, 1.0])
def test_wal_upgrade_waits_for_first_reader_only_within_budget(
    store_path: Path, monkeypatch: pytest.MonkeyPatch, timeout: float
) -> None:
    # A rollback-journal reader prevents a new connection from enabling WAL.
    store_path.parent.mkdir(parents=True, exist_ok=True)
    pauses: list[float] = []
    with raw(store_path) as reader:
        reader.execute("PRAGMA journal_mode = DELETE").fetchone()
        reader.execute("CREATE TABLE held (id INTEGER)")
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM held").fetchall()

        def release(seconds: float) -> None:
            pauses.append(seconds)
            reader.execute("ROLLBACK")

        monkeypatch.setattr("hulansiao.store.database.time.sleep", release)
        if not timeout:
            with pytest.raises(BusyError):
                AuditStore(store_path, busy_timeout_s=timeout)
            assert not pauses
        else:
            database = Database.open(store_path, migrations=MIGRATIONS, busy_timeout_s=timeout)
            with closing(database), database.transaction(write=False) as db:
                assert db.execute("PRAGMA busy_timeout").fetchone() == (1000,)
                assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert len(pauses) == 1
            assert 0 < pauses[0] <= timeout
