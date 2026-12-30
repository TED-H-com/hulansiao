"""README structure with line numbers: headings, fences, bullets, tables, comments, badges."""

from __future__ import annotations

from hulansiao.engines.repo_forensics.markdown import BlockKind, parse_markdown, strip_inline

README = """\
<h1 align="center">Quillmere</h1>
[![build](https://img.shields.io/badge/build-passing-brightgreen)](https://example.invalid/ci)
<img src="https://img.shields.io/badge/coverage-100%25-green" alt="coverage">

A **fast** toolkit for [parsing](https://example.invalid) ledgers.

## Features

- Parses `ledger` files
  across several lines
- Exports reports
<!-- - Hidden roadmap item
     still hidden -->

| Feature | Status |
|---------|--------|
| Sync    | done   |

Install
-------

```bash
pip install quillmere
```

### Usage

~~~python
import quillmere
~~~
"""


def test_headings_with_levels_and_sections() -> None:
    doc = parse_markdown(README.split("\n"))
    heads = [(h.level, h.text, h.line_start) for h in doc.headings]
    assert heads == [(1, "Quillmere", 1), (2, "Features", 7), (2, "Install", 19), (3, "Usage", 26)]
    assert doc.title is not None
    assert doc.title.text == "Quillmere"
    usage = next(h for h in doc.headings if h.text == "Usage")
    assert usage.section == ("Quillmere", "Install")


def test_only_a_level_one_heading_is_a_title() -> None:
    banner = (
        "<sup>Sponsored by</sup>\n\n### [Brambleford Cloud](https://example.com)\n\n## Features\n"
    )
    assert parse_markdown(banner.split("\n")).title is None
    html = parse_markdown(['<h1 align="center">Quillmere</h1>', "", "## Install"])
    assert html.title is not None
    assert html.title.text == "Quillmere"


def test_bullets_paragraphs_tables_and_comments() -> None:
    doc = parse_markdown(README.split("\n"))
    bullets = [b for b in doc.blocks if b.kind is BlockKind.BULLET]
    assert [(b.text, b.line_start, b.line_end) for b in bullets] == [
        ("Parses ledger files across several lines", 9, 10),
        ("Exports reports", 11, 11),
    ]
    assert bullets[0].section == ("Quillmere", "Features")
    paragraph = next(b for b in doc.blocks if b.kind is BlockKind.PARAGRAPH and "toolkit" in b.text)
    assert paragraph.text == "A fast toolkit for parsing ledgers."
    assert paragraph.raw.startswith("A **fast**")
    rows = [b.text for b in doc.blocks if b.kind is BlockKind.TABLE_ROW]
    assert rows == ["Feature | Status", "Sync | done"]
    assert not any("roadmap" in b.text for b in doc.blocks)


def test_fences_keep_body_lines() -> None:
    doc = parse_markdown(README.split("\n"))
    assert [(f.info, f.body, f.line_start, f.line_end) for f in doc.fences] == [
        ("bash", "pip install quillmere", 23, 23),
        ("python", "import quillmere", 29, 29),
    ]
    assert doc.fences[1].section == ("Quillmere", "Install", "Usage")


def test_badges_from_markdown_and_html() -> None:
    doc = parse_markdown(README.split("\n"))
    assert [(b.alt, b.line) for b in doc.badges] == [("build", 2), ("coverage", 3)]
    assert "build-passing" in doc.badges[0].image_url


def test_restructured_text_headings() -> None:
    rst = "Ledgerly\n========\n\nIntro text.\n\nInstallation\n------------\n\nUse pip.\n"
    doc = parse_markdown(rst.split("\n"), rst=True)
    assert [(h.level, h.text, h.line_start) for h in doc.headings] == [
        (1, "Ledgerly", 1),
        (2, "Installation", 6),
    ]


def test_unterminated_fence_and_inline_comment() -> None:
    doc = parse_markdown(["Intro <!-- hidden --> visible", "```", "code"])
    assert doc.blocks[0].text == "Intro visible"
    assert doc.fences[0].body == "code"


def test_strip_inline() -> None:
    assert strip_inline("**Bold** and _it_ with `code` [link](x) ![img](y)") == (
        "Bold and it with code link"
    )
    assert strip_inline("snake_case_name stays") == "snake_case_name stays"
