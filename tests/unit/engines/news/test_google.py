"""Google claims:search uses short queries and preserves TFC reviews as unscored leads."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from hulansiao.core.models import ImpactTier, StageStatus
from hulansiao.core.options import GOOGLE_FACTCHECK_API_KEY, service_key
from hulansiao.engines.base import EngineContext
from hulansiao.engines.news_forensics.factcheck import CheckClaim, LookupOutcome
from hulansiao.engines.news_forensics.google import lookup_google
from hulansiao.net.http import HttpFetcher
from hulansiao_testkit.news import AUDIT_CLOCK, MOCK_BASE, AsgiFetcher

BASE = "https://factchecktools.googleapis.com"
SERVICE = service_key("google_factcheck")
KEY = "fictional-query-key"
PUBLISHER = "tfc-taiwan.org.tw"
REPORT = f"https://{PUBLISHER}/fact-check-reports/fictional-storage/"
MOCK_REPORT = f"{MOCK_BASE}/tfc/fact-check-reports/wugang-home-storage-subsidy/"
OPTIONS = {GOOGLE_FACTCHECK_API_KEY: KEY, SERVICE: BASE}
MOCK_OPTIONS = {
    **OPTIONS,
    SERVICE: f"{MOCK_BASE}/google_factcheck",
    service_key("tfc"): f"{MOCK_BASE}/tfc",
}
SUBSIDY = "霧港市政府明年起將補助每戶購買家用儲能設備5萬元"


def _claim(text: str = SUBSIDY) -> CheckClaim:
    return CheckClaim("headline", 0, len(text), text, ImpactTier.CORE_THESIS)


def _payload(*reviews: object, text: str = SUBSIDY) -> dict[str, object]:
    return {"claims": [{"text": text, "claimReview": list(reviews)}]}


def _review(url: str = REPORT, **overrides: object) -> dict[str, object]:
    return {
        "publisher": {"site": PUBLISHER},
        "url": url,
        "reviewDate": "2026-12-22T03:00:00Z",
        "textualRating": "錯誤",
        "languageCode": "zh-TW",
        **overrides,
    }


def _lookup(
    tmp_path: Path, response: httpx.Response | Exception, *, mock: bool = False
) -> LookupOutcome:
    """Inspect the actual HTTP request, with all traffic confined to MockTransport."""
    requests: list[httpx.Request] = []
    options = MOCK_OPTIONS if mock else OPTIONS
    base = options[SERVICE]

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    with HttpFetcher(
        user_agent="test",
        trusted_origins=[base],
        clock=AUDIT_CLOCK,
        transport=httpx.MockTransport(answer),
    ) as fetcher:
        ctx = EngineContext(tmp_path, fetcher=fetcher, options=options, clock=AUDIT_CLOCK)
        outcome = lookup_google(ctx, [_claim()])
    (request,) = requests
    assert request.method == "GET"
    assert request.content == b""
    assert str(request.url).split("?")[0] == f"{base}/v1alpha1/claims:search"
    assert dict(request.url.params) == {
        "query": "霧港市政府 儲能設備",
        "reviewPublisherSiteFilter": PUBLISHER,
        "languageCode": "zh-TW",
        "pageSize": "5",
    }
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)
    assert KEY not in repr(outcome)
    return outcome


def test_preserves_the_review_as_a_lead_without_applying_its_rating(tmp_path: Path) -> None:
    payload = _payload(_review(f"{REPORT}?campaign=private#fragment"))
    outcome = _lookup(tmp_path, httpx.Response(200, json=payload))
    assert outcome.stages[0].status is StageStatus.RAN
    (hit,) = outcome.hits
    assert hit.claim == _claim()
    assert hit.anchor.url == REPORT
    assert hit.anchor.quote == SUBSIDY
    assert hit.anchor.retrieved_at == AUDIT_CLOCK.now()
    assert "2026-12-22" in hit.summary
    assert "private" not in repr(outcome)
    assert hit.label == "錯誤"
    assert hit.rating == "unclear"
    assert hit.confidence == 0


def test_mock_reuses_tfc_pages_and_shares_a_query_across_claims(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    ctx = EngineContext(tmp_path, fetcher=fetcher, options=MOCK_OPTIONS, clock=AUDIT_CLOCK)
    claims = [_claim(), _claim(SUBSIDY.replace("5萬", "4萬"))]
    result = lookup_google(ctx, claims)
    (call,) = fetcher.calls
    assert call.trusted
    assert call.url == f"{MOCK_BASE}/google_factcheck/v1alpha1/claims:search"
    assert [h.claim for h in result.hits] == claims
    assert all(h.anchor.url == MOCK_REPORT and h.rating == "unclear" for h in result.hits)
    assert "霧港市政府" in fetcher.get(MOCK_REPORT).text()
    # The mirror is only valid when both mock services share a base.
    options = {**MOCK_OPTIONS, service_key("tfc"): "https://other.example/tfc"}
    assert not lookup_google(replace(ctx, options=options), [_claim()]).hits


def test_local_mock_respects_credentials_query_and_publisher_filters() -> None:
    fetcher = AsgiFetcher()
    url = f"{MOCK_BASE}/google_factcheck/v1alpha1/claims:search"
    headers = {"x-goog-api-key": KEY}
    params = {"query": "霧港"}
    assert fetcher.get(url, params=params).status == 403
    assert fetcher.get(url, headers=headers).status == 400
    for filt in ({"languageCode": "en"}, {"reviewPublisherSiteFilter": "other.example"}):
        assert fetcher.get(url, headers=headers, params=params | filt).body == b"{}"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"claims": []},
        _payload(_review(), text="山城戲團在碼頭連續演出三天"),
        _payload(_review(publisher={"site": "other.example"})),
        _payload(_review(reviewDate="2026-12-31T03:00:00Z")),
        _payload(_review(MOCK_REPORT)),
        _payload(_review(f"http://{PUBLISHER}/article")),
        _payload(_review(f"https://{PUBLISHER}.other.example/article")),
        _payload(_review(f"https://{PUBLISHER}@other.example/article")),
        _payload(_review(f"https://{PUBLISHER}/")),
        _payload(_review("javascript:alert(1)")),
        _payload(_review("https://[invalid")),
    ],
)
def test_no_eligible_tfc_review_does_not_mean_failure(tmp_path: Path, payload: object) -> None:
    outcome = _lookup(tmp_path, httpx.Response(200, json=payload))
    assert not outcome.hits
    assert outcome.stages[0].status is StageStatus.RAN
    assert "0 related records" in outcome.notices[0]


def test_mock_does_not_accept_arbitrary_paths_on_its_host(tmp_path: Path) -> None:
    payload = _payload(
        _review(f"{MOCK_BASE}/news/articles/report.html"),
        _review(f"{MOCK_BASE}/tfc/fact-check-reports/../unrelated/"),
        _review(f"{MOCK_REPORT}?token=private"),
        _review(MOCK_REPORT),
    )
    outcome = _lookup(tmp_path, httpx.Response(200, json=payload), mock=True)
    assert [h.anchor.url for h in outcome.hits] == [MOCK_REPORT]


@pytest.mark.parametrize(
    "response",
    [
        httpx.ConnectError(KEY),
        httpx.Response(307, headers={"location": "https://other.example/redirect"}),
        httpx.Response(403, json={"error": KEY}),
        httpx.Response(429),
        httpx.Response(503),
        httpx.Response(200, content=b"bad JSON"),
        httpx.Response(200, json={"error": {"message": KEY}}),
        httpx.Response(200, json={"claims": None}),
        httpx.Response(200, json={"claims": [{"text": SUBSIDY}]}),
        httpx.Response(200, json=_payload(None)),
    ],
)
def test_errors_are_reported_once_and_do_not_leak_credentials(
    tmp_path: Path, response: httpx.Response | Exception
) -> None:
    outcome = _lookup(tmp_path, response)
    assert not outcome.hits
    assert outcome.stages[0].status is StageStatus.FAILED
    assert "1 failed" in outcome.notices[0]


def test_not_configured_offline_and_no_keywords_make_no_requests(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    for options in ({SERVICE: BASE}, {GOOGLE_FACTCHECK_API_KEY: KEY}):
        ctx = EngineContext(tmp_path, fetcher=fetcher, options=options)
        assert lookup_google(ctx, [_claim()]).stages[0].status is StageStatus.SKIPPED
    offline = EngineContext(tmp_path, options=OPTIONS)
    assert lookup_google(offline, [_claim()]).stages[0].status is StageStatus.SKIPPED
    ctx = EngineContext(tmp_path, fetcher=fetcher, options=OPTIONS)
    assert lookup_google(ctx, [_claim("123")]).stages[0].status is StageStatus.SKIPPED
    assert fetcher.calls == []
