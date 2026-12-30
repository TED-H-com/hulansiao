"""HttpCache: the fetcher's response cache in SQLite (expiry, byte budget, purge, damage)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from hulansiao.core.errors import ConfigError
from hulansiao.core.ports import FetchResult
from hulansiao.store.audits import AuditStore

T0 = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
BUDGET = 40_000


@dataclass
class MovingClock:
    at: datetime

    def now(self) -> datetime:
        return self.at

    def today(self) -> date:
        return self.at.date()

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def fetched(
    body: bytes = b"<p>fictional</p>", *, url: str = "https://news.example.org/a"
) -> FetchResult:
    return FetchResult(
        url=url,
        status=200,
        headers={"content-type": "text/html; charset=utf-8", "Set-Cookie": "tracking=1"},
        body=body,
        retrieved_at=T0 - timedelta(seconds=5),
    )


@pytest.fixture
def clock() -> MovingClock:
    return MovingClock(T0)


@pytest.fixture
def store(store_path: Path, clock: MovingClock) -> Iterator[AuditStore]:
    with AuditStore(store_path, clock=clock, cache_max_bytes=BUDGET) as opened:
        yield opened


def test_round_trip_without_cookies(store: AuditStore) -> None:
    cache = store.http_cache
    cache.put("k1", fetched(), 600)
    assert cache.get("k1") == FetchResult(
        url="https://news.example.org/a",
        status=200,
        headers={"content-type": "text/html; charset=utf-8"},
        body=b"<p>fictional</p>",
        retrieved_at=T0 - timedelta(seconds=5),
        from_cache=True,
    )
    assert cache.get("missing") is None


def test_a_put_replaces_the_entry_for_the_same_key(store: AuditStore) -> None:
    store.http_cache.put("k", fetched(b"first"), 600)
    store.http_cache.put("k", fetched(b"second"), 600)
    hit = store.http_cache.get("k")
    assert hit is not None
    assert hit.body == b"second"
    assert store.stats().cache_entries == 1


def test_entries_expire_after_their_ttl(store: AuditStore, clock: MovingClock) -> None:
    cache = store.http_cache
    cache.put("k", fetched(), 60)
    clock.advance(59)
    assert cache.get("k") is not None
    clock.advance(1)
    assert cache.get("k") is None
    assert (store.stats().cache_entries, store.stats().cache_expired) == (1, 1)
    cache.put("other", fetched(), 60)  # every write sweeps expired rows
    assert (store.stats().cache_entries, store.stats().cache_expired) == (1, 0)


@pytest.mark.parametrize("ttl", [0, -30])
def test_a_non_positive_ttl_is_not_stored(store: AuditStore, ttl: int) -> None:
    store.http_cache.put("k", fetched(), ttl)
    assert store.stats().cache_entries == 0


def test_a_ttl_beyond_a_year_is_capped(store: AuditStore, clock: MovingClock) -> None:
    store.http_cache.put("k", fetched(), 10**12)
    clock.advance(366 * 24 * 3600 - 1)
    assert store.http_cache.get("k") is not None
    clock.advance(1)
    assert store.http_cache.get("k") is None


def test_the_byte_budget_evicts_the_oldest_entries(store: AuditStore, clock: MovingClock) -> None:
    for number in range(15):
        clock.advance(1)
        page = fetched(b"x" * 3_900, url=f"https://news.example.org/{number:02d}")
        store.http_cache.put(f"k{number:02d}", page, 3600)
        assert store.stats().cache_bytes <= BUDGET
    kept = [n for n in range(15) if store.http_cache.get(f"k{n:02d}") is not None]
    assert kept == list(range(6, 15))
    assert store.stats().cache_bytes <= BUDGET * 0.9


def test_an_entry_larger_than_its_share_is_not_kept(store: AuditStore) -> None:
    store.http_cache.put("small", fetched(), 600)
    store.http_cache.put("huge", fetched(b"x" * (BUDGET // 4)), 600)
    assert store.http_cache.get("huge") is None
    assert store.http_cache.get("small") is not None


def test_purge_empties_the_cache_and_shrinks_the_file(store_path: Path) -> None:
    with AuditStore(store_path, clock=MovingClock(T0)) as store:
        for number in range(20):
            page = fetched(bytes([number]) * 100_000, url=f"https://cdn.example.net/{number}")
            store.http_cache.put(f"k{number}", page, 3600)
        before = store.stats()
        assert (before.cache_entries, before.database_bytes > 2_000_000) == (20, True)
        assert store.purge_cache() == 20
        after = store.stats()
        assert (after.cache_entries, after.cache_bytes) == (0, 0)
        assert after.database_bytes < before.database_bytes // 4
        assert store.http_cache.get("k3") is None


@pytest.mark.parametrize(
    "damage",
    [
        "headers = 'not json'",
        "headers = '[\"a list\"]'",
        "headers = '{\"n\": 1}'",
        "body = 'text instead of bytes'",
        "retrieved_at = 'yesterday'",
    ],
)
def test_a_damaged_entry_is_reported(store: AuditStore, store_path: Path, damage: str) -> None:
    store.http_cache.put("k", fetched(), 600)
    with closing(sqlite3.connect(store_path, isolation_level=None)) as connection:
        connection.execute(f"UPDATE http_cache SET {damage}")  # noqa: S608
    with pytest.raises(ConfigError, match=r"a cached response in hulansiao\.sqlite3 is damaged"):
        store.http_cache.get("k")
