"""The optional vTaiwan client sends one claim and only returns source links for review."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from hulansiao.core.models import ImpactTier, StageStatus
from hulansiao.core.options import service_key
from hulansiao.engines.base import EngineContext
from hulansiao.engines.news_forensics.factcheck import CheckClaim, LookupOutcome
from hulansiao.engines.news_forensics.vtaiwan import lookup_vtaiwan
from hulansiao.net.http import HttpFetcher
from hulansiao_testkit.news import AUDIT_CLOCK, MOCK_BASE, AsgiFetcher, news_options

BASE = "https://fact-check.test/api"
OPTIONS = {service_key("vtaiwan"): BASE}
CLAIM = "霧港市政府明年起將補助每戶購買家用儲能設備5萬元"
ARTICLE = "https://cofacts.tw/article/test-001"
SECOND = "https://cofacts.tw/article/test_002"


def _claim(text: str = CLAIM) -> CheckClaim:
    return CheckClaim("headline", 0, len(text), text, ImpactTier.CORE_THESIS)


def _check(url: str, kind: str = "cofacts_human") -> dict[str, str]:
    return {
        "type": kind,
        "text": "unsourced reply",
        "url": url,
        "reference_url": "https://untrusted.example/claim",
    }


def _payload(*records: object, **overrides: object) -> dict[str, object]:
    return {
        "text": CLAIM,
        "status": "completed",
        "meta": {"no_relevant_evidence": not records},
        "related_checks": list(records),
        "feedback": "unsourced feedback",
        "verdict": "mostly_supported",
        "confidence": 0.4,
        **overrides,
    }


def _lookup(tmp_path: Path, response: httpx.Response | Exception) -> LookupOutcome:
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    with HttpFetcher(
        user_agent="test", trusted_origins=[BASE], transport=httpx.MockTransport(answer)
    ) as fetcher:
        ctx = EngineContext(workdir=tmp_path, fetcher=fetcher, clock=AUDIT_CLOCK, options=OPTIONS)
        outcome = lookup_vtaiwan(ctx, [_claim(), _claim("另一項主張")])
    (request,) = requests
    assert request.method == "POST"
    assert str(request.url) == f"{BASE}/fact-check"
    assert json.loads(request.content) == {"text": CLAIM}
    assert not {"authorization", "payment-signature", "x-payment"} & set(request.headers)
    assert not outcome.hits
    assert "unsourced" not in str(outcome)
    assert "mostly_supported" not in str(outcome)
    assert "untrusted.example" not in str(outcome)
    return outcome


def test_related_links_are_unique_labelled_limited_and_unscored(tmp_path: Path) -> None:
    payload = _payload(
        _check(ARTICLE, "cofacts_ai"),
        _check(SECOND, "cofacts_ai"),
        _check(ARTICLE),
        _check(ARTICLE),
        status="partial",
    )
    result = _lookup(tmp_path, httpx.Response(200, json=payload))
    assert result.stages[0].status is StageStatus.RAN
    note, community, ai = result.notices
    assert "partial" in note
    assert "unscored" in note
    assert "community reply" in community
    assert community.endswith(ARTICLE)
    assert "AI reply" in ai
    assert ai.endswith(SECOND)
    many = _payload(*(_check(f"{ARTICLE}-{i}") for i in range(15)))
    clipped = _lookup(tmp_path, httpx.Response(200, json=many))
    assert len(clipped.notices) == 4


def test_no_relevant_evidence_does_not_relay_the_model_estimate(tmp_path: Path) -> None:
    result = _lookup(tmp_path, httpx.Response(200, json=_payload()))
    assert result.stages[0].status is StageStatus.RAN
    assert "no relevant evidence" in result.notices[0]


def test_local_mock_links_open_fictional_replies_on_the_same_server(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    options = {**news_options(), service_key("vtaiwan"): f"{MOCK_BASE}/vtaiwan"}
    ctx = EngineContext(tmp_path, fetcher=fetcher, options=options, clock=AUDIT_CLOCK)
    result = lookup_vtaiwan(ctx, [_claim()])
    (call,) = fetcher.calls
    assert call.trusted
    assert call.url == f"{MOCK_BASE}/vtaiwan/fact-check"
    assert result.stages[0].status is StageStatus.RAN
    _, source = result.notices
    url = source.rsplit(" ", 1)[1]
    assert url == f"{MOCK_BASE}/cofacts/article/mk7e2qz0a1b3c"
    assert "市府已澄清" in fetcher.get(url).text()
    missing = lookup_vtaiwan(ctx, [_claim("紫澄樂團發行第三張專輯")])
    assert "no relevant evidence" in missing.notices[0]
    assert fetcher.post(call.url, json_body={"text": "  "}).status == 400


def test_rejects_unknown_checks_and_noncanonical_urls(tmp_path: Path) -> None:
    payload = _payload(
        None,
        _check("javascript:alert(1)"),
        _check("https://cofacts.tw@untrusted.example/article/one"),
        _check("https://cofacts.tw/article/../one"),
        _check(ARTICLE + "?token=sensitive"),
        _check(ARTICLE + "\n"),
        _check(ARTICLE, "unknown"),
        {**_check(ARTICLE), "text": ""},
    )
    result = _lookup(tmp_path, httpx.Response(200, json=payload))
    assert result.stages[0].status is StageStatus.FAILED
    assert "https://" not in str(result)


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (httpx.Response(402, json={"error": "unsourced"}), "payment required"),
        (httpx.Response(429), "HTTP 429"),
        (httpx.Response(503), "HTTP 503"),
        (httpx.Response(307, headers={"location": "/api/demo"}), "request failed"),
        (httpx.ConnectError("unsourced"), "request failed"),
        (httpx.Response(200, content=b"bad"), "invalid JSON"),
        (httpx.Response(200, json=_payload(status="blocked")), "blocked"),
        (httpx.Response(200, json=_payload(status="unknown")), "invalid fact-check"),
        (httpx.Response(200, json=_payload(_check(ARTICLE), text="different")), "did not match"),
        (httpx.Response(200, json=_payload(related_checks=True)), "invalid fact-check"),
        (httpx.Response(200, json=_payload(meta=None)), "invalid fact-check"),
    ],
)
def test_failure_is_visible_without_replaying(
    tmp_path: Path, response: httpx.Response | Exception, reason: str
) -> None:
    result = _lookup(tmp_path, response)
    assert result.stages[0].status is StageStatus.FAILED
    assert reason in result.notices[0]


def test_offline_unconfigured_and_missing_or_long_claims_are_skipped(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    assert (
        lookup_vtaiwan(EngineContext(tmp_path, options=OPTIONS), [_claim()]).stages[0].status
        is StageStatus.SKIPPED
    )
    assert (
        lookup_vtaiwan(EngineContext(tmp_path, fetcher=fetcher), [_claim()]).stages[0].status
        is StageStatus.SKIPPED
    )
    ctx = EngineContext(tmp_path, fetcher=fetcher, options=OPTIONS)
    for claims in ([], [_claim("  ")], [_claim("文" * 1001)]):
        assert lookup_vtaiwan(ctx, claims).stages[0].status is StageStatus.SKIPPED
    assert not fetcher.calls
