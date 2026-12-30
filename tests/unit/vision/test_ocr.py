"""Exercise strict sidecars and the lazy OCR boundary without requiring model weights."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
from collections.abc import Iterator, Sequence
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFont

from hulansiao.core.errors import InputError, OptionalDependencyError
from hulansiao.core.ports import OcrToken
from hulansiao.vision.ocr import RapidOcrEngine, SidecarOcr


def _png(image: Image.Image) -> bytes:
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


@pytest.fixture
def png() -> bytes:
    """Use encoded pixels to verify matching by exact file content."""
    return _png(Image.new("RGB", (120, 80), "white"))


def _sidecar(png: bytes) -> dict[str, object]:
    return {
        "format": "hulansiao.ocr/1",
        "image": "demo.png",
        "image_sha256": hashlib.sha256(png).hexdigest(),
        "width": 120,
        "height": 80,
        "engine": "demo",
        "tokens": [
            {"text": "Demo", "bbox": [12, 14, 30, 10], "score": 0.85},
            {"text": "2026", "bbox": [0, 0, 34, 12], "score": 1.0},
        ],
    }


def test_sidecars_match_bytes_and_keep_file_order(tmp_path: Path, png: bytes) -> None:
    """Check both entry points and exclude unrelated and nested files."""
    path = tmp_path / "demo.ocr.json"
    path.write_text(json.dumps(_sidecar(png)), encoding="utf-8")
    (tmp_path / "other.json").write_text("invalid", encoding="utf-8")
    nested = tmp_path / "nested.ocr.json"
    nested.mkdir()
    (nested / path.name).write_text("invalid", encoding="utf-8")
    expected = [OcrToken("Demo", (12, 14, 30, 10), 0.85), OcrToken("2026", (0, 0, 34, 12), 1.0)]
    assert SidecarOcr([path, path]).read(png) == expected
    engine = SidecarOcr.from_directory(tmp_path)
    assert engine.read(png) == expected
    other = _png(Image.new("RGB", (120, 80), "blue"))
    with pytest.raises(InputError, match=hashlib.sha256(other).hexdigest()[:12]) as caught:
        engine.read(other)
    assert "uv sync --extra ocr" in caught.value.hint


def test_animated_sidecar_ignores_valid_frame_tokens(tmp_path: Path, png: bytes) -> None:
    """Keep frame-specific OCR separate from whole-image tokens."""
    data = _sidecar(png)
    data["frames"] = [{"index": 0, "time_s": 0.0, "tokens": data.pop("tokens")}]
    path = tmp_path / "animation.ocr.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert SidecarOcr([path]).read(png) == []


@pytest.mark.parametrize(
    "change",
    [
        {"format": "hulansiao.ocr/2"},
        {"unexpected": True},
        {"width": "120"},
        {"height": 0},
        {"image_sha256": "A" * 64},
        {"tokens": [{"text": "Demo", "bbox": [-1, 2, 3, 4], "score": 1}]},
        {"tokens": [{"text": "Demo", "bbox": [0, 0, 0, 4], "score": 1}]},
        {"tokens": [{"text": " ", "bbox": [0, 0, 3, 4], "score": 1}]},
        {"tokens": [{"text": "Demo", "bbox": [0, 0, 3, 4], "score": 1.1}]},
        {"frames": [{"index": 0, "time_s": 0.0, "tokens": [{"text": "Demo"}]}]},
    ],
)
def test_invalid_sidecar(tmp_path: Path, png: bytes, change: dict[str, object]) -> None:
    """Reject malformed evidence even when it belongs to an ignored frame."""
    path = tmp_path / "bad.ocr.json"
    path.write_text(json.dumps(_sidecar(png) | change), encoding="utf-8")
    with pytest.raises(InputError, match=path.name) as caught:
        SidecarOcr([path])
    assert "regenerate" in caught.value.hint.lower()


def test_unreadable_sidecar_or_directory(tmp_path: Path) -> None:
    """Identify the failing input for missing files, bad JSON and missing directories."""
    path = tmp_path / "missing.ocr.json"
    with pytest.raises(InputError, match=path.name):
        SidecarOcr([path])
    path.write_bytes(b"{")
    with pytest.raises(InputError, match=path.name):
        SidecarOcr([path])
    with pytest.raises(InputError, match="missing"):
        SidecarOcr.from_directory(tmp_path / "missing")


def test_conflicting_sidecars(tmp_path: Path, png: bytes) -> None:
    """Prevent a later file from silently replacing evidence for the same image."""
    data = _sidecar(png)
    (tmp_path / "a.ocr.json").write_text(json.dumps(data), encoding="utf-8")
    data["tokens"] = []
    (tmp_path / "b.ocr.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(InputError, match="conflicting"):
        SidecarOcr.from_directory(tmp_path)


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
