"""Bounded PDF text extraction shared by papers and pitch decks.

Keep physical page order, raw line boundaries and page numbers. Only the paper reader
strips repeated headers and footers and joins wrapped sentences.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
from itertools import islice
from typing import Final

from pypdf import PageObject, PasswordType, PdfReader, apply_configuration
from pypdf.errors import DependencyError, PyPdfError

from hulansiao.core.errors import InputError, LimitExceededError, UnsupportedTargetError
from hulansiao.core.ids import sha256_hex
from hulansiao.core.ports import CancelToken
from hulansiao.engines.base import EngineContext
from hulansiao.engines.scan_review import ScanReview

#: Pages read at most; the rest of a longer document is listed in a notice.
MAX_PAGES: Final = 400
MAX_PAGE_CHARS: Final = 200_000
#: Form XObject draws read per page (pypdf's default is 5,000). pypdf parses a form's content
#: stream anew on every draw, so one page that draws a large form thousands of times would
#: take hours; later draws on the page are skipped.
MAX_FORM_DRAWS: Final = 100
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


@dataclass(frozen=True)
class PdfPages:
    name: str
    sha256: str
    size: int
    lines: tuple[tuple[str, ...], ...] = ()
    page_count: int = 0
    landscape_pages: int = 0
    title: str | None = None
    author: str | None = None
    encrypted: bool = False
    notices: tuple[str, ...] = ()
    #: Physical pages where extraction failed or stopped before the end.
    partial_pages: tuple[int, ...] = ()
    scan: ScanReview | None = None


def read_pages(data: bytes, name: str, ctx: EngineContext, *, stage: str = "pdf.read") -> PdfPages:
    """Read a PDF once, before deciding which checks apply to its content."""
    if len(data) > ctx.limits.max_input_bytes:
        raise LimitExceededError(
            f"{name} exceeds the input limit of {ctx.limits.max_input_bytes} bytes"
        )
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
            return PdfPages(name, digest, size, encrypted=True, notices=(_encrypted_notice(name),))
        page_count = len(reader.pages)
        title, author = _metadata(reader)
    except DependencyError as exc:
        return PdfPages(name, digest, size, encrypted=True, notices=(f"{name}: {exc}",))
    except PDF_ERRORS as exc:
        raise InputError(
            f"{name} is not a readable PDF: {type(exc).__name__}: {exc}",
            hint="The file may be damaged; re-export it as PDF and try again.",
        ) from exc
    if page_count == 0:
        raise InputError(f"{name} has no pages")

    notices: list[str] = []
    limit = min(page_count, MAX_PAGES)
    partial: set[int] = set()
    if page_count > limit:
        notices.append(
            f"{name} has {page_count} pages; only the first {limit} were read (page limit)."
        )
    raw_pages: list[tuple[str, ...]] = []
    landscape = 0
    unreadable: list[int] = []
    image_pages: set[int] = set()
    budget = ctx.limits.text_max_chars
    for index in range(limit):
        if index % 10 == 0:
            ctx.step(stage, f"reading page {index + 1} of {limit}", 0.05 + 0.1 * index / limit)
        else:
            ctx.cancel.raise_if_cancelled()
        try:
            page = reader.pages[index]
            raw = _page_text(page, ctx.cancel)
            # A scan with a short selectable stamp may otherwise pass as readable.
            # Inspect a bounded number of resource dictionaries, never decode images.
            if raw and len(raw.strip()) < 20:
                with suppress(*PDF_ERRORS):
                    resources = page["/Resources"]
                    objects = resources["/XObject"] if isinstance(resources, dict) else None
                    if isinstance(objects, dict) and any(
                        objects[k].get("/Subtype") == "/Image" for k in islice(objects, 16)
                    ):
                        image_pages.add(index + 1)
            # Page geometry is only a routing hint. Broken metadata must
            # not discard text already read from the page.
            with suppress(*PDF_ERRORS):
                box = page.mediabox
                if (box.width > box.height) != (page.rotation % 180 == 90):
                    landscape += 1
        except PDF_ERRORS:
            unreadable.append(index + 1)
            raw = ""
        if len(raw) > MAX_PAGE_CHARS:
            partial.add(index + 1)
            notices.append(f"Page {index + 1} holds more than {MAX_PAGE_CHARS} characters; cut.")
            raw = raw[:MAX_PAGE_CHARS]
        lines = _clean_lines(raw[:budget])
        normalized = "\n".join(lines)
        # Compatibility characters such as ligatures can expand during NFKC.
        raw_pages.append(tuple(normalized[:budget].splitlines()))
        budget -= max(len(raw), len(normalized))
        if budget < 0 or (budget == 0 and index + 1 < limit):
            partial.add(index + 1)
            notices.append(
                f"The text limit of {ctx.limits.text_max_chars} characters was reached on page "
                f"{index + 1}; later pages were not read."
            )
            break
    if unreadable:
        notices.append(f"Pages {page_list(unreadable)} could not be decoded and were skipped.")

    # Text and OCR have distinct provenance. Never splice OCR into native lines.
    scan = None
    candidates = tuple(
        n
        for n, lines in enumerate(raw_pages, 1)
        if not lines
        or n in image_pages
        or (
            len(lines) == 1
            and re.fullmatch(r"(?i)(?:page\s*)?\d{1,4}(?:\s*(?:/|of)\s*\d{1,4})?", lines[0])
        )
    )
    if candidates and ctx.pdf_ocr is None:
        scan = ScanReview(page_count, candidates, ())
    elif candidates and ctx.pdf_ocr is not None:
        ctx.step("pdf.ocr", "reading scans locally for manual review", 0.16)
        readings = ctx.pdf_ocr.read_pages(
            data,
            candidates,
            ctx.cancel,
            page_count=page_count,
            max_pixels=ctx.limits.image_max_pixels,
            max_chars=max(budget, 0),
        )
        scan = ScanReview(page_count, candidates, readings)
    return PdfPages(
        name,
        digest,
        size,
        tuple(raw_pages),
        page_count,
        landscape,
        title,
        author,
        notices=tuple(notices),
        partial_pages=tuple(sorted(partial.union(unreadable))),
        scan=scan,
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


def page_list(numbers: Sequence[int]) -> str:
    shown = ", ".join(str(n) for n in numbers[:20])
    return shown + (f" and {len(numbers) - 20} more" if len(numbers) > 20 else "")
