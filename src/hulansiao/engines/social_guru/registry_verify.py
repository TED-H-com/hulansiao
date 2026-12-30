"""Checks that the AI tool registry still quotes its sources: each quoted fact's quote must
occur in the visible text of its source page.

`verify_registry` fetches every distinct source URL once through the Fetcher it is given (the
product's SSRF-guarded one, with trusted=False: the URLs come from a data file, not from the
configured services), reduces each page to the text a reader sees and looks for each quote in
it. Both sides are normalised first (NFKC, straight quotes and apostrophes, one kind of
hyphen, no Markdown code backticks, collapsed whitespace, no spaces next to CJK characters),
so typography does not count as a change while a reworded sentence does.

Every fact ends as `confirmed`, `quote_not_found` (the page may render its text with
JavaScript, or may have changed since the quote was checked) or `unreachable` (an HTTP error
status or a network failure, in one line).

A page that cannot be read as text is left for a reader, and the run goes on with the other
pages: its quotes end `quote_not_found` with that reason. Such a page names a charset that is
a Python codec no page is written in (base64, zlib, rot13, idna, punycode, UTF-7 and the like),
or the text a reader sees on it holds characters no text may contain (U+FFFE, U+FFFF, or a
control character such as ESC written as a character reference; control characters typed into
the markup read as spaces).
"""

from __future__ import annotations

import codecs
import datetime as dt
import html
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import Final

import lxml.html
from lxml import etree

from hulansiao.core.errors import AuditCancelledError, HulansiaoError
from hulansiao.core.ports import (
    CancelToken,
    Clock,
    Fetcher,
    FetchResult,
    NullProgress,
    ProgressEvent,
    ProgressSink,
)
from hulansiao.engines.social_guru.registry import Registry, ToolEntry
from hulansiao.engines.social_guru.registry_facts import FactRef, sourced_facts

STAGE: Final = "registry.verify"
#: Vendors serve the page a reader sees for this Accept header, not an API representation.
ACCEPT: Final = "text/html,application/xhtml+xml;q=0.9,text/plain;q=0.8,*/*;q=0.5"
#: Longest network error message kept in a result.
_MAX_DETAIL: Final = 240

#: Characters compared as one, by code point so that none hides in the source: quotes,
#: apostrophes and primes as ', double quotes as ", hyphens, dashes and the minus sign as -.
#: Dropped: Markdown code backticks (pages print `codex exec` where a reader sees code type),
#: soft hyphens, zero-width spaces and joiners, word joiners and byte-order marks.
_SAME_TEXT: Final[dict[int, str | None]] = {
    **dict.fromkeys((0x2018, 0x2019, 0x201A, 0x201B, 0x2032, 0x2035, 0x02B9, 0x02BC), "'"),
    **dict.fromkeys((0x201C, 0x201D, 0x201E, 0x201F), '"'),
    **dict.fromkeys((0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015, 0x2212), "-"),
    **dict.fromkeys((0x0060, 0x00AD, 0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF)),
}
#: Scripts written without spaces between words, with their punctuation and fullwidth forms.
_CJK_RANGES: Final = (
    (0x2E80, 0x2FDF),  # CJK and Kangxi radicals
    (0x3000, 0x303F),  # CJK symbols and punctuation
    (0x3040, 0x30FF),  # hiragana and katakana
    (0x3100, 0x312F),  # bopomofo
    (0x3190, 0x31FF),  # kanbun, bopomofo extended, strokes, katakana extensions
    (0x3400, 0x4DBF),  # unified ideographs extension A
    (0x4E00, 0x9FFF),  # unified ideographs
    (0xF900, 0xFAFF),  # compatibility ideographs
    (0xFE30, 0xFE4F),  # compatibility forms
    (0xFF00, 0xFFEF),  # halfwidth and fullwidth forms
    (0x20000, 0x3134F),  # unified ideographs extensions B to H
)
_CJK: Final = "".join(f"{chr(first)}-{chr(last)}" for first, last in _CJK_RANGES)
_SPACE_BY_CJK: Final = re.compile(f"(?<=[{_CJK}]) | (?=[{_CJK}])")

#: Elements whose content a reader never sees as text.
_UNSEEN: Final = ("script", "style", "noscript", "template")
#: Elements that start a new line, so words of neighbouring blocks never run together.
_BLOCKS: Final = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "caption", "dd", "details", "div",
        "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
        "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
        "summary", "table", "td", "th", "title", "tr", "ul",
    }
)  # fmt: skip
_XML_DECLARATION: Final = re.compile(r"^\s*<\?xml[^>]*\?>", re.IGNORECASE)
#: Control characters typed into the markup; they read as spaces.
_CONTROL: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
#: Characters no text may contain (lxml refuses them): C0 controls other than tab, line feed
#: and carriage return, lone surrogates and the noncharacters U+FFFE and U+FFFF.
_NOT_TEXT: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
#: Python text codecs no page is written in: idna refuses to replace bad bytes, undefined
#: decodes nothing, punycode takes time that grows with the square of the page's length, and
#: UTF-7 and Python's string escapes can give lone surrogates. Python itself refuses to decode
#: text with its codecs for bytes (base64, zlib, ...) and with rot13.
_NOT_PAGE_CODECS: Final = frozenset(
    {"idna", "undefined", "punycode", "utf-7", "unicode-escape", "raw-unicode-escape"}
)
_UNREADABLE: Final = "the page could not be read as text; compare it by hand"
_BOMS: Final = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)
_META_CHARSET: Final = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9._:-]+)""", re.IGNORECASE
)
_HTML_TYPES: Final = ("text/html", "application/xhtml+xml")
#: Searched as they are, besides text/*.
_TEXT_TYPES: Final = ("application/json", "application/xml")


class Outcome(StrEnum):
    CONFIRMED = "confirmed"
    QUOTE_NOT_FOUND = "quote_not_found"
    UNREACHABLE = "unreachable"


def normalise(text: str) -> str:
    """Text as compared: NFKC, straight quotes, one hyphen, no backticks, single spaces and
    none beside CJK."""
    folded = unicodedata.normalize("NFKC", text).translate(_SAME_TEXT)
    return _SPACE_BY_CJK.sub("", " ".join(folded.split()))


def visible_text(markup: str) -> str:
    """The text a reader sees on an HTML page: without scripts, styles and comments, with a
    line break around every block so words of neighbouring blocks stay apart.

    Raises ValueError when that text holds a character no text may contain: U+FFFE, U+FFFF,
    or a control character such as ESC written as a character reference (control characters
    typed into the markup read as spaces).
    """
    root = _parse(markup)
    if root is None:
        return ""
    parts: list[str] = []
    walk = etree.iterwalk(root, events=("start", "end"))
    for event, element in walk:
        tag = element.tag.lower() if isinstance(element.tag, str) else ""
        if event == "start" and tag in _UNSEEN:
            walk.skip_subtree()
            continue
        newline = "\n" if tag in _BLOCKS else ""
        parts.append(newline + ((element.text if event == "start" else element.tail) or ""))
    text = "".join(parts)
    if _NOT_TEXT.search(text):
        raise ValueError("the text of the page holds characters no text may contain")
    return text


def _parse(markup: str) -> lxml.html.HtmlElement | None:
    """Untrusted HTML parsed without network access; None for an empty or unreadable page."""
    text = _CONTROL.sub(" ", _XML_DECLARATION.sub("", markup, count=1))
    if not text.strip():
        return None
    parser = lxml.html.HTMLParser(
        remove_comments=True, remove_pis=True, no_network=True, huge_tree=False, recover=True
    )
    try:
        return lxml.html.document_fromstring(text, parser=parser)
    except (etree.ParserError, ValueError):
        return None


def decode(result: FetchResult) -> str:
    """The body as text: a byte-order mark first, then the charset the server names, then
    the page's own <meta charset>, else UTF-8 (undecodable bytes replaced).

    Raises LookupError when that charset names a Python codec no page is written in: one for
    bytes, rot13, or one of _NOT_PAGE_CODECS.
    """
    body = result.body
    for bom, codec in _BOMS:
        if body.startswith(bom):
            return body[len(bom) :].decode(codec, errors="replace")
    declared = _charset(result.headers.get("content-type", ""))
    if declared is None:
        meta = _META_CHARSET.search(body[:4096])
        declared = meta.group(1).decode("ascii") if meta is not None else None
    return body.decode(_codec(declared), errors="replace")


def _charset(content_type: str) -> str | None:
    for part in content_type.split(";")[1:]:
        key, _, value = part.strip().partition("=")
        if key.lower() == "charset" and value.strip("\"' "):
            return value.strip("\"' ")
    return None


def _codec(name: str | None) -> str:
    """The Python codec for a declared charset; UTF-8 for none or an unknown one."""
    try:
        codec = codecs.lookup(name).name if name else "utf-8"
    except LookupError:
        return "utf-8"
    if codec in _NOT_PAGE_CODECS:
        raise LookupError(f"{codec} is a Python codec, not a charset pages are written in")
    return codec


@dataclass(frozen=True)
class _Page:
    """What one source URL gave: normalised text to search, or the outcome for every quote
    on it when there is none (unreachable, not a text page, or not readable as text)."""

    status: int | None = None
    final_url: str | None = None
    outcome: Outcome | None = None
    detail: str = ""
    visible: str = ""
    markup: str = ""


def _read(result: FetchResult) -> _Page:
    """Normalised visible text and markup of a fetched page; a page that cannot be read as
    text is left for a reader, so that one page never stops the run."""
    content_type = result.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type and not (
        content_type in _HTML_TYPES
        or content_type in _TEXT_TYPES
        or content_type.startswith("text/")
    ):
        return _Page(
            status=result.status,
            final_url=result.url,
            outcome=Outcome.QUOTE_NOT_FOUND,
            detail=f"the page is {content_type}, not HTML or text, so the quote was not "
            "looked for; compare it by hand",
        )
    try:
        text = decode(result)
        head = text[:1024].lower()
        unlabelled_html = not content_type and ("<html" in head or "<!doctype html" in head)
        if content_type in _HTML_TYPES or unlabelled_html:
            visible, markup = normalise(visible_text(text)), normalise(html.unescape(text))
        else:
            visible = markup = normalise(text)
    except (LookupError, ValueError):
        # decode or visible_text refuse the page, or Python cannot unescape its markup (a
        # decimal character reference of more digits than Python converts to a number).
        return _Page(
            status=result.status,
            final_url=result.url,
            outcome=Outcome.QUOTE_NOT_FOUND,
            detail=_UNREADABLE,
        )
    return _Page(status=result.status, final_url=result.url, visible=visible, markup=markup)


def _not_fetched(reason: str) -> _Page:
    return _Page(outcome=Outcome.UNREACHABLE, detail=f"not fetched: {reason}")


def _fetch(fetcher: Fetcher, url: str, cancel: CancelToken | None) -> _Page:
    try:
        result = fetcher.get(url, headers={"accept": ACCEPT}, trusted=False)
    except AuditCancelledError:
        return _not_fetched(cancel.reason if cancel is not None and cancel.reason else "cancelled")
    except HulansiaoError as exc:
        return _Page(outcome=Outcome.UNREACHABLE, detail=_one_line(exc.message))
    if not result.ok:
        return _Page(
            status=result.status,
            final_url=result.url,
            outcome=Outcome.UNREACHABLE,
            detail=_http_status(result.status),
        )
    return _read(result)


def _one_line(message: str) -> str:
    line = " ".join(message.split())
    return line if len(line) <= _MAX_DETAIL else line[: _MAX_DETAIL - 1] + "…"


def _http_status(status: int) -> str:
    try:
        phrase = HTTPStatus(status).phrase
    except ValueError:
        return f"HTTP {status}"
    return f"HTTP {status} {phrase}"


@dataclass(frozen=True)
class FactCheck:
    """The outcome for one quoted fact."""

    ref: FactRef
    outcome: Outcome
    detail: str
    http_status: int | None = None
    #: The URL the page was finally read from, after redirects.
    final_url: str | None = None

    @property
    def path(self) -> str:
        """`jules.status_timeline[2]`, as reports cite the fact."""
        return f"{self.ref.entry.id}.{self.ref.field}"

    def as_dict(self) -> dict[str, object]:
        fact = self.ref.fact
        return {
            "id": self.ref.entry.id,
            "field": self.ref.field,
            "outcome": self.outcome.value,
            "detail": self.detail,
            "source_url": fact.source_url,
            "quote": fact.quote,
            "published": None if fact.published is None else fact.published.isoformat(),
            "as_of": fact.as_of.isoformat(),
            "http_status": self.http_status,
            "final_url": self.final_url,
        }


def _check(ref: FactRef, page: _Page) -> FactCheck:
    fact = ref.fact

    def result(outcome: Outcome, detail: str) -> FactCheck:
        return FactCheck(ref, outcome, detail, http_status=page.status, final_url=page.final_url)

    if page.outcome is not None:
        return result(page.outcome, page.detail)
    quote = normalise(fact.quote)
    if quote and quote in page.visible:
        return result(Outcome.CONFIRMED, "quote found in the page text")
    moved = (
        f"; the URL now leads to {page.final_url}"
        if page.final_url is not None and page.final_url != fact.source_url
        else ""
    )
    if quote and quote in page.markup:
        return result(
            Outcome.QUOTE_NOT_FOUND,
            "the quote is only in the page's scripts or markup, not in its visible text; the "
            f"page may render its text with JavaScript{moved}",
        )
    return result(
        Outcome.QUOTE_NOT_FOUND,
        "the quote is not in the page text; the page may render its text with JavaScript, or "
        f"it may have changed since the quote was checked on {fact.as_of.isoformat()}{moved}",
    )


@dataclass(frozen=True)
class RegistryVerification:
    """Every checked fact, with the registry date and when the check ran."""

    registry_as_of: dt.date
    checked_at: dt.datetime
    #: Distinct source pages requested.
    pages: int
    checks: tuple[FactCheck, ...]

    @property
    def ok(self) -> bool:
        return all(check.outcome is Outcome.CONFIRMED for check in self.checks)

    def totals(self) -> Mapping[Outcome, int]:
        counts = Counter(check.outcome for check in self.checks)
        return {outcome: counts[outcome] for outcome in Outcome}

    def as_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "registry_as_of": self.registry_as_of.isoformat(),
            "checked_at": self.checked_at.isoformat(),
            "facts": len(self.checks),
            "pages": self.pages,
            "totals": {outcome.value: count for outcome, count in self.totals().items()},
            "checks": [check.as_dict() for check in self.checks],
        }


def verify_registry(
    registry: Registry,
    entries: Sequence[ToolEntry],
    fetcher: Fetcher,
    *,
    clock: Clock,
    cancel: CancelToken | None = None,
    progress: ProgressSink | None = None,
) -> RegistryVerification:
    """Check every quoted fact of `entries` against its source page, each page fetched once.

    Once `cancel` is cancelled, pages not yet fetched are reported unreachable with its reason.
    """
    started = clock.now()
    sink = progress or NullProgress()
    facts = [ref for entry in entries for ref in sourced_facts(entry)]
    urls = list(dict.fromkeys(ref.fact.source_url for ref in facts))
    pages: dict[str, _Page] = {}
    for number, url in enumerate(urls, start=1):
        if cancel is not None and cancel.cancelled:
            pages[url] = _not_fetched(cancel.reason or "cancelled")
            continue
        sink.emit(
            ProgressEvent(STAGE, f"page {number} of {len(urls)}: {url}", (number - 1) / len(urls))
        )
        pages[url] = _fetch(fetcher, url, cancel)
    return RegistryVerification(
        registry_as_of=registry.as_of,
        checked_at=started,
        pages=len(urls),
        checks=tuple(_check(ref, pages[ref.fact.source_url]) for ref in facts),
    )
