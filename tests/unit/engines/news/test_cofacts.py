"""Cofacts lookups: the GraphQL request, answer parsing and skip/failure handling."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

from hulansiao.core.models import ImpactTier, StageStatus
from hulansiao.core.options import COFACTS_APP_ID, COFACTS_APP_SECRET
from hulansiao.core.ports import FetchResult
from hulansiao.engines.base import EngineContext
from hulansiao.engines.news_forensics.cofacts import (
    QUERY,
    article_url,
    lookup_cofacts,
    parse_hits,
)
from hulansiao.engines.news_forensics.factcheck import CheckClaim
from hulansiao_testkit.news import APP_ID, AUDIT_CLOCK, MOCK_BASE, AsgiFetcher, news_options

SUBSIDY = "霧港市政府明年起將補助每戶購買家用儲能設備5萬元"
BASE = f"{MOCK_BASE}/cofacts"


def _claim(text: str = SUBSIDY) -> CheckClaim:
    return CheckClaim("body", 10, 10 + len(text), text, ImpactTier.QUANTITATIVE_METRIC)


def _result(status: int = 200) -> FetchResult:
    return FetchResult(
        url=f"{BASE}/graphql",
        status=status,
        headers={"content-type": "application/json"},
        body=b"{}",
        retrieved_at=AUDIT_CLOCK.now(),
    )


def _edge(article_id: str, text: str, *types: str) -> dict[str, object]:
    replies = [
        {"replyType": kind, "reply": {"status": "NORMAL", "type": kind, "text": f"{kind} 回應"}}
        for kind in types
    ]
    return {"score": 3.2, "node": {"id": article_id, "text": text, "articleReplies": replies}}


def _payload(*edges: dict[str, object]) -> dict[str, object]:
    return {"data": {"ListArticles": {"edges": list(edges)}}}


def _ctx(tmp_path: Path, fetcher: AsgiFetcher | None, **options: str) -> EngineContext:
    return EngineContext(workdir=tmp_path, clock=AUDIT_CLOCK, fetcher=fetcher, options=options)


def test_article_url() -> None:
    assert article_url("https://api.cofacts.tw", "abc") == "https://cofacts.tw/article/abc"
    assert article_url(BASE, "abc") == f"{BASE}/article/abc"


def test_conflicting_replies_are_review_only_even_if_one_side_has_a_majority() -> None:
    message = "霧港市政府宣布明年起補助每戶購買家用儲能設備5萬元！趕快轉傳！"
    payload = _payload(
        _edge("a1", message, "RUMOR", "RUMOR", "NOT_RUMOR"),
        _edge("a2", message, "NOT_ARTICLE"),
        _edge("a3", "早安！祝大家週末愉快", "RUMOR"),
        _edge("a4", message),
    )
    hits, errors = parse_hits(payload, _claim(), BASE, _result())
    assert errors == []
    assert [(h.anchor.url, h.rating, h.label) for h in hits] == [
        (f"{BASE}/article/a1", "unclear", "UNCLEAR"),
        (f"{BASE}/article/a4", "unanswered", "UNANSWERED"),
    ]
    rumor = hits[0]
    # Replies disagree, so confidence is capped.
    assert rumor.confidence <= 0.6
    assert rumor.anchor.status == 200
    assert rumor.anchor.retrieved_at == AUDIT_CLOCK.now()
    assert rumor.anchor.quote == message
    assert "2 RUMOR" in rumor.summary
    assert "1 NOT_RUMOR" in rumor.summary


@pytest.mark.parametrize(
    "payload",
    [
        ["not", "a", "dict"],
        {"data": {"ListArticles": None}},
        _payload({"node": "not an object"}),
        _payload(_edge("../unrelated", SUBSIDY, "RUMOR")),
        _payload(_edge("a1", SUBSIDY, "RUMOR")) | {"errors": [{"message": "boom"}, {}]},
    ],
)
def test_malformed_or_partial_graphql_answers_fail_once(payload: object) -> None:
    hits, errors = parse_hits(payload, _claim(), BASE, _result())
    assert not hits
    assert len(errors) == 1


@pytest.mark.parametrize(
    "message",
    [
        SUBSIDY.replace("5萬", "6萬"),
        SUBSIDY.replace("5萬", "5千"),
        SUBSIDY.replace("將", "不會"),
        SUBSIDY.replace("將", "沒有"),
        SUBSIDY.replace("明年", "去年"),
    ],
)
def test_similar_message_with_different_claim_is_review_only(message: str) -> None:
    hits, errors = parse_hits(_payload(_edge("a1", message, "RUMOR")), _claim(), BASE, _result())
    assert not errors
    assert [h.rating for h in hits] == ["unclear"]
    assert hits[0].anchor.url == f"{BASE}/article/a1"


def test_only_a_visible_reply_counts() -> None:
    replies = [
        {"replyType": "RUMOR", "reply": None},
        {"reply": {"status": "BLOCKED", "type": "RUMOR", "text": "下架"}},
        {"reply": {"status": "NORMAL", "type": "RUMOR", "text": None}},
        {"reply": {"status": "NORMAL", "type": "NOT_RUMOR", "text": "已公布"}},
    ]
    node = {"id": "normal_1", "text": SUBSIDY.replace("5", "５"), "articleReplies": replies}
    hits, _ = parse_hits(_payload({"node": node}), _claim(), BASE, _result())
    (hit,) = hits
    assert hit.rating == "true"
    assert hit.anchor.quote == "已公布"


def test_lookup_against_the_mock(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    ctx = _ctx(tmp_path, fetcher, **news_options(sites=""))
    outcome = lookup_cofacts(ctx, [_claim()])
    (call,) = fetcher.calls
    assert (call.method, call.url, call.trusted) == ("POST", f"{BASE}/graphql", True)
    assert call.headers["x-app-id"] == APP_ID
    assert isinstance(call.json_body, dict)
    assert call.json_body["query"] == QUERY
    assert call.json_body["variables"] == {"text": SUBSIDY, "first": 5}
    (hit,) = outcome.hits
    assert hit.rating == "false"
    assert hit.anchor.url == f"{BASE}/article/mk7e2qz0a1b3c"
    assert hit.anchor.quote is not None
    assert "未公布此項補助" in hit.anchor.quote
    (stage,) = outcome.stages
    assert stage.status is StageStatus.RAN
    assert outcome.notices == []


def test_server_credential_takes_precedence(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    opts = news_options() | {COFACTS_APP_SECRET: "fictional-secret"}
    result = lookup_cofacts(_ctx(tmp_path, fetcher, **opts), [_claim()])
    (call,) = fetcher.calls
    assert call.headers["x-app-secret"] == "fictional-secret"
    assert "x-app-id" not in call.headers
    assert "fictional-secret" not in repr((result, call.json_body, call.url))
    assert result.hits[0].rating == "false"
    assert "statuses: [NORMAL]" in QUERY
    assert "NOT_RUMOR" not in result.hits[0].summary


def test_no_match_is_distinct_from_a_failed_or_skipped_lookup(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    ctx = _ctx(tmp_path, fetcher, **news_options())
    result = lookup_cofacts(ctx, [_claim("Coppercloud ferry ridership doubled in May")])
    assert not result.hits
    assert result.stages[0].status is StageStatus.RAN
    assert "0 matching messages" in result.stages[0].detail
    assert "no close matches" in result.notices[0]


def test_multiple_graphql_errors_count_once_and_do_not_echo_credentials(tmp_path: Path) -> None:
    async def answer(request: Request) -> JSONResponse:
        error = {"message": request.headers["x-app-secret"]}
        body = (await request.json())["variables"]["text"]
        payload = _payload(_edge("a1", SUBSIDY, "RUMOR"))
        if body != SUBSIDY:
            payload["errors"] = [error, error]
        return JSONResponse(payload)

    fetcher = AsgiFetcher(Router([Route("/cofacts/graphql", answer, methods=["POST"])]))
    opts = news_options(app_id=None) | {COFACTS_APP_SECRET: "fictional-secret"}
    result = lookup_cofacts(_ctx(tmp_path, fetcher, **opts), [_claim(), _claim("另一則訊息")])
    assert len(result.hits) == 1
    assert result.stages[0].status is StageStatus.RAN
    assert "1 of 2 queries failed" in result.notices[0]
    assert "fictional-secret" not in repr(result)


def test_lookup_is_skipped_without_url_app_id_or_fetcher(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    no_app = lookup_cofacts(_ctx(tmp_path, fetcher, **news_options(app_id=None)), [_claim()])
    assert no_app.notices == ["Cofacts lookup skipped: set COFACTS_APP_SECRET or COFACTS_APP_ID."]
    assert no_app.stages[0].status is StageStatus.SKIPPED
    offline = lookup_cofacts(_ctx(tmp_path, None, **news_options()), [_claim()])
    assert offline.stages[0].status is StageStatus.SKIPPED
    no_url = lookup_cofacts(_ctx(tmp_path, fetcher, **{COFACTS_APP_ID: APP_ID}), [_claim()])
    assert "no Cofacts URL" in no_url.notices[0]
    assert fetcher.calls == []


def test_failed_queries_are_notices(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    options = news_options(base=f"{MOCK_BASE}/missing")
    outcome = lookup_cofacts(
        _ctx(tmp_path, fetcher, **options), [_claim(), _claim("另一則訊息內容")]
    )
    assert outcome.hits == []
    (stage,) = outcome.stages
    assert stage.status is StageStatus.FAILED
    assert outcome.notices == ["Cofacts lookup: 2 of 2 queries failed (HTTP 404)."]


def test_graphql_errors_from_the_mock_are_reported(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    ctx = _ctx(tmp_path, fetcher, **news_options())
    outcome = lookup_cofacts(ctx, [CheckClaim("headline", 0, 2, "  ", ImpactTier.CORE_THESIS)])
    # A blank "like" text is an execution error in a 200 answer, not an HTTP error.
    assert outcome.hits == []
    assert outcome.stages[0].status is StageStatus.FAILED
    assert outcome.notices == ["Cofacts lookup: 1 of 1 queries failed (GraphQL error)."]
