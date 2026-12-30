"""Safety limits applied at the ingestion boundary (untrusted files, archives, downloads)."""

from __future__ import annotations

from dataclasses import dataclass

MB = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    max_input_bytes: int = 200 * MB
    zip_max_entries: int = 20_000
    zip_max_member_bytes: int = 256 * MB
    zip_max_total_bytes: int = 1024 * MB
    zip_max_ratio: float = 200.0
    xml_max_bytes: int = 64 * MB
    http_max_bytes: int = 50 * MB
    http_timeout_s: float = 30.0
    http_connect_timeout_s: float = 10.0
    http_max_redirects: int = 5
    image_max_pixels: int = 80_000_000
    video_max_frames: int = 24
    video_max_bytes: int = 300 * MB
    clone_max_bytes: int = 400 * MB
    clone_timeout_s: float = 180.0
    repo_max_files: int = 20_000
    repo_max_file_bytes: int = 2 * MB
    text_max_chars: int = 2_000_000
    audit_timeout_s: float = 600.0


DEFAULT_LIMITS = Limits()
