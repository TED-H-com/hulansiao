"""Loading a social post: post bundles, pasted text, a single image and a single clip.

A post bundle is a directory holding post.json, or a .json file next to its media files.
post.json (format "hulansiao.post/1"; only "post" is required):

    {
      "format": "hulansiao.post/1",
      "post": "the post text, verbatim",
      "author": "name as displayed on the post",
      "platform": "facebook",
      "posted_at": "2026-12-20T09:30:00+08:00",
      "url": "https://... where the post was published",
      "captions": ["text shown with the media"],
      "links": ["https://... links attached to the post"],
      "images": [{"file": "office.png", "alt": "", "caption": "", "ocr": "office.ocr.json"}],
      "video": {"file": "office.gif", "caption": "", "ocr": "office.gif.ocr.json"}
    }

posted_at is an ISO 8601 date or date-time; dated registry facts are compared with its
calendar date as shown on the post. Media paths are relative and must stay inside the bundle.
"ocr" names an OCR sidecar (see media.py), so audits do not need the optional OCR extra; a
single image may carry one as "<image file name>.ocr.json" next to it. Animated GIFs are read
with Pillow; other clips need the frame extractor the service injects (ffmpeg).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hulansiao.core.errors import (
    HulansiaoError,
    InputError,
    LimitExceededError,
    OptionalDependencyError,
    UnsafeInputError,
)
from hulansiao.core.ids import sha256_hex
from hulansiao.core.models import MediaItem
from hulansiao.core.ports import OcrToken
from hulansiao.core.router import OFFICE_SUFFIXES, LocatorKind, Target
from hulansiao.engines.base import EngineContext
from hulansiao.engines.office_text import MAX_OFFICE_BYTES, OfficeLocations, extract_office_text
from hulansiao.engines.social_guru.media import (
    FRAME_PREVIEW_EDGE,
    STILL_PREVIEW_EDGE,
    Sidecar,
    animation_frames,
    is_animated,
    media_item,
    open_image,
    parse_sidecar,
    png_bytes,
    read_json,
    signature,
)
from hulansiao.engines.social_guru.text_files import decode_text

if TYPE_CHECKING:
    from PIL import Image

POST_FORMAT: Final = "hulansiao.post/1"
SIDECAR_SUFFIX: Final = ".ocr.json"
_CLIP_ID: Final = "clip-1"
_MAX_SIDECAR_BYTES: Final = 64 * 1024 * 1024


class _MediaRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    file: str = Field(min_length=1)
    alt: str = ""
    caption: str = ""
    ocr: str | None = None


class PostFile(BaseModel):
    """The post.json schema. Unknown keys are kept aside and reported, never silently used."""

    model_config = ConfigDict(frozen=True, extra="allow")

    format: Literal["hulansiao.post/1"] = POST_FORMAT
    post: str = Field(min_length=1)
    author: str = ""
    platform: str = ""
    posted_at: str | None = None
    url: str = ""
    captions: tuple[str, ...] = ()
    links: tuple[str, ...] = ()
    images: tuple[_MediaRef, ...] = ()
    video: _MediaRef | None = None


@dataclass(frozen=True)
class Still:
    """One picture attached to the post, with OCR tokens when any OCR path was available."""

    image_id: str
    name: str
    width: int
    height: int
    alt: str
    caption: str
    tokens: tuple[OcrToken, ...] | None
    media: MediaItem


@dataclass(frozen=True)
class ClipFrame:
    image_id: str
    index: int
    time_s: float
    tokens: tuple[OcrToken, ...] | None
    signature: bytes
    media: MediaItem


@dataclass(frozen=True)
class Clip:
    """Sampled frames of an animation or video attached to the post."""

    clip_id: str
    name: str
    caption: str
    frames: tuple[ClipFrame, ...]


@dataclass(frozen=True)
class Post:
    text: str
    source: str
    author: str = ""
    platform: str = ""
    posted_at: datetime | None = None
    posted_on: date | None = None
    url: str = ""
    captions: tuple[str, ...] = ()
    links: tuple[str, ...] = ()
    stills: tuple[Still, ...] = ()
    clips: tuple[Clip, ...] = ()
    sha256: str | None = None
    size: int | None = None
    notices: tuple[str, ...] = ()
    review_skip_reason: str = ""
    office: OfficeLocations | None = None
    delimiter: str | None = None


class _Digest:
    """SHA-256 over the post file and every media file it references, in order."""

    def __init__(self) -> None:
        self._hasher = hashlib.sha256()
        self.size = 0

    def add(self, name: str, data: bytes) -> None:
        self._hasher.update(name.encode("utf-8") + b"\x00" + data + b"\x00")
        self.size += len(data)

    def add_file(self, name: str, path: Path) -> None:
        """Hash a large file (a video) in chunks instead of reading it whole."""
        self._hasher.update(name.encode("utf-8") + b"\x00")
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                self._hasher.update(chunk)
                self.size += len(chunk)
        self._hasher.update(b"\x00")

    def hexdigest(self) -> str:
        return self._hasher.hexdigest()


def load_document(
    data: bytes, name: str, ctx: EngineContext, *, allow_console_logs: bool = False
) -> Post:
    """Load the same bounded text and Office documents from native files and browser bytes.

    The contents never go back through routing, even if the first line is a path or URL.
    """
    if len(data) > ctx.limits.max_input_bytes:
        raise LimitExceededError(
            f"{name} is {len(data)} bytes; the limit is {ctx.limits.max_input_bytes}"
        )
    office = None
    if Path(name).suffix.lower() in OFFICE_SUFFIXES:
        text, notices, office = extract_office_text(data, name, limits=ctx.limits)
    else:
        text, notices = decode_text(data, allow_console_logs=allow_console_logs)
    return Post(
        text=_bounded_text(text, ctx),
        source=f"text file {name}",
        sha256=sha256_hex(data),
        size=len(data),
        notices=notices,
        office=office,
        delimiter={".csv": ",", ".tsv": "\t"}.get(Path(name).suffix.lower()),
    )


def load_local(target: Target, ctx: EngineContext) -> Post:
    """Every non-URL social target: bundle directory, post JSON, text file, image, clip, text."""
    if target.locator is LocatorKind.INLINE_TEXT and target.text is not None:
        return Post(text=_bounded_text(target.text, ctx), source="pasted text")
    if target.path is None:
        raise InputError(f"{target.display_name} is not a file, a directory or pasted text")
    if target.path.is_dir():
        return _Loader(ctx, target.path).bundle(target.path / "post.json")
    media_type = target.media_type or ""
    if media_type == "application/json":
        return _Loader(ctx, target.path.parent).bundle(target.path)
    if media_type == "text/plain" or media_type in OFFICE_SUFFIXES.values():
        # Even a UTF-8 file with BOM and only four-byte code points cannot be
        # longer than this if it fits the configured decoded-character limit.
        limit = (
            4 * ctx.limits.text_max_chars + 3 if media_type == "text/plain" else MAX_OFFICE_BYTES
        )
        data = _read(target.path, min(ctx.limits.max_input_bytes, limit))
        return load_document(data, target.display_name, ctx, allow_console_logs=True)
    if media_type.startswith(("image/", "video/")):
        return _Loader(ctx, target.path.parent).single_media(target.path, media_type)
    raise InputError(f"{target.display_name} is not a post bundle, text, image or video")


def _posted(value: str | None, source: str) -> tuple[datetime | None, date | None]:
    if value is None or not value.strip():
        return None, None
    text = value.strip()
    try:
        if "T" in text or " " in text:
            moment = datetime.fromisoformat(text)
            return moment, moment.date()
        return None, date.fromisoformat(text)
    except ValueError as exc:
        raise InputError(
            f"{source}: posted_at {value!r} is not an ISO 8601 date or date-time",
            hint='Use e.g. "2026-12-20" or "2026-12-20T09:30:00+08:00".',
        ) from exc


class _Loader:
    """Reads one post's files; collects the content digest and notices along the way."""

    def __init__(self, ctx: EngineContext, root: Path) -> None:
        self.ctx = ctx
        self.root = root
        self.digest = _Digest()
        self.notices: list[str] = []

    def bundle(self, post_path: Path) -> Post:
        raw = _read(post_path, self.ctx.limits.max_input_bytes)
        document = read_json(raw, post_path.name)
        try:
            spec = PostFile.model_validate(document)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first.get("loc", ()))
            raise InputError(
                f"{post_path.name} does not match the post bundle schema at "
                f"{where or 'top level'}: {first.get('msg', '')}",
                hint="See the post.json schema in hulansiao.engines.social_guru.bundle.",
            ) from exc
        self.digest.add(post_path.name, raw)
        if spec.model_extra:
            keys = ", ".join(sorted(spec.model_extra))
            self.notices.append(f"{post_path.name} keys not used: {keys}.")
        posted_at, posted_on = _posted(spec.posted_at, post_path.name)
        stills = [self.still(ref, index) for index, ref in enumerate(spec.images, start=1)]
        clip = self.clip(spec.video) if spec.video is not None else None
        return Post(
            text=_bounded_text(spec.post, self.ctx),
            source=f"post bundle {self.root.name}/{post_path.name}",
            author=spec.author.strip(),
            platform=spec.platform.strip(),
            posted_at=posted_at,
            posted_on=posted_on,
            url=spec.url.strip(),
            captions=tuple(c for c in (c.strip() for c in spec.captions) if c),
            links=tuple(link.strip() for link in spec.links if link.strip()),
            stills=tuple(stills),
            clips=(clip,) if clip is not None else (),
            sha256=self.digest.hexdigest(),
            size=self.digest.size,
            notices=tuple(self.notices),
        )

    def still(self, ref: _MediaRef, index: int) -> Still:
        path = _inside(self.root, ref.file)
        data = _read(path, self.ctx.limits.max_input_bytes)
        self.digest.add(ref.file, data)
        image = open_image(data, ref.file, self.ctx.limits)
        sidecar = self.sidecar(ref.ocr, data, image) if ref.ocr is not None else None
        tokens = sidecar.still_tokens() if sidecar is not None else None
        if tokens is None:
            tokens = self.ocr(image, data, ref.file)
        caption = ref.caption.strip() or ref.alt.strip() or ref.file
        image_id = f"image-{index}"
        return Still(
            image_id=image_id,
            name=ref.file,
            width=image.width,
            height=image.height,
            alt=ref.alt.strip(),
            caption=ref.caption.strip(),
            tokens=tokens,
            media=media_item(image_id, image, caption=caption, edge=STILL_PREVIEW_EDGE),
        )

    def clip(self, ref: _MediaRef) -> Clip | None:
        path = _inside(self.root, ref.file)
        if _is_gif(path):
            data = _read(path, self.ctx.limits.video_max_bytes)
            self.digest.add(ref.file, data)
            image = open_image(data, ref.file, self.ctx.limits)
            sidecar = self.sidecar(ref.ocr, data, image) if ref.ocr is not None else None
            return self.gif_clip(image, ref.file, ref.caption.strip(), sidecar)
        if ref.ocr is not None:
            self.notices.append(
                f"OCR sidecar {ref.ocr} was not used: sidecars are read for images and GIFs, "
                f"while frames of {ref.file} are sampled when it is audited."
            )
        if self.ctx.frames is None:
            self.digest.add_file(ref.file, path)
            self.notices.append(
                f"Video {ref.file} was not inspected: no frame extractor is configured "
                "(install ffmpeg)."
            )
            return None
        return self.video_clip(path, ref.caption.strip())

    def sidecar(self, name: str, image_data: bytes, image: Image.Image) -> Sidecar | None:
        raw = _read(_inside(self.root, name), _MAX_SIDECAR_BYTES)
        self.digest.add(name, raw)
        return self.matching(parse_sidecar(raw, name), name, image_data, image)

    def matching(
        self, sidecar: Sidecar, name: str, image_data: bytes, image: Image.Image
    ) -> Sidecar | None:
        if sidecar.image_sha256 != sha256_hex(image_data):
            self.notices.append(f"OCR sidecar {name} was made for a different file; ignored.")
            return None
        if (sidecar.width, sidecar.height) != (image.width, image.height):
            self.notices.append(f"OCR sidecar {name} has the wrong image size; ignored.")
            return None
        return sidecar

    def gif_clip(
        self, image: Image.Image, name: str, caption: str, sidecar: Sidecar | None
    ) -> Clip | None:
        if not is_animated(image):
            self.notices.append(f"{name} has a single frame; it was read as one frame.")
        frame_tokens = sidecar.frame_tokens() if sidecar is not None else {}
        wanted = sorted(frame_tokens) if frame_tokens else None
        decoded = animation_frames(
            image, name, wanted=wanted, limits=self.ctx.limits, cancel=self.ctx.cancel
        )
        frames: list[ClipFrame] = []
        for item in decoded:
            self.ctx.step("social.frames", f"reading frame {item.index} of {name}")
            tokens = frame_tokens.get(item.index)
            if tokens is None:
                tokens = self.ocr(item.image, png_bytes(item.image), f"{name} frames")
            frames.append(_clip_frame(item.index, item.time_s, item.image, tokens, name))
        return Clip(_CLIP_ID, name, caption, tuple(frames)) if frames else None

    def video_clip(self, path: Path, caption: str) -> Clip | None:
        size = path.stat().st_size
        limit = self.ctx.limits.video_max_bytes
        if size > limit:
            raise LimitExceededError(f"{path.name} is {size} bytes; the limit is {limit}")
        self.digest.add_file(path.name, path)
        if self.ctx.frames is None:
            raise OptionalDependencyError(
                f"reading frames of {path.name} needs a frame extractor",
                hint="Install ffmpeg and put it on PATH (animated GIFs work without it).",
            )
        self.ctx.step("social.frames", f"extracting frames of {path.name}")
        extracted = self.ctx.frames.frames(path, max_frames=self.ctx.limits.video_max_frames)
        frames: list[ClipFrame] = []
        for index, video_frame in enumerate(extracted):
            image = open_image(video_frame.png, f"{path.name} frame {index}", self.ctx.limits)
            tokens = self.ocr(image, video_frame.png, f"{path.name} frames")
            frames.append(_clip_frame(index, video_frame.time_s, image, tokens, path.name))
        return Clip(_CLIP_ID, path.name, caption, tuple(frames)) if frames else None

    def single_media(self, path: Path, media_type: str) -> Post:
        if media_type.startswith("video/"):
            clip = self.video_clip(path, "")
            return self.single_post(path, (), (clip,) if clip else ())
        data = _read(path, self.ctx.limits.max_input_bytes)
        self.digest.add(path.name, data)
        image = open_image(data, path.name, self.ctx.limits)
        sidecar = self.neighbour_sidecar(path, data, image)
        if is_animated(image):
            clip = self.gif_clip(image, path.name, "", sidecar)
            if clip is None or all(f.tokens is None for f in clip.frames):
                raise self.unreadable(path.name)
            return self.single_post(path, (), (clip,))
        tokens = sidecar.still_tokens() if sidecar is not None else None
        if tokens is None:
            tokens = self.ocr(image, data, path.name)
        if tokens is None:
            raise self.unreadable(path.name)
        still = Still(
            image_id="image-1",
            name=path.name,
            width=image.width,
            height=image.height,
            alt="",
            caption="",
            tokens=tokens,
            media=media_item("image-1", image, caption=path.name, edge=STILL_PREVIEW_EDGE),
        )
        return self.single_post(path, (still,), ())

    def single_post(self, path: Path, stills: tuple[Still, ...], clips: tuple[Clip, ...]) -> Post:
        return Post(
            text="",
            source=f"image {path.name}" if stills else f"clip {path.name}",
            stills=stills,
            clips=clips,
            sha256=self.digest.hexdigest(),
            size=self.digest.size,
            notices=tuple(self.notices),
        )

    def neighbour_sidecar(self, path: Path, data: bytes, image: Image.Image) -> Sidecar | None:
        candidate = path.with_name(path.name + SIDECAR_SUFFIX)
        if not candidate.is_file():
            return None
        raw = _read(candidate, _MAX_SIDECAR_BYTES)
        self.digest.add(candidate.name, raw)
        return self.matching(parse_sidecar(raw, candidate.name), candidate.name, data, image)

    def unreadable(self, name: str) -> HulansiaoError:
        """Why a lone image or clip has no text to audit."""
        if self.ctx.ocr is None:
            return _no_ocr(name)
        return InputError(
            f"no text could be read from {name}",
            hint=" ".join(self.notices) or "Check that the picture shows legible text.",
        )

    def ocr(self, image: Image.Image, data: bytes, name: str) -> tuple[OcrToken, ...] | None:
        """Tokens from the injected OCR engine; PNG files are passed through unchanged."""
        engine = self.ctx.ocr
        if engine is None:
            self.notices.append(f"No OCR ran on {name}: no sidecar and no OCR engine configured.")
            return None
        self.ctx.step("social.ocr", f"reading text in {name} with {engine.name}")
        payload = data if data.startswith(b"\x89PNG\r\n\x1a\n") else png_bytes(image)
        try:
            return tuple(t for t in engine.read(payload) if t.text.strip())
        except HulansiaoError as exc:
            self.notices.append(f"OCR skipped for {name}: {exc.message}")
            return None


def _clip_frame(
    index: int,
    time_s: float,
    image: Image.Image,
    tokens: tuple[OcrToken, ...] | None,
    name: str,
) -> ClipFrame:
    image_id = f"{_CLIP_ID}-frame-{index:04d}"
    return ClipFrame(
        image_id=image_id,
        index=index,
        time_s=time_s,
        tokens=tokens,
        signature=signature(image),
        media=media_item(
            image_id, image, caption=f"{name} at {time_s:.1f}s", edge=FRAME_PREVIEW_EDGE
        ),
    )


def _no_ocr(name: str) -> OptionalDependencyError:
    return OptionalDependencyError(
        f"auditing the image {name} on its own needs OCR",
        hint=(
            "Install the ocr extra (uv sync --extra ocr), or put a hulansiao.ocr/1 sidecar "
            f"named {name}{SIDECAR_SUFFIX} next to it."
        ),
    )


def _inside(root: Path, relative: str) -> Path:
    """Resolve a bundle-relative path; absolute paths, '..' and escaping links are refused."""
    pure = PurePosixPath(relative.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise UnsafeInputError(f"media path {relative!r} must be relative and inside the bundle")
    base = root.resolve()
    resolved = (base / Path(*pure.parts)).resolve()
    if not resolved.is_relative_to(base):
        raise UnsafeInputError(f"media path {relative!r} points outside the bundle")
    if not resolved.is_file():
        raise InputError(f"media file {relative!r} named in post.json was not found")
    return resolved


def _read(path: Path, limit: int) -> bytes:
    try:
        size = path.stat().st_size
        if size > limit:
            raise LimitExceededError(f"{path.name} is {size} bytes; the limit is {limit}")
        # A file may change after stat. Never allocate more than the checked
        # size plus one byte, or silently audit only a prefix after growth.
        with path.open("rb") as stream:
            data = stream.read(size + 1)
    except OSError as exc:
        raise InputError(f"cannot read {path.name}: {exc.strerror or exc}") from exc
    if len(data) != size:
        raise InputError(f"{path.name} changed size while being read")
    return data


def _is_gif(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(6) in (b"GIF87a", b"GIF89a")


def _bounded_text(text: str, ctx: EngineContext) -> str:
    if len(text) > ctx.limits.text_max_chars:
        raise LimitExceededError(
            f"the post text has {len(text)} characters; the limit is {ctx.limits.text_max_chars}"
        )
    return text
