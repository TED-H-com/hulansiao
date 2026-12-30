"""Contradictions inside the body: figures for the same metric and period, event dates."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from hulansiao.core.models import Basis, Finding, TextSpanAnchor, Verdict
from hulansiao.engines.news_forensics.article import Article, decode_html, extract_article
from hulansiao.engines.news_forensics.consistency import (
    DETECTOR,
    DateMention,
    contradiction_findings,
    date_mentions,
    dates_conflict,
)
from hulansiao.engines.news_forensics.facts import body_figures
from hulansiao_testkit.news import FIXTURE, alignment, news_page

LIMIT = 200_000


def _article(paragraphs: Sequence[str]) -> Article:
    return extract_article(news_page("霧港新能源法說會", paragraphs), max_chars=LIMIT)


def _findings(article: Article) -> list[Finding]:
    return contradiction_findings(article, body_figures(article))


def test_fixture_states_two_revenue_figures_for_one_period() -> None:
    article = extract_article(decode_html(FIXTURE.read_bytes()), max_chars=LIMIT)
    (finding,) = _findings(article)
    assert finding.detector == DETECTOR
    assert finding.title == "Article states two different values for 營收"
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.confidence == 0.9
    first, second = (a for a in finding.evidence if isinstance(a, TextSpanAnchor))
    for anchor in (first, second):
        assert article.body[anchor.start : anchor.end] == anchor.quote
    assert "8.2億元" in first.quote
    assert "6.4億元" in second.quote
    assert "Paragraph 2" in finding.explanation
    assert "Paragraph 4" in finding.explanation
    assert "differ by 22%" in finding.explanation
    (pair,) = alignment(finding)
    assert pair["deterministic"] is True
    assert pair["claim"]["paragraph"] == 2
    assert pair["evidence"]["paragraph"] == 4
    assert pair["normalized"]["period"] == "2026 M1-9"


@pytest.mark.parametrize(
    "second",
    [
        # Another period.
        "財務長周品妤指出，去年全年營收為6.4億元。",
        # A target, not a reported figure.
        "財務長周品妤指出，前三季營收目標原為6.4億元。",
        # Another subject.
        "同業霧港電池前三季營收為6.4億元。",
        # Another metric (net profit, not revenue).
        "財務長周品妤指出，前三季稅後淨利為6.4億元。",
    ],
)
def test_figures_that_do_not_conflict(second: str) -> None:
    article = _article(["霧港新能源今年前三季營收為8.2億元，毛利率約31%。", second])
    assert _findings(article) == []


@pytest.mark.parametrize(
    "second",
    [
        # A competitor, introduced as one.
        "相較之下，同業河灣食品 2025 年營收 5.2 億元，仍居業界之冠。",
        "至於主要競爭對手河灣食品，據其年報，2025 年營收 5.2 億元。",
        # One store: a part of the company total.
        "其中位於河灣區的旗艦店表現最好，2025 年營收 3,000 萬元。",
        # Another company, named in an earlier clause of the same sentence.
        "河灣食品今（28）日也公布財報，2025 年營收 5.2 億元。",
    ],
)
def test_peer_and_part_figures_are_not_contradictions(second: str) -> None:
    # The figure clause of the first sentence names no subject (松丘食品 is in the clause
    # before it), so it must not match whatever subject the other paragraph names.
    page = news_page(
        "松丘食品去年營收 3.5 億元",
        ["松丘食品今（28）日公布自結財報，2025 年營收 3.5 億元，年增 12%。", second],
    )
    assert _findings(extract_article(page, max_chars=LIMIT)) == []


def test_unnamed_subject_is_a_lexical_alignment() -> None:
    # The second figure's clause names no subject and the clause before it is an
    # attribution, so it may describe another company: flag it, do not confirm it.
    article = _article(
        [
            "霧港新能源今年前三季營收為8.2億元，毛利率約31%。",
            "財務長周品妤指出，前三季營收為6.4億元，較去年同期成長約25%。",
        ]
    )
    (finding,) = _findings(article)
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence <= 0.85
    assert not finding.confirmed
    assert "The subject of one figure is implied" in finding.explanation
    (pair,) = alignment(finding)
    assert pair["deterministic"] is False


def test_same_named_subject_stays_deterministic() -> None:
    article = _article(
        [
            "霧港新能源今年前三季營收為8.2億元，毛利率約31%。",
            "財務長周品妤指出，霧港新能源前三季營收為6.4億元。",
        ]
    )
    (finding,) = _findings(article)
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.confidence == 0.9


def test_same_paragraph_is_not_compared() -> None:
    text = "霧港新能源今年前三季營收為8.2億元。財務長周品妤指出，前三季營收為6.4億元。"
    assert _findings(_article([text])) == []


def test_implied_period_is_a_lexical_alignment() -> None:
    article = _article(
        [
            "霧港新能源今年前三季營收為8.2億元，毛利率約31%。",
            "財務長周品妤在法說會上指出，霧港新能源營收為6.4億元，毛利率持平。",
        ]
    )
    findings = _findings(article)
    assert len(findings) == 1
    assert findings[0].basis is Basis.PROBABILISTIC
    assert findings[0].confidence <= 0.85
    assert "implied" in findings[0].explanation


def test_two_dates_for_one_event() -> None:
    article = _article(
        [
            "霧港市政府宣布，港區輕軌延伸線將於明年3月動工，總經費約120億元。",
            "市府交通局長表示，輕軌延伸線預定明年6月動工，工期約四年。",
        ]
    )
    (finding,) = _findings(article)
    assert finding.title == "Article states two different dates for 開工"
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence <= 0.85
    (pair,) = alignment(finding)
    assert pair["conflict_type"] == "TEMPORAL"
    assert pair["normalized"]["claim_date"] == "2027-M3-3"
    assert pair["normalized"]["evidence_date"] == "2027-M6-6"


def test_dates_of_different_events_are_not_compared() -> None:
    article = _article(
        [
            "霧港市政府宣布，港區輕軌延伸線將於明年3月動工。",
            "市府交通局長表示，新港區轉運站預定明年6月動工。",
        ]
    )
    assert _findings(article) == []


def test_date_mentions() -> None:
    def keys(text: str) -> list[tuple[int | None, tuple[int, int] | None, int | None]]:
        return [(m.year, m.months, m.day) for m in date_mentions(text, 2026)]

    assert keys("預計2027年3月15日量產") == [(2027, (3, 3), 15)]
    assert keys("明年下半年進軍歐洲") == [(2027, (7, 12), None)]
    assert keys("2027-03-15 上市") == [(2027, (3, 3), 15)]
    assert keys("opens on March 15, 2027") == [(2027, (3, 3), 15)]
    assert keys("expand into Europe in 2028") == [(2028, None, None)]
    assert keys("2027年第二季開賣") == [(2027, (4, 6), None)]
    undated = date_mentions("明年動工", None)
    assert [(m.year, m.relative) for m in undated] == [(None, 1)]


def _mention(
    year: int | None, months: tuple[int, int] | None, day: int | None = None
) -> DateMention:
    return DateMention(0, 1, "x", year, None, months, day)


def test_dates_conflict() -> None:
    assert dates_conflict(_mention(2027, (3, 3)), _mention(2028, (3, 3)))
    assert dates_conflict(_mention(2027, (1, 6)), _mention(2027, (7, 12)))
    assert not dates_conflict(_mention(2027, (7, 12)), _mention(2027, (9, 9)))
    assert dates_conflict(_mention(2027, (3, 3), 1), _mention(2027, (3, 3), 15))
    assert not dates_conflict(_mention(2027, None), _mention(None, (3, 3)))
