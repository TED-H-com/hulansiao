"""Public error metadata and small engine ports."""

from datetime import UTC, date, datetime

import pytest

from hulansiao.core.errors import (
    AuditCancelledError,
    AuditTimeoutError,
    BlockedDestinationError,
    ConfigError,
    HulansiaoError,
    InputError,
    LimitExceededError,
    LLMError,
    NetworkError,
    OptionalDependencyError,
    UnsafeInputError,
    UnsupportedTargetError,
    UpstreamError,
)
from hulansiao.core.ports import CancelToken, FetchResult, FixedClock, NullProgress, ProgressEvent

INSTANT = datetime(2026, 3, 1, 23, 59, 59, tzinfo=UTC)


@pytest.mark.parametrize(
    ("error_type", "code", "exit_code", "http_status"),
    [
        (HulansiaoError, "internal_error", 1, 500),
        (InputError, "input_error", 2, 400),
        (UnsupportedTargetError, "unsupported_target", 2, 415),
        (LimitExceededError, "limit_exceeded", 2, 413),
        (UnsafeInputError, "unsafe_input", 2, 422),
        (ConfigError, "config_error", 3, 500),
        (NetworkError, "network_error", 4, 502),
        (BlockedDestinationError, "blocked_destination", 4, 403),
        (UpstreamError, "upstream_error", 4, 502),
        (LLMError, "llm_error", 4, 502),
        (AuditCancelledError, "cancelled", 130, 499),
        (AuditTimeoutError, "timeout", 5, 504),
        (OptionalDependencyError, "missing_optional_dependency", 6, 501),
    ],
)
def test_error_contract(
    error_type: type[HulansiaoError], code: str, exit_code: int, http_status: int
) -> None:
    error = error_type("Audit failed", hint="Check the input")
    assert error.code == code
    assert error.exit_code == exit_code
    assert error.http_status == http_status
    assert str(error) == "Audit failed"
    assert error.to_dict() == {"code": code, "message": "Audit failed", "hint": "Check the input"}


@pytest.mark.parametrize(
    ("status", "ok"), [(199, False), (200, True), (299, True), (300, False), (404, False)]
)
def test_fetch_result_ok(status: int, ok: bool) -> None:
    result = FetchResult("https://example.org", status, {}, b"", INSTANT)
    assert result.ok is ok


@pytest.mark.parametrize(
    ("content_type", "encoding"),
    [
        ("text/html; charset=big5", "big5"),
        ('text/html; Charset="big5"', "big5"),
        ("text/html; charset='big5'", "big5"),
        ("text/plain", "utf-8"),
        (None, "utf-8"),
        pytest.param("text/plain; charset=unknown-encoding", "utf-8", id="unknown-charset"),
    ],
)
def test_fetch_result_text(content_type: str | None, encoding: str) -> None:
    headers = {"content-type": content_type} if content_type else {}
    body = "繁體中文".encode(encoding)
    result = FetchResult("https://example.org", 200, headers, body, INSTANT)
    assert result.text() == "繁體中文"


@pytest.mark.parametrize(
    "charset", ["base64", "rot13", "idna", "undefined", "punycode", "utf-7", "unicode_escape"]
)
def test_fetch_result_text_reads_a_codec_no_page_is_written_in_as_utf8(charset: str) -> None:
    body = "<p>繁體中文 +ADw-b+AD4- \\ud800</p>".encode()
    headers = {"content-type": f"text/html; charset={charset}"}
    result = FetchResult("https://example.org", 200, headers, body, INSTANT)
    assert result.text() == body.decode("utf-8")


def test_cancel_token_raises_with_reason() -> None:
    token = CancelToken()
    initially_cancelled = token.cancelled
    assert not initially_cancelled
    token.raise_if_cancelled()
    token.cancel("user requested a stop")
    assert token.cancelled
    with pytest.raises(AuditCancelledError, match="user requested a stop"):
        token.raise_if_cancelled()


def test_fixed_clock_returns_the_same_utc_instant_and_date() -> None:
    clock = FixedClock(INSTANT)
    assert clock.now() == INSTANT
    assert clock.today() == date(2026, 3, 1)
    assert clock.now() == INSTANT


def test_null_progress_accepts_events() -> None:
    sink = NullProgress()
    sink.emit(ProgressEvent(stage="read", message="Loading"))
    sink.emit(ProgressEvent(stage="read", message="Loaded", fraction=1.0))
