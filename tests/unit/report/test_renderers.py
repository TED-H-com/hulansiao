"""HTML and Markdown renderers: content, escaping and self-containment."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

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
from hulansiao.core.ports import FixedClock
from hulansiao.report.anchors import describe, quote_of, short_citation
from hulansiao.report.html import render_html
from hulansiao.report.markdown import render_markdown
from hulansiao.service.audit import AuditService
from hulansiao_testkit.decks import SlideSpec, build_deck, numbered

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


@pytest.fixture
def report(tmp_path: Path) -> AuditReport:
    specs = numbered(20, skip=range(16, 20))
    specs[1] = SlideSpec("<script>alert(1)</script>", printed="2", hidden=True, body="x 5")
    path = tmp_path / "deck.pptx"
    path.write_bytes(build_deck(specs, title="Deck <b>& co</b>"))
    return AuditService(clock=FixedClock(AT)).audit(str(path))


def test_html_is_self_contained_and_escaped(report: AuditReport) -> None:
    html = render_html(report)
    assert html.startswith("<!doctype html>")
    assert "Content-Security-Policy" in html
    assert "<script" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "Deck &lt;b&gt;&amp; co&lt;/b&gt;" in html
    assert not re.search(r"""(?:src|href)=["']https?:""", html)
    assert "Printed page numbers jump 15 → 20" in html
    assert f">{report.score.value:.0f}</text>" in html


def test_html_orders_cards_by_severity(report: AuditReport) -> None:
    html = render_html(report)
    critical = html.index("Critical 致命")
    medium = html.index("Medium 中等")
    assert critical < medium


def test_markdown_lists_score_findings_and_evidence(report: AuditReport) -> None:
    md = render_markdown(report)
    assert md.startswith("# hulansiao report: Deck <b>& co</b>")
    assert f"**Hulan Score {report.score.value:.0f}/100" in md
    assert "### 1. [Critical 致命] Printed page numbers jump 15 → 20" in md
    assert "Slide 16 (printed “20”)" in md
    assert "| Labels |" not in md or "FINANCIAL_DECK" not in md


ANCHORS: list[tuple[EvidenceAnchor, str, str]] = [
    (
        SlideAnchor(slide_index=3, part="ppt/notesSlides/notesSlide3.xml", quote="q"),
        "Slide 3 · notes · ppt/notesSlides/notesSlide3.xml",
        "q",
    ),
    (FileLinesAnchor(path="src/a.py", line_start=4, line_end=9), "src/a.py:4-9", ""),
    (
        FileLinesAnchor(path="a.py", line_start=2, line_end=2, commit="abcdef1234567"),
        "a.py:2 @ abcdef1234",
        "",
    ),
    (
        ImageRegionAnchor(image_id="img1", bbox=(1, 2, 3, 4), frame_time_s=2.5),
        "Image img1 at 2.5s, region x=1 y=2 w=3 h=4",
        "",
    ),
    (TextSpanAnchor(document="post", start=0, end=4, quote="Wow!"), "post, characters 0-4", "Wow!"),
    (
        TextSpanAnchor(document="paper", start=10, end=20, quote="state of the art", page=3),
        "paper, page 3, characters 10-20",
        "state of the art",
    ),
    (
        ExternalSourceAnchor(
            url="https://doi.org/10.1/x", source="crossref", status=404, retrieved_at=AT
        ),
        "crossref: https://doi.org/10.1/x (HTTP 404), retrieved 2026-12-30",
        "",
    ),
    (
        RegistryAnchor(
            entry_id="jules",
            field="status",
            as_of=date(2026, 12, 1),
            source_url="https://x",
            quote="read-only",
        ),
        "AI tool registry jules.status (as of 2026-12-01; source https://x)",
        "read-only",
    ),
    (
        TableCellAnchor(
            part="ppt/embeddings/a.xlsx", sheet="S", cell="B2", value="120", slide_index=4
        ),
        "slide 4, ppt/embeddings/a.xlsx S!B2 = 120",
        "120",
    ),
]


@pytest.mark.parametrize(("anchor", "text", "quote"), ANCHORS)
def test_every_anchor_kind_has_a_location(anchor: EvidenceAnchor, text: str, quote: str) -> None:
    assert describe(anchor) == text
    assert quote_of(anchor) == quote


@pytest.mark.parametrize(
    ("anchor", "expected"),
    [
        (SlideAnchor(slide_index=3, part="ppt/notesSlides/notesSlide3.xml", quote="q"), "notes 3"),
        (
            SlideAnchor(
                slide_index=16, part="ppt/slides/slide16.xml", quote="20", printed_number="20"
            ),
            "slide 16 (p. 20)",
        ),
        (FileLinesAnchor(path="src/a.py", line_start=4, line_end=9), "src/a.py:4-9"),
        (FileLinesAnchor(path="src/a.py", line_start=4, line_end=4), "src/a.py:4"),
        (
            ImageRegionAnchor(image_id="img1", bbox=(1, 2, 3, 4), frame_time_s=2.5),
            "image img1 @ 2.5s",
        ),
        (TextSpanAnchor(document="paper", start=0, end=4, quote="Wow!", page=3), "paper p. 3"),
        (ExternalSourceAnchor(url="https://doi.org/10.1/x", source="crossref"), "crossref"),
        (
            RegistryAnchor(
                entry_id="jules",
                field="status",
                as_of=date(2026, 12, 1),
                source_url="https://x",
                quote="q",
            ),
            "registry jules.status",
        ),
        (
            TableCellAnchor(part="ppt/embeddings/a.xlsx", sheet="Sheet1", cell="B2", value="5"),
            "Sheet1!B2",
        ),
    ],
)
def test_short_citation(anchor: EvidenceAnchor, expected: str) -> None:
    assert short_citation(anchor) == expected
