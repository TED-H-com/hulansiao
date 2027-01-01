"""Loading posts: bundles, pasted text, text files, single images, GIFs, videos and URLs."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from hulansiao.core.errors import (
    AuditCancelledError,
    HulansiaoError,
    InputError,
    LimitExceededError,
    OptionalDependencyError,
    UnsafeInputError,
    UpstreamError,
)
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.models import TargetKind
from hulansiao.core.ports import (
    CancelToken,
    CapturedPage,
    FetchResult,
    FixedClock,
    FrameExtractor,
    OcrEngine,
    OcrToken,
    PageCapturer,
    VideoFrame,
)
from hulansiao.core.router import LocatorKind, Target, route
from hulansiao.engines.base import EngineContext
from hulansiao.engines.social_guru import SocialGuruEngine
from hulansiao.engines.social_guru.bundle import Post, load_local
from hulansiao.engines.social_guru.remote import load_url, read_meta
from hulansiao_testkit import guru

FIXTURE = Path(__file__).resolve().parents[3] / "fixtures" / "guru_25d_office"
CLOCK = FixedClock(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
_FICTIONAL_POST = "https://www.facebook.com/yam.planet.fictional/posts/1001"


@dataclass
class FakeOcr:
    """An OCR engine returning fixed tokens (or failing) that records what it was given."""

    tokens: tuple[OcrToken, ...] = ()
    error: HulansiaoError | None = None
    name: str = "fake-ocr"
    seen: list[bytes] = field(default_factory=list)

    def read(self, image_png: bytes) -> list[OcrToken]:
        self.seen.append(image_png)
        if self.error is not None:
            raise self.error
        return list(self.tokens)


@dataclass
class FakeFrames:
    output: list[VideoFrame]
    calls: list[tuple[Path, int]] = field(default_factory=list)

    def frames(self, video: Path, *, max_frames: int) -> list[VideoFrame]:
        self.calls.append((video, max_frames))
        return self.output


@dataclass
class FakeFetcher:
    result: FetchResult
    calls: list[tuple[str, bool]] = field(default_factory=list)

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        del params, headers, cache_ttl_s
        self.calls.append((url, trusted))
        return self.result

    def post(
        self,
        url: str,
        *,
        json_body: object,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        del json_body, headers, cache_ttl_s, trusted
        raise AssertionError(f"the social engine never posts ({url})")


@dataclass
class FakeCapturer:
    page: CapturedPage
    urls: list[str] = field(default_factory=list)

    def capture(self, url: str) -> CapturedPage:
        self.urls.append(url)
        return self.page


def _ctx(
    tmp_path: Path,
    *,
    ocr: OcrEngine | None = None,
    frames: FrameExtractor | None = None,
    fetcher: FakeFetcher | None = None,
    capturer: PageCapturer | None = None,
    limits: Limits = DEFAULT_LIMITS,
) -> EngineContext:
    return EngineContext(
        workdir=tmp_path,
        clock=CLOCK,
        limits=limits,
        ocr=ocr,
        frames=frames,
        fetcher=fetcher,
        capturer=capturer,
    )


def _load(path: Path, ctx: EngineContext) -> Post:
    return load_local(route(str(path)), ctx)


def _image_bytes(
    size: tuple[int, int] = (64, 48), colour: str = "white", fmt: str = "PNG"
) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format=fmt)
    return buffer.getvalue()


def _gif_bytes(values: Sequence[int], size: tuple[int, int] = (40, 30)) -> bytes:
    """A GIF of 200 ms frames filled with one palette index each.

    Indices 0 and 1 are both red, 2 and 3 both blue: frames 0 and 1 are stored as separate
    frames but look the same.
    """
    frames: list[Image.Image] = []
    for value in values:
        frame = Image.new("P", size, value)
        frame.putpalette([255, 0, 0] * 2 + [0, 0, 255] * 2)
        frames.append(frame)
    buffer = io.BytesIO()
    frames[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=200,
        loop=0,
        optimize=False,
    )
    return buffer.getvalue()


def _dot_gif(size: tuple[int, int], dots: Sequence[tuple[int, int]]) -> bytes:
    """An animated GIF in which every frame paints one more pixel, at `dots[i]`.

    Each frame is 1x1 and kept on screen (disposal 1), so every frame is a new state while
    the file grows by 23 bytes per frame. A dot outside the logical screen enlarges the canvas.
    """
    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", *size, 0b10000001, 0, 0)  # four-colour global palette
    out += bytes([255, 255, 255, 200, 30, 30, 30, 30, 200, 0, 0, 0])
    out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"  # loop forever
    for x, y in dots:
        out += b"\x21\xf9\x04\x04" + struct.pack("<H", 10) + b"\x00\x00"  # keep, 100 ms
        out += b"\x2c" + struct.pack("<HHHH", x, y, 1, 1) + b"\x00"
        out += b"\x02\x02\x4c\x01\x00"  # LZW, minimum code size 2: clear, colour 1, end
    out += b"\x3b"
    return bytes(out)


def _dots(count: int, width: int) -> list[tuple[int, int]]:
    return [(i % width, i // width) for i in range(count)]


@dataclass
class _Conversions:
    """Counts Image.convert calls and the most converted images alive at one time."""

    alive: list[weakref.ref[Image.Image]] = field(default_factory=list)
    calls: int = 0
    peak: int = 0


@pytest.fixture
def conversions(monkeypatch: pytest.MonkeyPatch) -> _Conversions:
    seen = _Conversions()
    convert = Image.Image.convert

    def counted(image: Image.Image, *args: Any, **kwargs: Any) -> Image.Image:
        result = convert(image, *args, **kwargs)
        seen.calls += 1
        seen.alive = [ref for ref in seen.alive if ref() is not None]
        seen.alive.append(weakref.ref(result))
        seen.peak = max(seen.peak, len(seen.alive))
        return result

    monkeypatch.setattr(Image.Image, "convert", counted)
    return seen


@dataclass
class _StopAtCheck(CancelToken):
    """A token the user cancels while the audit is at its `at`-th cancellation check."""

    at: int = 1
    checks: int = 0

    def raise_if_cancelled(self) -> None:
        self.checks += 1
        if self.checks >= self.at:
            self.cancel("user stopped")
        super().raise_if_cancelled()


def _sidecar(
    name: str,
    data: bytes,
    size: tuple[int, int],
    *,
    tokens: Sequence[tuple[str, list[int]]] = (),
    frames: Mapping[int, Sequence[tuple[str, list[int]]]] | None = None,
) -> str:
    def items(found: Sequence[tuple[str, list[int]]]) -> list[dict[str, Any]]:
        return [{"text": text, "bbox": bbox, "score": 0.9} for text, bbox in found]

    document: dict[str, Any] = {
        "format": "hulansiao.ocr/1",
        "image": name,
        "image_sha256": hashlib.sha256(data).hexdigest(),
        "width": size[0],
        "height": size[1],
        "tokens": items(tokens),
        "frames": [
            {"index": index, "time_s": index * 0.2, "tokens": items(found)}
            for index, found in (frames or {}).items()
        ],
    }
    return json.dumps(document, ensure_ascii=False)


def _bundle(tmp_path: Path, **fields: object) -> Path:
    directory = tmp_path / "bundle"
    directory.mkdir(exist_ok=True)
    spec = {"post": "AI 員工每天自動上班", **fields}
    (directory / "post.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return directory


# --------------------------------------------------------------------------- bundles


def test_fixture_bundle(tmp_path: Path) -> None:
    post = _load(FIXTURE, _ctx(tmp_path))
    assert post.source == "post bundle guru_25d_office/post.json"
    assert post.author == guru.AUTHOR
    assert post.posted_on == date(2026, 12, 20)
    assert post.posted_at is not None
    assert post.posted_at.utcoffset() == timedelta(hours=8)
    (still,) = post.stills
    assert still.tokens is not None
    assert guru.BADGE in [token.text for token in still.tokens]
    assert (still.width, still.height) == guru.OFFICE_SIZE
    assert (still.media.width, still.media.height) == guru.OFFICE_SIZE
    (clip,) = post.clips
    assert [frame.index for frame in clip.frames] == list(range(len(guru.CLIP_PROGRESS)))
    assert all(frame.tokens for frame in clip.frames)
    assert post.notices == ()
    hashed = ["post.json", "office.png", "office.png.ocr.json", "agents.gif", "agents.gif.ocr.json"]
    assert post.size == sum((FIXTURE / name).stat().st_size for name in hashed)


@pytest.mark.parametrize("name", ["../outside.png", "/etc/hostname", "media/../../outside.png"])
def test_media_paths_stay_inside_the_bundle(tmp_path: Path, name: str) -> None:
    directory = _bundle(tmp_path, images=[{"file": name}])
    with pytest.raises(UnsafeInputError, match="must be relative"):
        _load(directory, _ctx(tmp_path))


def test_links_out_of_the_bundle_are_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside.png"
    outside.write_bytes(_image_bytes())
    directory = _bundle(tmp_path, images=[{"file": "link.png"}])
    (directory / "link.png").symlink_to(outside)
    with pytest.raises(UnsafeInputError, match="outside the bundle"):
        _load(directory, _ctx(tmp_path))


def test_missing_media_file(tmp_path: Path) -> None:
    directory = _bundle(tmp_path, images=[{"file": "missing.png"}])
    with pytest.raises(InputError, match="was not found"):
        _load(directory, _ctx(tmp_path))


def test_sidecar_made_for_another_file_is_ignored(tmp_path: Path) -> None:
    directory = _bundle(tmp_path, images=[{"file": "a.png", "ocr": "a.png.ocr.json"}])
    (directory / "a.png").write_bytes(_image_bytes())
    other = _image_bytes(colour="black")
    sidecar = _sidecar("a.png", other, (64, 48), tokens=[("營收 NT$1,000", [1, 1, 30, 10])])
    (directory / "a.png.ocr.json").write_text(sidecar, encoding="utf-8")
    post = _load(directory, _ctx(tmp_path))
    assert post.stills[0].tokens is None
    assert "OCR sidecar a.png.ocr.json was made for a different file; ignored." in post.notices
    assert any(notice.startswith("No OCR ran on a.png") for notice in post.notices)


def test_sidecar_with_the_wrong_size_is_ignored(tmp_path: Path) -> None:
    directory = _bundle(tmp_path, images=[{"file": "a.png", "ocr": "a.png.ocr.json"}])
    data = _image_bytes()
    (directory / "a.png").write_bytes(data)
    (directory / "a.png.ocr.json").write_text(_sidecar("a.png", data, (10, 10)), encoding="utf-8")
    ocr = FakeOcr(tokens=(OcrToken("營收", (1, 1, 20, 10), 0.9),))
    post = _load(directory, _ctx(tmp_path, ocr=ocr))
    assert "OCR sidecar a.png.ocr.json has the wrong image size; ignored." in post.notices
    assert post.stills[0].tokens == ocr.tokens
    assert ocr.seen == [data]


def test_unused_keys_are_reported(tmp_path: Path) -> None:
    post = _load(_bundle(tmp_path, likes=12, shares=3), _ctx(tmp_path))
    assert post.notices == ("post.json keys not used: likes, shares.",)


@pytest.mark.parametrize(
    ("value", "day", "has_time"),
    [
        ("2026-12-20", date(2026, 12, 20), False),
        ("2026-12-20T23:30:00+08:00", date(2026, 12, 20), True),
        ("2026-12-20 09:30", date(2026, 12, 20), True),
        ("  ", None, False),
    ],
)
def test_posted_at_forms(tmp_path: Path, value: str, day: date | None, has_time: bool) -> None:
    post = _load(_bundle(tmp_path, posted_at=value), _ctx(tmp_path))
    assert post.posted_on == day
    assert (post.posted_at is not None) is has_time


def test_unreadable_posted_at(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="not an ISO 8601 date") as caught:
        _load(_bundle(tmp_path, posted_at="20/12/2026"), _ctx(tmp_path))
    assert "2026-12-20" in caught.value.hint


def test_post_json_that_is_not_json(tmp_path: Path) -> None:
    directory = tmp_path / "bundle"
    directory.mkdir()
    (directory / "post.json").write_bytes(b"{")
    with pytest.raises(InputError, match="not UTF-8 JSON"):
        _load(directory, _ctx(tmp_path))


#: Well-formed JSON that Python's reader refuses: an integer past the 4300-digit conversion
#: limit, and arrays nested past the recursion limit.
_JSON_PAST_READER_LIMITS = pytest.mark.parametrize(
    "content",
    [
        b'{"post": "AI", "views": ' + b"7" * 5000 + b"}",
        b'{"post": "AI", "extra": ' + b"[" * 100_000 + b"]" * 100_000 + b"}",
    ],
    ids=["5000-digit-number", "deep-nesting"],
)


@_JSON_PAST_READER_LIMITS
def test_post_json_past_the_json_reader_limits(tmp_path: Path, content: bytes) -> None:
    directory = tmp_path / "bundle"
    directory.mkdir()
    (directory / "post.json").write_bytes(content)
    with pytest.raises(LimitExceededError, match=r"post\.json has a number too long or nesting"):
        _load(directory, _ctx(tmp_path))


@pytest.mark.parametrize(
    ("fields", "where"),
    [
        ({"post": ""}, "post"),
        ({"images": [{"alt": "no file"}]}, "images.0.file"),
        ({"format": "other/1"}, "format"),
    ],
)
def test_post_json_schema_errors(tmp_path: Path, fields: dict[str, Any], where: str) -> None:
    with pytest.raises(InputError, match=f"schema at {where}:") as caught:
        _load(_bundle(tmp_path, **fields), _ctx(tmp_path))
    assert "post.json schema" in caught.value.hint


def test_post_json_file_next_to_its_media(tmp_path: Path) -> None:
    data = _image_bytes()
    (tmp_path / "chart.png").write_bytes(data)
    spec = {"post": "AI 經理每天自動管理所有 AI 員工", "images": [{"file": "chart.png"}]}
    path = tmp_path / "guru-post.json"
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    post = _load(path, _ctx(tmp_path))
    assert post.source == f"post bundle {tmp_path.name}/guru-post.json"
    assert post.stills[0].name == "chart.png"


def test_bundle_video_without_an_extractor_is_reported(tmp_path: Path) -> None:
    directory = _bundle(tmp_path, video={"file": "clip.mp4", "ocr": "clip.ocr.json"})
    (directory / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(64))
    post = _load(directory, _ctx(tmp_path))
    assert post.clips == ()
    assert any("sidecars are read for images and GIFs" in notice for notice in post.notices)
    assert any("Video clip.mp4 was not inspected" in notice for notice in post.notices)


def test_single_frame_gif_in_a_bundle(tmp_path: Path) -> None:
    directory = _bundle(tmp_path, video={"file": "still.gif"})
    (directory / "still.gif").write_bytes(_image_bytes(fmt="GIF"))
    ocr = FakeOcr(tokens=(OcrToken("Waiting for approval", (1, 1, 30, 8), 0.9),))
    post = _load(directory, _ctx(tmp_path, ocr=ocr))
    assert "still.gif has a single frame; it was read as one frame." in post.notices
    assert [frame.tokens for frame in post.clips[0].frames] == [ocr.tokens]


# --------------------------------------------------------------------------- single files


def test_pasted_text(tmp_path: Path) -> None:
    text = "我們是 13 個 AI 員工、零真人的公司"
    target = route(text)
    post = load_local(target, _ctx(tmp_path))
    assert (post.text, post.source, post.sha256) == (text, "pasted text", None)


def test_text_file(tmp_path: Path) -> None:
    path = tmp_path / "post.txt"
    path.write_text("Jules 每天自動寫程式\n", encoding="utf-8")
    post = _load(path, _ctx(tmp_path))
    assert post.text == "Jules 每天自動寫程式\n"
    assert post.source == "text file post.txt"
    assert post.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_text_limit(tmp_path: Path) -> None:
    with pytest.raises(LimitExceededError, match="characters"):
        load_local(
            route("一段很長的貼文內容超過上限"), _ctx(tmp_path, limits=Limits(text_max_chars=5))
        )


def test_local_byte_and_character_limits_preserve_exact_boundaries(tmp_path: Path) -> None:
    path = tmp_path / "claims.tsv"
    text = "營收\t三萬\r\n"
    data = text.encode("utf-16")
    path.write_bytes(data)
    limits = Limits(max_input_bytes=len(data), text_max_chars=len(text))
    assert _load(path, _ctx(tmp_path, limits=limits)).text == text
    for lower in (
        replace(limits, max_input_bytes=len(data) - 1),
        replace(limits, text_max_chars=len(text) - 1),
    ):
        with pytest.raises(LimitExceededError):
            _load(path, _ctx(tmp_path, limits=lower))


def test_native_text_uses_configured_limits_independent_of_browser_cap(tmp_path: Path) -> None:
    path = tmp_path / "report.md"
    text = "中" * 350_000
    path.write_text(text, encoding="utf-8")
    assert _load(path, _ctx(tmp_path)).text == text


def test_growing_text_is_not_audited_as_a_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "growing.txt"
    path.write_bytes(b"small")
    target = route(str(path))
    old_size = path.stat()
    original = Path.stat
    path.write_bytes(b"small then unexpectedly much larger")
    monkeypatch.setattr(Path, "stat", lambda p: old_size if p == path else original(p))
    with pytest.raises(InputError, match="changed size"):
        load_local(target, _ctx(tmp_path, limits=Limits(max_input_bytes=10)))


@pytest.mark.parametrize("data", [b"binary\x00file", b"\xff\xfeX", b"\xff\x92", b"   \n"])
def test_malformed_native_text_fails_without_substitution(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "report.csv"
    path.write_bytes(data)
    with pytest.raises(InputError):
        _load(path, _ctx(tmp_path))


def test_image_with_a_sidecar_needs_no_ocr_engine(tmp_path: Path) -> None:
    path = tmp_path / "shot.png"
    data = _image_bytes((200, 100))
    path.write_bytes(data)
    sidecar = _sidecar("shot.png", data, (200, 100), tokens=[("營收 NT$1,000", [1, 2, 30, 10])])
    (tmp_path / "shot.png.ocr.json").write_text(sidecar, encoding="utf-8")
    post = _load(path, _ctx(tmp_path))
    (still,) = post.stills
    assert still.tokens == (OcrToken("營收 NT$1,000", (1, 2, 30, 10), 0.9),)
    assert (post.text, post.source) == ("", "image shot.png")


def test_image_without_any_ocr_path(tmp_path: Path) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(_image_bytes())
    with pytest.raises(OptionalDependencyError, match="needs OCR") as caught:
        _load(path, _ctx(tmp_path))
    assert "shot.png.ocr.json" in caught.value.hint
    assert "uv sync --extra ocr" in caught.value.hint


def test_image_read_by_the_ocr_engine(tmp_path: Path) -> None:
    png = tmp_path / "shot.png"
    jpeg = tmp_path / "shot.jpg"
    png.write_bytes(_image_bytes())
    jpeg.write_bytes(_image_bytes(fmt="JPEG"))
    ocr = FakeOcr(tokens=(OcrToken("示意", (1, 1, 10, 10), 0.9), OcrToken(" ", (1, 1, 1, 1), 0.9)))
    assert _load(png, _ctx(tmp_path, ocr=ocr)).stills[0].tokens == ocr.tokens[:1]
    _load(jpeg, _ctx(tmp_path, ocr=ocr))
    assert ocr.seen[0] == png.read_bytes()
    assert ocr.seen[1].startswith(b"\x89PNG\r\n\x1a\n")


def test_ocr_failure_on_a_lone_image(tmp_path: Path) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(_image_bytes())
    ocr = FakeOcr(error=InputError("engine could not decode the picture"))
    with pytest.raises(InputError, match=r"no text could be read from shot\.png") as caught:
        _load(path, _ctx(tmp_path, ocr=ocr))
    assert "engine could not decode the picture" in caught.value.hint


def test_unreadable_image(tmp_path: Path) -> None:
    path = tmp_path / "broken.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"not really a picture")
    with pytest.raises(InputError, match="not a readable PNG"):
        _load(path, _ctx(tmp_path))


def _striped(size: tuple[int, int], shift: int = 0) -> Image.Image:
    """A picture that compresses poorly, so cutting its file cuts into the pixel data."""
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for x in range(0, size[0], 5):
        colour = ((x * 7 + shift) % 256, 60, 200 - x % 150)
        draw.line((x, 0, size[0] - x + shift, size[1]), fill=colour)
    return image


@pytest.mark.parametrize(("fmt", "suffix"), [("PNG", "png"), ("JPEG", "jpg")])
def test_picture_cut_short_is_an_input_error(tmp_path: Path, fmt: str, suffix: str) -> None:
    buffer = io.BytesIO()
    _striped((240, 160)).save(buffer, format=fmt)
    data = buffer.getvalue()
    path = tmp_path / f"cut.{suffix}"
    path.write_bytes(data[: len(data) // 2])
    with pytest.raises(InputError, match=rf"cut\.{suffix} is damaged"):
        _load(path, _ctx(tmp_path, ocr=FakeOcr()))


def test_gif_cut_short_in_a_later_frame_is_an_input_error(tmp_path: Path) -> None:
    frames = [_striped((120, 80), shift).convert("P") for shift in range(0, 60, 10)]
    buffer = io.BytesIO()
    frames[0].save(
        buffer, format="GIF", save_all=True, append_images=frames[1:], duration=200, loop=0
    )
    data = buffer.getvalue()
    path = tmp_path / "cut.gif"
    path.write_bytes(data[: len(data) * 3 // 4])
    with pytest.raises(InputError, match=r"cut\.gif is damaged"):
        _load(path, _ctx(tmp_path, ocr=FakeOcr()))


def test_pixel_limit(tmp_path: Path) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(_image_bytes())
    with pytest.raises(LimitExceededError, match="pixels"):
        _load(path, _ctx(tmp_path, limits=Limits(image_max_pixels=100)))


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{", "is not UTF-8 JSON"),
        ('{"format": "hulansiao.ocr/1"}', "is invalid at image:"),
    ],
)
def test_invalid_neighbour_sidecar(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(_image_bytes())
    (tmp_path / "shot.png.ocr.json").write_text(content, encoding="utf-8")
    with pytest.raises(InputError, match=message):
        _load(path, _ctx(tmp_path))


@_JSON_PAST_READER_LIMITS
def test_neighbour_sidecar_past_the_json_reader_limits(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(_image_bytes())
    (tmp_path / "shot.png.ocr.json").write_bytes(content)
    message = r"OCR sidecar shot\.png\.ocr\.json has a number too long or nesting"
    with pytest.raises(LimitExceededError, match=message):
        _load(path, _ctx(tmp_path))


def test_sidecar_boxes_must_have_an_area(tmp_path: Path) -> None:
    path = tmp_path / "shot.png"
    data = _image_bytes()
    path.write_bytes(data)
    sidecar = _sidecar("shot.png", data, (64, 48), tokens=[("示意", [1, 1, 0, 10])])
    (tmp_path / "shot.png.ocr.json").write_text(sidecar, encoding="utf-8")
    with pytest.raises(InputError, match=r"invalid at tokens\.0\.bbox"):
        _load(path, _ctx(tmp_path))


def test_gif_frames_read_by_the_ocr_engine(tmp_path: Path) -> None:
    path = tmp_path / "agents.gif"
    path.write_bytes(_gif_bytes([0, 1, 2, 3]))
    ocr = FakeOcr(tokens=(OcrToken("Rate limit", (1, 1, 30, 8), 0.9),))
    post = _load(path, _ctx(tmp_path, ocr=ocr))
    (clip,) = post.clips
    assert [(frame.index, frame.time_s) for frame in clip.frames] == [(0, 0.0), (2, 0.4)]
    assert all(frame.tokens == ocr.tokens for frame in clip.frames)
    assert post.source == "clip agents.gif"


def test_gif_sidecar_picks_the_frames(tmp_path: Path) -> None:
    path = tmp_path / "agents.gif"
    data = _gif_bytes([0, 2, 0])
    path.write_bytes(data)
    sidecar = _sidecar("agents.gif", data, (40, 30), frames={1: [("Error 429", [1, 1, 30, 8])]})
    (tmp_path / "agents.gif.ocr.json").write_text(sidecar, encoding="utf-8")
    post = _load(path, _ctx(tmp_path))
    (frame,) = post.clips[0].frames
    assert (frame.index, frame.time_s, frame.image_id) == (1, 0.2, "clip-1-frame-0001")
    assert frame.tokens == (OcrToken("Error 429", (1, 1, 30, 8), 0.9),)


def test_gif_without_any_ocr_path(tmp_path: Path) -> None:
    path = tmp_path / "agents.gif"
    path.write_bytes(_gif_bytes([0, 2]))
    with pytest.raises(OptionalDependencyError, match="needs OCR"):
        _load(path, _ctx(tmp_path))


@pytest.mark.parametrize("with_sidecar", [False, True], ids=["ocr", "sidecar"])
def test_gif_frames_in_memory_do_not_grow_with_the_frame_count(
    tmp_path: Path, conversions: _Conversions, with_sidecar: bool
) -> None:
    """A changed GIF frame can take 23 bytes; only a few frames are decoded at one time."""
    peaks = []
    for count in (40, 160):
        path = tmp_path / f"dots-{count}.gif"
        data = _dot_gif((64, 48), _dots(count, 64))
        path.write_bytes(data)
        if with_sidecar:
            every = {index: [("Agent busy", [1, 1, 30, 8])] for index in range(count)}
            sidecar = _sidecar(path.name, data, (64, 48), frames=every)
            (tmp_path / f"{path.name}.ocr.json").write_text(sidecar, encoding="utf-8")
        conversions.peak = 0
        ocr = FakeOcr()
        post = _load(path, _ctx(tmp_path, ocr=ocr))
        (clip,) = post.clips
        assert len(clip.frames) == DEFAULT_LIMITS.video_max_frames
        assert (clip.frames[0].index, clip.frames[-1].index) == (0, count - 1)
        assert len(ocr.seen) == (0 if with_sidecar else len(clip.frames))
        peaks.append(conversions.peak)
    assert peaks[0] == peaks[1] <= 4


def test_cancel_is_honoured_while_gif_frames_are_scanned(
    tmp_path: Path, conversions: _Conversions
) -> None:
    path = tmp_path / "dots.gif"
    path.write_bytes(_dot_gif((64, 48), _dots(400, 64)))
    ctx = replace(_ctx(tmp_path, ocr=FakeOcr()), cancel=_StopAtCheck(at=3))
    with pytest.raises(AuditCancelledError, match="user stopped"):
        _load(path, ctx)
    assert conversions.calls <= 3


def test_gif_frame_that_enlarges_the_canvas_past_the_pixel_limit(tmp_path: Path) -> None:
    path = tmp_path / "grows.gif"
    path.write_bytes(_dot_gif((10, 10), [(0, 0), (200, 200)]))
    limits = Limits(image_max_pixels=10_000)
    with pytest.raises(LimitExceededError, match=r"frame 1 of grows\.gif has 201x201 pixels"):
        _load(path, _ctx(tmp_path, ocr=FakeOcr(), limits=limits))


def test_gif_frame_far_outside_the_screen_is_a_limit_error(tmp_path: Path) -> None:
    path = tmp_path / "far.gif"
    path.write_bytes(_dot_gif((10, 10), [(0, 0), (60_000, 60_000)]))
    with pytest.raises(LimitExceededError, match=r"far\.gif"):
        _load(path, _ctx(tmp_path, ocr=FakeOcr()))


def _video(tmp_path: Path) -> Path:
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(64))
    return path


def test_video_frames_come_from_the_extractor(tmp_path: Path) -> None:
    video = _video(tmp_path)
    extractor = FakeFrames(
        [VideoFrame(0.0, _image_bytes(colour="red")), VideoFrame(2.5, _image_bytes())]
    )
    ocr = FakeOcr(tokens=(OcrToken("Waiting for approval", (1, 1, 50, 10), 0.9),))
    post = _load(video, _ctx(tmp_path, ocr=ocr, frames=extractor))
    (clip,) = post.clips
    assert [frame.time_s for frame in clip.frames] == [0.0, 2.5]
    assert all(frame.tokens == ocr.tokens for frame in clip.frames)
    assert extractor.calls == [(video.resolve(), DEFAULT_LIMITS.video_max_frames)]
    assert post.source == "clip clip.mp4"
    assert post.sha256 == hashlib.sha256(b"clip.mp4\x00" + video.read_bytes() + b"\x00").hexdigest()


def test_video_without_an_extractor(tmp_path: Path) -> None:
    with pytest.raises(OptionalDependencyError, match="needs a frame extractor") as caught:
        _load(_video(tmp_path), _ctx(tmp_path))
    assert "ffmpeg" in caught.value.hint


def test_video_size_limit(tmp_path: Path) -> None:
    extractor = FakeFrames([])
    with pytest.raises(LimitExceededError, match="bytes"):
        _load(_video(tmp_path), _ctx(tmp_path, frames=extractor, limits=Limits(video_max_bytes=8)))
    assert extractor.calls == []


def test_target_without_a_path(tmp_path: Path) -> None:
    target = Target("post", TargetKind.SOCIAL, LocatorKind.LOCAL_FILE, "post")
    with pytest.raises(InputError, match="post is not a file, a directory or pasted text"):
        load_local(target, _ctx(tmp_path))


# --------------------------------------------------------------------------- URLs

_PAGE = """<!doctype html><html><head><title>Fictional page</title>
<meta property="og:title" content="番薯星球 AI 有限公司">
<meta property="og:description" content="我們有 13 個 AI 員工，Jules 每天自動寫程式。">
<meta name="description" content="shorter text">
<meta property="article:author" content="王大明">
<meta property="article:published_time" content="2026-12-20T09:30:00+08:00">
</head><body><p>log in to see more</p></body></html>"""


def _result(status: int = 200, body: str = _PAGE) -> FetchResult:
    return FetchResult(
        url=_FICTIONAL_POST,
        status=status,
        headers={"content-type": "text/html; charset=utf-8"},
        body=body.encode("utf-8"),
        retrieved_at=CLOCK.now(),
    )


def test_read_meta() -> None:
    meta, title = read_meta(_PAGE)
    assert title == "Fictional page"
    assert meta["og:description"].startswith("我們有 13 個 AI 員工")
    assert meta["description"] == "shorter text"


def test_link_preview_is_fetched_untrusted(tmp_path: Path) -> None:
    fetcher = FakeFetcher(_result())
    post = load_url(route(_FICTIONAL_POST), _ctx(tmp_path, fetcher=fetcher))
    assert fetcher.calls == [(_FICTIONAL_POST, False)]
    assert post.text == "我們有 13 個 AI 員工，Jules 每天自動寫程式。"
    assert (post.author, post.platform, post.url) == ("王大明", "facebook.com", _FICTIONAL_POST)
    assert post.posted_on == date(2026, 12, 20)
    assert "link-preview text" in post.notices[0]
    assert post.notices[1] == "Page title: 番薯星球 AI 有限公司"


def test_link_preview_errors(tmp_path: Path) -> None:
    target = route(_FICTIONAL_POST)
    with pytest.raises(UpstreamError, match="answered HTTP 404") as failed:
        load_url(target, _ctx(tmp_path, fetcher=FakeFetcher(_result(404))))
    empty = FakeFetcher(_result(body="<html><head><title>Log in</title></head></html>"))
    with pytest.raises(InputError, match="shows no post text") as hidden:
        load_url(target, _ctx(tmp_path, fetcher=empty))
    assert "--browser-profile" in failed.value.hint
    assert "--browser-profile" in hidden.value.hint


def test_url_without_any_adapter(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="needs a browser capture or network access") as caught:
        load_url(route(_FICTIONAL_POST), _ctx(tmp_path))
    assert "--browser-profile" in caught.value.hint


def _page(text: str, screenshot: bytes | None) -> CapturedPage:
    return CapturedPage(_FICTIONAL_POST, "Fictional page", text, screenshot, CLOCK.now())


def test_browser_capture_is_preferred(tmp_path: Path) -> None:
    capturer = FakeCapturer(_page("  Jules 每天自動寫程式  ", _image_bytes((300, 200))))
    fetcher = FakeFetcher(_result())
    ocr = FakeOcr(tokens=(OcrToken("董事長 李小華", (10, 10, 80, 12), 0.9),))
    post = load_url(
        route(_FICTIONAL_POST), _ctx(tmp_path, capturer=capturer, fetcher=fetcher, ocr=ocr)
    )
    assert capturer.urls == [_FICTIONAL_POST]
    assert fetcher.calls == []
    assert post.text == "Jules 每天自動寫程式"
    (still,) = post.stills
    assert still.tokens == ocr.tokens
    assert (still.width, still.height) == (300, 200)
    assert still.media.caption == f"Screenshot of {_FICTIONAL_POST}"
    assert post.notices[0].startswith(f"Captured {_FICTIONAL_POST} through the configured")


def test_browser_capture_with_failing_ocr(tmp_path: Path) -> None:
    capturer = FakeCapturer(_page("", _image_bytes()))
    ocr = FakeOcr(error=InputError("engine could not decode the picture"))
    post = load_url(route(_FICTIONAL_POST), _ctx(tmp_path, capturer=capturer, ocr=ocr))
    assert post.stills[0].tokens is None
    assert post.notices[-1] == (
        "OCR skipped for the page screenshot: engine could not decode the picture"
    )


def test_empty_browser_capture(tmp_path: Path) -> None:
    capturer = FakeCapturer(_page("   ", None))
    with pytest.raises(UpstreamError, match="contained no text"):
        load_url(route(_FICTIONAL_POST), _ctx(tmp_path, capturer=capturer))


@pytest.mark.parametrize("boundary", ["capturer", "engine", "exact"])
def test_browser_capture_reports_partial_text(tmp_path: Path, boundary: str) -> None:
    text = "12 of 50 participants (60%)."
    page = replace(
        _page(text + (" Additional words." if boundary == "engine" else ""), None),
        text_truncated=boundary == "capturer",
    )
    ctx = _ctx(tmp_path, capturer=FakeCapturer(page), limits=Limits(text_max_chars=len(text)))
    result = SocialGuruEngine().analyze(route(_FICTIONAL_POST), ctx)
    assert any(f.detector == "social.proportion" for f in result.findings)
    if boundary == "exact":
        assert not result.review_skip_reason
    else:
        assert result.review_skip_reason == "incomplete browser capture"
        assert any("text limit" in notice for notice in result.notices)


def test_link_preview_alone_cannot_qualify_for_full_review(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, fetcher=FakeFetcher(_result()))
    result = SocialGuruEngine().analyze(route(_FICTIONAL_POST), ctx)
    assert result.review_skip_reason == "only a link preview was available"
