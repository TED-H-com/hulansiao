"""Native PDFium page rendering, cancellation and OCR output budgets."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from io import BytesIO

import pytest
from PIL import Image, ImageDraw, ImageFont

from hulansiao.core.errors import AuditCancelledError
from hulansiao.core.ports import CancelToken, OcrToken
from hulansiao.vision.ocr import RapidOcrEngine
from hulansiao.vision.pdf_ocr import MAX_EXCERPT_CHARS, MAX_OCR_PAGES, MAX_PIXELS, PdfiumOcr
from hulansiao_testkit.pdfs import image_only_pdf


def scan() -> bytes:
    image = Image.new("RGB", (850, 170), "white")
    ImageDraw.Draw(image).text(
        (40, 42), "Demo 2026", font=ImageFont.load_default(size=62), fill="black"
    )
    buffer = BytesIO()
    image.save(buffer, format="PDF", resolution=144)
    return buffer.getvalue()


@dataclass
class Reader:
    name: str = "test"
    calls: int = 0
    cancel: CancelToken | None = None
    pixels: int = 0

    def read(self, image_png: bytes) -> list[OcrToken]:
        with Image.open(BytesIO(image_png)) as image:
            self.pixels = max(self.pixels, image.width * image.height)
        self.calls += 1
        if self.cancel:
            self.cancel.cancel("user left")
        return [
            OcrToken("uncertain", (0, 0, 4, 4), 0.2),
            OcrToken("Demo 2026\x1b[0m", (0, 0, 40, 40), 0.94),
            OcrToken("detail" * 500, (0, 0, 40, 40), 0.89),
        ]


def test_only_requested_pages_are_rendered_with_pixel_text_and_page_caps() -> None:
    reader = Reader()
    selected = tuple(range(2, 20))
    results = PdfiumOcr(reader).read_pages(
        image_only_pdf(20),
        selected,
        CancelToken(),
        page_count=20,
        max_pixels=20_000,
        max_chars=MAX_EXCERPT_CHARS + 30,
    )
    assert 0 < reader.pixels <= 20_000
    assert reader.calls == 2
    assert tuple(r.page for r in results) == selected[:MAX_OCR_PAGES]
    assert len(results[0].text) == MAX_EXCERPT_CHARS
    assert len(results[1].text) <= 30
    assert results[0].text.startswith("Demo 2026")
    assert "\x1b" not in results[0].text
    assert "uncertain" not in results[0].text
    assert results[0].minimum_confidence == 0.89
    assert results[0].note == "partial excerpt"
    assert results[-1].note == "OCR budget exhausted"


def test_ocr_cancellation_stops_the_next_page_and_releases_the_renderer() -> None:
    cancel = CancelToken()
    reader = Reader(cancel=cancel)
    engine = PdfiumOcr(reader)
    with pytest.raises(AuditCancelledError, match="user left"):
        engine.read_pages(
            image_only_pdf(2), (1, 2), cancel, page_count=2, max_pixels=25_000, max_chars=120
        )
    assert reader.calls == 1
    reader.cancel = None
    (reading,) = engine.read_pages(
        image_only_pdf(), (2,), CancelToken(), page_count=2, max_pixels=25_000, max_chars=120
    )
    assert reading.page == 2
    assert reading.text.startswith("Demo")


def test_renderer_rejects_conflicting_page_numbers_and_stops_after_budget() -> None:
    reader = Reader()
    source = image_only_pdf(2)
    (refused,) = PdfiumOcr(reader).read_pages(
        source, (1,), CancelToken(), page_count=3, max_pixels=MAX_PIXELS, max_chars=300
    )
    assert "ambiguous" in refused.note
    times = iter([0.0, 31.0])
    (expired,) = PdfiumOcr(reader, timer=lambda: next(times)).read_pages(
        source, (1,), CancelToken(), page_count=2, max_pixels=MAX_PIXELS, max_chars=300
    )
    assert "budget exhausted" in expired.note
    assert reader.calls == 0


def test_concurrent_audits_do_not_mix_page_numbers() -> None:
    reader = Reader()
    engine = PdfiumOcr(reader)
    data = image_only_pdf(4)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(
                engine.read_pages,
                data,
                (n,),
                CancelToken(),
                page_count=4,
                max_pixels=12_000,
                max_chars=100,
            )
            for n in range(1, 5)
        ]
        assert [future.result()[0].page for future in futures] == [1, 2, 3, 4]
    assert reader.calls == 4


@pytest.mark.ocr
def test_real_ocr_over_an_actual_image_only_pdf() -> None:
    pytest.importorskip("rapidocr")
    (reading,) = PdfiumOcr(RapidOcrEngine()).read_pages(
        scan(), (1,), CancelToken(), page_count=1, max_pixels=MAX_PIXELS, max_chars=1_000
    )
    assert "demo" in reading.text.lower()
    assert "2026" in reading.text
