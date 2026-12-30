"""Check frame timing and resource limits with local synthetic media."""

from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import GifImagePlugin, Image, PngImagePlugin

from hulansiao.core.errors import (
    AuditTimeoutError,
    InputError,
    LimitExceededError,
    OptionalDependencyError,
)
from hulansiao.vision.frames import FfmpegFrames, _evenly, _split_pngs

_PNG = b"\x89PNG\r\n\x1a\n"
_FFMPEG = shutil.which("ffmpeg")


@pytest.fixture
def animation(tmp_path: Path) -> Path:
    """Keep twelve distinct frame records by alternating identical palette entries."""
    path = tmp_path / "demo.gif"
    frames = []
    for index in range(12):
        frame = Image.new("P", (80, 60), index % 2 + (2 if index >= 6 else 0))
        frame.putpalette([255, 0, 0] * 2 + [0, 0, 255] * 2)
        frames.append(frame)
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=100, optimize=False)
    with Image.open(path) as image:
        assert isinstance(image, GifImagePlugin.GifImageFile)
        assert image.n_frames == 12
    return path


def test_gif_selection(animation: Path) -> None:
    """Detect the colour change without ffmpeg and check scaled image content."""
    frames = FfmpegFrames(ffmpeg="absent", max_edge=40).frames(animation, max_frames=24)
    assert [frame.time_s for frame in frames] == [0.0, 0.6]
    for frame, colour in zip(frames, [(255, 0, 0), (0, 0, 255)], strict=True):
        with Image.open(io.BytesIO(frame.png)) as image:
            assert image.format == "PNG"
            assert image.mode == "RGB"
            assert image.size == (40, 30)
            assert image.getpixel((0, 0)) == colour


def test_gif_intervals_and_endpoints(animation: Path) -> None:
    """Select on exact millisecond boundaries and keep both ends when thinning."""
    extractor = FfmpegFrames(interval_s=0.3)
    frames = extractor.frames(animation, max_frames=24)
    assert [frame.time_s for frame in frames] == [0.0, 0.3, 0.6, 0.9]
    assert extractor.frames(animation, max_frames=2) == [frames[0], frames[-1]]


def test_gif_missing_and_variable_duration(tmp_path: Path) -> None:
    """Use 100 ms for zero delay and accumulate prior frame durations."""
    path = tmp_path / "demo.bin"
    images = [Image.new("RGB", (24, 24), colour) for colour in ("red", "white", "blue")]
    images[0].save(
        path, format="GIF", save_all=True, append_images=images[1:], duration=[0, 230, 100]
    )
    frames = FfmpegFrames().frames(path, max_frames=3)
    assert [frame.time_s for frame in frames] == [0.0, 0.1, 0.33]


def test_frame_limits(animation: Path) -> None:
    """Reject oversized inputs and invalid requests before any frame is decoded."""
    with (
        patch("PIL.GifImagePlugin.GifImageFile.load", side_effect=AssertionError),
        pytest.raises(LimitExceededError, match="pixels"),
    ):
        FfmpegFrames(max_pixels=100).frames(animation, max_frames=24)
    with pytest.raises(LimitExceededError, match="bytes"):
        FfmpegFrames(max_bytes=10).frames(animation, max_frames=24)
    with pytest.raises(InputError, match="max_frames"):
        FfmpegFrames().frames(animation, max_frames=0)


def test_invalid_video(tmp_path: Path) -> None:
    """Reject paths without a regular file and report broken GIF data as input errors."""
    path = tmp_path / "x.gif"
    for invalid in (tmp_path, path):
        with pytest.raises(InputError, match="regular file"):
            FfmpegFrames().frames(invalid, max_frames=2)
    path.write_bytes(b"GIF89agarbage")
    with pytest.raises(InputError, match=r"x\.gif"):
        FfmpegFrames().frames(path, max_frames=2)


def test_even_spacing() -> None:
    """Check small budgets and inclusive endpoints for evenly spaced samples."""
    items = list(range(10))
    assert _evenly(items, 1) == [0]
    assert _evenly(items, 2) == [0, 9]
    assert _evenly(items, 4) == [0, 3, 6, 9]
    assert _evenly(items, 10) == items
    assert _evenly(items, 12) == items


def _png(colour: str, size: int = 16) -> bytes:
    output = io.BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("note", "IEND inside chunk data")
    Image.new("RGB", (size, size), colour).save(output, format="PNG", pnginfo=metadata)
    return output.getvalue()


def test_split_pngs() -> None:
    """Ignore marker text in a chunk and detect incomplete headers and payloads."""
    red, blue = _png("red"), _png("blue")
    assert _split_pngs(red + blue) == [red, blue]
    for tail in (blue[:4], blue[:24], blue[:-1]):
        with pytest.raises(InputError, match="truncated"):
            _split_pngs(red + tail)


def test_missing_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Explain how to enable extraction when no binary is installed."""
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"video")
    monkeypatch.setattr("hulansiao.vision.frames.shutil.which", lambda _: None)
    with pytest.raises(OptionalDependencyError, match="ffmpeg"):
        FfmpegFrames().frames(video, max_frames=2)


def test_ffmpeg_timestamps_and_fallback(tmp_path: Path) -> None:
    """Round showinfo times and use the original frame index when timestamps run out."""
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"video")
    log = b"[Parsed_showinfo_1] n:0 pts_time:0.12345\n[Parsed_showinfo_1] n:1 pts_time:1.6\n"
    pngs = _png("red") + _png("blue") + _png("white")
    result = subprocess.CompletedProcess(["ffmpeg"], 0, pngs, log)
    with patch("hulansiao.vision.frames.subprocess.run", return_value=result) as run:
        frames = FfmpegFrames(ffmpeg="local-ffmpeg").frames(video, max_frames=3)
    assert [frame.time_s for frame in frames] == [0.123, 1.6, 4.0]
    argv = run.call_args.args[0]
    assert argv[0] == "local-ffmpeg"
    assert argv[argv.index("-protocol_whitelist") + 1] == "file"
    assert argv[argv.index("-format_whitelist") + 1] == "mov,matroska,avi"
    assert argv.index("-format_whitelist") < argv.index("-i")
    assert argv[argv.index("-i") + 1] == f"file:{video.resolve()}"
    assert argv[argv.index("-frames:v") + 1] == "9"
    assert run.call_args.kwargs["stdin"] == subprocess.DEVNULL
    assert run.call_args.kwargs["shell"] is False


def test_ffmpeg_checks_discarded_frames(tmp_path: Path) -> None:
    """Enforce pixel limits even on frames that would be skipped by downsampling."""
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"video")
    pngs = _png("red") + _png("blue", 32) + _png("white")
    result = subprocess.CompletedProcess(["ffmpeg"], 0, pngs, b"")
    with (
        patch("hulansiao.vision.frames.subprocess.run", return_value=result),
        pytest.raises(LimitExceededError, match="pixels"),
    ):
        FfmpegFrames(ffmpeg="local-ffmpeg", max_pixels=256).frames(video, max_frames=2)


def test_long_clip_spreads_samples(tmp_path: Path) -> None:
    """Periodic samples cover a long clip: the interval grows with the probed duration."""
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"video")
    probe = subprocess.CompletedProcess(
        ["ffmpeg"], 1, b"", b"  Duration: 00:10:00.00, start: 0.000000, bitrate: 900 kb/s\n"
    )
    extraction = subprocess.CompletedProcess(["ffmpeg"], 0, _png("red") + _png("blue"), b"")
    with patch("hulansiao.vision.frames.subprocess.run", side_effect=[probe, extraction]) as run:
        frames = FfmpegFrames(ffmpeg="local-ffmpeg").frames(video, max_frames=24)
    probe_argv, extract_argv = (call.args[0] for call in run.call_args_list)
    assert probe_argv[-2:] == ["-i", f"file:{video.resolve()}"]
    assert "-protocol_whitelist" in probe_argv
    assert "-format_whitelist" in probe_argv
    assert "gte(t-prev_selected_t,25)" in extract_argv[extract_argv.index("-vf") + 1]
    assert [frame.time_s for frame in frames] == [0.0, 25.0]


@pytest.fixture
def clip(tmp_path: Path) -> Path:
    """Generate a four-second clip locally with a hard cut at two seconds."""
    assert _FFMPEG is not None
    path = tmp_path / "clip.mp4"
    subprocess.run(
        [
            _FFMPEG,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:size=160x120:rate=10:duration=2",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:size=160x120:rate=10:duration=2",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0",
            "-c:v",
            "mpeg4",
            "-q:v",
            "3",
            str(path),
        ],
        stdin=subprocess.DEVNULL,
        shell=False,
        timeout=30,
        check=True,
    )
    return path


@pytest.mark.skipif(_FFMPEG is None, reason="ffmpeg is unavailable")
class TestRealFfmpeg:
    """Verify the complete local subprocess path when the binary is available."""

    def test_video_cut(self, clip: Path) -> None:
        """Find the colour change and preserve chronological presentation times."""
        frames = FfmpegFrames().frames(clip, max_frames=24)
        times = [frame.time_s for frame in frames]
        assert times[0] == 0
        assert any(abs(time - 2) <= 0.25 for time in times)
        assert times == sorted(times)
        assert all(frame.png.startswith(_PNG) for frame in frames)

    def test_broken_video(self, tmp_path: Path) -> None:
        """Include the input name and ffmpeg's reason when a truncated MP4 is rejected."""
        video = tmp_path / "broken.mp4"
        ftyp = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
        mdat = (8 + 240).to_bytes(4, "big") + b"mdat" + bytes(range(240))
        video.write_bytes(ftyp + mdat)  # an MP4 header and media data, but no moov index
        with pytest.raises(InputError, match=r"ffmpeg could not read broken\.mp4: "):
            FfmpegFrames().frames(video, max_frames=24)

    def test_timeout(self, clip: Path) -> None:
        """Turn subprocess expiry into the audit timeout error."""
        with pytest.raises(AuditTimeoutError):
            FfmpegFrames(timeout_s=0.0001).frames(clip, max_frames=24)

    def test_playlists_cannot_open_other_files(self, clip: Path) -> None:
        """An HLS playlist naming another local file is refused instead of followed."""
        playlist = clip.with_name("feed.m3u8")
        playlist.write_text(
            f"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\n{clip.name}\n#EXT-X-ENDLIST\n",
            encoding="utf-8",
        )
        with pytest.raises(InputError, match=r"feed\.m3u8 is not an MP4, MOV, WebM"):
            FfmpegFrames().frames(playlist, max_frames=4)
