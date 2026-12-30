"""The lazy RapidOCR boundary, exercised without model weights."""

from __future__ import annotations

import io
import os
import sys
from collections.abc import Iterator, Sequence
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec
from types import ModuleType, SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFont

from hulansiao.core.errors import InputError, OptionalDependencyError
from hulansiao.core.ports import OcrToken
from hulansiao.vision.ocr import RapidOcrEngine


def _png(image: Image.Image) -> bytes:
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


@pytest.fixture
def png() -> bytes:
    """Use encoded pixels to verify matching by exact file content."""
    return _png(Image.new("RGB", (120, 80), "white"))


class _RapidImport(MetaPathFinder, Loader):
    def __init__(self) -> None:
        self.missing = False
        self.telemetry: list[str | None] = []
        self.constructions: list[dict[str, object]] = []
        self.result: object = SimpleNamespace(
            boxes=[
                [[-2.2, 5.1], [9.1, 1.8], [11.3, 7.6], [0.0, 10.2]],
                [[1, 2], [3, 2], [3, 4], [1, 4]],
                [[3, -1], [3, -1], [3, 0], [3, 0]],
            ],
            txts=(" Demo ", "  ", "2026"),
            scores=(0.987654, 0.7, 0.5),
        )

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        """Intercept only RapidOCR so the test controls its availability."""
        if fullname != "rapidocr":
            return None
        if self.missing:
            raise ModuleNotFoundError(fullname)
        return ModuleSpec(fullname, self)

    def exec_module(self, module: ModuleType) -> None:
        """Observe the actual import order before exposing a lightweight recogniser."""
        self.telemetry.append(os.environ.get("ORT_DISABLE_TELEMETRY"))
        loader = self

        class _RapidOCR:
            def __init__(self, *, params: dict[str, object]) -> None:
                loader.constructions.append(params)

            def __call__(self, image: bytes) -> object:
                assert isinstance(image, bytes)
                if isinstance(loader.result, Exception):
                    raise loader.result
                return loader.result

        module.__dict__["RapidOCR"] = _RapidOCR


@pytest.fixture
def rapid_import(monkeypatch: pytest.MonkeyPatch) -> Iterator[_RapidImport]:
    """Restore the module and environment even when RapidOCR was initially absent."""
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "0")
    monkeypatch.delenv("ORT_DISABLE_TELEMETRY", raising=False)
    monkeypatch.delitem(sys.modules, "rapidocr", raising=False)
    loader = _RapidImport()
    sys.meta_path.insert(0, loader)
    try:
        yield loader
    finally:
        sys.meta_path.remove(loader)
        sys.modules.pop("rapidocr", None)


def test_lazy_rapidocr(rapid_import: _RapidImport, png: bytes) -> None:
    """Check telemetry before import, enclosing boxes and reuse across images."""
    engine = RapidOcrEngine()
    assert rapid_import.telemetry == []
    expected = [OcrToken("Demo", (0, 1, 12, 10), 0.9877), OcrToken("2026", (3, 0, 1, 1), 0.5)]
    assert engine.read(png) == expected
    assert engine.read(png) == expected
    assert rapid_import.telemetry == ["1"]
    assert rapid_import.constructions == [{"Global.use_cls": False, "Global.log_level": "error"}]


def test_explicit_telemetry(
    rapid_import: _RapidImport, monkeypatch: pytest.MonkeyPatch, png: bytes
) -> None:
    """Respect an existing runtime preference at import and afterwards."""
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "0")
    RapidOcrEngine().read(png)
    assert rapid_import.telemetry == ["0"]
    assert os.environ["ORT_DISABLE_TELEMETRY"] == "0"


def test_missing_extra(rapid_import: _RapidImport, png: bytes) -> None:
    """Give an install command when the optional runtime is unavailable."""
    rapid_import.missing = True
    with pytest.raises(OptionalDependencyError) as caught:
        RapidOcrEngine().read(png)
    assert "uv sync --extra ocr" in caught.value.hint


def test_empty_or_failed_recognition(rapid_import: _RapidImport, png: bytes) -> None:
    """Distinguish an empty recognition result from a backend failure."""
    engine = RapidOcrEngine()
    rapid_import.result = None
    assert engine.read(png) == []
    rapid_import.result = SimpleNamespace(boxes=None, txts=None, scores=None)
    assert engine.read(png) == []
    rapid_import.result = RuntimeError("invalid pixels")
    with pytest.raises(InputError, match="OCR failed on this image: invalid pixels") as caught:
        engine.read(png)
    assert caught.value.__cause__ is rapid_import.result


@pytest.mark.ocr
def test_real_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify the installed recogniser can locate a high-contrast line of text."""
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", os.environ.get("ORT_DISABLE_TELEMETRY", "1"))
    pytest.importorskip("rapidocr")
    image = Image.new("RGB", (420, 120), "white")
    ImageDraw.Draw(image).text(
        (24, 24), "Demo 2026", font=ImageFont.load_default(size=48), fill="black"
    )
    tokens = RapidOcrEngine().read(_png(image))
    assert any(
        "demo" in token.text.lower()
        and 0 <= x < x + w <= image.width
        and 0 <= y < y + h <= image.height
        for token in tokens
        for x, y, w, h in [token.bbox]
    )
