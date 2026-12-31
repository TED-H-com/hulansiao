"""Paper test kit: small, valid text PDFs written deterministically, and a scholarly upstream.

The PDF objects are written by hand (uncompressed content streams, the standard Helvetica
fonts with WinAnsiEncoding, a correct cross-reference table), so the bytes depend only on the
input text: no timestamps, no random file ids and no extra dependency. Each page is a list of
blocks; a block is a paragraph (wrapped to the page width) or a heading (bold, own line).

`citation_fixture_paper()` builds tests/fixtures/paper_citations/paper.pdf. Regenerate the
committed file with `uv run python tests/hulansiao_testkit/pdfs.py`.

`MockUpstreamFetcher` is a core.ports.Fetcher that serves the scholarly part of the Local Mock
Upstream in process (Starlette's TestClient, no sockets), so paper tests run without network.
"""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pypdf import PdfReader, PdfWriter
from starlette.applications import Starlette
from starlette.testclient import TestClient
from starlette.types import ASGIApp

from hulansiao.core.options import USER_AGENT, service_key
from hulansiao.core.ports import Clock, FetchResult
from hulansiao.mock_upstream.scholarly import routes

if TYPE_CHECKING:
    from hulansiao.engines.paper_forensics.pdftext import PaperText

#: The audit time of the paper tests: dated facts are judged against 2026-12-30.
AUDIT_TIME: Final = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)

#: The paper tests' make_paper fixture: (body blocks, reference entries) -> a parsed paper.
type PaperFactory = Callable[..., PaperText]

PAGE_WIDTH: Final = 612
PAGE_HEIGHT: Final = 792
MARGIN: Final = 72
FONT_SIZE: Final = 10
HEADING_SIZE: Final = 12
LEADING: Final = 13
WRAP: Final = 92
MAX_LINES: Final = (PAGE_HEIGHT - 2 * MARGIN) // LEADING


@dataclass(frozen=True)
class Heading:
    """A section heading, set in Helvetica-Bold on its own line."""

    text: str


Block = str | Heading


def _escape(text: str) -> bytes:
    """A PDF literal string in WinAnsi (cp1252) bytes with (, ) and \\ escaped."""
    try:
        raw = text.encode("cp1252")
    except UnicodeEncodeError as exc:
        raise ValueError(f"the test PDF writer only supports cp1252 text: {text!r}") from exc
    raw = raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
    return b"(" + raw + b")"


def _page_lines(blocks: Sequence[Block], wrap: int) -> list[tuple[str, bool]]:
    """(text, is_heading) lines; an empty text is a blank line between blocks."""
    lines: list[tuple[str, bool]] = []
    for block in blocks:
        if lines:
            lines.append(("", False))
        if isinstance(block, Heading):
            lines.append((block.text, True))
        else:
            lines.extend((line, False) for line in textwrap.wrap(block, wrap) or [""])
    if len(lines) > MAX_LINES:
        raise ValueError(f"page holds {len(lines)} lines; the limit is {MAX_LINES}")
    return lines


def _content_stream(lines: Sequence[tuple[str, bool]]) -> bytes:
    out = [b"BT", f"/F1 {FONT_SIZE} Tf".encode(), f"{LEADING} TL".encode()]
    out.append(f"{MARGIN} {PAGE_HEIGHT - MARGIN} Td".encode())
    for text, heading in lines:
        if text:
            if heading:
                out.append(f"/F2 {HEADING_SIZE} Tf".encode())
            out.append(_escape(text) + b" Tj")
            if heading:
                out.append(f"/F1 {FONT_SIZE} Tf".encode())
        out.append(b"T*")
    out.append(b"ET")
    return b"\n".join(out) + b"\n"


def _image_stream() -> bytes:
    """An 8x8 grey-scale checkerboard drawn over most of the page, like a scanned page."""
    width, height = PAGE_WIDTH - 2 * MARGIN, PAGE_HEIGHT - 2 * MARGIN
    return f"q {width} 0 0 {height} {MARGIN} {MARGIN} cm\n".encode() + b"/Im1 Do\nQ\n"


def _assemble(objects: Sequence[bytes]) -> bytes:
    """Number objects from 1, write the xref table and trailer (object 1 is the catalog)."""
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 2 0 R >>\n".encode()
    out += f"startxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _stream(data: bytes, extra: str = "") -> bytes:
    head = f"<< /Length {len(data)}{extra} >>\nstream\n".encode()
    return head + data + b"\nendstream"


def _build(
    page_streams: Sequence[bytes], *, title: str | None, author: str | None, image: bool
) -> bytes:
    # 1 catalog, 2 info, 3 pages, 4 font, 5 bold font, [6 image], then page + content pairs.
    first_page = 7 if image else 6
    kids = " ".join(f"{first_page + 2 * i} 0 R" for i in range(len(page_streams)))
    info = b"<< /Producer (hulansiao testkit)"
    if title is not None:
        info += b" /Title " + _escape(title)
    if author is not None:
        info += b" /Author " + _escape(author)
    info += b" >>"
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 3 0 R >>",
        info,
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_streams)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
    ]
    resources = "/Font << /F1 4 0 R /F2 5 0 R >>"
    if image:
        pixels = bytes((0 if (x + y) % 2 else 255) for y in range(8) for x in range(8))
        objects.append(
            _stream(
                pixels,
                " /Type /XObject /Subtype /Image /Width 8 /Height 8"
                " /ColorSpace /DeviceGray /BitsPerComponent 8",
            )
        )
        resources += " /XObject << /Im1 6 0 R >>"
    for index, content in enumerate(page_streams):
        content_ref = first_page + 2 * index + 1
        objects.append(
            f"<< /Type /Page /Parent 3 0 R /MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
            f"/Resources << {resources} >> /Contents {content_ref} 0 R >>".encode()
        )
        objects.append(_stream(content))
    return _assemble(objects)


def text_pdf(
    pages: Sequence[Sequence[Block]],
    *,
    title: str | None = None,
    author: str | None = None,
    wrap: int = WRAP,
) -> bytes:
    """A text PDF: one page per entry, paragraphs wrapped at `wrap` characters."""
    if not pages:
        raise ValueError("a PDF needs at least one page")
    streams = [_content_stream(_page_lines(blocks, wrap)) for blocks in pages]
    return _build(streams, title=title, author=author, image=False)


def image_only_pdf(pages: int = 2, *, title: str | None = None) -> bytes:
    """Pages that carry only an image and no text layer, like an unprocessed scan."""
    return _build([_image_stream()] * pages, title=title, author=None, image=True)


def encrypted_pdf(pages: Sequence[Sequence[Block]], *, password: str) -> bytes:
    """`text_pdf(pages)` encrypted with a user password (AES-128) through pypdf."""
    writer = PdfWriter(clone_from=PdfReader(BytesIO(text_pdf(pages))))
    writer.encrypt(user_password=password, owner_password=None, algorithm="AES-128")
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def form_pdf(text: str, draws: int) -> bytes:
    """One page that draws the same form XObject `draws` times; the form shows `text`.

    pypdf extracts a form's text anew on every draw, so a page that repeats a form many
    times costs one extraction per draw.
    """
    form = b"BT /F1 10 Tf 72 700 Td " + _escape(text) + b" Tj ET\n"
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 3 0 R >>",
        b"<< /Producer (hulansiao testkit) >>",
        b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 3 0 R /MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
        "/Resources << /Font << /F1 5 0 R >> /XObject << /X1 6 0 R >> >> "
        "/Contents 7 0 R >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        _stream(
            form,
            f" /Type /XObject /Subtype /Form /BBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}]"
            " /Resources << /Font << /F1 5 0 R >> >>",
        ),
        _stream(b"/X1 Do\n" * draws),
    ]
    return _assemble(objects)


# --------------------------------------------------------------------------- fixture 4

FIXTURE_TITLE: Final = "SparseGate: Gated Recurrence for Low-Resource Machine Translation"
FIXTURE_AUTHORS: Final = "Ilse Marrowfield and Tobias Quennell"
HALLUCINATED_DOI: Final = "10.99999/jnsm.2019.0312"
LAUNDERING_SENTENCE: Final = (
    "Transformer models rely on recurrence and convolutions to capture long-range dependencies [2]."
)


def citation_fixture_paper() -> bytes:
    """Fixture 4: a fictional two-page paper with one invented and one misquoted reference.

    Reference [1] carries a DOI that is registered nowhere and a title no index knows.
    Reference [2] is arXiv:1706.03762 ("Attention Is All You Need"), cited for the opposite of
    its abstract, which says the Transformer dispenses with recurrence and convolutions.
    Reference [3] is a fictional work the Local Mock Upstream knows; it is cited correctly.
    """
    page_one: list[Block] = [
        Heading(FIXTURE_TITLE),
        f"{FIXTURE_AUTHORS}. Northfold Institute for Language Systems (fictional).",
        Heading("Abstract"),
        (
            "We introduce SparseGate, a gated recurrent translation model for low-resource "
            "language pairs. SparseGate achieves state-of-the-art accuracy on four low-resource "
            "benchmarks and significantly outperforms attention-only models."
        ),
        Heading("1 Introduction"),
        LAUNDERING_SENTENCE
        + (
            " Recurrent attention has been shown to be necessary for long-range sequence "
            "transduction [1]. Gated recurrent units remain competitive with attention-based "
            "models on small translation corpora [3]. We therefore build SparseGate on gated "
            "recurrence."
        ),
    ]
    page_two: list[Block] = [
        Heading("2 Results"),
        (
            "SparseGate reaches 31.2 BLEU on our held-out test set, the best result reported to "
            "date for this language pair. All numbers come from a single training run. The "
            "improvement is significant (p < 0.05)."
        ),
        Heading("References"),
        (
            "[1] M. Lindqvist and R. Okafor, “Recurrent attention is necessary for long-range "
            "sequence transduction,” Journal of Neural Sequence Modeling, vol. 12, no. 3, "
            f"pp. 211-229, 2019, doi:{HALLUCINATED_DOI}."
        ),
        (
            "[2] A. Vaswani, N. Shazeer, N. Parmar, J. Uszkoreit, L. Jones, A. N. Gomez, "
            "L. Kaiser, and I. Polosukhin, “Attention is all you need,” in Advances in "
            "Neural Information Processing Systems 30, 2017, arXiv:1706.03762."
        ),
        (
            "[3] I. Marrowfield and T. Quennell, “Gated recurrent units remain competitive on "
            "small translation corpora,” in Proceedings of the Fictional Workshop on "
            "Low-Resource Translation, 2021, pp. 14-22, doi:10.99999/flrt.2021.0014."
        ),
    ]
    return text_pdf([page_one, page_two], title=FIXTURE_TITLE, author=FIXTURE_AUTHORS)


MOCK_BASE: Final = "http://mock.test"
SCHOLARLY_SERVICES: Final = ("crossref", "openalex", "semantic_scholar", "arxiv")


def scholarly_options(
    base: str = MOCK_BASE, services: Sequence[str] = SCHOLARLY_SERVICES
) -> dict[str, str]:
    """Engine options that point the scholarly services at the mock upstream under `base`."""
    options = {service_key(name): f"{base}/{name}" for name in services}
    options[USER_AGENT] = "hulansiao-tests"
    return options


@dataclass(frozen=True)
class Call:
    """One request an engine made through the fetcher."""

    url: str
    params: dict[str, str]
    headers: dict[str, str]
    trusted: bool


@dataclass
class MockUpstreamFetcher:
    """core.ports.Fetcher over the Local Mock Upstream's scholarly routes, in process.

    `files` serves fixed bodies (for example a PDF) at exact URLs; `overrides` answers every
    URL that starts with a prefix with a fixed HTTP status, to simulate outages and rate limits.
    """

    clock: Clock
    files: Mapping[str, bytes] = field(default_factory=dict)
    overrides: Mapping[str, int] = field(default_factory=dict)
    app: ASGIApp | None = None
    calls: list[Call] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._client = TestClient(self.app or Starlette(routes=routes()), base_url=MOCK_BASE)

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        self.calls.append(Call(url, dict(params or {}), dict(headers or {}), trusted))
        canned = self._canned(url)
        if canned is not None:
            return canned
        response = self._client.get(url, params=dict(params or {}), headers=dict(headers or {}))
        return self._result(
            str(response.url), response.status_code, response.headers, response.content
        )

    def post(
        self,
        url: str,
        *,
        json_body: object,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        self.calls.append(Call(url, {}, dict(headers or {}), trusted))
        canned = self._canned(url)
        if canned is not None:
            return canned
        response = self._client.post(url, json=json_body, headers=dict(headers or {}))
        return self._result(
            str(response.url), response.status_code, response.headers, response.content
        )

    def _canned(self, url: str) -> FetchResult | None:
        if url in self.files:
            headers = {"content-type": "application/pdf"}
            return FetchResult(url, 200, headers, self.files[url], self.clock.now())
        for prefix, status in self.overrides.items():
            if url.startswith(prefix):
                return FetchResult(url, status, {}, b"", self.clock.now())
        return None

    def _result(
        self, url: str, status: int, headers: Mapping[str, str], body: bytes
    ) -> FetchResult:
        return FetchResult(url, status, dict(headers), body, self.clock.now())


FIXTURE_PATH: Final = (
    Path(__file__).resolve().parent.parent / "fixtures" / "paper_citations" / "paper.pdf"
)

if __name__ == "__main__":
    FIXTURE_PATH.write_bytes(citation_fixture_paper())
    print(f"wrote {FIXTURE_PATH}")


def pitch_deck_pdf() -> bytes:
    """A fictional investor presentation with a gap in the printed page numbers."""
    return text_pdf(
        [
            ["Coppercloud Bakery investor presentation", "Series A funding round", "Page 1"],
            ["Revenue and gross margin", "2025 revenue $4 million", "Page 2"],
            ["Expansion plans", "2026 revenue target $9 million", "Page 3"],
            ["Use of funds", "Valuation and cash flow assumptions", "Page 6"],
        ],
        title="Coppercloud Bakery pitch deck",
    )
