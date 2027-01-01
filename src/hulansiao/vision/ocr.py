"""Recognise text in images locally with RapidOCR, from the optional ocr extra.

OCR sidecars (hulansiao.ocr/1) need no adapter: the social_guru engine reads them next to the
images they describe.
"""

from __future__ import annotations

import importlib
import math
import os
import threading
from typing import Any

from hulansiao.core.errors import InputError, OptionalDependencyError
from hulansiao.core.ports import OcrToken


class RapidOcrEngine:
    """Share a lazily loaded local recogniser so other audits need no OCR runtime."""

    name = "rapidocr"

    def __init__(self) -> None:
        """Defer importing the runtime until the first recognition request."""
        self._engine: Any = None
        self._lock = threading.Lock()

    def _recogniser(self) -> Any:
        with self._lock:
            if self._engine is None:
                # RapidOCR imports ONNX Runtime, which reads this setting at import time.
                os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
                try:
                    module = importlib.import_module("rapidocr")
                    rapid_ocr = module.RapidOCR
                    self._engine = rapid_ocr(
                        params={"Global.use_cls": False, "Global.log_level": "error"}
                    )
                except ImportError as exc:
                    raise OptionalDependencyError(
                        "OCR needs the optional 'ocr' extra (rapidocr and onnxruntime)",
                        hint="Install it with: uv sync --extra ocr   "
                        "(or: pip install 'hulansiao[ocr]')",
                    ) from exc
            return self._engine

    def read(self, image_png: bytes) -> list[OcrToken]:
        """Convert detected quadrilaterals into integer boxes enclosing each text line."""
        engine = self._recogniser()
        try:
            # RapidOCR reuses mutable preprocessing and inference state.
            with self._lock:
                result = engine(image_png)
        except Exception as exc:
            # RapidOCR and its native backends have no common recognition error type.
            raise InputError(
                f"OCR failed on this image: {exc}", hint="Check the image or supply an OCR sidecar."
            ) from exc
        if result is None or result.boxes is None or result.txts is None or result.scores is None:
            return []
        tokens = []
        for box, line, score in zip(result.boxes, result.txts, result.scores, strict=True):
            text = line.strip()
            if not text:
                continue
            xs, ys = zip(*box, strict=True)
            x = max(0, math.floor(min(xs)))
            y = max(0, math.floor(min(ys)))
            width = max(1, math.ceil(max(xs)) - x)
            height = max(1, math.ceil(max(ys)) - y)
            tokens.append(OcrToken(text, (x, y, width, height), round(float(score), 4)))
        return tokens
