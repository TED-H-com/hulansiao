"""The HTTP response cache table: responses net.http.HttpFetcher keeps between audits.

`HttpCache` matches the fetcher's ResponseCache protocol (get/put) structurally, so neither
adapter imports the other. Keys are opaque SHA-256 digests the fetcher derives from the method,
the URL, a hash of the request body, the content-negotiation headers and the trust scope. Entries
expire after their TTL, and the stored keys, URLs, headers and bodies stay within a byte budget:
every write removes expired rows, then the least recently stored rows until the total is back
under 90 % of the budget. Set-Cookie headers are never written, and the URL kept is the one the
fetcher reports, with credential-like query values already masked.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from hulansiao.core.errors import ConfigError
from hulansiao.core.ports import Clock, FetchResult
from hulansiao.store.database import Database, parse_timestamp, timestamp

#: One entry may use at most 1/_MAX_SHARE of the budget, so one download cannot flush the rest.
_MAX_SHARE: Final = 4
_EVICT_TO: Final = 0.9
_MAX_TTL_S: Final = 366 * 24 * 3600
_NEVER_STORED: Final = frozenset({"set-cookie", "set-cookie2"})

_SELECT: Final = (
    "SELECT url, status, headers, body, retrieved_at FROM http_cache "
    "WHERE key = ? AND expires_at > ?"
)
_UPSERT: Final = (
    "INSERT OR REPLACE INTO http_cache "
    "(key, url, status, headers, body, retrieved_at, stored_at, expires_at, size) VALUES "
    "(:key, :url, :status, :headers, :body, :retrieved_at, :stored_at, :expires_at, :size)"
)
_EVICT_OLDEST: Final = """
    DELETE FROM http_cache WHERE key IN (
        SELECT key FROM (
            SELECT key, SUM(size) OVER (
                ORDER BY stored_at DESC, key DESC
                ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            ) AS newer_bytes
            FROM http_cache
        ) WHERE newer_bytes > :keep
    )
"""
_USAGE: Final = (
    "SELECT COUNT(*), COALESCE(SUM(size), 0), COALESCE(SUM(expires_at <= ?), 0) FROM http_cache"
)


@dataclass(frozen=True)
class CacheUsage:
    entries: int
    bytes: int
    expired: int


class HttpCache:
    """Response cache rows in the store's SQLite file, bounded by `max_bytes`."""

    def __init__(self, database: Database, *, clock: Clock, max_bytes: int) -> None:
        self._db = database
        self._clock = clock
        self.max_bytes = max_bytes

    def get(self, key: str) -> FetchResult | None:
        """The stored response for `key`, or None when it is missing or expired."""
        now = timestamp(self._clock.now())
        with self._db.transaction(write=False) as connection:
            row = connection.execute(_SELECT, (key, now)).fetchone()
        if row is None:
            return None
        try:
            return FetchResult(
                url=str(row[0]),
                status=int(row[1]),
                headers=_headers(row[2]),
                body=bytes(row[3]),
                retrieved_at=parse_timestamp(str(row[4])),
                from_cache=True,
            )
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"a cached response in {self._db.name} is damaged",
                hint="Purge the HTTP response cache; the next lookups fetch fresh copies.",
            ) from exc

    def put(self, key: str, result: FetchResult, ttl_s: int) -> None:
        """Keep `result` for `ttl_s` seconds (at most a year) within the byte budget."""
        if ttl_s <= 0:
            return
        kept = {k: v for k, v in result.headers.items() if k.lower() not in _NEVER_STORED}
        headers = json.dumps(kept, ensure_ascii=False, sort_keys=True)
        size = len(key) + len(result.url.encode()) + len(headers.encode()) + len(result.body)
        if size > self.max_bytes // _MAX_SHARE:
            return
        now = self._clock.now()
        row = {
            "key": key,
            "url": result.url,
            "status": result.status,
            "headers": headers,
            "body": result.body,
            "retrieved_at": timestamp(result.retrieved_at),
            "stored_at": timestamp(now),
            "expires_at": timestamp(now + timedelta(seconds=min(ttl_s, _MAX_TTL_S))),
            "size": size,
        }
        with self._db.transaction(write=True) as connection:
            connection.execute(_UPSERT, row)
            connection.execute("DELETE FROM http_cache WHERE expires_at <= ?", (row["stored_at"],))
            total = connection.execute("SELECT COALESCE(SUM(size), 0) FROM http_cache").fetchone()
            if int(total[0]) > self.max_bytes:
                connection.execute(_EVICT_OLDEST, {"keep": int(self.max_bytes * _EVICT_TO)})

    def purge(self) -> int:
        """Remove every entry and give the space back; returns how many entries there were."""
        with self._db.transaction(write=True) as connection:
            removed = connection.execute("DELETE FROM http_cache").rowcount
        self._db.reclaim()
        return int(removed)

    def usage(self) -> CacheUsage:
        now = timestamp(self._clock.now())
        with self._db.transaction(write=False) as connection:
            entries, size, expired = connection.execute(_USAGE, (now,)).fetchone()
        return CacheUsage(entries=int(entries), bytes=int(size), expired=int(expired))


def _headers(text: object) -> dict[str, str]:
    data = json.loads(str(text))
    if not isinstance(data, dict) or not all(isinstance(value, str) for value in data.values()):
        raise ValueError("cached headers are not a JSON object of strings")
    return {str(name): str(value) for name, value in data.items()}
