"""HttpFetcher with AuditStore.http_cache: the wiring the service uses, end to end in-process."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from ipaddress import IPv4Address
from pathlib import Path

import httpx
import pytest

from hulansiao.net.guard import DestinationGuard, IPAddress
from hulansiao.net.http import HttpFetcher
from hulansiao.store.audits import AuditStore

T0 = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
AGENT = "hulansiao-test/1.0 (+https://example.org/hulansiao)"
URL = "https://news.example.org/story?api_key=fictional-secret&id=7"


@dataclass
class MovingClock:
    at: datetime

    def now(self) -> datetime:
        return self.at

    def today(self) -> date:
        return self.at.date()


class StaticResolver:
    def resolve(self, host: str, port: int) -> Sequence[IPAddress]:
        assert (host, port) == ("news.example.org", 443)
        return [IPv4Address("93.184.216.34")]


@dataclass
class Origin:
    """The mock news site; counts the requests that reach it."""

    calls: int = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        body = f"<p>fictional story, request {self.calls}</p>".encode()
        headers = {"content-type": "text/html", "set-cookie": "visitor=1"}
        return httpx.Response(200, headers=headers, content=body)


def fetcher(store: AuditStore, clock: MovingClock, origin: Origin) -> HttpFetcher:
    return HttpFetcher(
        user_agent=AGENT,
        cache=store.http_cache,
        clock=clock,
        guard=DestinationGuard(resolver=StaticResolver()),
        transport=httpx.MockTransport(origin),
    )


def test_cached_responses_survive_a_restart_without_secrets(store_path: Path) -> None:
    clock, origin = MovingClock(T0), Origin()
    with AuditStore(store_path, clock=clock) as store, fetcher(store, clock, origin) as client:
        first = client.get(URL, cache_ttl_s=3600)
    clock.at += timedelta(minutes=30)
    with AuditStore(store_path, clock=clock) as store, fetcher(store, clock, origin) as client:
        second = client.get(URL, cache_ttl_s=3600)
    assert origin.calls == 1
    assert (second.from_cache, second.body, second.retrieved_at) == (True, first.body, T0)
    assert second.url == "https://news.example.org/story?api_key=REDACTED&id=7"
    with closing(sqlite3.connect(store_path)) as connection:
        ((url, headers),) = connection.execute("SELECT url, headers FROM http_cache").fetchall()
    assert url == second.url
    assert "set-cookie" not in headers
    assert b"fictional-secret" not in store_path.read_bytes()


def test_expired_and_purged_entries_are_fetched_again(store_path: Path) -> None:
    clock, origin = MovingClock(T0), Origin()
    with AuditStore(store_path, clock=clock) as store, fetcher(store, clock, origin) as client:
        client.get(URL, cache_ttl_s=60)
        assert client.get(URL, cache_ttl_s=60).from_cache
        clock.at += timedelta(seconds=61)
        assert not client.get(URL, cache_ttl_s=60).from_cache
        assert store.purge_cache() == 1
        assert not client.get(URL, cache_ttl_s=60).from_cache
    assert origin.calls == 3


def test_a_damaged_entry_falls_back_to_the_network_and_heals(
    store_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    clock, origin = MovingClock(T0), Origin()
    with AuditStore(store_path, clock=clock) as store, fetcher(store, clock, origin) as client:
        client.get(URL, cache_ttl_s=3600)
        with closing(sqlite3.connect(store_path, isolation_level=None)) as connection:
            connection.execute("UPDATE http_cache SET headers = 'not json'")
        again = client.get(URL, cache_ttl_s=3600)
        healed = client.get(URL, cache_ttl_s=3600)
    assert (again.from_cache, healed.from_cache) == (False, True)
    assert origin.calls == 2
    assert "response cache unavailable, fetching instead" in caplog.text
    assert "is damaged" in caplog.text
