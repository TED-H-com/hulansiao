"""Bounded native PDF rendering and OCR for pages without selectable text.

Keep every PDFium handle inside the process-wide lock. No native bitmap or Pillow
view of a native buffer escapes. A scan can consume at most six page renders.
"""

from __future__ import annotations

import importlib
import math
import threading
import time
from collections.abc import Callable
from contextlib import closing
from io import BytesIO
from typing import Any, Final

from hulansiao.core.errors import AuditCancelledError
from hulansiao.core.ports import CancelToken, OcrEngine, OcrToken, PageReading

MAX_OCR_PAGES: Final = 6
MAX_EXCERPT_CHARS: Final = 1_200
MAX_PIXELS: Final = 2_400_000
MAX_SIDE: Final = 2_400
# A soft budget: finish a native operation already in progress, then stop.
BUDGET_SECONDS: Final = 30.0
_RENDER_LOCK = threading.Lock()


def _png(document: Any, number: int, limit: int) -> bytes:
    with closing(document[number - 1]) as page:
        width, height = page.get_size()
        if any(not math.isfinite(n) or not 1 <= n <= 100_000 for n in (width, height)):
            raise ValueError("invalid page dimensions")
        # Leave space for PDFium rounding each dimension up to a whole pixel.
        scale = min(2.0, MAX_SIDE / max(width, height), math.sqrt(limit / (width * height)))
        if math.ceil(width * scale) * math.ceil(height * scale) > limit:
            scale *= 0.99
        if scale <= 0 or math.ceil(width * scale) * math.ceil(height * scale) > limit:
            raise ValueError("page exceeds pixel limit")
        with (
            closing(page.render(scale=scale, may_draw_forms=False)) as bitmap,
            bitmap.to_pil() as image,
            BytesIO() as buffer,
        ):
            image.save(buffer, format="PNG")
            return buffer.getvalue()


def _excerpt(number: int, tokens: list[OcrToken], limit: int) -> PageReading:
    lines: list[str] = []
    minimum = 1.0
    skipped = False
    for token in tokens[:512]:
        if not 0.5 <= token.score <= 1:
            skipped = True
            continue
        clean = "".join(ch if ch.isprintable() else " " for ch in token.text[:limit])
        text = " ".join(clean.split())
        if not text:
            continue
        lines.append(text)
        minimum = min(minimum, token.score)
        limit -= len(text) + 1
        if limit <= 0:
            break
    if not lines:
        return PageReading(number, note="no legible text recognised")
    partial = skipped or limit <= 0 or len(tokens) > 512
    return PageReading(number, "\n".join(lines), minimum, "partial excerpt" if partial else "")


class PdfiumOcr:
    """Use the runtime's local OCR engine. A second PDF worker waits cancellably."""

    def __init__(self, ocr: OcrEngine, timer: Callable[[], float] = time.monotonic) -> None:
        self._ocr = ocr
        self._timer = timer

    def read_pages(
        self,
        data: bytes,
        pages: tuple[int, ...],
        cancel: CancelToken,
        *,
        page_count: int,
        max_pixels: int,
        max_chars: int,
    ) -> tuple[PageReading, ...]:
        result: list[PageReading] = []
        selected = pages[:MAX_OCR_PAGES]
        deadline = self._timer() + BUDGET_SECONDS
        pixels = min(max_pixels, MAX_PIXELS)
        if not selected:
            return ()
        cancel.raise_if_cancelled()
        while not _RENDER_LOCK.acquire(timeout=0.1):
            cancel.raise_if_cancelled()
            if self._timer() >= deadline:
                return tuple(PageReading(n, note="renderer busy") for n in selected)
        try:
            cancel.raise_if_cancelled()
            pdfium = importlib.import_module("pypdfium2")
            with pdfium.PdfDocument(data) as document:
                if len(document) != page_count:
                    return tuple(
                        PageReading(n, note="page numbering is ambiguous") for n in selected
                    )
                for number in selected:
                    cancel.raise_if_cancelled()
                    if self._timer() >= deadline or max_chars <= 0 or pixels <= 0:
                        result.append(PageReading(number, note="OCR budget exhausted"))
                        continue
                    if number < 1 or number > len(document):
                        result.append(PageReading(number, note="page unavailable"))
                        continue
                    try:
                        png = _png(document, number, pixels)
                        cancel.raise_if_cancelled()
                        if self._timer() >= deadline:
                            result.append(PageReading(number, note="OCR time budget exhausted"))
                            continue
                        tokens = self._ocr.read(png)
                        cancel.raise_if_cancelled()
                        reading = _excerpt(number, tokens, min(max_chars, MAX_EXCERPT_CHARS))
                    except AuditCancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - native renderers and OCR use unrelated errors
                        reading = PageReading(number, note="page rendering or recognition failed")
                    max_chars -= len(reading.text)
                    result.append(reading)
        except AuditCancelledError:
            raise
        except Exception:  # noqa: BLE001 - never echo arbitrary file or backend error details
            result.extend(
                PageReading(n, note="native PDF renderer unavailable")
                for n in selected[len(result) :]
            )
        finally:
            _RENDER_LOCK.release()
        cancel.raise_if_cancelled()
        return tuple(result)
