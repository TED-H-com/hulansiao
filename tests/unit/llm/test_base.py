"""Shared adapter machinery: retries, Retry-After, error mapping, SSE parsing, key hygiene."""

from __future__ import annotations

import logging
from collections.abc import Callable

import httpx
import pytest

from hulansiao.core.errors import ConfigError
from hulansiao.llm.base import (
    ErrorDetail,
    HttpCaller,
    HttpOptions,
    ProviderInfo,
    RetryPolicy,
    Secret,
    SseEvent,
    iter_sse,
    require_key,
    retry_after_s,
    safe_url,
    scrub,
)
from hulansiao.llm.errors import (
    LLMAuthError,
    LLMModelNotFoundError,
    LLMQuotaError,
    LLMRateLimitError,
    LLMRefusalError,
    LLMRequestError,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)

Handler = Callable[[httpx.Request], httpx.Response]
Options = Callable[[Handler], HttpOptions]

KEY = "test-key-base-0000000001"
INFO = ProviderInfo("anthropic", "Anthropic", "ANTHROPIC_API_KEY")
URL = "https://llm.example.test/v1/messages"


def _detail(status: int, body: object) -> ErrorDetail:
    del status
    error = body.get("error", {}) if isinstance(body, dict) else {}
    return ErrorDetail(message=str(error.get("message", "")), code=str(error.get("type", "")))


def _caller(handler: Handler, options: Options) -> HttpCaller:
    return HttpCaller(
        INFO, model="model-x", key=Secret(KEY), error_detail=_detail, options=options(handler)
    )


def _script(*responses: httpx.Response | Exception) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handler, seen


def _error(status: int, message: str = "boom", kind: str = "", **headers: str) -> httpx.Response:
    return httpx.Response(
        status, json={"error": {"message": message, "type": kind}}, headers=headers
    )


def _ok() -> httpx.Response:
    return httpx.Response(200, json={"ok": True})


def test_secret_never_shows_its_value() -> None:
    secret = Secret(KEY)
    assert secret.reveal() == KEY
    for rendered in (repr(secret), str(secret), f"{secret}", f"{secret!r}"):
        assert KEY not in rendered
    assert not hasattr(secret, "__dict__")


def test_scrub_removes_the_key_masked_keys_and_bounds_length() -> None:
    text = f"Incorrect API key provided: {KEY}. Also test-key-ab********************0001 here."
    cleaned = scrub(text, Secret(KEY))
    assert KEY not in cleaned
    assert "****" not in cleaned
    assert cleaned.count("[redacted]") == 2
    assert len(scrub("x" * 1000, None)) == 300


def test_scrub_removes_key_fragments_that_look_random() -> None:
    key = "test-Q7xK2mPv-key-a1B2c3"
    cleaned = scrub(f"key starts {key[:10]} and ends {key[-6:]}", Secret(key))
    assert key[:10] not in cleaned
    assert key[-6:] not in cleaned


def test_scrub_keeps_ordinary_words_that_a_readable_key_contains() -> None:
    key = Secret("hulansiao-mock-upstream")
    cleaned = scrub("hulansiao-mock-upstream: the stream ended before message_stop", key)
    assert cleaned == "[redacted]: the stream ended before message_stop"


def test_scrub_removes_a_short_key_only_as_a_whole_word() -> None:
    cleaned = scrub("Incorrect API key provided: k. Check the key and retry.", Secret("k"))
    assert cleaned == "Incorrect API key provided: [redacted]. Check the key and retry."


def test_retry_after_seconds_milliseconds_and_http_dates() -> None:
    assert retry_after_s(httpx.Headers({"retry-after": "7"})) == 7.0
    assert retry_after_s(httpx.Headers({"retry-after-ms": "1500", "retry-after": "9"})) == 1.5
    dated = httpx.Headers(
        {
            "retry-after": "Wed, 30 Dec 2026 10:00:30 GMT",
            "date": "Wed, 30 Dec 2026 10:00:00 GMT",
        }
    )
    assert retry_after_s(dated) == 30.0
    assert retry_after_s(httpx.Headers({"retry-after": "soon"})) is None
    assert retry_after_s(httpx.Headers({})) is None


def test_backoff_is_exponential_capped_and_jittered_downwards() -> None:
    policy = RetryPolicy(base_delay_s=1.0, max_delay_s=5.0)
    assert [policy.backoff(n, 0.0) for n in (1, 2, 3, 4)] == [1.0, 2.0, 4.0, 5.0]
    assert policy.backoff(2, 1.0) == 1.5


def test_iter_sse_handles_comments_multiline_data_and_a_missing_final_blank_line() -> None:
    lines = [
        ": keep-alive",
        "event: first",
        "data: one",
        "data: two",
        "",
        "id: 7",
        "data: {}",
    ]
    assert list(iter_sse(lines)) == [SseEvent("first", "one\ntwo"), SseEvent("message", "{}")]


def test_429_waits_for_retry_after_and_resends_the_same_body(
    options: Options, sleeps: list[float]
) -> None:
    handler, seen = _script(_error(429, kind="rate_limit_error", **{"retry-after": "2"}), _ok())
    result = _caller(handler, options).post_json(URL, {"x-test": "1"}, {"q": "Δ"})
    assert result == {"ok": True}
    assert sleeps == [2.0]
    assert [r.content for r in seen] == [seen[0].content] * 2
    assert seen[0].headers["content-type"] == "application/json"
    assert seen[0].headers["x-test"] == "1"
    assert seen[0].headers["user-agent"].startswith("hulansiao/")


def test_server_errors_back_off_exponentially(options: Options, sleeps: list[float]) -> None:
    handler, seen = _script(_error(500), _error(503), _ok())
    assert _caller(handler, options).post_json(URL, {}, {}) == {"ok": True}
    assert sleeps == [1.0, 2.0]
    assert len(seen) == 3


def test_retries_stop_after_max_attempts(options: Options, sleeps: list[float]) -> None:
    handler, seen = _script(*(_error(529, "Overloaded", "overloaded_error") for _ in range(3)))
    with pytest.raises(LLMUnavailableError) as caught:
        _caller(handler, options).post_json(URL, {}, {})
    assert len(seen) == 3
    assert len(sleeps) == 2
    assert "HTTP 529" in caught.value.message
    assert "overloaded_error" in caught.value.message
    assert "HULANSIAO_ANTHROPIC_BASE_URL" in caught.value.hint


def test_client_errors_are_not_retried(options: Options, sleeps: list[float]) -> None:
    handler, seen = _script(_error(400, "max_tokens too large", "invalid_request_error"))
    with pytest.raises(LLMRequestError):
        _caller(handler, options).post_json(URL, {}, {})
    assert len(seen) == 1
    assert sleeps == []


def test_x_should_retry_false_stops_a_retryable_status(
    options: Options, sleeps: list[float]
) -> None:
    handler, seen = _script(_error(500, **{"x-should-retry": "false"}))
    with pytest.raises(LLMUnavailableError):
        _caller(handler, options).post_json(URL, {}, {})
    assert len(seen) == 1
    assert sleeps == []


def test_a_retry_after_beyond_the_cap_is_raised_instead_of_waited(
    options: Options, sleeps: list[float]
) -> None:
    handler, seen = _script(_error(429, **{"retry-after": "120"}))
    with pytest.raises(LLMRateLimitError) as caught:
        _caller(handler, options).post_json(URL, {}, {})
    assert len(seen) == 1
    assert sleeps == []
    assert "wait 120 s" in caught.value.message
    assert "HULANSIAO_ANTHROPIC_MODEL" in caught.value.hint


def test_the_deadline_stops_retrying() -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    handler, seen = _script(*(_error(503) for _ in range(5)))
    caller = HttpCaller(
        INFO,
        model="model-x",
        key=Secret(KEY),
        error_detail=_detail,
        options=HttpOptions(
            transport=httpx.MockTransport(handler),
            retry=RetryPolicy(max_attempts=5, base_delay_s=4.0, deadline_s=10.0),
            sleep=sleep,
            monotonic=lambda: now[0],
            jitter=lambda: 0.0,
        ),
    )
    with pytest.raises(LLMUnavailableError):
        caller.post_json(URL, {}, {})
    assert slept == [4.0]
    assert len(seen) == 2


def test_connection_failures_are_retried_then_reported(
    options: Options, sleeps: list[float]
) -> None:
    refused = httpx.ConnectError("[Errno 111] Connection refused")
    handler, seen = _script(refused, refused, refused)
    with pytest.raises(LLMUnavailableError) as caught:
        _caller(handler, options).post_json(URL, {}, {})
    assert len(seen) == 3
    assert sleeps == [1.0, 2.0]
    assert "ConnectError" in caught.value.message


def test_read_timeouts_become_timeout_errors(options: Options) -> None:
    slow = httpx.ReadTimeout("timed out")
    handler, _ = _script(slow, slow, slow)
    with pytest.raises(LLMTimeoutError) as caught:
        _caller(handler, options).post_json(URL, {}, {})
    assert "read timeout" in caught.value.message


def test_an_unusable_base_url_is_a_request_error_without_retries(
    options: Options, sleeps: list[float]
) -> None:
    handler, seen = _script(httpx.UnsupportedProtocol("Request URL has an unsupported protocol"))
    with pytest.raises(LLMRequestError) as caught:
        _caller(handler, options).post_json(URL, {}, {})
    assert len(seen) == 1
    assert sleeps == []
    assert "HULANSIAO_ANTHROPIC_BASE_URL" in caught.value.hint


def test_a_non_json_success_body_is_a_response_error(options: Options) -> None:
    handler, _ = _script(httpx.Response(200, text="<html>gateway</html>"))
    with pytest.raises(LLMResponseError):
        _caller(handler, options).post_json(URL, {}, {})


@pytest.mark.parametrize(
    ("status", "detail", "expected"),
    [
        (401, ErrorDetail("invalid x-api-key", "authentication_error"), LLMAuthError),
        (403, ErrorDetail("no access", "permission_error"), LLMAuthError),
        (400, ErrorDetail("API key not valid", "API_KEY_INVALID"), LLMAuthError),
        (402, ErrorDetail("add credits"), LLMQuotaError),
        (429, ErrorDetail("quota", "insufficient_quota"), LLMQuotaError),
        (404, ErrorDetail("model: nope"), LLMModelNotFoundError),
        (413, ErrorDetail("too large", "request_too_large"), LLMRequestError),
        (429, ErrorDetail("slow down"), LLMRateLimitError),
        (408, ErrorDetail("timeout"), LLMTimeoutError),
        (504, ErrorDetail("gateway timeout"), LLMTimeoutError),
        (502, ErrorDetail("bad gateway"), LLMUnavailableError),
        (403, ErrorDetail("flagged", refusal=True), LLMRefusalError),
    ],
)
def test_status_and_code_map_to_actionable_errors(
    status: int, detail: ErrorDetail, expected: type[Exception], options: Options
) -> None:
    handler, _ = _script()
    error = _caller(handler, options).fail(status, detail)
    assert type(error) is expected
    assert error.hint


def test_auth_and_model_hints_name_the_settings_to_check(options: Options) -> None:
    handler, _ = _script()
    caller = _caller(handler, options)
    assert "ANTHROPIC_API_KEY" in caller.fail(401, ErrorDetail()).hint
    assert "HULANSIAO_ANTHROPIC_MODEL" in caller.fail(404, ErrorDetail()).hint


def test_the_key_never_reaches_messages_hints_or_logs(
    options: Options, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    echo = f"Incorrect API key provided: {KEY}"
    handler, _ = _script(_error(429, echo), _error(401, echo, "authentication_error"))
    caller = _caller(handler, options)
    with pytest.raises(LLMAuthError) as caught:
        caller.post_json(URL, {"x-api-key": KEY}, {})
    error = caught.value
    assert caplog.records
    for text in (error.message, error.hint, str(error), repr(error), caplog.text):
        assert KEY not in text
    assert error.to_dict()["code"] == "llm_auth_error"


def test_require_key_names_the_variable_and_rejects_blank_keys() -> None:
    assert require_key(INFO, f"  {KEY} ").reveal() == KEY
    for missing in (None, "", "   "):
        with pytest.raises(ConfigError) as caught:
            require_key(INFO, missing)
        assert "ANTHROPIC_API_KEY" in caught.value.hint


def test_safe_url_drops_credentials_query_and_fragment() -> None:
    url = "https://user:pass@llm.example.test:8443/v1/x?key=abc#frag"
    assert safe_url(url) == "https://llm.example.test:8443/v1/x"
