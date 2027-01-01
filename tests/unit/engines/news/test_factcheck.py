"""Claim selection, keyword queries and how fact-check matches become findings."""

from __future__ import annotations

from collections.abc import Sequence

from hulansiao.core.models import (
    Basis,
    ExternalSourceAnchor,
    FindingTag,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.engines.claim_queries import keywords
from hulansiao.engines.news_forensics.article import (
    Article,
    decode_html,
    extract_article,
)
from hulansiao.engines.news_forensics.factcheck import (
    CheckClaim,
    Hit,
    Rating,
    claim_overlap,
    factcheck_findings,
    select_claims,
)
from hulansiao_testkit.news import AUDIT_CLOCK, FIXTURE, alignment, news_page

LIMIT = 200_000


def _fixture() -> Article:
    return extract_article(decode_html(FIXTURE.read_bytes()), max_chars=LIMIT)


def _subsidy_claim(article: Article) -> CheckClaim:
    return next(c for c in select_claims(article) if "家用儲能設備5萬元" in c.text)


def _hit(claim: CheckClaim, service: str, rating: Rating, url: str) -> Hit:
    return Hit(
        service=service,
        claim=claim,
        rating=rating,
        label={"false": "RUMOR", "true": "NOT_RUMOR"}.get(rating, "部分錯誤"),
        overlap=0.8,
        confidence=0.85,
        anchor=ExternalSourceAnchor(
            url=url,
            source=service,
            retrieved_at=AUDIT_CLOCK.now(),
            status=200,
            quote="紀錄內容",
        ),
        summary=f"{service} record",
        record_text="紀錄內容",
    )


def test_select_claims_from_the_fixture() -> None:
    article = _fixture()
    claims = select_claims(article)
    assert claims[0].document == "headline"
    assert claims[0].impact is ImpactTier.CORE_THESIS
    body = claims[1:]
    assert 1 <= len(body) <= 4
    for claim in body:
        assert claim.document == "body"
        assert article.body[claim.start : claim.end] == claim.text
        assert claim.anchor() == TextSpanAnchor(
            document="body", start=claim.start, end=claim.end, quote=claim.text
        )
    # The dateline 【霧港晚報記者林子晴／霧港報導】 is not part of any claim.
    assert not any(c.text.startswith("【") for c in body)
    subsidy = _subsidy_claim(article)
    assert subsidy.text.startswith("霧港市政府明年起將補助")


def test_keywords() -> None:
    assert keywords("霧港市政府明年起將補助每戶購買家用儲能設備5萬元") == "霧港市政府 儲能設備"
    assert keywords("Lumen Harbor Ferries will convert three routes to electric boats") == (
        "Lumen Harbor"
    )
    assert keywords("的了在") == ""


def test_claim_overlap_uses_the_best_clause() -> None:
    record = "霧港市政府宣布明年起補助每戶購買家用儲能設備5萬元！名額有限，趕快轉傳給親友！"
    claim = (
        "霧港市政府明年起將補助每戶購買家用儲能設備5萬元，申請期限至明年6月底，相關細則將另行公告"
    )
    assert claim_overlap(claim, record) >= 0.6
    assert claim_overlap("霧港捷運環狀線第二階段明年通車", record) < 0.3


def test_rumor_match_becomes_a_contradiction_with_attribution() -> None:
    article = _fixture()
    claim = _subsidy_claim(article)
    hits = [
        _hit(claim, "cofacts", "false", "https://cofacts.example/article/1"),
        _hit(claim, "mygopen", "misleading", "https://mygopen.example/1.html"),
    ]
    findings, notices = factcheck_findings(article, hits)
    assert notices == []
    (finding,) = findings
    assert finding.verdict is Verdict.CONTRADICTED_BY_SOURCE
    assert finding.basis is Basis.EXTERNAL_LOOKUP
    assert finding.tags == (FindingTag.FACT_CHECKED_CLAIM,)
    assert [a.url for a in finding.evidence if isinstance(a, ExternalSourceAnchor)] == [
        "https://cofacts.example/article/1",
        "https://mygopen.example/1.html",
    ]
    assert "Cofacts, CC BY-SA 4.0" in finding.explanation
    assert "Other matching records: MyGoPen rated partly false" in finding.explanation
    claim_anchor = finding.claim.anchors[0]
    assert isinstance(claim_anchor, TextSpanAnchor)
    assert claim_anchor.quote == claim.text
    relations = [pair["relation"] for pair in alignment(finding)]
    assert relations == ["CONTRADICTS", "PARTIAL"]


def test_conflicting_ratings_require_manual_review() -> None:
    article = _fixture()
    claim = _subsidy_claim(article)
    hits = [
        _hit(claim, "tfc", "false", "https://tfc.example/1/"),
        _hit(claim, "cofacts", "true", "https://cofacts.example/article/2"),
    ]
    findings, notices = factcheck_findings(article, hits)
    assert not findings
    assert "Conflicting fact-check ratings" in notices[0]
    assert all(hit.anchor.url in notices[0] for hit in hits)


def test_accurate_and_unrated_matches() -> None:
    article = _fixture()
    claim = _subsidy_claim(article)
    (verified,) = factcheck_findings(
        article, [_hit(claim, "cofacts", "true", "https://cofacts.example/article/3")]
    )[0]
    assert verified.verdict is Verdict.VERIFIED
    findings, notices = factcheck_findings(
        article, [_hit(claim, "tfc", "unclear", "https://tfc.example/2/")]
    )
    assert findings == []
    assert notices[0].startswith("Taiwan FactCheck Center: a record similar to")
    assert "no finding raised" in notices[0]


def _page(paragraphs: Sequence[str]) -> Article:
    return extract_article(news_page("霧港儲能補助？", paragraphs), max_chars=LIMIT)


def test_article_that_debunks_the_rumour_gets_a_notice() -> None:
    article = _page(
        [
            "網傳霧港市政府明年起將補助每戶購買家用儲能設備5萬元，市府今日澄清並無此項計畫。",
        ]
    )
    claim = next(c for c in select_claims(article) if c.document == "body")
    findings, notices = factcheck_findings(
        article, [_hit(claim, "cofacts", "false", "https://cofacts.example/article/1")]
    )
    assert findings == []
    assert "frames" in notices[0]
    assert "「澄清」" in notices[0]
