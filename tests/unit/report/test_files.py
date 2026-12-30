"""Report files on disk: format parsing, atomic writes and clean errors when they fail."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.core.errors import InputError
from hulansiao.core.models import AuditReport
from hulansiao.core.ports import FixedClock
from hulansiao.report.files import FORMATS, parse_formats, write_reports
from hulansiao.service.audit import AuditService
from hulansiao_testkit.decks import SlideSpec, build_deck, numbered

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


@pytest.fixture
def report(tmp_path: Path) -> AuditReport:
    specs = numbered(20, skip=range(16, 20))
    specs[2] = SlideSpec("Roadmap", printed="3", hidden=True, body="Hidden plan")
    path = tmp_path / "deck.pptx"
    path.write_bytes(build_deck(specs, title="Fixture bakery deck"))
    return AuditService(clock=FixedClock(AT)).audit(str(path))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("html,json", ["html", "json"]),
        (" PNG , md ,png", ["png", "md"]),
        (["json", "json", "html"], ["json", "html"]),
        (",".join(FORMATS), list(FORMATS)),
    ],
)
def test_formats_are_normalised_and_deduplicated(
    value: str | list[str], expected: list[str]
) -> None:
    assert parse_formats(value) == expected


@pytest.mark.parametrize(
    ("value", "named"), [("html,pdf", "pdf"), (" , ", "(none)"), ([], "(none)")]
)
def test_unknown_or_empty_formats_are_refused(value: str | list[str], named: str) -> None:
    with pytest.raises(InputError) as caught:
        parse_formats(value)
    assert caught.value.message == f"unknown format {named}"
    assert caught.value.hint == "Choose from html, json, md, png."


def test_reports_are_written_atomically_with_card_notices(
    report: AuditReport, tmp_path: Path
) -> None:
    out = tmp_path / "nested" / "out"
    notices: list[str] = []
    written = write_reports(report, out, FORMATS, layout="portrait", notices=notices)
    assert [path.name for path in written] == [
        "hulan-report.html",
        "hulan-report.json",
        "hulan-report.md",
        "hulan-card.png",
    ]
    assert sorted(path.name for path in out.iterdir()) == sorted(p.name for p in written)
    assert json.loads((out / "hulan-report.json").read_text("utf-8"))["id"] == report.id
    assert (out / "hulan-card.png").read_bytes().startswith(b"\x89PNG")
    assert isinstance(notices, list)
    rewritten = write_reports(report, out, ["md"])
    assert rewritten == [out / "hulan-report.md"]
    assert not list(out.glob(".*.tmp"))


def test_an_existing_file_where_the_directory_goes_is_an_input_error(
    report: AuditReport, tmp_path: Path
) -> None:
    taken = tmp_path / "report.json"
    taken.write_text("fictional notes\n", encoding="utf-8")
    for out, reason in ((taken, "file exists"), (taken / "out", "not a directory")):
        with pytest.raises(InputError) as caught:
            write_reports(report, out, ["json"])
        assert caught.value.message == f"cannot create the report directory {out}: {reason}"
        assert caught.value.exit_code == 2
        assert caught.value.hint == (
            "Name a directory you can write to; it is created when it does not exist."
        )
    assert taken.read_text(encoding="utf-8") == "fictional notes\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes to read-only directories")
def test_a_read_only_directory_is_an_input_error(report: AuditReport, tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        with pytest.raises(InputError) as missing:
            write_reports(report, locked / "out", ["json"])
        with pytest.raises(InputError) as existing:
            write_reports(report, locked, ["md"])
    finally:
        locked.chmod(0o755)
    out = locked / "out"
    assert missing.value.message == f"cannot create the report directory {out}: permission denied"
    path = locked / "hulan-report.md"
    assert existing.value.message == f"cannot write {path}: permission denied"
    assert list(locked.iterdir()) == []


def test_a_failed_write_leaves_no_temporary_file(report: AuditReport, tmp_path: Path) -> None:
    out = tmp_path / "out"
    (out / "hulan-report.json").mkdir(parents=True)  # a directory where the file goes
    with pytest.raises(InputError) as caught:
        write_reports(report, out, ["md", "json"])
    assert caught.value.message == f"cannot write {out / 'hulan-report.json'}: is a directory"
    assert sorted(path.name for path in out.iterdir()) == ["hulan-report.json", "hulan-report.md"]
