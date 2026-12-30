"""Report files on disk: format parsing and atomic writes."""

from __future__ import annotations

import json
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
