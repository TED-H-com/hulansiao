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
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from io import BytesIO
from typing import Final

from pypdf import PageObject, PasswordType, PdfReader, apply_configuration
from pypdf.errors import DependencyError, PyPdfError

from hulansiao.core.errors import InputError, UnsupportedTargetError
from hulansiao.core.ids import sha256_hex
from hulansiao.core.models import TextSpanAnchor
from hulansiao.core.ports import CancelToken
from hulansiao.engines.base import EngineContext

#: Pages read at most; the rest of a longer document is listed in a notice.
MAX_PAGES: Final = 400
MAX_PAGE_CHARS: Final = 200_000
#: Form XObject draws read per page (pypdf's default is 5,000). pypdf parses a form's content
#: stream anew on every draw, so one page that draws a large form thousands of times would
#: take hours; later draws on the page are skipped.
MAX_FORM_DRAWS: Final = 100
MAX_QUOTE_CHARS: Final = 600
#: A page with fewer visible characters than this has no usable text layer.
MIN_PAGE_CHARS: Final = 20

#: pypdf raises these (beyond its own error classes) on malformed or hostile files.
PDF_ERRORS: Final = (
    PyPdfError,
    ValueError,
    KeyError,
    IndexError,
    TypeError,
    AttributeError,
    RecursionError,
    OverflowError,
    ZeroDivisionError,
    MemoryError,
)

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u2028\u2029\ufeff]")
_SPACES = re.compile(r"[ \t\u00a0\u3000]+")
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

    @property
    def pages_read(self) -> int:
        return len(self.pages)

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
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        raise UnsupportedTargetError(
            f"{name} is not a PDF file",
            hint="Pass a PDF file, a direct link to a PDF, a DOI or an arXiv id.",
        )
    digest, size = sha256_hex(data), len(data)
    try:
        reader = PdfReader(BytesIO(data), strict=False)
        encrypted = reader.is_encrypted
        if encrypted and reader.decrypt("") is PasswordType.NOT_DECRYPTED:
            return _unreadable(name, digest, size, TextStatus.ENCRYPTED, _encrypted_notice(name))
        page_count = len(reader.pages)
        title, author = _metadata(reader)
    except DependencyError as exc:
        return _unreadable(name, digest, size, TextStatus.ENCRYPTED, f"{name}: {exc}")
    except PDF_ERRORS as exc:
        raise InputError(
            f"{name} is not a readable PDF: {type(exc).__name__}: {exc}",
            hint="The file may be damaged; re-export it as PDF and try again.",
        ) from exc
    if page_count == 0:
        raise InputError(f"{name} has no pages")

    notices: list[str] = []
    limit = min(page_count, MAX_PAGES)
    if page_count > limit:
        notices.append(
            f"{name} has {page_count} pages; only the first {limit} were read (page limit)."
        )
    raw_pages: list[list[str]] = []
    unreadable: list[int] = []
    budget = ctx.limits.text_max_chars
    for index in range(limit):
        if index % 10 == 0:
            ctx.step(
                "paper.text", f"reading page {index + 1} of {limit}", 0.05 + 0.1 * index / limit
            )
        else:
            ctx.cancel.raise_if_cancelled()
        try:
            raw = _page_text(reader.pages[index], ctx.cancel)
        except PDF_ERRORS:
            unreadable.append(index + 1)
            raw = ""
        if len(raw) > MAX_PAGE_CHARS:
            notices.append(f"Page {index + 1} holds more than {MAX_PAGE_CHARS} characters; cut.")
            raw = raw[:MAX_PAGE_CHARS]
        budget -= len(raw)
        raw_pages.append(_clean_lines(raw))
        if budget < 0:
            notices.append(
                f"The text limit of {ctx.limits.text_max_chars} characters was reached on page "
                f"{index + 1}; later pages were not read."
            )
            break
    if unreadable:
        notices.append(f"Pages {_page_list(unreadable)} could not be decoded and were skipped.")

    pages_lines = _drop_running_lines(raw_pages)
    blank = [n for n, lines in enumerate(pages_lines, 1) if sum(map(len, lines)) < MIN_PAGE_CHARS]
    if len(blank) == len(pages_lines):
        return _unreadable(
            name,
            digest,
            size,
            TextStatus.NO_TEXT,
            f"{name} has no text layer: its {page_count} page(s) look like scanned images. "
            "Run OCR on the file (for example with ocrmypdf) and audit the result.",
            page_count=page_count,
            title=title,
            author=author,
        )
    if blank:
        notices.append(
            f"Pages {_page_list(blank)} have no text layer (scanned images?); "
            "they were not audited."
        )
    text, pages, headings = _assemble(pages_lines)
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
    )


class _PageCancelledError(BaseException):
    """Ends pypdf's text extraction of a page from inside its operator visitor.

    A BaseException, for the reason asyncio.CancelledError is one: pypdf reads every form
    XObject inside `except Exception`, logs what it caught as an undecodable form and reads on.
    """


def _page_text(page: PageObject, cancel: CancelToken) -> str:
    """Text of one page, with the cancel token checked before every content-stream operator."""

    def checkpoint(*_: object) -> None:
        if cancel.cancelled:
            raise _PageCancelledError

    with apply_configuration(xform_maximum_invocations_per_extraction=MAX_FORM_DRAWS):
        try:
            text = page.extract_text(visitor_operand_before=checkpoint)
        except _PageCancelledError:
            text = ""  # the token is cancelled, so the check below raises
    cancel.raise_if_cancelled()
    return text


def _unreadable(
    name: str,
    digest: str,
    size: int,
    status: TextStatus,
    notice: str,
    *,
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
        notices=(notice,),
    )


def _encrypted_notice(name: str) -> str:
    return (
        f"{name} is encrypted with a password, so its text could not be read. Remove the "
        "password (for example `qpdf --decrypt --password=... in.pdf out.pdf`) and audit the "
        "decrypted copy."
    )


def _metadata(reader: PdfReader) -> tuple[str | None, str | None]:
    info = reader.metadata
    if info is None:
        return None, None
    return _meta_text(info.title), _meta_text(info.author)


def _meta_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = _SPACES.sub(" ", _CONTROL.sub("", value)).strip()
    lowered = text.lower()
    if (
        not text
        or lowered in {"untitled", "title", "unknown", "none"}
        or lowered.startswith("microsoft word -")
        or re.search(r"\.(?:dvi|tex|docx?|pdf|odt|indd)$", lowered)
    ):
        return None
    return text[:300]


def _clean_lines(raw: str) -> list[str]:
    lines: list[str] = []
    for line in raw.splitlines():
        clean = unicodedata.normalize("NFKC", _CONTROL.sub("", line))
        clean = _SPACES.sub(" ", clean).strip()
        if clean:
            lines.append(clean)
    return lines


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


def _page_list(numbers: Sequence[int]) -> str:
    shown = ", ".join(str(n) for n in numbers[:20])
    return shown + (f" and {len(numbers) - 20} more" if len(numbers) > 20 else "")
