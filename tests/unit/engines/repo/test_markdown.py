"""README structure with line numbers: headings, fences, bullets, tables, comments, badges."""

from __future__ import annotations

import time

import pytest

from hulansiao.engines.repo_forensics.markdown import (
    INLINE_MAX_CHARS,
    BlockKind,
    parse_markdown,
    strip_inline,
)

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


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[Ledger](https://example.invalid/wiki/Ledger_(accounting)) tools", "Ledger tools"),
        ("![logo](https://example.invalid/logo.png) Ledgerly", "Ledgerly"),
        ("[Docs][docs] and <b>bold</b> text", "Docs and bold text"),
        ("***Fast*** and ~~slow~~ and __init__", "Fast and slow and init"),
        ("Ignores *.pyc *.log and 2 * 3 files", "Ignores *.pyc *.log and 2 * 3 files"),
        ("[[draft](x) and [ref [x](y)", "[draft and [ref x"),
    ],
)
def test_strip_inline_keeps_the_readable_text(text: str, expected: str) -> None:
    assert strip_inline(text) == expected


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("# Ledgerly #", "Ledgerly"),
        ("## Ledgerly ##   ", "Ledgerly"),
        ("#\tLedgerly\t#\t", "Ledgerly"),
        ("# Ledgerly#", "Ledgerly#"),
        ("# C# tools", "C# tools"),
        ("# ##", "##"),
    ],
)
def test_atx_heading_closing_sequence(line: str, text: str) -> None:
    doc = parse_markdown([line, "", "## Next"])
    assert doc.headings[0].text == text
    assert doc.headings[0].level == len(line) - len(line.lstrip("#"))


def _parse_cpu_time(line: str, calls: int) -> float:
    """Least CPU time of three runs of `calls` parses of a README holding one line."""
    runs = []
    for _ in range(3):
        started = time.process_time()
        for _ in range(calls):
            parse_markdown([line])
        runs.append(time.process_time() - started)
    return min(runs)


@pytest.mark.parametrize(
    ("prefix", "unit", "chars"),
    [
        ("", "[", 4_000),
        ("", "![", 4_000),
        ("", "*a ", 4_000),
        ("", "_a ", 4_000),
        ("", "~~a ", 4_000),
        ("", "**a ", 4_000),
        ("", "![](x", 4_000),
        ("", "<img src='x ", 4_000),
        ("# x", " ", 4_000),
        # Rescanning these takes a quick loop per opener, so a longer line shows it.
        ("", "<", 16_000),
        ("", "[a](", 32_000),
    ],
)
def test_readme_markup_is_read_in_linear_time(prefix: str, unit: str, chars: int) -> None:
    # A README of unmatched openers ("[", "*a ", "<img ..."), or a heading with a long gap
    # before its last word: one long line costs about as much as many short ones of the same
    # total length. Every opener rescanning to the end made it cost tens of times more.
    def readme(size: int) -> str:
        return prefix + unit * (size // len(unit)) + "y"

    long_line = _parse_cpu_time(readme(chars), calls=1)
    short_lines = _parse_cpu_time(readme(125), calls=chars // 125)
    # Linear work gives a ratio near 1, quadratic work a ratio near chars / 125.
    resolution = time.get_clock_info("process_time").resolution
    assert long_line < 8 * short_lines + 10 * resolution


def test_feature_list_of_file_globs_is_read_quickly_and_verbatim() -> None:
    # An honest README whose features paragraph lists file patterns over many short lines:
    # the lines join into one paragraph, and the patterns are not emphasis.
    globs = "*.pyc *.log *.tmp *.bak *.swp *.orig"
    lines = ["# Ledgerly", "", "## Features", "", "Cleans up", *([globs] * 600)]
    started = time.process_time()
    doc = parse_markdown(lines)
    assert time.process_time() - started < 2.0
    features = doc.blocks[-1]
    assert features.text.startswith(f"Cleans up {globs} {globs}")
    assert (features.line_start, features.line_end) == (5, 605)


def test_inline_markup_is_stripped_from_a_bounded_prefix() -> None:
    text = strip_inline("ledger " * 10_000)
    assert len(text) <= INLINE_MAX_CHARS
    assert text.startswith("ledger ledger")
