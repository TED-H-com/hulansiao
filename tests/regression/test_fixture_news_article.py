"""Regression: the fictional 霧港晚報 article through the whole audit pipeline, with the
fact-check services and the page itself answered by the Local Mock Upstream in process.

The fixture is built so that each detector has exactly one thing to find:

* the headline says 訂單暴增3倍; the body says orders are 1.5倍 of the same period last year;
* the headline says 明年登陸歐洲; the body says the company 可能 enters Europe next year;
* paragraphs 2 and 4 give 前三季營收 as 8.2億元 and 6.4億元;
* paragraph 5 repeats a subsidy claim that the mock Cofacts, TFC and MyGoPen rate false.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hulansiao.core.models import (
    AuditReport,
    Basis,
    ExternalSourceAnchor,
    FileLinesAnchor,
    Finding,
    FindingTag,
    StageStatus,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.engines.news_forensics.article import decode_html, extract_article
from hulansiao.mock_upstream.news import article_bytes
from hulansiao.service.audit import Adapters, AuditService
from hulansiao_testkit.news import (
    ARTICLE_SLUG,
    ARTICLE_URL,
    AUDIT_CLOCK,
    FIXTURE,
    MOCK_BASE,
    AsgiFetcher,
    alignment,
    news_options,
    write_mbfc_csv,
)

RATED_HOSTS = (
    ("Mock Upstream", "mock-upstream.test", "Mixed", "Medium Credibility", "", "", "", ""),
    ("Wugang Evening", "wugang-evening.example", "Low", "Low Credibility", "", "", "", ""),
)


def _audit(raw: str, tmp_path: Path, fetcher: AsgiFetcher) -> AuditReport:
    ratings = write_mbfc_csv(tmp_path / "ratings.csv", RATED_HOSTS)
    service = AuditService(
        clock=AUDIT_CLOCK,
        options=news_options(mbfc_csv=ratings),
        adapters=Adapters(fetcher=fetcher),
    )
    return service.audit(raw, base_dir=tmp_path)


def _one(report: AuditReport, detector: str) -> Finding:
    found = [f for f in report.findings if f.detector == detector]
    assert len(found) == 1, [f.title for f in found]
    return found[0]


def _check_text_anchors(report: AuditReport) -> None:
    article = extract_article(decode_html(FIXTURE.read_bytes()), max_chars=2_000_000)
    documents = {"headline": article.headline, "body": article.body}
    for finding in report.findings:
        assert finding.evidence, finding.detector
        for anchor in (*finding.evidence, *finding.claim.anchors):
            if isinstance(anchor, TextSpanAnchor):
                assert documents[anchor.document][anchor.start : anchor.end] == anchor.quote


def test_mock_serves_the_fixture_bytes() -> None:
    assert article_bytes(ARTICLE_SLUG) == FIXTURE.read_bytes()


def test_url_audit_against_the_mock(tmp_path: Path) -> None:
    fetcher = AsgiFetcher()
    report = _audit(ARTICLE_URL, tmp_path, fetcher)
    assert report.title == "霧港新能源訂單暴增3倍 明年登陸歐洲"
    assert {f.detector for f in report.findings} == {
        "news.headline_number",
        "news.headline_hedge",
        "news.internal_contradiction",
        "news.fact_check",
    }
    _check_text_anchors(report)

    number = _one(report, "news.headline_number")
    assert (number.verdict, number.basis) == (Verdict.INTERNAL_CONTRADICTION, Basis.DETERMINISTIC)
    assert FindingTag.HEADLINE_BODY_MISMATCH in number.tags

    hedge = _one(report, "news.headline_hedge")
    assert hedge.basis is Basis.PROBABILISTIC
    assert hedge.confidence <= 0.85

    conflict = _one(report, "news.internal_contradiction")
    assert conflict.basis is Basis.DETERMINISTIC
    assert [pair["relation"] for pair in alignment(conflict)] == ["CONTRADICTS"]

    checked = _one(report, "news.fact_check")
    assert checked.verdict is Verdict.CONTRADICTED_BY_SOURCE
    assert checked.basis is Basis.EXTERNAL_LOOKUP
    assert checked.tags == (FindingTag.FACT_CHECKED_CLAIM,)
    external = [a for a in checked.evidence if isinstance(a, ExternalSourceAnchor)]
    assert [a.url for a in external] == [
        f"{MOCK_BASE}/cofacts/article/mk7e2qz0a1b3c",
        f"{MOCK_BASE}/tfc/fact-check-reports/wugang-home-storage-subsidy/",
        f"{MOCK_BASE}/mygopen/2026/12/wg5000.html",
    ]
    for anchor in external:
        assert anchor.status == 200
        assert anchor.retrieved_at == AUDIT_CLOCK.now()
    assert "Cofacts, CC BY-SA 4.0" in checked.explanation

    # The page came from the user (untrusted); the configured services are trusted.
    page_calls = [c for c in fetcher.calls if c.url == ARTICLE_URL]
    assert [c.trusted for c in page_calls] == [False]
    assert all(c.trusted for c in fetcher.calls if c.url != ARTICLE_URL)

    # The fetched host is rated MEDIUM: a notice, not a finding.
    assert any(
        n.startswith("Source credibility: Mock Upstream in the supplied MBFC CSV")
        for n in report.notices
    )
    stages = {s.name: s.status for s in report.stages}
    for name in ("news.credibility", "news.cofacts", "news.tfc", "news.mygopen"):
        assert stages[name] is StageStatus.RAN
    assert report.score.value > 0


def test_saved_file_rates_the_declared_outlet(tmp_path: Path) -> None:
    saved = tmp_path / "article.html"
    saved.write_bytes(FIXTURE.read_bytes())
    report = _audit("article.html", tmp_path, AsgiFetcher())
    credibility = _one(report, "news.source_credibility")
    assert credibility.tags == (FindingTag.LOW_CREDIBILITY_SOURCE,)
    assert credibility.basis is Basis.PROBABILISTIC
    (anchor,) = credibility.evidence
    assert isinstance(anchor, FileLinesAnchor)
    assert (anchor.path, anchor.line_start) == ("ratings.csv", 3)
    assert "declares its address" in credibility.explanation
    assert "news.fact_check" in {f.detector for f in report.findings}


@pytest.mark.parametrize("missing", ["app_id", "sites"])
def test_lookups_degrade_to_notices(tmp_path: Path, missing: str) -> None:
    options = news_options(app_id=None) if missing == "app_id" else news_options(sites="")
    service = AuditService(
        clock=AUDIT_CLOCK, options=options, adapters=Adapters(fetcher=AsgiFetcher())
    )
    report = service.audit(ARTICLE_URL)
    stages = {s.name: s.status for s in report.stages}
    if missing == "app_id":
        assert stages["news.cofacts"] is StageStatus.SKIPPED
        assert "Cofacts lookup skipped: set COFACTS_APP_SECRET or COFACTS_APP_ID." in report.notices
        # TFC and MyGoPen still rate the subsidy claim false.
        assert _one(report, "news.fact_check").verdict is Verdict.CONTRADICTED_BY_SOURCE
    else:
        assert stages["news.tfc"] is StageStatus.SKIPPED
        assert stages["news.mygopen"] is StageStatus.SKIPPED
        checked = _one(report, "news.fact_check")
        assert [a.source for a in checked.evidence if isinstance(a, ExternalSourceAnchor)] == [
            "cofacts"
        ]
