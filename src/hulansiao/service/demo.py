"""The public demo handles only a single submitted excerpt.

Never compose AuditService or install a general-purpose LLM endpoint here. The only
runtime adapters are a restricted Gemini client and a separate quota database.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

import httpx

from hulansiao.core.errors import AuditCancelledError, ConfigError, HulansiaoError, LLMError
from hulansiao.core.models import Basis, EngineId, Finding, TextSpanAnchor, Verdict
from hulansiao.core.ports import CancelToken, Clock, LLMRequest, LLMResponse, SystemClock
from hulansiao.engines import adversarial
from hulansiao.engines.base import AuditDocument, AuditMaterial, EngineContext
from hulansiao.llm.base import HttpOptions, RetryPolicy
from hulansiao.llm.errors import LLMTimeoutError
from hulansiao.llm.gemini import GeminiClient
from hulansiao.net.deadline import DeadlineTransport, attempt_deadline
from hulansiao.store.demo import Balance, DemoBudget, DemoBusyError, QuotaExhaustedError

MODEL: Final = "gemini-3.5-flash-lite"
MAX_CHARS: Final = 1_000
_MAX_ANSWER_BYTES: Final = 96 * 1024
_MAX_OUTPUT_TOKENS: Final = 1_536
_SECONDS: Final = 45
_MAX_FINDINGS: Final = 3
_PAGES: Final = "https://ted-h-com.github.io"
_LOCAL: Final = re.compile(r"http://(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})")
Mode = Literal["live", "mock", "unavailable"]


class DemoError(Exception):
    """Only fixed codes from this service are safe to return to the caller."""

    def __init__(self, status: int, code: str) -> None:
        self.status = status
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class DemoStatus:
    mode: Mode
    remaining: int
    resets_at: str
    demo: bool = True
    model: str = MODEL
    max_chars: int = MAX_CHARS


@dataclass(frozen=True)
class DemoFinding:
    quote: str
    start: int
    end: int
    verdict: str
    confidence: float
    explanation: str
    counter_quote: str | None


@dataclass(frozen=True)
class DemoResult:
    findings: tuple[DemoFinding, ...]
    disagreements: int
    reviews: int = 2
    basis: str = Basis.PROBABILISTIC.value


# Restrict public output to a known verdict and verified substrings. No arbitrary
# model-generated prose, upstream URLs, hidden reasoning or credential echoes.
_EXPLANATIONS: Final = {
    Verdict.CHERRY_PICKED: "Check the comparison period, baseline and sample in the source.",
    Verdict.UNVERIFIED_BOAST: "Check the original source for support beyond this excerpt.",
    Verdict.INTERNAL_CONTRADICTION: "Compare the two passages for the same scope and time period.",
}


def _finding(text: str, finding: Finding) -> DemoFinding:
    anchor = finding.evidence[0]
    if not isinstance(anchor, TextSpanAnchor) or text[anchor.start : anchor.end] != anchor.quote:
        raise DemoError(502, "invalid_evidence")
    counter = None
    if finding.verdict is Verdict.INTERNAL_CONTRADICTION:
        if len(finding.evidence) < 2:
            raise DemoError(502, "invalid_evidence")
        other = finding.evidence[1]
        if not isinstance(other, TextSpanAnchor) or text[other.start : other.end] != other.quote:
            raise DemoError(502, "invalid_evidence")
        counter = other.quote
    return DemoFinding(
        anchor.quote,
        anchor.start,
        anchor.end,
        finding.verdict.value,
        min(finding.confidence, adversarial.MAX_CONFIDENCE),
        _EXPLANATIONS[finding.verdict],
        counter,
    )


class _DemoClient(GeminiClient):
    """Both passes must end normally within the provider output allowance."""

    def complete(self, request: LLMRequest) -> LLMResponse:
        response = super().complete(request)
        if response.finish_reason != "stop" or response.usage.output_tokens > request.max_tokens:
            raise DemoError(502, "incomplete_review")
        return response


class _BoundedTransport(httpx.BaseTransport):
    """Cap the provider envelope before the SDK can decode or buffer a large body."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.headers["accept-encoding"] = "identity"
        with closing(self._inner.handle_request(request)) as response:
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise LLMError("Unexpected encoding")
            data = bytearray()
            chunks = (response.content,) if response.is_stream_consumed else response.iter_raw()
            for chunk in chunks:
                if len(data) + len(chunk) > _MAX_ANSWER_BYTES:
                    raise LLMError("Demo response exceeded size limit")
                data.extend(chunk)
            return httpx.Response(response.status_code, content=bytes(data))

    def close(self) -> None:
        self._inner.close()


def _network() -> httpx.BaseTransport:
    return DeadlineTransport(
        httpx.create_ssl_context(trust_env=False), httpx.Limits(max_connections=1)
    )


def _origin(value: str) -> str:
    match = _LOCAL.fullmatch(value)
    if not match or int(match[1]) > 65_535:
        raise ConfigError(
            "Demo test origins must use http://localhost:PORT or http://127.0.0.1:PORT"
        )
    return value


def _count(value: str, default: int) -> int:
    if not value:
        return default
    if not re.fullmatch(r"[1-9][0-9]{0,3}", value):
        raise ConfigError("Demo limits must be positive integers up to 9999")
    return int(value)


def demo_budget(env: Mapping[str, str], *, clock: Clock | None = None) -> DemoBudget:
    """Shared by the gateway and a separate operator process with no model access."""
    configured = env.get("HULANSIAO_DEMO_DB", "").strip()
    directory = Path.home() / ".local" / "share" / "hulansiao-demo"
    path = Path(configured).expanduser() if configured else directory / "quota.sqlite3"
    return DemoBudget(
        path,
        daily=_count(env.get("HULANSIAO_DEMO_DAILY", ""), 24),
        per_client=_count(env.get("HULANSIAO_DEMO_PER_CLIENT", ""), 3),
        concurrent=_count(env.get("HULANSIAO_DEMO_CONCURRENT", ""), 2),
        clock=clock or SystemClock(),
    )


@dataclass(frozen=True)
class DemoService:
    budget: DemoBudget
    origin: str
    mode: Mode
    _base: str
    _key: str = field(repr=False)
    _transport: Callable[[], httpx.BaseTransport] = field(repr=False)

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str],
        *,
        clock: Clock | None = None,
        transport: Callable[[], httpx.BaseTransport] = _network,
    ) -> DemoService:
        """No project .env search, provider/model overrides or environment proxies."""
        origin = env.get("HULANSIAO_DEMO_ORIGIN", "").strip()
        origin = _origin(origin) if origin and origin != _PAGES else _PAGES
        mock = env.get("HULANSIAO_DEMO_MOCK", "").strip()
        mode: Mode
        if mock:
            mode = "mock"
            base = _origin(mock) + "/gemini"
            key = "demo-mock"
        else:
            key = env.get("GEMINI_API_KEY", "").strip()
            mode = "live" if key and key.isascii() and key.isprintable() else "unavailable"
            base = "https://generativelanguage.googleapis.com"
        budget = demo_budget(env, clock=clock)
        return cls(budget, origin, mode, base, key, transport)

    def _status(self, balance: Balance) -> DemoStatus:
        remaining = 0 if self.mode == "unavailable" else balance.remaining
        return DemoStatus(self.mode, remaining, balance.resets_at.isoformat())

    def status(self, peer: str) -> DemoStatus:
        try:
            return self._status(self.budget.status(peer))
        except sqlite3.Error:
            raise DemoError(503, "quota_unavailable") from None

    def review(
        self, peer: str, text: str, cancel: CancelToken | None = None
    ) -> tuple[DemoStatus, DemoResult]:
        text = text.strip()
        if not 4 <= len(text) <= MAX_CHARS or re.search(
            r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]", text
        ):
            raise DemoError(400, "invalid_text")
        if self.mode == "unavailable":
            raise DemoError(503, "unavailable")
        cancel = cancel or CancelToken()
        try:
            cancel.raise_if_cancelled()
            with self.budget.reserve(peer, lease_s=_SECONDS + 30):
                result = self._review(text, cancel)
        except AuditCancelledError:
            raise DemoError(499, "cancelled") from None
        except QuotaExhaustedError:
            raise DemoError(429, "quota_exhausted") from None
        except DemoBusyError:
            raise DemoError(429, "busy") from None
        except sqlite3.Error:
            raise DemoError(503, "quota_unavailable") from None
        except (TimeoutError, LLMTimeoutError):
            raise DemoError(504, "timeout") from None
        except (HulansiaoError, ValueError, OverflowError, RecursionError, httpx.HTTPError):
            raise DemoError(502, "review_failed") from None
        return self.status(peer), result

    def _review(self, text: str, cancel: CancelToken) -> DemoResult:
        material = AuditMaterial(
            persona="investigative_journalist",
            documents=(AuditDocument("excerpt", "User-selected excerpt", text),),
            focus="Review only this excerpt. Return at most three issues, or no issues.",
        )
        ctx = EngineContext(workdir=self.budget.path.parent, clock=self.budget.clock, cancel=cancel)
        deadline = time.monotonic() + _SECONDS
        options = HttpOptions(
            transport=_BoundedTransport(self._transport()),
            connect_timeout_s=5,
            timeout_s=25,
            retry=RetryPolicy(max_attempts=1),
        )
        llm = _DemoClient(model=MODEL, api_key=self._key, base_url=self._base, options=options)
        passes = []
        with closing(llm), attempt_deadline(deadline, ctx.cancel):
            for challenge in (False, True):
                review = adversarial.review(
                    material,
                    (),
                    llm,
                    ctx,
                    engine=EngineId.NEWS,
                    challenge=challenge,
                    request_limit=1,
                    max_tokens=_MAX_OUTPUT_TOKENS,
                )
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if (
                    not review.complete
                    or review.requests != 1
                    or len(review.findings) > _MAX_FINDINGS
                ):
                    raise DemoError(502, "incomplete_review")
                passes.append(review)
        agreed = adversarial.consensus(passes[0], passes[1])
        if not agreed.complete or len(agreed.findings) > _MAX_FINDINGS:
            raise DemoError(502, "incomplete_review")
        return DemoResult(tuple(_finding(text, f) for f in agreed.findings), agreed.disagreements)
