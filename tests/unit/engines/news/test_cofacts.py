"""Cofacts lookups: the GraphQL request, answer parsing and skip/failure handling."""

from __future__ import annotations

from pathlib import Path

from hulansiao.core.models import ImpactTier, StageStatus
from hulansiao.core.options import COFACTS_APP_ID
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
        {"replyType": kind, "reply": {"id": f"r{n}", "type": kind, "text": f"{kind} 回應"}}
        for n, kind in enumerate(types)
    ]
    return {"score": 3.2, "node": {"id": article_id, "text": text, "articleReplies": replies}}


def _payload(*edges: dict[str, object]) -> dict[str, object]:
    return {"data": {"ListArticles": {"edges": list(edges)}}}


def _ctx(tmp_path: Path, fetcher: AsgiFetcher | None, **options: str) -> EngineContext:
    return EngineContext(workdir=tmp_path, clock=AUDIT_CLOCK, fetcher=fetcher, options=options)


def test_article_url() -> None:
    assert article_url("https://api.cofacts.tw", "abc") == "https://cofacts.tw/article/abc"
    assert article_url(BASE, "abc") == f"{BASE}/article/abc"


def test_parse_hits_rates_by_reply_majority() -> None:
    message = "霧港市政府宣布明年起補助每戶購買家用儲能設備5萬元！趕快轉傳！"
    payload = _payload(
        _edge("a1", message, "RUMOR", "RUMOR", "NOT_RUMOR"),
        _edge("a2", message, "NOT_ARTICLE"),
        _edge("a3", "早安！祝大家週末愉快", "RUMOR"),
        _edge("a4", message),
        {"node": "not an object"},
    )
    hits, errors = parse_hits(payload, _claim(), BASE, _result())
    assert errors == []
    assert [(h.anchor.url, h.rating, h.label) for h in hits] == [
        (f"{BASE}/article/a1", "false", "RUMOR"),
        (f"{BASE}/article/a4", "unanswered", "UNANSWERED"),
    ]
    rumor = hits[0]
    # Replies disagree, so confidence is capped.
    assert rumor.confidence <= 0.6
    assert rumor.anchor.status == 200
    assert rumor.anchor.retrieved_at == AUDIT_CLOCK.now()
    assert rumor.anchor.quote == "RUMOR 回應"
    assert "2 RUMOR" in rumor.summary
    assert "1 NOT_RUMOR" in rumor.summary


def test_parse_hits_reports_graphql_errors_and_survives_garbage() -> None:
    hits, errors = parse_hits({"errors": [{"message": "boom"}, {}]}, _claim(), BASE, _result())
    assert hits == []
    assert errors == ["boom", "unknown error"]
    assert parse_hits(["not", "a", "dict"], _claim(), BASE, _result()) == ([], [])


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


def test_lookup_is_skipped_without_url_app_id_or_fetcher(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    no_app = lookup_cofacts(_ctx(tmp_path, fetcher, **news_options(app_id=None)), [_claim()])
    assert no_app.notices == ["Cofacts lookup skipped: no Cofacts app id (set COFACTS_APP_ID)."]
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
    assert outcome.notices == [
        (
            "Cofacts lookup: 1 of 1 queries failed (The mock answers ListArticles with "
            "filter.moreLikeThis.like only.)."
        )
    ]
