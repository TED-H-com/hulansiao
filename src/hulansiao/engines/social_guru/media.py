"""Bounded image decoding, previews, animated GIF frames and OCR sidecars for social posts.

Images are opened with a format allow-list (PNG, JPEG, GIF, WebP) and the pixel limit is
checked before any pixel data is decoded. Report previews are downscaled PNGs, while
MediaItem.width/height keep the original size because every ImageRegionAnchor bbox is in
original pixels (the HTML report stretches the preview over that coordinate space).

OCR sidecar (format hulansiao.ocr/1), committed next to an image so audits run without the
optional OCR extra:

    {"format": "hulansiao.ocr/1", "image": "office.png", "image_sha256": "<hex of the file>",
     "width": 1600, "height": 1000, "engine": "who produced the tokens",
     "tokens": [{"text": "示意 (Demo)", "bbox": [x, y, w, h], "score": 0.98}],
     "frames": [{"index": 0, "time_s": 0.0, "tokens": [...]}]}

"tokens" describe a still image, "frames" the frames of an animation (by frame index).
"""

from __future__ import annotations

import base64
import io
import json
import struct
import warnings
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, ValidationError

from hulansiao.core.errors import InputError, LimitExceededError
from hulansiao.core.limits import Limits
from hulansiao.core.models import MediaItem
from hulansiao.core.ports import CancelToken, OcrToken

# Text-only checks run in Pyodide without the native image codecs.
if TYPE_CHECKING:
    from PIL import Image

ALLOWED_FORMATS: Final = ("PNG", "JPEG", "GIF", "WEBP")
STILL_PREVIEW_EDGE: Final = 1280
FRAME_PREVIEW_EDGE: Final = 720
MAX_ANIMATION_FRAMES: Final = 10_000
DEFAULT_FRAME_MS: Final = 100
_SIGNATURE_SIZE: Final = (32, 32)
# What Pillow raises while decoding damaged pixel data: "image file is truncated" and
# "broken data stream" (OSError), bad chunks (SyntaxError), short reads (EOFError,
# struct.error) and out-of-range values (ValueError, IndexError).
DECODE_ERRORS: Final = (OSError, ValueError, EOFError, IndexError, SyntaxError, struct.error)


def open_image(data: bytes, name: str, limits: Limits) -> Image.Image:
    """Open an image and decode its (first) frame; refuse unknown formats, damaged pixel
    data and pixel counts above the limit, which is checked before anything is decoded."""
    from PIL import Image, UnidentifiedImageError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data), formats=ALLOWED_FORMATS)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise LimitExceededError(f"{name} has too many pixels to decode safely") from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise InputError(
            f"{name} is not a readable PNG, JPEG, GIF or WebP image",
            hint="Export the picture again as PNG or JPEG.",
        ) from exc
    pixels = image.width * image.height
    if pixels > limits.image_max_pixels:
        raise LimitExceededError(
            f"{name} has {image.width}x{image.height} pixels; the limit is "
            f"{limits.image_max_pixels}"
        )
    try:
        image.load()
    except DECODE_ERRORS as exc:
        raise _damaged(name) from exc
    return image


def _damaged(name: str) -> InputError:
    return InputError(
        f"{name} is damaged: its image data is cut short or cannot be decoded",
        hint="Export the picture again as PNG, JPEG or GIF.",
    )


def is_animated(image: Image.Image) -> bool:
    return bool(getattr(image, "is_animated", False))


def png_bytes(image: Image.Image) -> bytes:
    """Full-resolution PNG of the first frame (what OCR engines are given)."""
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


def media_item(media_id: str, image: Image.Image, *, caption: str, edge: int) -> MediaItem:
    """A downscaled PNG preview whose width/height stay in original pixels (anchor space)."""
    from PIL import Image

    preview = image.convert("RGB")
    preview.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    preview.save(buffer, format="PNG", optimize=True)
    return MediaItem(
        id=media_id,
        mime="image/png",
        width=image.width,
        height=image.height,
        data_b64=base64.b64encode(buffer.getvalue()).decode("ascii"),
        caption=caption,
    )


def signature(image: Image.Image) -> bytes:
    """A 32x32 grayscale thumbnail used to compare animation frames."""
    from PIL import Image

    return image.convert("L").resize(_SIGNATURE_SIZE, Image.Resampling.BILINEAR).tobytes()


@dataclass(frozen=True)
class DecodedFrame:
    index: int
    time_s: float
    image: Image.Image


def animation_frames(
    image: Image.Image,
    name: str,
    *,
    wanted: Sequence[int] | None,
    limits: Limits,
    cancel: CancelToken,
) -> Iterator[DecodedFrame]:
    """Frames of an animated image, decoded one at a time as the caller iterates.

    With `wanted` (frame indices named by an OCR sidecar) exactly those frames are used.
    Otherwise every frame whose pixels differ from the previously kept one is a new state.
    Either way the frames are thinned evenly to `limits.video_max_frames`, keeping the first
    and the last. The scan keeps frame numbers and one decoded frame, so memory stays flat
    however many frames the file has (a changed frame can cost a GIF as little as 23 bytes).
    """
    from PIL import Image

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            states = _frame_states(image, name, wanted, limits, cancel)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise LimitExceededError(f"a frame of {name} has too many pixels to decode safely") from exc
    except DECODE_ERRORS as exc:
        raise _damaged(name) from exc
    for index, time_s in evenly(states, limits.video_max_frames):
        cancel.raise_if_cancelled()
        try:
            image.seek(index)
            frame = image.convert("RGB")
        except DECODE_ERRORS as exc:
            raise _damaged(name) from exc
        yield DecodedFrame(index, time_s, frame)


def _frame_states(
    image: Image.Image,
    name: str,
    wanted: Sequence[int] | None,
    limits: Limits,
    cancel: CancelToken,
) -> list[tuple[int, float]]:
    """(index, time_s) of every wanted frame, or of every frame that starts a new state."""
    from PIL import ImageChops, ImageSequence

    wanted_set = set(wanted) if wanted is not None else None
    states: list[tuple[int, float]] = []
    last_kept: Image.Image | None = None
    elapsed_ms = 0
    for index, frame in enumerate(ImageSequence.Iterator(image)):
        if index >= MAX_ANIMATION_FRAMES:
            break
        cancel.raise_if_cancelled()
        # A frame drawn outside the logical screen enlarges the canvas open_image checked.
        if frame.width * frame.height > limits.image_max_pixels:
            raise LimitExceededError(
                f"frame {index} of {name} has {frame.width}x{frame.height} pixels; the limit is "
                f"{limits.image_max_pixels}"
            )
        duration = frame.info.get("duration")
        step = duration if isinstance(duration, int | float) and duration > 0 else DEFAULT_FRAME_MS
        if wanted_set is not None:
            keep = index in wanted_set
        else:
            rgb = frame.convert("RGB")
            keep = last_kept is None or ImageChops.difference(last_kept, rgb).getbbox() is not None
            if keep:
                last_kept = rgb
        if keep:
            states.append((index, round(elapsed_ms / 1000, 3)))
        elapsed_ms += int(step)
    return states


def evenly[T](items: Sequence[T], count: int) -> list[T]:
    """`count` items spread evenly over the sequence, always including the first and last."""
    if count >= len(items):
        return list(items)
    if count <= 1:
        return list(items[:1])
    last = len(items) - 1
    picks = sorted({round(i * last / (count - 1)) for i in range(count)})
    return [items[i] for i in picks]


# --------------------------------------------------------------------------- OCR sidecars


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SidecarToken(_Strict):
    text: str = Field(min_length=1)
    bbox: tuple[NonNegativeInt, NonNegativeInt, PositiveInt, PositiveInt]  # x, y, width, height
    score: float = Field(ge=0.0, le=1.0)

    def token(self) -> OcrToken:
        return OcrToken(text=self.text.strip(), bbox=self.bbox, score=self.score)


class SidecarFrame(_Strict):
    index: int = Field(ge=0)
    time_s: float = Field(ge=0.0)
    tokens: tuple[SidecarToken, ...] = ()


class Sidecar(_Strict):
    format: Literal["hulansiao.ocr/1"]
    image: str = Field(min_length=1)
    image_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    engine: str = ""
    tokens: tuple[SidecarToken, ...] = ()
    frames: tuple[SidecarFrame, ...] = ()

    def still_tokens(self) -> tuple[OcrToken, ...]:
        return tuple(t.token() for t in self.tokens if t.text.strip())

    def frame_tokens(self) -> dict[int, tuple[OcrToken, ...]]:
        return {f.index: tuple(t.token() for t in f.tokens if t.text.strip()) for f in self.frames}


def read_json(data: bytes, label: str) -> object:
    """Decode a UTF-8 JSON file; any problem is an InputError naming it by `label`."""
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"{label} is not UTF-8 JSON") from exc
    except (ValueError, RecursionError) as exc:
        # Well-formed, but Python refuses integers longer than its digit limit (4300 by
        # default; ValueError) and nesting past its recursion limit (RecursionError).
        raise LimitExceededError(
            f"{label} has a number too long or nesting too deep to read safely"
        ) from exc


def parse_sidecar(data: bytes, name: str) -> Sidecar:
    """Validate an OCR sidecar; any problem is an InputError naming the file."""
    document = read_json(data, f"OCR sidecar {name}")
    try:
        return Sidecar.model_validate(document)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first.get("loc", ()))
        raise InputError(
            f"OCR sidecar {name} is invalid at {where or 'top level'}: {first.get('msg', '')}",
            hint="Regenerate it in the hulansiao.ocr/1 format.",
        ) from exc
