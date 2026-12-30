"""Headline versus body: figures (deterministic), hedges, absolutes and quotes (lexical)."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from hulansiao.core.models import (
    Basis,
    Finding,
    FindingTag,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.engines.news_forensics.article import Article, decode_html, extract_article
from hulansiao.engines.news_forensics.facts import body_figures, headline_figures
from hulansiao.engines.news_forensics.headline import (
    ABSOLUTE,
    HEDGE,
    NUMBER,
    QUOTE,
    headline_clauses,
    headline_findings,
    same_speaker,
)
from hulansiao_testkit.news import FIXTURE, alignment, news_page

LIMIT = 200_000
ORDERS = "霧港新能源今年前三季營收為8.2億元，毛利率約31%。"
QUALITY = "霧港新能源董事長宋柏翰表示：「我們不會為了衝規模而犧牲品質。」"


def _article(headline: str, paragraphs: Sequence[str]) -> Article:
    return extract_article(news_page(headline, paragraphs), max_chars=LIMIT)


def _findings(article: Article, detector: str | None = None) -> list[Finding]:
    found = headline_findings(article, headline_figures(article), body_figures(article))
    return [f for f in found if detector is None or f.detector == detector]


def _spans(article: Article, finding: Finding) -> list[TextSpanAnchor]:
    """Every evidence span, checked verbatim against the document it points into."""
    spans = [a for a in finding.evidence if isinstance(a, TextSpanAnchor)]
    for anchor in spans:
        text = article.headline if anchor.document == "headline" else article.body
        assert text[anchor.start : anchor.end] == anchor.quote
    return spans


def test_fixture_headline_inflates_the_body_figure() -> None:
    article = extract_article(decode_html(FIXTURE.read_bytes()), max_chars=LIMIT)
    (finding,) = _findings(article, NUMBER)
    assert finding.title == "Headline figure larger than in the body"
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.confidence == 0.9
    assert finding.claim.impact is ImpactTier.CORE_THESIS
    assert set(finding.tags) == {FindingTag.HEADLINE_BODY_MISMATCH, FindingTag.OVERCLAIM}
    head, body = _spans(article, finding)
    assert (head.document, head.quote) == ("headline", "3倍")
    assert body.document == "body"
    assert "1.5倍" in body.quote
    assert "「3倍」 for 「訂單」" in finding.explanation
    (pair,) = alignment(finding)
    assert pair["relation"] == "CONTRADICTS"
    assert pair["conflict_type"] == "NUMERIC"
    assert pair["normalized"]["period"] == "2026 M1-9"


def test_fixture_headline_drops_the_hedge() -> None:
    article = extract_article(decode_html(FIXTURE.read_bytes()), max_chars=LIMIT)
    (finding,) = _findings(article, HEDGE)
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence <= 0.85
    head, body = _spans(article, finding)
    assert head.quote == "明年登陸歐洲"
    assert "可能於明年下半年進軍歐洲市場" in body.quote
    assert "「可能」" in finding.explanation


def test_derived_change_supports_the_headline() -> None:
    article = _article(
        "霧港新能源營收成長28%", ["霧港新能源今年前三季營收由去年同期的6.4億元增至8.2億元。"]
    )
    assert _findings(article, NUMBER) == []


def test_headline_figure_missing_from_the_body() -> None:
    article = _article("霧港新能源員工擴增至500人", [ORDERS])
    (finding,) = _findings(article, NUMBER)
    assert finding.title == "Headline figure not stated in the body"
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.basis is Basis.DETERMINISTIC
    assert _spans(article, finding)[0].quote == "500人"


@pytest.mark.parametrize(
    ("headline", "body"),
    [
        ("松丘食品去年營收 3.5 億元", "松丘食品今（28）日公布自結財報，2025 年營收 3億5,000萬元。"),
        ("松丘食品去年營收 3億5,000萬元", "松丘食品今（28）日公布自結財報，2025 年營收 3.5 億元。"),
        ("松丘食品 11 月營收 3.5 億元", "松丘食品 11 月自結營收 3億4,876萬元，創下新高。"),
        ("明年總預算 2.88 兆元", "行政院今（28）日通過明年度總預算案，歲出規模 2兆8,800億元。"),
        ("霧港新能源砸2千億元擴廠", "霧港新能源今（28）日宣布，將投資 2,000 億元擴建新廠。"),
    ],
)
def test_compound_amount_supports_the_same_figure(headline: str, body: str) -> None:
    # 3億5,000萬元 is one amount (3.5億), not 3億 followed by 5,000萬.
    assert _findings(_article(headline, [body]), NUMBER) == []


def test_smaller_headline_figure_is_a_supporting_detail() -> None:
    article = _article("霧港新能源營收3億元", [ORDERS])
    (finding,) = _findings(article, NUMBER)
    assert finding.title == "Headline figure smaller than in the body"
    assert finding.claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert finding.confidence <= 0.6
    assert FindingTag.OVERCLAIM not in finding.tags


def test_questions_and_hedged_headlines_are_not_flagged() -> None:
    body = ["霧港新能源董事長宋柏翰表示，公司可能於明年下半年進軍歐洲市場。"]
    assert _findings(_article("霧港新能源明年登陸歐洲？", body), HEDGE) == []
    assert _findings(_article("霧港新能源可能明年登陸歐洲", body), HEDGE) == []
    flat = ["霧港新能源董事長宋柏翰表示，公司將於明年下半年進軍歐洲市場。"]
    assert _findings(_article("霧港新能源明年登陸歐洲", flat), HEDGE) == []


def test_english_hedge() -> None:
    article = _article(
        "Lumen Harbor Ferries to convert three routes to electric",
        [
            (
                "Lumen Harbor Ferries could convert three of its five routes to electric boats "
                "by 2028, chief executive Mara Quill said on Tuesday."
            )
        ],
    )
    (finding,) = _findings(article, HEDGE)
    assert '"could"' in finding.explanation
    assert finding.confidence <= 0.85


def test_absolute_word_the_body_does_not_use() -> None:
    plain = "霧港市政府今日舉辦國際港灣論壇，邀集多國港務單位交流港區轉型經驗。"
    article = _article("霧港市首次舉辦國際港灣論壇", [plain])
    (finding,) = _findings(article, ABSOLUTE)
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence <= 0.85
    assert _spans(article, finding)[0].quote == "首次"
    assert finding.trace["absolute"] == "首次"
    assert alignment(finding)[0]["conflict_type"] == "QUANTIFIER_ABSOLUTE"
    # 首度 in the body is the same claim in other words.
    same = plain.replace("今日舉辦", "今日首度舉辦")
    assert _findings(_article("霧港市首次舉辦國際港灣論壇", [same]), ABSOLUTE) == []


def test_headline_quote_attributed_to_someone_else() -> None:
    body = [QUALITY + "財務長周品妤則說明毛利率變化。"]
    article = _article("周品妤：「我們不會為了衝規模而犧牲品質」", body)
    (finding,) = _findings(article, QUOTE)
    assert finding.title == "Headline quote attributed to a different speaker"
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.basis is Basis.PROBABILISTIC
    assert "「周品妤」" in finding.explanation
    assert "「宋柏翰」" in finding.explanation
    _spans(article, finding)
    # An abbreviated form of the same speaker (宋董) is the same person.
    assert _findings(_article("宋董：「我們不會為了衝規模而犧牲品質」", [QUALITY]), QUOTE) == []


def test_headline_quote_missing_from_the_body() -> None:
    article = _article("宋柏翰：「明年訂單一定翻倍成長」", [QUALITY])
    quotes = _findings(article, QUOTE)
    assert [f.title for f in quotes] == ["Headline quote not found in the body"]
    assert quotes[0].confidence <= 0.85
    assert _spans(article, quotes[0])[0].quote == "明年訂單一定翻倍成長"


def test_headline_clauses() -> None:
    zh = "霧港新能源訂單暴增3倍　明年登陸歐洲"
    assert [zh[s:e] for s, e in headline_clauses(zh)] == ["霧港新能源訂單暴增3倍", "明年登陸歐洲"]
    en = "Lumen Harbor Ferries ridership doubles as all routes go electric"
    assert [en[s:e] for s, e in headline_clauses(en)] == [
        "Lumen Harbor Ferries ridership doubles",
        "all routes go electric",
    ]


def test_same_speaker() -> None:
    assert same_speaker("宋柏翰", "宋董")
    assert same_speaker("mara quill", "quill")
    assert not same_speaker("宋柏翰", "周品妤")
    assert not same_speaker("mara quill", "dev arlow")
