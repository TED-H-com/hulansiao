"""Ports: the interfaces engines depend on. Adapters (net, llm, vision, store) implement them.

Engines never import an adapter package; the service layer injects implementations, and
tests inject real local fakes. Browser-safe: standard library and pydantic only.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from hulansiao.core.errors import AuditCancelledError
from hulansiao.core.models import AuditReport
from hulansiao.core.text import page_codec

# --------------------------------------------------------------------------- clock


class Clock(Protocol):
    def now(self) -> datetime: ...

    def today(self) -> date: ...


class SystemClock:
    """UTC wall clock."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def today(self) -> date:
        return self.now().date()


@dataclass(frozen=True)
class FixedClock:
    """A frozen clock for tests and reproducible reports."""

    at: datetime

    def now(self) -> datetime:
        return self.at

    def today(self) -> date:
        return self.at.date()


# ------------------------------------------------------------------ progress and cancellation


@dataclass(frozen=True)
class ProgressEvent:
    stage: str
    message: str
    fraction: float | None = None


class ProgressSink(Protocol):
    def emit(self, event: ProgressEvent) -> None: ...


class NullProgress:
    def emit(self, event: ProgressEvent) -> None:
        del event


@dataclass
class CancelToken:
    """Cooperative cancellation shared between an entry point and a running audit."""

    _event: threading.Event = field(default_factory=threading.Event)
    reason: str = ""

    def cancel(self, reason: str = "cancelled") -> None:
        self.reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise AuditCancelledError(f"audit cancelled: {self.reason or 'cancelled'}")


# --------------------------------------------------------------------------- network


@dataclass(frozen=True)
class FetchResult:
    url: str
    status: int
    headers: Mapping[str, str]
    body: bytes
    retrieved_at: datetime
    from_cache: bool = False

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def text(self) -> str:
        """The body in the charset the server names, else UTF-8; undecodable bytes replaced.

        A charset no page is written in (see core.text.page_codec) counts as none.
        """
        declared = None
        content_type = self.headers.get("content-type", "")
        for part in content_type.split(";"):
            key, _, value = part.strip().partition("=")
            if key.lower() == "charset" and value:
                declared = value
        return self.body.decode(page_codec(declared) or "utf-8", errors="replace")


@runtime_checkable
class Fetcher(Protocol):
    """HTTP access for engines. Implementations enforce SSRF rules, limits and caching."""

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult: ...

    def post(
        self,
        url: str,
        *,
        json_body: object,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult: ...


@runtime_checkable
class SingleAttemptFetcher(Fetcher, Protocol):
    """A fetcher that can disable retries, redirects and caching for a sensitive request."""

    def single_attempt(self) -> Fetcher: ...


@runtime_checkable
class CancellableFetcher(Fetcher, Protocol):
    """A Fetcher that hands out per-audit views which stop retrying and downloading once that
    audit's token is cancelled. The service uses a view when the adapter offers one."""

    def with_cancel(self, cancel: CancelToken) -> Fetcher: ...


class RepoCloner(Protocol):
    def clone(self, url: str, dest: Path, *, cancel: CancelToken | None = None) -> Path: ...


class PageCapturer(Protocol):
    """Captures a rendered page (text + screenshot) through a user-supplied browser profile."""

    def capture(self, url: str) -> CapturedPage: ...


@dataclass(frozen=True)
class CapturedPage:
    url: str
    title: str
    text: str
    screenshot_png: bytes | None
    captured_at: datetime
    text_truncated: bool = False


# --------------------------------------------------------------------------- vision


@dataclass(frozen=True)
class OcrToken:
    text: str
    bbox: tuple[int, int, int, int]
    score: float


class OcrEngine(Protocol):
    name: str

    def read(self, image_png: bytes) -> list[OcrToken]: ...


@dataclass(frozen=True)
class PageReading:
    """Unverified OCR output. The physical page number is one-based."""

    page: int
    text: str = ""
    minimum_confidence: float = 0.0
    note: str = ""


class PdfOcr(Protocol):
    def read_pages(
        self,
        data: bytes,
        pages: tuple[int, ...],
        cancel: CancelToken,
        *,
        page_count: int,
        max_pixels: int,
        max_chars: int,
    ) -> tuple[PageReading, ...]: ...


@dataclass(frozen=True)
class VideoFrame:
    time_s: float
    png: bytes


class FrameExtractor(Protocol):
    def frames(self, video: Path, *, max_frames: int) -> list[VideoFrame]: ...


# --------------------------------------------------------------------------- LLM


@dataclass(frozen=True)
class LLMImage:
    mime: Literal["image/png", "image/jpeg", "image/webp", "image/gif"]
    data_b64: str


@dataclass(frozen=True)
class LLMMessage:
    role: Literal["user", "assistant"]
    text: str
    images: tuple[LLMImage, ...] = ()


@dataclass(frozen=True)
class LLMRequest:
    system: str
    messages: tuple[LLMMessage, ...]
    max_tokens: int = 2048
    temperature: float = 0.0
    json_schema: Mapping[str, object] | None = None


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    usage: LLMUsage = LLMUsage()
    finish_reason: str = ""


class LLMClient(Protocol):
    provider: str
    model: str

    def complete(self, request: LLMRequest) -> LLMResponse: ...

    def stream(self, request: LLMRequest) -> Iterator[str]: ...


# --------------------------------------------------------------------------- history


class ReportArchive(Protocol):
    """Keeps finished reports (the audit history); implemented by the SQLite store."""

    def save_report(self, report: AuditReport) -> None: ...
