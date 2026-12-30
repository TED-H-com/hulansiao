"""AuditStore: finished audit reports and the HTTP response cache in one SQLite file.

Each report is kept whole (JSON, zlib-compressed) next to the columns a history list needs
(target name, kind, engine, score, band, finding count, target SHA-256), so listing never
inflates a report. Reading one back validates it against the current AuditReport model; a row
that no longer validates is reported as damaged instead of being shown half-read.
"""

from __future__ import annotations

import re
import zlib
from datetime import datetime
from pathlib import Path
from typing import Final

from hulansiao.core.errors import ConfigError, InputError, LimitExceededError, StoreError
from hulansiao.core.models import AuditReport, EngineId, Frozen, ScoreBand, TargetKind
from hulansiao.core.ports import Clock, SystemClock
from hulansiao.store.cache import HttpCache
from hulansiao.store.database import Database, parse_timestamp, timestamp
from hulansiao.store.schema import MIGRATIONS

MB: Final = 1024 * 1024
DEFAULT_CACHE_MAX_BYTES: Final = 256 * MB
#: Reports embed their images, but a single report larger than this is refused.
MAX_REPORT_BYTES: Final = 256 * MB
MAX_LIST_LIMIT: Final = 500
MAX_QUERY_CHARS: Final = 200
_COMPRESSION_LEVEL: Final = 6
_SHA256_PREFIX: Final = re.compile(r"[0-9a-f]{8,64}")
_DAMAGED_HINT: Final = "Delete the entry from the audit history and run the audit again."

_SAVE: Final = """
    INSERT OR REPLACE INTO audits (
        id, created_at, finished_at, display_name, title, kind, engine, score, band,
        finding_count, target_sha256, report_bytes, report
    ) VALUES (
        :id, :created_at, :finished_at, :display_name, :title, :kind, :engine, :score, :band,
        :finding_count, :target_sha256, :report_bytes, :report
    )
"""
_LIST: Final = """
    SELECT id, created_at, finished_at, display_name, title, kind, engine, score, band,
           finding_count, target_sha256
    FROM audits
    WHERE :pattern IS NULL
       OR display_name LIKE :pattern ESCAPE '\\'
       OR title LIKE :pattern ESCAPE '\\'
       OR id = :exact
       OR target_sha256 LIKE :sha256_prefix
    ORDER BY created_at DESC, id DESC
    LIMIT :limit OFFSET :offset
"""


class ReportSummary(Frozen):
    """One row of the audit history: enough to list and search without loading the report."""

    id: str
    created_at: datetime
    finished_at: datetime
    display_name: str
    title: str
    kind: TargetKind
    engine: EngineId
    score: float
    band: ScoreBand
    finding_count: int
    target_sha256: str | None


class StoreStats(Frozen):
    schema_version: int
    reports: int
    cache_entries: int
    cache_bytes: int
    cache_expired: int
    cache_max_bytes: int
    database_bytes: int


class AuditStore:
    """Audit history and the HTTP response cache in one SQLite file (Settings.db_path).

    Safe to share between threads; several processes may open the same file.
    """

    def __init__(
        self,
        path: Path,
        *,
        clock: Clock | None = None,
        cache_max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
        busy_timeout_s: float = 5.0,
    ) -> None:
        if cache_max_bytes <= 0:
            raise ConfigError("the HTTP cache budget must be a positive number of bytes")
        self._clock: Clock = clock or SystemClock()
        self._db = Database.open(path, migrations=MIGRATIONS, busy_timeout_s=busy_timeout_s)
        self._cache = HttpCache(self._db, clock=self._clock, max_bytes=cache_max_bytes)

    @property
    def http_cache(self) -> HttpCache:
        """The response cache to pass as HttpFetcher(cache=...)."""
        return self._cache

    def save_report(self, report: AuditReport) -> None:
        """Store `report`, replacing an earlier copy with the same id."""
        payload = report.model_dump_json().encode("utf-8")
        if len(payload) > MAX_REPORT_BYTES:
            raise LimitExceededError(
                f"report {report.id} is {len(payload):,} bytes; the audit history keeps "
                f"reports up to {MAX_REPORT_BYTES:,} bytes",
                hint="Export the report to a file instead.",
            )
        row = {
            "id": report.id,
            "created_at": timestamp(report.started_at),
            "finished_at": timestamp(report.finished_at),
            "display_name": report.target.display_name,
            "title": report.title,
            "kind": report.target.kind.value,
            "engine": report.engine.value,
            "score": report.score.value,
            "band": report.score.band.value,
            "finding_count": len(report.findings),
            "target_sha256": report.target.sha256,
            "report_bytes": len(payload),
            "report": zlib.compress(payload, _COMPRESSION_LEVEL),
        }
        with self._db.transaction(write=True) as connection:
            connection.execute(_SAVE, row)

    def get_report(self, report_id: str) -> AuditReport | None:
        """The stored report, or None when there is no report with this id."""
        with self._db.transaction(write=False) as connection:
            row = connection.execute(
                "SELECT report, report_bytes FROM audits WHERE id = ?", (report_id,)
            ).fetchone()
        if row is None:
            return None
        try:
            return AuditReport.model_validate_json(_inflate(row[0], row[1]))
        except (TypeError, ValueError, zlib.error) as exc:
            raise StoreError(
                f"stored report {report_id} in {self._db.name} is damaged or was written by "
                "an incompatible hulansiao version",
                hint=_DAMAGED_HINT,
            ) from exc

    def list_reports(
        self, *, limit: int = 50, offset: int = 0, query: str | None = None
    ) -> list[ReportSummary]:
        """Newest first. `query` matches the target name or title (substring, ASCII case
        folded), an exact report id, or a target SHA-256 prefix of at least 8 hex digits."""
        if not 1 <= limit <= MAX_LIST_LIMIT:
            raise InputError(f"limit must be between 1 and {MAX_LIST_LIMIT}")
        if offset < 0:
            raise InputError("offset must not be negative")
        parameters = {"limit": limit, "offset": offset, **_search(query)}
        with self._db.transaction(write=False) as connection:
            rows = connection.execute(_LIST, parameters).fetchall()
        try:
            return [_summary(row) for row in rows]
        except (TypeError, ValueError) as exc:
            raise StoreError(
                f"the audit history in {self._db.name} is damaged", hint=_DAMAGED_HINT
            ) from exc

    def delete_report(self, report_id: str) -> bool:
        """Remove a report; False when there was none with this id."""
        with self._db.transaction(write=True) as connection:
            deleted = connection.execute("DELETE FROM audits WHERE id = ?", (report_id,)).rowcount
        return int(deleted) > 0

    def purge_cache(self) -> int:
        """Empty the HTTP response cache; returns the number of entries removed."""
        return self._cache.purge()

    def stats(self) -> StoreStats:
        with self._db.transaction(write=False) as connection:
            reports = connection.execute("SELECT COUNT(*) FROM audits").fetchone()[0]
        usage = self._cache.usage()
        return StoreStats(
            schema_version=self._db.schema_version,
            reports=int(reports),
            cache_entries=usage.entries,
            cache_bytes=usage.bytes,
            cache_expired=usage.expired,
            cache_max_bytes=self._cache.max_bytes,
            database_bytes=self._db.size_bytes(),
        )

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> AuditStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _search(query: str | None) -> dict[str, str | None]:
    text = (query or "").strip()
    if len(text) > MAX_QUERY_CHARS:
        raise InputError(f"the search text is longer than {MAX_QUERY_CHARS} characters")
    if not text:
        return {"pattern": None, "exact": None, "sha256_prefix": None}
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    lowered = text.lower()
    return {
        "pattern": f"%{escaped}%",
        "exact": text.upper(),
        "sha256_prefix": f"{lowered}%" if _SHA256_PREFIX.fullmatch(lowered) else None,
    }


def _summary(row: tuple[object, ...]) -> ReportSummary:
    return ReportSummary.model_validate(
        {
            "id": row[0],
            "created_at": parse_timestamp(str(row[1])),
            "finished_at": parse_timestamp(str(row[2])),
            "display_name": row[3],
            "title": row[4],
            "kind": row[5],
            "engine": row[6],
            "score": row[7],
            "band": row[8],
            "finding_count": row[9],
            "target_sha256": row[10],
        }
    )


def _inflate(blob: object, size: object) -> bytes:
    """Inflate a stored report, never past the size recorded when it was saved."""
    if not isinstance(blob, bytes) or not isinstance(size, int):
        raise TypeError("the report columns have unexpected types")
    if not 0 <= size <= MAX_REPORT_BYTES:
        raise ValueError(f"recorded report size {size} is out of range")
    inflater = zlib.decompressobj()
    payload = inflater.decompress(blob, size + 1)
    if len(payload) != size or not inflater.eof:
        raise ValueError("the report does not inflate to its recorded size")
    return payload
