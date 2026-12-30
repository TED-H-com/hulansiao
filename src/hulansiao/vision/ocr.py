"""Read reproducible OCR sidecars or recognise text locally with optional RapidOCR."""

from __future__ import annotations

import hashlib
import importlib
import math
import os
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    ValidationError,
)

from hulansiao.core.errors import InputError, OptionalDependencyError
from hulansiao.core.ports import OcrToken


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", allow_inf_nan=False)


class _Token(_Record):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    bbox: tuple[NonNegativeInt, NonNegativeInt, PositiveInt, PositiveInt]
    score: float = Field(ge=0, le=1)


class _Frame(_Record):
    index: NonNegativeInt
    time_s: float = Field(ge=0)
    tokens: tuple[_Token, ...] = ()


class _Sidecar(_Record):
    """The hulansiao.ocr/1 format; the social_guru engine reads the same files in bundles."""

    format: Literal["hulansiao.ocr/1"]
    image: str = Field(min_length=1)
    image_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    width: PositiveInt
    height: PositiveInt
    engine: str = ""
    tokens: tuple[_Token, ...] = ()
    frames: tuple[_Frame, ...] = ()


class SidecarOcr:
    """Index validated sidecars by content so renaming an image preserves its OCR."""

    name = "sidecar"

    def __init__(self, sidecars: Iterable[Path]) -> None:
        """Validate the entire collection up front to reject ambiguous OCR evidence."""
        self._tokens: dict[str, tuple[OcrToken, ...]] = {}
        for path in sidecars:
            try:
                sidecar = _Sidecar.model_validate_json(path.read_bytes())
            except (OSError, ValidationError) as exc:
                raise InputError(
                    f"cannot read OCR sidecar {path}",
                    hint="Regenerate it in hulansiao.ocr/1 format.",
                ) from exc
            digest = sidecar.image_sha256
            tokens = tuple(OcrToken(t.text, t.bbox, t.score) for t in sidecar.tokens)
            if digest in self._tokens and self._tokens[digest] != tokens:
                raise InputError(
                    f"conflicting OCR sidecars for sha256 {digest} in {path}",
                    hint="Keep one set of OCR tokens per image.",
                )
            self._tokens[digest] = tokens

    @classmethod
    def from_directory(cls, directory: Path) -> SidecarOcr:
        """Load only this directory's sidecars in a deterministic order."""
        if not directory.is_dir():
            raise InputError(
                f"OCR sidecar directory not found: {directory}",
                hint="Choose an existing directory containing *.ocr.json files.",
            )
        return cls(sorted(path for path in directory.glob("*.ocr.json") if path.is_file()))

    def read(self, image_png: bytes) -> list[OcrToken]:
        """Match exact file bytes so OCR cannot silently apply to a different image."""
        digest = hashlib.sha256(image_png).hexdigest()
        if digest not in self._tokens:
            raise InputError(
                f"no OCR sidecar matches this image (sha256 {digest[:12]})",
                hint="Add a hulansiao.ocr/1 sidecar for it, or install the ocr extra: "
                "uv sync --extra ocr",
            )
        return list(self._tokens[digest])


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
