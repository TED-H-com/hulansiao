"""The store's schema as forward migrations; a released step is never edited, only appended."""

from __future__ import annotations

from typing import Final

from hulansiao.store.database import Migration

MIGRATIONS: Final[tuple[Migration, ...]] = (
    Migration(
        version=1,
        description="audit records and the HTTP response cache",
        statements=(
            """
            CREATE TABLE audits (
                id TEXT PRIMARY KEY NOT NULL,
                created_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                display_name TEXT NOT NULL,
                title TEXT NOT NULL,
                kind TEXT NOT NULL,
                engine TEXT NOT NULL,
                score REAL NOT NULL CHECK (score BETWEEN 0 AND 100),
                band TEXT NOT NULL,
                finding_count INTEGER NOT NULL CHECK (finding_count >= 0),
                target_sha256 TEXT,
                report_bytes INTEGER NOT NULL CHECK (report_bytes >= 0),
                report BLOB NOT NULL
            )
            """,
            "CREATE INDEX audits_by_time ON audits (created_at DESC, id DESC)",
            "CREATE INDEX audits_by_target ON audits (target_sha256)",
            """
            CREATE TABLE http_cache (
                key TEXT PRIMARY KEY NOT NULL,
                url TEXT NOT NULL,
                status INTEGER NOT NULL,
                headers TEXT NOT NULL,
                body BLOB NOT NULL,
                retrieved_at TEXT NOT NULL,
                stored_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                size INTEGER NOT NULL CHECK (size >= 0)
            )
            """,
            "CREATE INDEX http_cache_by_expiry ON http_cache (expires_at)",
            "CREATE INDEX http_cache_by_age ON http_cache (stored_at)",
        ),
    ),
)
