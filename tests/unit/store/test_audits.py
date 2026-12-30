"""AuditStore: report round trips, history search and paging, deletion, stats, threads."""

from __future__ import annotations

import sqlite3
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from hulansiao.core.errors import ConfigError, InputError, LimitExceededError
from hulansiao.core.models import (
    AuditReport,
    EvidenceAnchor,
    ExternalSourceAnchor,
    FileLinesAnchor,
    ImageRegionAnchor,
    RegistryAnchor,
    SlideAnchor,
    TableCellAnchor,
    TextSpanAnchor,
)
from hulansiao.store import audits as audits_module
from hulansiao.store.audits import AuditStore

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


def variant(
    report: AuditReport,
    number: int,
    *,
    name: str | None = None,
    title: str | None = None,
    sha256: str | None = None,
) -> AuditReport:
    """A copy of `report` with its own id, start time and target."""
    started = AT + timedelta(minutes=number)
    target = report.target.model_copy(
        update={
            "display_name": name or f"deck-{number:03d}.pptx",
            "sha256": sha256 or f"{number:064x}",
        }
    )
    return report.model_copy(
        update={
            "id": f"R{number:025d}",
            "started_at": started,
            "finished_at": started + timedelta(seconds=3),
            "target": target,
            "title": title or report.title,
        }
    )


def raw(path: Path) -> closing[sqlite3.Connection]:
    return closing(sqlite3.connect(path, isolation_level=None))


def test_a_real_report_round_trips(store: AuditStore, report: AuditReport) -> None:
    assert report.findings, "the fixture deck should produce findings"
    store.save_report(report)
    assert store.get_report(report.id) == report
    assert store.get_report("NO-SUCH-REPORT") is None


def test_every_anchor_kind_survives_the_round_trip(store: AuditStore, report: AuditReport) -> None:
    image_id = report.media[0].id if report.media else "img1"
    anchors: tuple[EvidenceAnchor, ...] = (
        SlideAnchor(slide_index=3, part="ppt/notesSlides/notesSlide3.xml", quote="TAM 50B"),
        FileLinesAnchor(path="src/a.py", line_start=4, line_end=9, commit="abcdef1234567"),
        ImageRegionAnchor(image_id=image_id, bbox=(1, 2, 3, 4), frame_time_s=2.5),
        TextSpanAnchor(document="post", start=0, end=4, quote="Wow!", page=2),
        ExternalSourceAnchor(
            url="https://api.example.org/works/fictional",
            source="crossref",
            status=404,
            retrieved_at=AT,
        ),
        RegistryAnchor(
            entry_id="fictional-tool",
            field="status",
            as_of=date(2026, 12, 1),
            source_url="https://registry.example.org/fictional-tool",
            quote="read-only",
        ),
        TableCellAnchor(part="ppt/embeddings/a.xlsx", sheet="S", cell="B2", value="120"),
    )
    extra = report.findings[0].model_copy(
        update={"id": "store-test:every-anchor", "evidence": anchors, "trace": {"n": [1, "二"]}}
    )
    enriched = report.model_copy(
        update={"findings": (*report.findings, extra), "notices": ("雲端 notice",)}
    )
    store.save_report(enriched)
    loaded = store.get_report(enriched.id)
    assert loaded == enriched
    assert loaded is not None
    assert loaded.findings[-1].evidence == anchors


def test_saving_the_same_id_replaces_the_report(store: AuditStore, report: AuditReport) -> None:
    store.save_report(report)
    retitled = report.model_copy(update={"title": "Second run"})
    store.save_report(retitled)
    assert store.get_report(report.id) == retitled
    assert [summary.title for summary in store.list_reports()] == ["Second run"]
    assert store.stats().reports == 1


def test_history_rows_summarise_the_report(store: AuditStore, report: AuditReport) -> None:
    store.save_report(report)
    (summary,) = store.list_reports()
    assert summary.id == report.id
    assert summary.created_at == report.started_at
    assert summary.finished_at == report.finished_at
    assert summary.display_name == report.target.display_name
    assert summary.title == report.title
    assert summary.kind is report.target.kind
    assert summary.engine is report.engine
    assert summary.score == report.score.value
    assert summary.band is report.score.band
    assert summary.finding_count == len(report.findings)
    assert summary.target_sha256 == report.target.sha256


def test_history_is_newest_first_and_paged(store: AuditStore, report: AuditReport) -> None:
    for number in (3, 1, 4, 2, 5):
        store.save_report(variant(report, number))
    newest_first = [f"R{n:025d}" for n in (5, 4, 3, 2, 1)]
    assert [s.id for s in store.list_reports()] == newest_first
    assert [s.id for s in store.list_reports(limit=2)] == newest_first[:2]
    assert [s.id for s in store.list_reports(limit=2, offset=2)] == newest_first[2:4]
    assert store.list_reports(offset=10) == []


def test_the_same_start_time_is_ordered_by_id(store: AuditStore, report: AuditReport) -> None:
    first = variant(report, 1).model_copy(update={"id": "A"})
    second = variant(report, 1).model_copy(update={"id": "B"})
    store.save_report(first)
    store.save_report(second)
    assert [s.id for s in store.list_reports()] == ["B", "A"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", [3, 2, 1]),
        ("   ", [3, 2, 1]),
        ("orbit", [1]),
        ("ORBIT", [1]),
        ("雲端", [2]),
        ("50%_off", [3]),
        ("_", [3]),
        ("%", [3]),
        (f"r{2:025d}", [2]),
        ("0" * 32, [3, 2, 1]),
        (f"{3:064x}", [3]),
        (f"{3:064X}", [3]),
        ("0" * 7, []),
        ("nothing like this", []),
    ],
)
def test_history_search(
    store: AuditStore, report: AuditReport, query: str, expected: list[int]
) -> None:
    store.save_report(variant(report, 1, name="Orbit Labs deck.pptx"))
    store.save_report(variant(report, 2, title="雲端 platform pitch"))
    store.save_report(variant(report, 3, name="50%_off promo.pptx"))
    found = store.list_reports(query=query)
    assert [s.id for s in found] == [f"R{n:025d}" for n in expected]


@pytest.mark.parametrize(
    ("limit", "offset", "query", "message"),
    [
        (0, 0, None, "limit must be between 1 and 500"),
        (501, 0, None, "limit must be between 1 and 500"),
        (50, -1, None, "offset must not be negative"),
        (50, 0, "x" * 201, "longer than 200 characters"),
    ],
)
def test_history_arguments_are_checked(
    store: AuditStore, limit: int, offset: int, query: str | None, message: str
) -> None:
    with pytest.raises(InputError, match=message):
        store.list_reports(limit=limit, offset=offset, query=query)


def test_delete_report(store: AuditStore, report: AuditReport) -> None:
    store.save_report(report)
    assert store.delete_report(report.id) is True
    assert store.delete_report(report.id) is False
    assert store.get_report(report.id) is None
    assert store.list_reports() == []


def test_stats(store: AuditStore, report: AuditReport) -> None:
    empty = store.stats()
    assert (empty.schema_version, empty.reports, empty.cache_entries) == (1, 0, 0)
    assert empty.cache_max_bytes == 256 * 1024 * 1024
    assert empty.database_bytes > 0
    store.save_report(report)
    store.save_report(variant(report, 1))
    assert store.stats().reports == 2


def test_concurrent_writers_in_threads_and_two_connections(
    store_path: Path, report: AuditReport
) -> None:
    with AuditStore(store_path) as first, AuditStore(store_path) as second:
        jobs = [(first if n % 3 else second, variant(report, n)) for n in range(120)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda job: job[0].save_report(job[1]), jobs))
            summaries = list(pool.map(lambda n: first.list_reports(limit=5), range(16)))
        assert all(len(found) == 5 for found in summaries)
        assert first.stats().reports == 120
        assert len(second.list_reports(limit=500)) == 120
        loaded = second.get_report(f"R{119:025d}")
        assert loaded is not None
        assert loaded.target.display_name == "deck-119.pptx"


INCOMPLETE = b'{"id": "only an id"}'


@pytest.mark.parametrize(
    ("column_sql", "parameters"),
    [
        ("report = ?", (b"not zlib at all",)),
        ("report = ?, report_bytes = ?", (zlib.compress(INCOMPLETE), len(INCOMPLETE))),
        ("report = ?", (zlib.compress(INCOMPLETE),)),
        ("report_bytes = report_bytes + 1", ()),
        ("report_bytes = ?", (10**12,)),
        ("report = ?", ("text instead of bytes",)),
    ],
)
def test_a_damaged_report_is_reported(
    store_path: Path, report: AuditReport, column_sql: str, parameters: tuple[object, ...]
) -> None:
    with AuditStore(store_path) as store:
        store.save_report(report)
    with raw(store_path) as connection:
        connection.execute(f"UPDATE audits SET {column_sql}", parameters)  # noqa: S608
    with AuditStore(store_path) as store, pytest.raises(ConfigError) as info:
        store.get_report(report.id)
    assert f"stored report {report.id} in hulansiao.sqlite3 is damaged" in info.value.message
    assert str(store_path.parent) not in info.value.message + info.value.hint


def test_a_damaged_history_row_is_reported(store_path: Path, report: AuditReport) -> None:
    with AuditStore(store_path) as store:
        store.save_report(report)
    with raw(store_path) as connection:
        connection.execute("UPDATE audits SET kind = 'spreadsheet'")
    with AuditStore(store_path) as store, pytest.raises(ConfigError, match=r"history .* damaged"):
        store.list_reports()


def test_an_oversized_report_is_refused(
    store: AuditStore, report: AuditReport, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audits_module, "MAX_REPORT_BYTES", 1000)
    with pytest.raises(LimitExceededError, match="keeps reports up to 1,000 bytes"):
        store.save_report(report)
    assert store.stats().reports == 0


def test_the_cache_budget_must_be_positive(store_path: Path) -> None:
    with pytest.raises(ConfigError, match="positive"):
        AuditStore(store_path, cache_max_bytes=0)
    assert not store_path.exists()
