"""Figures: Chinese and English multiples, shares and amounts, and what each one measures."""

from __future__ import annotations

from decimal import Decimal

import pytest

from hulansiao.engines.news_forensics.figures import (
    Figure,
    Reading,
    clause_subject,
    cn_number,
    compare,
    derived,
    extract_figures,
    figure_context,
    measured,
    period_in,
)


def _figure(text: str, raw: str) -> Figure:
    return next(f for f in extract_figures(text) if f.raw == raw)


def test_cn_numbers() -> None:
    assert cn_number("八") == 8
    assert cn_number("十二") == 12
    assert cn_number("二十五") == 25
    assert cn_number("一百零五") == 105
    assert cn_number("42") == 42
    assert cn_number("多") is None


@pytest.mark.parametrize(
    ("text", "raw", "unit", "value"),
    [
        ("訂單量約為去年同期的1.5倍", "1.5倍", "MULTIPLE", Decimal("1.5")),
        ("產能利用率維持在八成以上", "八成", "PERCENT", Decimal(80)),
        ("股價已上漲逾4成", "4成", "PERCENT", Decimal(40)),
        ("毛利率約31%", "約31%", "PERCENT", Decimal(31)),
        ("營收為新台幣8.2億元", "8.2億元", "CURRENCY", Decimal("8.2E+8")),
        ("Fare revenue reached $18.4 million", "$18.4 million", "CURRENCY", Decimal("1.84E+7")),
        ("ridership doubles", "doubles", "MULTIPLE", Decimal(2)),
    ],
)
def test_extract_figures(text: str, raw: str, unit: str, value: Decimal) -> None:
    figure = _figure(text, raw)
    assert figure.primary.unit == unit
    assert figure.primary.value == value
    assert text[figure.start : figure.end] == raw
    assert measured(figure)


def test_idioms_and_change_words() -> None:
    assert not [f for f in extract_figures("他八成是忘了") if f.raw == "八成"]
    doubled = extract_figures("營收翻倍")
    assert doubled
    assert doubled[0].primary.value == Decimal(2)
    halved = extract_figures("獲利腰斬")
    assert halved
    # A cut is read as its size (50 %) and as the factor that remains (x0.5).
    readings = {(r.unit, r.value) for r in halved[0].readings}
    assert readings == {("PERCENT", Decimal(50)), ("MULTIPLE", Decimal("0.5"))}
    tripled = extract_figures("Orders tripled")
    assert tripled[0].primary == Reading("MULTIPLE", Decimal(3))


def test_bounds() -> None:
    assert _figure("維持在八成以上", "八成").bound == "at_least"
    assert _figure("上漲逾4成", "4成").bound == "at_least"
    assert _figure("毛利率約31%", "約31%").bound == "about"


def test_period_skips_comparison_bases() -> None:
    text = "今年前三季訂單量約為去年同期的1.5倍"
    figure = _figure(text, "1.5倍")
    context = figure_context(text, figure, 2026)
    assert context.metric == "訂單"
    assert (context.year, context.span) == ("2026", "M1-9")
    assert period_in("較去年同期成長25%", 2026) == (None, None)


def test_english_period_follows_the_figure() -> None:
    text = (
        "Ridership rose 48% in the first half of 2026 compared with the same period last year, "
        "the operator said."
    )
    context = figure_context(text, _figure(text, "48%"), 2026)
    assert (context.year, context.span) == ("2026", "M1-6")
    assert context.metric_word == "Ridership"


def test_chinese_year_after_the_figure_belongs_to_something_else() -> None:
    text = "霧港新能源訂單暴增3倍 明年登陸歐洲"
    context = figure_context(text, _figure(text, "3倍"), 2026)
    assert context.year is None
    assert context.metric == "訂單"
    assert context.subject == "霧港新能源"


def test_digit_grouping_commas_do_not_split_clauses() -> None:
    text = "The port handled 1,200 containers in the first quarter of 2026."
    figure = next(f for f in extract_figures(text) if "1,200" in f.raw)
    context = figure_context(text, figure, 2026)
    assert (context.year, context.span) == ("2026", "M1-3")


def test_unstated_subject_comes_from_an_earlier_clause() -> None:
    text = "松丘食品今（28）日公布自結財報，2025 年營收 3.5 億元"
    context = figure_context(text, _figure(text, "3.5 億元"), 2026)
    assert not context.subject_stated
    assert context.subject == "松丘食品今（28）日公布自結財報"
    # An attribution names a speaker, not the subject of the figure.
    text = "財務長周品妤指出，前三季營收為6.4億元"
    context = figure_context(text, _figure(text, "6.4億元"), 2026)
    assert (context.subject_stated, context.subject) == (False, "")
    # 公司 states the subject: the company the article is about.
    text = "財務長周品妤指出，公司前三季營收為6.4億元"
    context = figure_context(text, _figure(text, "6.4億元"), 2026)
    assert (context.subject_stated, context.subject) == (True, "")


def test_clause_subject() -> None:
    assert clause_subject("另外，周品妤指出霧港新能源") == "霧港新能源"
    assert clause_subject("公司") == ""
    assert clause_subject("較") == ""
    assert clause_subject("the company's") == ""
    assert clause_subject("The theater") == "theater"
    assert clause_subject("Android sales") == "Android sales"


def test_compare_and_derived() -> None:
    head = _figure("營收成長28%", "28%")
    body = _figure("營收成長約25%", "約25%")
    assert compare(head, body) == "larger"
    assert compare(_figure("成長25%", "25%"), body) == "supports"
    assert compare(_figure("營收成長35%", "35%"), body) == "larger"
    assert compare(_figure("營收成長26%", "26%"), body) == "supports"
    assert compare(_figure("營收翻倍", "翻倍"), _figure("營收成長約95%", "約95%")) == "supports"
    assert compare(_figure("訂單暴增3倍", "3倍"), _figure("約為去年的1.5倍", "1.5倍")) == "larger"
    assert compare(_figure("營收8億元", "8億元"), _figure("營收8.2億元", "8.2億元")) == "supports"
    assert compare(_figure("營收9億元", "9億元"), _figure("營收8.2億元", "8.2億元")) == "larger"
    assert compare(_figure("毛利率31%", "31%"), _figure("營收8.2億元", "8.2億元")) == (
        "incomparable"
    )
    base = _figure("去年同期營收為6.4億元", "6.4億元")
    current = _figure("今年營收為8.2億元", "8.2億元")
    assert derived(head, base, current)
    assert not derived(_figure("營收成長40%", "40%"), base, current)
