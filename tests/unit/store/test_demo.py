"""Daily quota and concurrent admission for the separately deployed demo."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hulansiao.core.ports import FixedClock
from hulansiao.store.demo import (
    DemoBudget,
    DemoBusyError,
    QuotaConflictError,
    QuotaExhaustedError,
    QuotaLimits,
)

START = datetime(2026, 12, 29, 23, 59, 55, tzinfo=UTC)
PEER = "192.0.2.9"


def _budget(tmp_path: Path, seconds: int = 0) -> DemoBudget:
    return DemoBudget(
        tmp_path / "demo.sqlite3",
        daily=3,
        per_client=2,
        concurrent=1,
        clock=FixedClock(START + timedelta(seconds=seconds)),
    )


def test_budget_survives_restart_and_charges_failed_attempts(tmp_path: Path) -> None:
    budget = _budget(tmp_path)
    assert budget.status(PEER).remaining == 2
    with budget.reserve(PEER, lease_s=60) as receipt:
        assert receipt.remaining == 1
        assert receipt.resets_at == START + timedelta(seconds=5)
        with pytest.raises(DemoBusyError), _budget(tmp_path).reserve(PEER, lease_s=60):
            pytest.fail("overbooked")
    with pytest.raises(TimeoutError), _budget(tmp_path).reserve("::ffff:192.0.2.9", lease_s=60):
        raise TimeoutError
    with pytest.raises(QuotaExhaustedError), _budget(tmp_path).reserve(PEER, lease_s=60):
        pytest.fail("lost per-client count")
    assert PEER.encode() not in budget.path.read_bytes()
    with budget.reserve("2001:db8::20", lease_s=60) as receipt:
        assert receipt.remaining == 0
    assert budget.status("2001:db8:1::28").remaining == 0
    assert _budget(tmp_path, seconds=6).status(PEER).remaining == 2


def test_ipv6_privacy_addresses_and_midnight_lease(tmp_path: Path) -> None:
    budget = _budget(tmp_path)
    with budget.reserve("2001:db8::11", lease_s=60):
        assert budget.status("2001:db8::99").remaining == 1
        assert budget.status("2001:db8:2::99").remaining == 2
        next_day = _budget(tmp_path, seconds=6)
        with pytest.raises(DemoBusyError), next_day.reserve(PEER, lease_s=60):
            pytest.fail("midnight released active slot")
        with _budget(tmp_path, seconds=61).reserve(PEER, lease_s=60) as receipt:
            assert receipt.remaining == 1


def test_concurrent_spend_is_atomic(tmp_path: Path) -> None:
    path = tmp_path / "quota.db"
    budgets = [
        DemoBudget(path, daily=4, per_client=3, concurrent=8, clock=FixedClock(START))
        for _ in range(8)
    ]

    def attempt(budget: DemoBudget) -> bool:
        try:
            with budget.reserve(PEER, lease_s=60):
                return True
        except QuotaExhaustedError:
            return False

    with ThreadPoolExecutor(max_workers=8) as executor:
        assert sum(executor.map(attempt, budgets)) == 3
    assert budgets[0].status("198.51.100.22").remaining == 1


def test_live_limits_and_reset_cannot_defeat_ceiling(tmp_path: Path) -> None:
    admin = _budget(tmp_path)
    shared = _budget(tmp_path)
    assert admin.overview().ceiling == QuotaLimits(3, 2, 1)
    reduced = admin.configure(0, QuotaLimits(2, 1, 1), paused=False)
    assert reduced.remaining == 2
    assert shared.status(PEER).remaining == 1
    with shared.reserve(PEER, lease_s=10):
        assert admin.overview().in_flight == 1
        with pytest.raises(QuotaConflictError):
            admin.reset(1, day=reduced.day, spent=1)
    with pytest.raises(QuotaConflictError):
        admin.reset(1, day=reduced.day, spent=0)
    assert shared.status(PEER).remaining == 0
    reset = admin.reset(1, day=reduced.day, spent=1)
    assert reset.spent == 1
    assert reset.used == 0
    assert reset.remaining == 2
    with shared.reserve(PEER, lease_s=10):
        assert admin.overview().spent == 2
    admin.reset(2, day=reduced.day, spent=2)
    assert shared.status(PEER).remaining == 0
    assert shared.status("192.0.2.24").remaining == 1
    with shared.reserve("192.0.2.24", lease_s=10):
        assert admin.overview().remaining == 0
    admin.reset(3, day=reduced.day, spent=3)
    assert admin.overview().remaining == 0
    with pytest.raises(QuotaConflictError):
        _budget(tmp_path, 6).reset(4, day=reduced.day, spent=0)
    assert _budget(tmp_path, 6).status(PEER).remaining == 1


def test_reject_overrides_above_process_caps_and_stale_operator(tmp_path: Path) -> None:
    admin = _budget(tmp_path)
    gateway = _budget(tmp_path)
    limits = admin.overview().limits
    for invalid in (QuotaLimits(4, 2, 1), QuotaLimits(3, 3, 1), QuotaLimits(3, 2, 2)):
        with pytest.raises(ValueError, match="limits"):
            admin.configure(0, invalid, paused=False)
    with gateway.reserve(PEER, lease_s=30):
        paused = admin.configure(0, limits, paused=True)
        assert paused.in_flight == 1
        assert paused.paused
        with pytest.raises(QuotaConflictError):
            admin.configure(0, limits, paused=False)
    assert gateway.status(PEER).remaining == 0
    with pytest.raises(QuotaExhaustedError), gateway.reserve(PEER, lease_s=30):
        pytest.fail("admitted while paused")
    admin.configure(1, limits, paused=False)
    assert gateway.status(PEER).remaining == 1


def test_old_schema_migration_preserves_spent_attempts(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "demo.sqlite3")) as db, db:
        db.execute(
            "CREATE TABLE reservations (ticket TEXT PRIMARY KEY, day TEXT NOT NULL, "
            "bucket BLOB NOT NULL, active_until REAL NOT NULL)"
        )
        db.execute("INSERT INTO reservations VALUES ('old', '2026-12-29', x'00', 0)")
    assert _budget(tmp_path).overview().spent == 1
    assert _budget(tmp_path).overview().used == 1
