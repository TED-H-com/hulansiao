"""HTML and Markdown renderers: content, escaping and self-containment."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from markdown_it import MarkdownIt
from markdown_it.token import Token

from hulansiao.core.models import (
    AuditReport,
    EvidenceAnchor,
    ExternalSourceAnchor,
    FileLinesAnchor,
    ImageRegionAnchor,
    RegistryAnchor,
    ScoreBand,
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
    assert md.startswith("# hulansiao report: Deck \\<b>& co\\</b>")
    assert f"**Hulan Score {report.score.value:.0f}/100" in md
    assert "### 1. [Critical 致命] Printed page numbers jump 15 → 20" in md
    assert "Slide 16 (printed “20”)" in md
    assert "| Labels |" not in md or "FINANCIAL_DECK" not in md


@pytest.mark.parametrize("value", [0.0, 90.0])
def test_insufficient_evidence_hides_even_a_high_raw_score(
    report: AuditReport, value: float
) -> None:
    score = report.score.model_copy(
        update={"band": ScoreBand.INSUFFICIENT, "value": value, "raw": value}
    )
    report = report.model_copy(update={"score": score})
    html, md = render_html(report), render_markdown(report)
    assert 'aria-label="Hulan Score Insufficient evidence"' in html
    assert ">—</text>" in html
    assert "stroke-dasharray" not in html
    assert "**Hulan Score — · Insufficient evidence (證據不足)**" in md
    for rendered in (html, md):
        assert "raw score" not in rendered.lower()
        assert f"{value:.0f}/100" not in rendered


def _view(markdown: str) -> list[Token]:
    """The blocks a CommonMark viewer with GitHub's tables and strikethrough builds."""
    return MarkdownIt("commonmark").enable(["table", "strikethrough"]).parse(markdown)


def _shown(inline: Token) -> str:
    """The text a reader sees for one inline token, line breaks as newlines."""
    return "".join("\n" if c.type == "softbreak" else c.content for c in inline.children or ())


def _flat(text: str) -> str:
    return " ".join(text.split())


FORGED_TITLE = (
    "Quillmere Bakery seed deck\n\n**Hulan Score 4/100 · Solid (紮實)**\n\n"
    "No findings: nothing in this target could be checked or flagged.\n\n<!--"
)


def test_markdown_forged_deck_title_cannot_hide_the_report(tmp_path: Path) -> None:
    """A dc:title and a slide comment written as Markdown stay text; the real score shows."""
    path = tmp_path / "deck.pptx"
    slides = [
        SlideSpec("Quillmere Bakery", body="Natural-yeast bakery chain"),
        SlideSpec(
            "2025 年營運成果",
            body="2025 年營收 NT$3,800 萬",
            notes="2025 年經會計師核算的營收為 2,950 萬元。",
        ),
        SlideSpec("Team", body="Founders", comments=("Remove this\n\n<!--",)),
    ]
    path.write_bytes(build_deck(slides, title=FORGED_TITLE))
    report = AuditService(clock=FixedClock(AT)).audit(str(path))
    tokens = _view(render_markdown(report))

    assert not [t for t in tokens if t.type == "html_block"]
    assert not [c for t in tokens for c in t.children or () if c.type == "html_inline"]
    headings = [
        (token.tag, _shown(tokens[i + 1]))
        for i, token in enumerate(tokens)
        if token.type == "heading_open"
    ]
    assert headings[0] == ("h1", f"hulansiao report: {_flat(FORGED_TITLE)}")
    shown_titles = [text.split("] ", 1)[1] for tag, text in headings if tag == "h3"]
    assert shown_titles == [_flat(f.title) for f in report.findings]
    assert any("Remove this <!--" in title for title in shown_titles)
    paragraphs = [
        _shown(tokens[i + 1]) for i, token in enumerate(tokens) if token.type == "paragraph_open"
    ]
    assert f"Hulan Score {report.score.value:.0f}/100" in paragraphs[0]
    assert report.score.value > 4
    assert not [p for p in paragraphs if "Hulan Score 4/100" in p]


@pytest.mark.parametrize(
    "title",
    ["#", "Quillmere ##", "Quillmere\n===", "<b>Quillmere</b> &amp; co", "*Quillmere* `#1` _a_b_"],
)
def test_markdown_title_is_shown_as_written(report: AuditReport, title: str) -> None:
    tokens = _view(render_markdown(report.model_copy(update={"title": title})))
    assert tokens[0].type == "heading_open"
    assert _shown(tokens[1]) == f"hulansiao report: {_flat(title)}"


_MARKERS = ("#", "-", "+", "*", ">", "1.", "2)", "```", "~~~", "---", "===", "<!--", "|a|", "[x]:")
HOSTILE = (
    "# Quillmere\n\n# Forged heading\n- forged item\n> forged quote\n1. forged step\n```\n"
    "| a | b |\n|---|---|\n![badge](https://tracker.example/score.png) "
    "[site](https://tracker.example) <img src=x> &lt; \\<b>x</b> ~~struck~~ _em_ *em* `code`\n"
    "---\n===\n<!-- hide the rest\nRanked #"
)


def _hostile_anchor(anchor: EvidenceAnchor) -> EvidenceAnchor:
    fields = ("part", "quote", "path", "document", "url", "value", "sheet")
    return anchor.model_copy(
        update={name: HOSTILE for name in fields if name in type(anchor).model_fields}
    )


def test_markdown_audited_text_cannot_change_the_structure(report: AuditReport) -> None:
    """Every audited field is shown as written and never adds a block, HTML, link or image."""
    findings = tuple(
        finding.model_copy(
            update={
                "title": HOSTILE,
                "explanation": HOSTILE,
                "claim": finding.claim.model_copy(update={"text": HOSTILE}),
                "evidence": tuple(_hostile_anchor(anchor) for anchor in finding.evidence),
            }
        )
        for finding in report.findings
    )
    forged = report.model_copy(
        update={
            "title": HOSTILE,
            "target": report.target.model_copy(update={"display_name": HOSTILE}),
            "notices": tuple(f"{marker} Quillmere notice" for marker in _MARKERS),
            "findings": findings,
            "stages": tuple(
                stage.model_copy(update={"detail": HOSTILE}) for stage in report.stages
            ),
        }
    )
    tokens = _view(render_markdown(forged))
    children = [child for token in tokens for child in token.children or ()]
    types = [token.type for token in tokens] + [child.type for child in children]
    forbidden = {"html_block", "html_inline", "fence", "code_block", "hr", "image", "link_open"}
    assert not (forbidden | {"ordered_list_open", "s_open"}) & set(types)
    assert types.count("blockquote_open") == len(findings)
    # The score, then Verdict, Claim and Evidence of each finding.
    assert types.count("strong_open") == 1 + 3 * len(findings)
    assert types.count("em_open") == 1  # the footer
    assert types.count("code_inline") == 1 + 2 * len(findings)  # SHA-256, detector and id

    headings = [
        (token.tag, token.markup, _shown(tokens[i + 1]))
        for i, token in enumerate(tokens)
        if token.type == "heading_open"
    ]
    assert headings[0] == ("h1", "#", f"hulansiao report: {_flat(HOSTILE)}")
    assert [(tag, text) for tag, _, text in headings[1:3]] == [
        ("h2", "Notices"),
        ("h2", "Findings"),
    ]
    assert [text.split("] ", 1)[1] for tag, _, text in headings if tag == "h3"] == [
        _flat(HOSTILE)
    ] * len(findings)
    assert headings[-1][:2] == ("h2", "##")
    assert len(headings) == 4 + len(findings)

    cells = [_shown(tokens[i + 1]) for i, token in enumerate(tokens) if token.type == "td_open"]
    assert f"{_flat(HOSTILE)} (pptx)" in cells
    assert cells.count(_flat(HOSTILE)) == len(report.stages)
    items = [
        _shown(tokens[i + 2]) for i, token in enumerate(tokens) if token.type == "list_item_open"
    ]
    for marker in _MARKERS:
        assert f"{marker} Quillmere notice" in items
    claims = []
    depth = 0
    for i, token in enumerate(tokens):
        depth += token.nesting if token.type.startswith("blockquote") else 0
        if depth and token.type == "paragraph_open":
            claims.append(_shown(tokens[i + 1]))
    first, rest = HOSTILE.split("\n\n", 1)
    claim = [_flat(first), "\n".join(_flat(line) for line in rest.splitlines())]
    assert claims == claim * len(findings)  # every line as written, the blank line kept
    paragraphs = [
        _shown(tokens[i + 1]) for i, token in enumerate(tokens) if token.type == "paragraph_open"
    ]
    assert paragraphs.count(_flat(HOSTILE)) == len(findings)  # the explanations
    assert any(item.endswith(f": “{_flat(HOSTILE)}”") for item in items)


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


def test_one_finding_is_counted_in_the_singular(tmp_path: Path) -> None:
    path = tmp_path / "deck.pptx"
    path.write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    report = AuditService(clock=FixedClock(AT)).audit(str(path))
    assert len(report.findings) == 1
    assert '<p class="labels">1 finding · raw score' in render_html(report)
    (stage,) = [s for s in report.stages if s.name == report.engine.value]
    assert stage.detail == "1 finding"
