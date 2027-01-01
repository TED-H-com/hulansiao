"""Text layer of a PDF with the page number kept for every character.

pypdf parses the file: it decodes every stream with output limits (pypdf.Configuration), so a
crafted PDF cannot expand a few kilobytes into gigabytes, and it returns text in content-stream
order, which is the reading order for LaTeX and word-processor output (two-column papers
included). Form XObject draws per page are capped and the audit's cancel token is checked
before every content-stream operator, so a page that repeats a costly form cannot hold the
audit past its time limit. The extracted text is rebuilt into one string per document:

* `text` keeps the line structure; headings and page breaks are separated by blank lines,
  running headers and footers repeated on most pages are dropped, and words hyphenated at a
  line end are rejoined when the joined word occurs elsewhere in the document;
* `flat` has the same length with single line breaks turned into spaces, so sentence offsets
  and quotes taken from it match `text` character for character.
"""

from __future__ import annotations

import bisect
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from hulansiao.core.models import TextSpanAnchor
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pdf import PdfPages, page_list, read_pages
from hulansiao.engines.scan_review import ScanReview

MAX_QUOTE_CHARS: Final = 600
#: A page with fewer visible characters than this has no usable text layer.
MIN_PAGE_CHARS: Final = 20

_HYPHEN_END = re.compile(r"([A-Za-z]{2,})-$")
_LOWER_START = re.compile(r"([a-z]{2,})")
_WORD = re.compile(r"[A-Za-z]{3,}")
_SENTENCE_END = re.compile(r"[.!?:;。！？：；)\]]$")
_PAGE_NUMBER_LINE = re.compile(r"^(?:page\s+)?\d{1,4}(?:\s*(?:/|of)\s*\d{1,4})?$", re.IGNORECASE)
_DIGITS = re.compile(r"\d+")
_SECTION_NAMES = (
    "abstract",
    "introduction",
    "related work",
    "related works",
    "background",
    "preliminaries",
    "method",
    "methods",
    "methodology",
    "approach",
    "materials and methods",
    "experiments",
    "experimental setup",
    "experimental results",
    "evaluation",
    "results",
    "results and discussion",
    "discussion",
    "conclusion",
    "conclusions",
    "limitations",
    "future work",
    "references",
    "bibliography",
    "literature cited",
    "works cited",
    "acknowledgments",
    "acknowledgements",
    "acknowledgment",
    "acknowledgement",
    "appendix",
    "appendices",
    "supplementary material",
    "摘要",
    "引言",
    "緒論",
    "前言",
    "相關研究",
    "研究方法",
    "方法",
    "實驗",
    "實驗結果",
    "結果",
    "討論",
    "結論",
    "參考文獻",
    "参考文献",
    "引用文獻",
    "致謝",
    "附錄",
)
_NUMBERING = (
    r"(?:\d{1,2}(?:\.\d{1,2}){0,3}\.?|[IVXLC]{1,6}\.|[A-Z]\.?"
    r"|\u7b2c[\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341]+[\u7ae0\u7bc0])"
)
_SECTION_ALTERNATION = "|".join(re.escape(name) for name in _SECTION_NAMES)
_KNOWN_HEADING = re.compile(
    rf"^(?:{_NUMBERING}\s*)?(?:{_SECTION_ALTERNATION})(?:\s+[A-Z0-9])?\s*[:\uff1a]?$",
    re.IGNORECASE,
)
_NUMBERED_HEADING = re.compile(
    rf"^({_NUMBERING})\s+([A-Z\u4e00-\u9fff][^.!?,;\u3002\uff0c\uff1b]{{1,80}})$"
)
#: Headings do not end on a function word; wrapped sentence lines often do.
_TRAILING_FUNCTION_WORD = re.compile(
    r"\b(?:a|an|the|and|or|of|to|in|on|for|with|by|from|as|at|that|which|is|are|we|our)$",
    re.IGNORECASE,
)


class TextStatus(StrEnum):
    OK = "ok"
    ENCRYPTED = "encrypted"
    NO_TEXT = "no_text"


@dataclass(frozen=True)
class Page:
    number: int
    start: int
    end: int


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class PaperText:
    name: str
    status: TextStatus
    text: str
    flat: str
    pages: tuple[Page, ...]
    headings: tuple[Span, ...]
    page_count: int
    title: str | None
    author: str | None
    sha256: str
    size: int
    notices: tuple[str, ...]
    #: Flat text offsets where a known extraction gap begins.
    gaps: tuple[int, ...] = ()
    sparse_pages: tuple[int, ...] = ()
    scan: ScanReview | None = None

    @property
    def pages_read(self) -> int:
        return len(self.pages) - len(self.sparse_pages)

    @property
    def incomplete(self) -> bool:
        return bool(self.gaps)

    def page_at(self, offset: int) -> int:
        """1-based page holding the character at `offset`."""
        starts = [page.start for page in self.pages]
        index = max(bisect.bisect_right(starts, offset) - 1, 0)
        return self.pages[index].number if self.pages else 1

    def anchor(self, start: int, end: int) -> TextSpanAnchor:
        """A span of the flat text, trimmed of whitespace and cut at MAX_QUOTE_CHARS."""
        chunk = self.flat[start:end]
        lead = len(chunk) - len(chunk.lstrip())
        start += lead
        end = start + len(chunk.strip())
        if end - start > MAX_QUOTE_CHARS:
            cut = self.flat.rfind(" ", start, start + MAX_QUOTE_CHARS)
            end = cut if cut > start else start + MAX_QUOTE_CHARS
        end = max(end, start + 1)
        return TextSpanAnchor(
            document=self.name,
            start=start,
            end=end,
            quote=self.flat[start:end],
            page=self.page_at(start),
        )


def read_pdf(data: bytes, name: str, ctx: EngineContext) -> PaperText:
    """Extract the text layer of a PDF; encrypted or text-less files come back with a notice."""
    return paper_text(read_pages(data, name, ctx, stage="paper.text"))


def paper_text(source: PdfPages) -> PaperText:
    """Rebuild paper structure from the shared, unfiltered page text."""
    name, digest, size = source.name, source.sha256, source.size
    if source.encrypted:
        return _unreadable(name, digest, size, TextStatus.ENCRYPTED, source.notices[0])
    page_count, title, author = source.page_count, source.title, source.author
    notices = list(source.notices)
    raw_pages = [list(lines) for lines in source.lines]
    pages_lines = _drop_running_lines(raw_pages)
    blank = [n for n, lines in enumerate(pages_lines, 1) if sum(map(len, lines)) < MIN_PAGE_CHARS]
    if len(blank) == len(pages_lines):
        return _unreadable(
            name,
            digest,
            size,
            TextStatus.NO_TEXT,
            f"{name} has no text layer: its {page_count} page(s) look like scanned images. "
            + (
                "Check the scan excerpts below or provide a selectable-text PDF."
                if source.scan and source.scan.readings
                else "Install hulansiao[ocr] for local OCR or export a PDF with selectable text."
            ),
            scan=source.scan,
            extra_notices=source.notices,
            page_count=page_count,
            title=title,
            author=author,
        )
    if blank:
        notices.append(
            f"Pages {page_list(blank)} have little or no extractable text. "
            "Review the original pages for figures or scans."
        )
    text, pages, headings = _assemble(pages_lines)
    gaps = {pages[n - 1].end for n in source.partial_pages}
    if len(pages) < page_count:
        gaps.add(len(text))
    return PaperText(
        name=name,
        status=TextStatus.OK,
        text=text,
        flat=re.sub(r"(?<!\n)\n(?!\n)", " ", text),
        pages=pages,
        headings=headings,
        page_count=page_count,
        title=title,
        author=author,
        sha256=digest,
        size=size,
        notices=tuple(notices),
        gaps=tuple(sorted(gaps)),
        sparse_pages=tuple(blank),
        scan=source.scan,
    )


def _unreadable(
    name: str,
    digest: str,
    size: int,
    status: TextStatus,
    notice: str,
    *,
    scan: ScanReview | None = None,
    extra_notices: tuple[str, ...] = (),
    page_count: int = 0,
    title: str | None = None,
    author: str | None = None,
) -> PaperText:
    return PaperText(
        name=name,
        status=status,
        text="",
        flat="",
        pages=(),
        headings=(),
        page_count=page_count,
        title=title,
        author=author,
        sha256=digest,
        size=size,
        notices=(notice, *extra_notices),
        scan=scan,
    )


def _drop_running_lines(pages: Sequence[list[str]]) -> list[list[str]]:
    """Remove running headers, footers and bare page numbers at the top or bottom of pages."""
    edges = 2
    keys: Counter[str] = Counter()
    for lines in pages:
        seen = {_DIGITS.sub("#", line.lower()) for line in lines[:edges] + lines[-edges:]}
        keys.update(seen)
    threshold = max(3, (len(pages) + 1) // 2)
    running = {key for key, count in keys.items() if count >= threshold}
    cleaned: list[list[str]] = []
    for lines in pages:
        keep: list[str] = []
        for position, line in enumerate(lines):
            at_edge = position < edges or position >= len(lines) - edges
            if at_edge and (
                _DIGITS.sub("#", line.lower()) in running or _PAGE_NUMBER_LINE.match(line)
            ):
                continue
            keep.append(line)
        cleaned.append(keep)
    return cleaned


def is_heading(line: str, previous: str | None, following: str | None = None) -> bool:
    """A short line naming a section, standing on its own after a finished sentence.

    Known section names ("2 Related Work", "References", "Abstract") always count. Other
    numbered lines count only after a finished sentence, when they do not end on a function
    word and the next line does not continue them in lower case; a bare capital letter as the
    number ("A Proofs") also needs Title Case, since body lines often start with "A ".
    """
    if len(line) > 90 or len(line.split()) > 12:
        return False
    if _KNOWN_HEADING.match(line):
        return True
    if previous is not None and not _SENTENCE_END.search(previous):
        return False
    match = _NUMBERED_HEADING.match(line)
    if match is None or _TRAILING_FUNCTION_WORD.search(line):
        return False
    if following is not None and following[:1].islower():
        return False
    if re.fullmatch(r"[A-Z]", match.group(1)):
        long_words = [word for word in match.group(2).split() if len(word) >= 4]
        capitalised = sum(word[0].isupper() for word in long_words)
        return bool(long_words) and capitalised >= 0.6 * len(long_words)
    return True


def _assemble(
    pages_lines: Sequence[list[str]],
) -> tuple[str, tuple[Page, ...], tuple[Span, ...]]:
    """Join the lines of all pages; a paragraph runs on across a page break.

    Lines of one paragraph are joined by a newline (or rejoined at a hyphen); headings and
    paragraph ends at a page break are set off by a blank line.
    """
    vocabulary = {
        word.lower() for lines in pages_lines for line in lines for word in _WORD.findall(line)
    }
    flat_lines = [line for lines in pages_lines for line in lines]
    chunks: list[str] = []
    pages: list[Page] = []
    headings: list[Span] = []
    cursor = 0
    position = 0
    previous: str | None = None
    previous_heading = False
    for number, lines in enumerate(pages_lines, start=1):
        page_start: int | None = None
        for index, line in enumerate(lines):
            position += 1
            following = flat_lines[position] if position < len(flat_lines) else None
            heading = is_heading(line, previous, following)
            if previous is None:
                separator = ""
            elif heading or previous_heading:
                separator = "\n\n"
            elif index == 0:
                separator = "\n\n" if _SENTENCE_END.search(previous) else "\n"
            else:
                separator = _line_join(previous, line, vocabulary)
                if separator == "-":
                    chunks[-1] = chunks[-1][:-1]
                    cursor -= 1
                    separator = ""
            chunks.append(separator)
            cursor += len(separator)
            if page_start is None:
                page_start = cursor
            if heading:
                headings.append(Span(cursor, cursor + len(line), line))
            chunks.append(line)
            cursor += len(line)
            previous, previous_heading = line, heading
        pages.append(Page(number, cursor if page_start is None else page_start, cursor))
    return "".join(chunks), tuple(pages), tuple(headings)


def _line_join(previous: str, line: str, vocabulary: set[str]) -> str:
    """Separator between two lines of one paragraph: newline, nothing, or '-' (drop hyphen)."""
    tail = _HYPHEN_END.search(previous)
    head = _LOWER_START.match(line)
    if tail is None or head is None:
        return "\n"
    joined = (tail.group(1) + head.group(1)).lower()
    return "-" if joined in vocabulary else ""
