"""Select scene changes and periodic frames from local GIFs and videos."""

from __future__ import annotations

import io
import re
import shutil
import struct
import subprocess
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from hulansiao.core.errors import (
    AuditTimeoutError,
    InputError,
    LimitExceededError,
    OptionalDependencyError,
)
from hulansiao.core.limits import DEFAULT_LIMITS
from hulansiao.core.ports import VideoFrame

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PTS_TIME = re.compile(r"\bpts_time:\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")
_DURATION = re.compile(r"\bDuration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_PROBE_TIMEOUT_S = 30.0
_GIF_SCAN_LIMIT = 10_000
# GIF state changes tend to be smaller than video cuts, so halve the scene threshold.
_GIF_SCENE_FACTOR = 0.5
_FFMPEG_HINT = "Install ffmpeg and put it on PATH (animated GIFs work without it)."
_DECODE_ERRORS = (OSError, ValueError, EOFError, IndexError, SyntaxError, struct.error)
# Only the containers core.router recognises (MP4/MOV, WebM/Matroska, AVI). Playlist and
# script demuxers (HLS, concat, ...) would otherwise open further local files named inside
# the audited file, which -protocol_whitelist file alone still allows.
_INPUT_ARGS = ("-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,avi")
_NOT_ALLOWED = "not on whitelist"


def _evenly[T](items: list[T], n: int) -> list[T]:
    """Space selections over the full time span, preferring the first for a single slot."""
    if len(items) <= n:
        return items
    if n <= 1:
        return items[: max(0, n)]
    return [items[round(i * (len(items) - 1) / (n - 1))] for i in range(n)]


def _split_pngs(stream: bytes) -> list[bytes]:
    """Walk chunk lengths so signatures and IEND inside payloads cannot split a frame."""
    frames = []
    offset = 0
    hint = "Re-encode the clip and retry frame extraction."
    while offset < len(stream):
        start = offset
        if len(stream) - offset < len(_PNG_SIGNATURE):
            raise InputError("truncated PNG signature from ffmpeg", hint=hint)
        if not stream.startswith(_PNG_SIGNATURE, offset):
            raise InputError("invalid PNG signature from ffmpeg", hint=hint)
        offset += len(_PNG_SIGNATURE)
        while True:
            # Every chunk carries a 4-byte length, a 4-byte type, data and a 4-byte CRC.
            if offset + 12 > len(stream):
                raise InputError("truncated PNG chunk from ffmpeg", hint=hint)
            size = int.from_bytes(stream[offset : offset + 4], "big")
            kind = stream[offset + 4 : offset + 8]
            offset += 12 + size
            if offset > len(stream):
                raise InputError("truncated PNG payload from ffmpeg", hint=hint)
            if kind == b"IEND":
                frames.append(stream[start:offset])
                break
    return frames


class FfmpegFrames:
    """Sample local video with ffmpeg while keeping animated GIF support self-contained."""

    def __init__(
        self,
        *,
        ffmpeg: str | None = None,
        interval_s: float = 2.0,
        scene_threshold: float = 0.3,
        timeout_s: float = 120.0,
        max_bytes: int = DEFAULT_LIMITS.video_max_bytes,
        max_edge: int = 1280,
        max_pixels: int = DEFAULT_LIMITS.image_max_pixels,
    ) -> None:
        """Store sampling and resource limits without requiring ffmpeg for GIFs."""
        self._ffmpeg = ffmpeg
        self._interval_s = interval_s
        self._scene_threshold = scene_threshold
        self._timeout_s = timeout_s
        self._max_bytes = max_bytes
        self._max_edge = max_edge
        self._max_pixels = max_pixels

    def frames(self, video: Path, *, max_frames: int) -> list[VideoFrame]:
        """Check file limits and select a decoder by content, independent of extension."""
        if max_frames < 1:
            raise InputError("max_frames must be positive", hint="Request at least one frame.")
        if not video.is_file():
            raise InputError(f"not a regular file: {video}", hint="Choose a local video file.")
        try:
            size = video.stat().st_size
            if size > self._max_bytes:
                raise LimitExceededError(
                    f"{video.name} exceeds {self._max_bytes} bytes", hint="Use a shorter clip."
                )
            with video.open("rb") as source:
                magic = source.read(6)
        except OSError as exc:
            raise InputError(f"cannot read {video}", hint="Check file permissions.") from exc

        try:
            if magic in (b"GIF87a", b"GIF89a"):
                return self._gif_frames(video, max_frames)
            return self._video_frames(video, max_frames)
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise LimitExceededError(
                f"{video.name} exceeds Pillow's pixel limit", hint="Reduce the frame resolution."
            ) from exc
        except _DECODE_ERRORS as exc:
            raise InputError(
                f"cannot decode frames from {video.name}", hint="Check or re-encode the file."
            ) from exc

    def _check_pixels(self, image: Image.Image) -> None:
        if image.width * image.height > self._max_pixels:
            raise LimitExceededError(
                f"frame exceeds {self._max_pixels} pixels", hint="Reduce the frame resolution."
            )

    def _gif_frames(self, video: Path, max_frames: int) -> list[VideoFrame]:
        with Image.open(video, formats=("GIF",)) as image:
            self._check_pixels(image)
            selected: list[tuple[int, int]] = []
            previous = None
            elapsed_ms = 0
            for index in range(_GIF_SCAN_LIMIT):
                try:
                    image.seek(index)
                except EOFError:
                    break
                # A later frame can expand the logical canvas.
                self._check_pixels(image)
                thumb = image.convert("L").resize((64, 64))
                if (
                    previous is None
                    or elapsed_ms - selected[-1][1] >= self._interval_s * 1000
                    or ImageStat.Stat(ImageChops.difference(previous, thumb)).mean[0] / 255
                    > self._scene_threshold * _GIF_SCENE_FACTOR
                ):
                    selected.append((index, elapsed_ms))
                    previous = thumb
                elapsed_ms += image.info.get("duration") or 100

            # Seek again so we only encode and retain the final bounded set of PNGs.
            frames = []
            for index, time_ms in _evenly(selected, max_frames):
                image.seek(index)
                rgb = image.convert("RGB")
                rgb.thumbnail((self._max_edge, self._max_edge), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                rgb.save(output, format="PNG")
                frames.append(VideoFrame(time_s=round(time_ms / 1000, 3), png=output.getvalue()))
            return frames

    def _video_frames(self, video: Path, max_frames: int) -> list[VideoFrame]:
        ffmpeg = self._ffmpeg or shutil.which("ffmpeg")
        if ffmpeg is None:
            raise OptionalDependencyError("extracting video frames needs ffmpeg", hint=_FFMPEG_HINT)
        source = f"file:{video.resolve()}"
        duration = self._duration_s(ffmpeg, source)
        # Spread the periodic samples over the whole clip, not only over its first minutes.
        interval = max(self._interval_s, duration / max_frames) if duration else self._interval_s
        filters = (
            f"select='gt(scene,{self._scene_threshold})+isnan(prev_selected_t)"
            f"+gte(t-prev_selected_t,{interval:g})',showinfo,"
            f"scale='min({self._max_edge},iw)':-2"
        )
        argv = [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-loglevel",
            "info",
            *_INPUT_ARGS,
            "-i",
            source,
            "-map",
            "0:v:0",
            "-vf",
            filters,
            "-fps_mode",
            "vfr",
            "-frames:v",
            str(max_frames * 3),
            "-f",
            "image2pipe",
            "-c:v",
            "png",
            "pipe:1",
        ]
        try:
            result = subprocess.run(
                argv,
                capture_output=True,
                timeout=self._timeout_s,
                check=False,
                shell=False,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise AuditTimeoutError(
                f"ffmpeg timed out reading {video.name}", hint="Use a shorter clip."
            ) from exc
        except OSError as exc:
            raise OptionalDependencyError(
                "extracting video frames needs ffmpeg", hint=_FFMPEG_HINT
            ) from exc

        log = result.stderr.decode("utf-8", errors="replace").splitlines()
        if result.returncode:
            if any(_NOT_ALLOWED in line for line in log):
                raise InputError(
                    f"{video.name} is not an MP4, MOV, WebM, Matroska or AVI video",
                    hint="Frames are only read from those containers; export the clip as MP4.",
                )
            reason = next((line.strip() for line in reversed(log) if line.strip()), "no details")
            raise InputError(
                f"ffmpeg could not read {video.name}: {reason}", hint="Check or re-encode the clip."
            )
        times = [
            float(match[1])
            for line in log
            if "showinfo" in line and (match := _PTS_TIME.search(line))
        ]
        frames = []
        for index, png in enumerate(_split_pngs(result.stdout)):
            with Image.open(io.BytesIO(png), formats=("PNG",)) as image:
                self._check_pixels(image)
                image.load()
            time_s = times[index] if index < len(times) else index * interval
            frames.append(VideoFrame(time_s=round(time_s, 3), png=png))
        if not frames:
            raise InputError(
                f"ffmpeg returned no frames for {video.name}", hint="Choose a clip with video."
            )
        return _evenly(frames, max_frames)

    def _duration_s(self, ffmpeg: str, source: str) -> float | None:
        """The duration ffmpeg prints while opening the input; None when it reports none."""
        argv = [ffmpeg, "-hide_banner", "-nostdin", *_INPUT_ARGS, "-i", source]
        try:
            # Without an output ffmpeg exits non-zero after describing the input; only the
            # description is needed.
            probe = subprocess.run(
                argv,
                capture_output=True,
                timeout=min(self._timeout_s, _PROBE_TIMEOUT_S),
                check=False,
                shell=False,
                stdin=subprocess.DEVNULL,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        match = _DURATION.search(probe.stderr.decode("utf-8", errors="replace"))
        if match is None:
            return None
        hours, minutes, seconds = match.groups()
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
