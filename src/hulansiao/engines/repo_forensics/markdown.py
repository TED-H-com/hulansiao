"""Line-oriented README structure: headings, fenced code, bullets, paragraphs and badges.

Not a renderer: it keeps 1-based line numbers so every claim can be anchored to the exact
README lines, understands ATX, setext, reStructuredText and single-line HTML headings, skips
HTML comments (invisible on the rendered page), and strips inline markup for matching.

Every pattern runs in time linear in its input: a scanned character class stops at the
delimiter that opens the next match, so text is not rescanned from every unmatched opener.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class BlockKind(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    BULLET = "bullet"
    TABLE_ROW = "table_row"


@dataclass(frozen=True)
class Block:
    kind: BlockKind
    text: str  # inline markup stripped
    raw: str  # the source lines, verbatim
    line_start: int
    line_end: int
    section: tuple[str, ...]  # enclosing headings, outermost first
    level: int = 0  # heading level (1-6)


@dataclass(frozen=True)
class Fence:
    info: str  # language tag after the opening fence, lower-cased
    body: str
    line_start: int  # first body line
    line_end: int  # last body line (== line_start - 1 when the fence is empty)
    section: tuple[str, ...]


@dataclass(frozen=True)
class Badge:
    alt: str
    image_url: str
    line: int


@dataclass(frozen=True)
class MarkdownDoc:
    blocks: tuple[Block, ...]
    fences: tuple[Fence, ...]
    badges: tuple[Badge, ...]

    @property
    def headings(self) -> tuple[Block, ...]:
        return tuple(b for b in self.blocks if b.kind is BlockKind.HEADING)

    @property
    def title(self) -> Block | None:
        """The first level-1 heading. Lower levels are not titles: READMEs without one often
        open with a sponsor banner or a section heading."""
        return next((h for h in self.headings if h.level == 1), None)


#: Inline markup is stripped from this much of a block; claims read its first sentences only.
INLINE_MAX_CHARS: Final = 20_000
_ATX = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*))?")
_HTML_HEADING = re.compile(r"^\s*<h([1-6])\b[^>]*>(.*?)</h\1>\s*$", re.IGNORECASE)
_FENCE_OPEN = re.compile(r"^\s*(`{3,}|~{3,})\s*([^`\s]*)")
_BULLET = re.compile(r"^(\s*)(?:[-*+•▪◦]|\d{1,3}[.)])\s+(.*)$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)\s*$")
_RST_RULE = re.compile(r"^([=\-~^*#+`:.'\"_])\1{2,}\s*$")
_THEMATIC = re.compile(r"^ {0,3}(?:[-*_]\s*){3,}$")
# Link and badge targets may hold one level of parentheses, as in .../wiki/Ledger_(accounting).
_TARGET = r"\([^()]*(?:\([^()]*\)[^()]*)*\)"
_BADGE_URL = r"[^()\s]*(?:\([^()\s]*\)[^()\s]*)*"
_BADGE = re.compile(rf"!\[([^\[\]]*)\]\(({_BADGE_URL})(?:\s+\"[^\"]*\")?\)")
_HTML_IMG = re.compile(r"<img\b[^<>]*?\bsrc=[\"']([^\"'<>]+)[\"'][^<>]*>", re.IGNORECASE)
_HTML_ALT = re.compile(r"\balt=[\"']([^\"']*)[\"']", re.IGNORECASE)
_IMAGE = re.compile(rf"!\[([^\[\]]*)\]{_TARGET}")
_LINK = re.compile(rf"\[([^\[\]]*)\]{_TARGET}")
_REF_LINK = re.compile(r"\[([^\[\]]+)\]\[[^\[\]]*\]")
_TAG = re.compile(r"<[^<>]+>")
_EMPHASIS = re.compile(
    r"\*\*(?=\S)([^*]+?)(?<=\S)\*\*"
    r"|\*(?=\S)([^*]+?)(?<=\S)\*"
    r"|~~(?=\S)([^~]+?)(?<=\S)~~"
    r"|(?<!\w)__(?=\S)([^_]+?)(?<=\S)__(?!\w)"
    r"|(?<!\w)_(?=\S)([^_]+?)(?<=\S)_(?!\w)"
)
_CODE_SPAN = re.compile(r"`+([^`]*)`+")
_BADGE_HOSTS: Final = (
    "img.shields.io",
    "badge.fury.io",
    "badgen.net",
    "codecov.io",
    "coveralls.io",
    "travis-ci",
    "circleci.com",
    "github.com/",
    "gitlab.com/",
    "readthedocs.org",
    "pepy.tech",
    "sonarcloud.io",
)


def strip_inline(text: str) -> str:
    """Inline Markdown/HTML removed: images dropped, links and emphasis keep their text.

    Only the first INLINE_MAX_CHARS characters are read.
    """
    text = _IMAGE.sub("", text[:INLINE_MAX_CHARS])
    text = _LINK.sub(r"\1", text)
    text = _REF_LINK.sub(r"\1", text)
    text = _TAG.sub("", text)
    text = _CODE_SPAN.sub(r"\1", text)
    for _ in range(3):
        text = _EMPHASIS.sub(lambda m: "".join(m.groups("")), text)
    return " ".join(text.split())


def parse_markdown(lines: Sequence[str], *, rst: bool = False) -> MarkdownDoc:
    parser = _Parser(lines, rst)
    parser.run()
    return MarkdownDoc(tuple(parser.blocks), tuple(parser.fences), tuple(parser.badges))


class _Parser:
    def __init__(self, lines: Sequence[str], rst: bool) -> None:
        self.lines = lines
        self.rst = rst
        self.blocks: list[Block] = []
        self.fences: list[Fence] = []
        self.badges: list[Badge] = []
        self.section: list[tuple[int, str]] = []
        self.para: list[int] = []  # 0-based line indexes of the open paragraph
        self.bullet: list[int] = []
        self.bullet_indent = 0

    def run(self) -> None:
        i = 0
        lines = self.lines
        while i < len(lines):
            line = lines[i]
            if "<!--" in line:
                i = self._skip_comment(i)
                continue
            fence = _FENCE_OPEN.match(line)
            if fence:
                i = self._fence(i, fence.group(1), fence.group(2).lower())
                continue
            self._collect_badges(i, line)
            if not line.strip():
                self._flush()
                i += 1
                continue
            consumed = self._heading(i)
            if consumed:
                i += consumed
                continue
            if _THEMATIC.match(line) and not self.para:
                self._flush()
            elif line.lstrip().startswith("|"):
                self._flush()
                self._emit(BlockKind.TABLE_ROW, [i])
            elif bullet := _BULLET.match(line):
                self._flush()
                self.bullet = [i]
                self.bullet_indent = len(bullet.group(1))
            elif self.bullet and _indent(line) > self.bullet_indent:
                self.bullet.append(i)
            else:
                if self.bullet:
                    self._flush()
                self.para.append(i)
            i += 1
        self._flush()

    # -- structure ------------------------------------------------------------------------

    def _heading(self, i: int) -> int:
        """Emit a heading starting at line i; returns how many lines it used (0: none)."""
        line = self.lines[i]
        atx = _ATX.fullmatch(line)
        html = _HTML_HEADING.match(line)
        if atx and not self.rst:
            self._add_heading(len(atx.group(1)), _atx_text(atx.group(2) or ""), [i])
            return 1
        if html:
            self._add_heading(int(html.group(1)), html.group(2), [i])
            return 1
        if self._underlined(i):
            level = 1 if self.lines[i + 1].strip().startswith("=") else 2
            self._add_heading(level, line, [i, i + 1])
            return 2
        return 0

    def _underlined(self, i: int) -> bool:
        """A paragraph line followed by a setext (Markdown) or adornment (reST) underline."""
        if i + 1 >= len(self.lines) or self.para or self.bullet:
            return False
        line, nxt = self.lines[i], self.lines[i + 1]
        if not line.strip() or _BULLET.match(line) or line.lstrip().startswith("|"):
            return False
        if self.rst:
            return bool(_RST_RULE.match(nxt)) and len(nxt.strip()) >= len(line.strip())
        return bool(_SETEXT.match(nxt))

    def _add_heading(self, level: int, text: str, idx: list[int]) -> None:
        self._flush()
        clean = strip_inline(text)
        while self.section and self.section[-1][0] >= level:
            self.section.pop()
        self._emit(BlockKind.HEADING, idx, text=clean, level=level)
        self.section.append((level, clean))

    def _fence(self, i: int, marker: str, info: str) -> int:
        self._flush()
        char, size = marker[0], len(marker)
        j = i + 1
        while j < len(self.lines):
            stripped = self.lines[j].strip()
            if stripped.startswith(char * size) and not stripped.strip(char):
                break
            j += 1
        body = "\n".join(self.lines[i + 1 : j])
        self.fences.append(Fence(info, body, i + 2, j, self._path()))
        return j + 1

    def _skip_comment(self, i: int) -> int:
        """Drop an HTML comment; text before it on the opening line is kept."""
        line = self.lines[i]
        before, _, after = line.partition("<!--")
        if "-->" in after:
            rest = before + after.split("-->", 1)[1]
            if rest.strip():
                self.para.append(i)
            return i + 1
        if before.strip():
            self.para.append(i)
        j = i + 1
        while j < len(self.lines) and "-->" not in self.lines[j]:
            j += 1
        self._flush()
        return j + 1

    def _collect_badges(self, i: int, line: str) -> None:
        for match in _BADGE.finditer(line):
            url = match.group(2)
            if any(host in url for host in _BADGE_HOSTS):
                self.badges.append(Badge(match.group(1).strip(), url, i + 1))
        for match in _HTML_IMG.finditer(line):
            url = match.group(1)
            if any(host in url for host in _BADGE_HOSTS):
                alt = _HTML_ALT.search(match.group(0))
                self.badges.append(Badge(alt.group(1).strip() if alt else "", url, i + 1))

    # -- emitting -------------------------------------------------------------------------

    def _flush(self) -> None:
        if self.bullet:
            self._emit(BlockKind.BULLET, self.bullet)
            self.bullet = []
        if self.para:
            self._emit(BlockKind.PARAGRAPH, self.para)
            self.para = []

    def _emit(self, kind: BlockKind, idx: list[int], *, text: str = "", level: int = 0) -> None:
        raw = "\n".join(self.lines[k] for k in idx)
        if kind is BlockKind.BULLET:
            first = _BULLET.match(self.lines[idx[0]])
            body = [first.group(2) if first else self.lines[idx[0]]]
            body += [self.lines[k].strip() for k in idx[1:]]
            text = strip_inline(" ".join(body))
        elif kind is BlockKind.TABLE_ROW:
            cells = [c.strip() for c in self.lines[idx[0]].strip().strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                return
            text = strip_inline(" | ".join(cells))
        elif kind is BlockKind.PARAGRAPH:
            text = strip_inline(" ".join(self.lines[k].strip() for k in idx))
        if not text:
            return
        self.blocks.append(Block(kind, text, raw, idx[0] + 1, idx[-1] + 1, self._path(), level))

    def _path(self) -> tuple[str, ...]:
        return tuple(text for _, text in self.section)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _atx_text(text: str) -> str:
    """An ATX heading's text without trailing blanks and a closing run of `#` after a blank."""
    body = text.rstrip(" \t")
    head = body.rstrip("#")
    if len(head) < len(body) and head[-1:] in (" ", "\t"):
        return head.rstrip(" \t")
    return body
