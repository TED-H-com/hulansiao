"""Opt-in TFC and MyGoPen searches: parsing, rating labels, fallbacks and skips."""

from __future__ import annotations

from pathlib import Path

from starlette.types import Receive, Scope, Send

from hulansiao.core.models import ImpactTier, StageStatus
from hulansiao.engines.base import EngineContext
from hulansiao.engines.news_forensics.factcheck import CheckClaim
from hulansiao.engines.news_forensics.sites import (
    enabled_sites,
    lookup_sites,
    parse_blogger_json,
    parse_rss,
    parse_tfc_json,
)
from hulansiao_testkit.news import AUDIT_CLOCK, MOCK_BASE, AsgiFetcher, mock_app, news_options

SUBSIDY = "霧港市政府明年起將補助每戶購買家用儲能設備5萬元"


def _claim(text: str = SUBSIDY) -> CheckClaim:
    return CheckClaim("body", 0, len(text), text, ImpactTier.QUANTITATIVE_METRIC)


def _ctx(tmp_path: Path, fetcher: AsgiFetcher | None, options: dict[str, str]) -> EngineContext:
    return EngineContext(workdir=tmp_path, clock=AUDIT_CLOCK, fetcher=fetcher, options=options)


def test_enabled_sites() -> None:
    sites, notices = enabled_sites({"factcheck.sites": "MyGoPen, tfc foo"})
    assert sites == ["tfc", "mygopen"]
    assert notices == ["Unknown fact-check site 'foo' ignored (known: tfc, mygopen)."]
    assert enabled_sites({}) == ([], [])


def test_parse_tfc_json() -> None:
    payload = [
        {
            "title": {"rendered": "【錯誤】霧港市補助家用儲能設備&#8220;5萬元&#8221;？"},
            "link": "https://tfc.example/fact-check-reports/a/",
            "excerpt": {"rendered": "<p>市府&#8217;s 回應</p>"},
            "class_list": ["post-1", "fact-check-report-classification-partially-incorrect"],
            "date_gmt": "2026-12-20T02:00:00",
        },
        {
            "title": {"rendered": "霧港捷運通車時程"},
            "link": "https://tfc.example/fact-check-reports/b/",
            "taxonomy_info": {"fact-check-report-classification": [{"label": "正確"}]},
        },
        {"title": {"rendered": "no link"}},
        {"title": "javascript link", "link": "javascript:alert(1)"},
        "not an object",
    ]
    first, second = parse_tfc_json(payload)
    # The classification slug wins over the title prefix.
    assert (first.label, first.excerpt) == ("部分錯誤", "市府’s 回應")
    assert first.title == "【錯誤】霧港市補助家用儲能設備“5萬元”？"
    assert (second.label, second.published) == ("正確", "")
    assert parse_tfc_json({"code": "rest_no_route"}) == []


def test_parse_rss() -> None:
    feed = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>search</title>
<item><title>\xe3\x80\x90\xe9\x8c\xaf\xe8\xaa\xa4\xe3\x80\x91rumour</title>
<link>https://tfc.example/r1/</link><description>&lt;p&gt;text&lt;/p&gt;</description></item>
<item><title>plain</title><link>https://tfc.example/r2/</link>
<category>\xe8\xaa\xa4\xe5\xb0\x8e</category>
<pubDate>Mon, 21 Dec 2026 10:00:00 +0000</pubDate></item>
<item><title>no link</title></item>
</channel></rss>"""
    first, second = parse_rss(feed)
    assert (first.label, first.excerpt) == ("錯誤", "text")
    assert (second.label, second.published) == ("誤導", "Mon, 21 Dec 2026 10:00:00 +0000")


def test_parse_blogger_json() -> None:
    payload = {
        "feed": {
            "entry": [
                {
                    "title": {"$t": "霧港儲能補助？"},
                    "link": [
                        {"rel": "self", "href": "https://blog.example/feeds/1"},
                        {"rel": "alternate", "href": "https://blog.example/2026/12/a.html"},
                    ],
                    "category": [{"term": "能源"}, {"term": "錯誤"}],
                    "summary": {"$t": "摘要"},
                    "published": {"$t": "2026-12-21T10:00:00.000+08:00"},
                },
                {"title": {"$t": "no alternate"}, "link": [{"rel": "self", "href": "x"}]},
            ]
        }
    }
    (record,) = parse_blogger_json(payload)
    assert (record.url, record.label, record.excerpt) == (
        "https://blog.example/2026/12/a.html",
        "錯誤",
        "摘要",
    )
    assert parse_blogger_json({"feed": {}}) == []
    assert parse_blogger_json(None) == []


def test_lookup_both_sites_against_the_mock(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    outcome = lookup_sites(_ctx(tmp_path, fetcher, news_options()), [_claim(), _claim()])
    by_service = {hit.service: hit for hit in outcome.hits}
    assert set(by_service) == {"tfc", "mygopen"}
    tfc = by_service["tfc"]
    assert (tfc.rating, tfc.label) == ("false", "錯誤")
    assert tfc.anchor.url == f"{MOCK_BASE}/tfc/fact-check-reports/wugang-home-storage-subsidy/"
    assert tfc.confidence <= 0.85
    mygopen = by_service["mygopen"]
    assert mygopen.anchor.url == f"{MOCK_BASE}/mygopen/2026/12/wg5000.html"
    # Two claims with the same keywords share one search per site.
    assert len(fetcher.calls) == 2
    assert all(call.trusted and call.method == "GET" for call in fetcher.calls)
    assert [stage.status for stage in outcome.stages] == [StageStatus.RAN, StageStatus.RAN]
    assert outcome.notices == []


def test_tfc_falls_back_to_the_search_feed(tmp_path: Path) -> None:
    mock = mock_app()

    async def no_rest_api(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and "/wp-json/" in scope["path"]:
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await mock(scope, receive, send)

    fetcher = AsgiFetcher(no_rest_api)
    outcome = lookup_sites(_ctx(tmp_path, fetcher, news_options(sites="tfc")), [_claim()])
    assert [call.params.get("feed") for call in fetcher.calls] == [None, "rss2"]
    (hit,) = outcome.hits
    # The feed carries no classification, so the record is a match without a rating.
    assert (hit.service, hit.rating, hit.label) == ("tfc", "unclear", "no rating label")


def test_skips_and_failures(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    off = lookup_sites(_ctx(tmp_path, fetcher, news_options(sites="")), [_claim()])
    assert off.notices == []
    assert [s.status for s in off.stages] == [StageStatus.SKIPPED, StageStatus.SKIPPED]
    offline = lookup_sites(_ctx(tmp_path, None, news_options()), [_claim()])
    assert offline.notices == [
        (
            "Taiwan FactCheck Center search skipped: offline or no Taiwan FactCheck Center "
            "URL configured."
        ),
        "MyGoPen search skipped: offline or no MyGoPen URL configured.",
    ]
    assert fetcher.calls == []
    broken = lookup_sites(
        _ctx(tmp_path, fetcher, news_options(base=f"{MOCK_BASE}/missing", sites="mygopen")),
        [_claim()],
    )
    assert broken.hits == []
    assert broken.stages[1].status is StageStatus.FAILED
    assert broken.notices == [
        "MyGoPen search: 1 of 1 queries failed (MyGoPen search answered HTTP 404)."
    ]
