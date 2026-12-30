"""Quantity and reporting period extraction from deck text."""

from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from hulansiao.core.numbers import (
    Period,
    Quantity,
    normalize_width,
    parse_periods,
    parse_quantities,
    ratio,
)
from hulansiao.core.numbers import QuantityUnit as Unit


def _check_quantity(
    text: str,
    raw: str,
    value: str,
    unit: Unit,
    *,
    currency: str | None = None,
    scale: str | None = None,
    counter: str | None = None,
    approx: bool = False,
) -> None:
    start = text.index(raw)
    (quantity,) = parse_quantities(text)
    assert quantity == Quantity(
        Decimal(value), unit, currency, approx, scale, counter, raw, start, start + len(raw)
    )
    assert text[quantity.start : quantity.end] == quantity.raw


def test_normalize_width() -> None:
    fullwidth = "".join(chr(code) for code in range(0xFF01, 0xFF5F))
    ascii_chars = "".join(chr(code) for code in range(0x21, 0x7F))
    text = f"📊營收　−{fullwidth}–—〜²"
    normalized = normalize_width(text)
    assert normalized == f"📊營收 -{ascii_chars}–—〜²"
    assert len(normalized) == len(text)
    assert normalize_width(normalized) == normalized


@pytest.mark.parametrize(
    ("text", "raw", "value", "currency", "scale", "approx"),
    [
        ("營收 96萬", "96萬", "960000", None, "萬", False),
        ("每月還款約213萬", "約213萬", "2130000", None, "萬", True),
        ("目標月營收 380萬元", "380萬元", "3800000", None, "萬", False),
        ("NT$3,800,000", "NT$3,800,000", "3800000", "TWD", None, False),
        ("US$1.2M", "US$1.2M", "1200000", "USD", "M", False),
        ("HK$ 36.6萬", "HK$ 36.6萬", "366000", "HKD", "萬", False),
        ("累計三百八十萬", "三百八十萬", "3800000", None, "萬", False),
        ("三百萬", "三百萬", "3000000", None, "百萬", False),
        ("1.2億", "1.2億", "120000000", None, "億", False),
        ("（＄１，２３４）", "（＄１，２３４）", "-1234", "USD", None, False),
        ("( 1,000 元 )", "( 1,000 元 )", "-1000", None, None, False),
        ("📈 約 ＵＳ＄　２．５Ｍ。", "約 ＵＳ＄　２．５Ｍ", "2500000", "USD", "Ｍ", True),
        ("USD -0.25 million", "USD -0.25 million", "-250000", "USD", "million", False),
    ],
)
def test_amounts(
    *,
    text: str,
    raw: str,
    value: str,
    currency: str | None,
    scale: str | None,
    approx: bool,
) -> None:
    _check_quantity(text, raw, value, Unit.CURRENCY, currency=currency, scale=scale, approx=approx)


@pytest.mark.parametrize(
    ("text", "raw", "value", "currency", "scale"),
    [
        ("營收 3億5,000萬元", "3億5,000萬元", "350000000", None, "億"),
        ("自結營收 3億4,876萬元", "3億4,876萬元", "348760000", None, "億"),
        ("營收3億5000萬元", "3億5000萬元", "350000000", None, "億"),
        ("營收 1億2千萬元", "1億2千萬元", "120000000", None, "億"),
        ("營收三億五千萬元", "三億五千萬元", "350000000", None, "億"),
        ("營收新台幣 38 億 4,000 萬元", "38 億 4,000 萬元", "3840000000", None, "億"),
        ("營收 1兆2,000億元", "1兆2,000億元", "1200000000000", None, "兆"),
        ("歲出 2兆8,800億元", "2兆8,800億元", "2880000000000", None, "兆"),
        ("營收 1.2 兆元", "1.2 兆元", "1200000000000", None, "兆"),
        ("一兆五千億", "一兆五千億", "1500000000000", None, "兆"),
        ("NT$1兆2,345億6,789萬", "NT$1兆2,345億6,789萬", "1234567890000", "TWD", "兆"),
        ("revenue NT$1.2 trillion", "NT$1.2 trillion", "1200000000000", "TWD", "trillion"),
        ("debt of $1.2tn", "$1.2tn", "1200000000000", "USD", "tn"),
        ("虧損 (3億5,000萬元)", "(3億5,000萬元)", "-350000000", None, "億"),
        ("砸2千億元擴廠", "2千億元", "200000000000", None, "千億"),
        ("投資 2千億5,000萬元", "2千億5,000萬元", "200050000000", None, "千億"),
        ("三千億元", "三千億元", "300000000000", None, "千億"),
        ("募資 3百億元", "3百億元", "30000000000", None, "百億"),
        ("1.2萬億港元", "1.2萬億港元", "1200000000000", "HKD", "萬億"),
        ("五萬億元", "五萬億元", "5000000000000", None, "萬億"),
    ],
)
def test_compound_amounts(
    text: str, raw: str, value: str, currency: str | None, scale: str
) -> None:
    _check_quantity(text, raw, value, Unit.CURRENCY, currency=currency, scale=scale)


def test_compound_count() -> None:
    _check_quantity(
        "用戶 3億5,000萬人", "3億5,000萬人", "350000000", Unit.COUNT, counter="人", scale="億"
    )


@pytest.mark.parametrize(
    ("text", "raws"),
    [
        # Not a compound: the second number is not smaller than one unit of the first scale,
        # the first number has decimals, the scales do not descend, or a comma separates them.
        ("3億15,000萬", ["3億", "15,000萬"]),
        ("3億12千萬", ["3億", "12千萬"]),
        ("3.5億5,000萬", ["3.5億", "5,000萬"]),
        ("3億5億", ["3億", "5億"]),
        ("3億，5,000萬元", ["3億", "5,000萬元"]),
    ],
)
def test_amounts_that_are_not_compounds(text: str, raws: list[str]) -> None:
    assert [q.raw for q in parse_quantities(text)] == raws


@pytest.mark.parametrize(
    "text",
    ["裝置容量 300兆瓦", "頻寬 300兆赫", "速率 300兆位元", "推出 300兆寬頻", "絕緣電阻 300兆歐"],
)
def test_mega_prefix_is_not_a_trillion(text: str) -> None:
    _check_quantity(text, "300", "300", Unit.PLAIN)


def test_trillion_euros() -> None:
    _check_quantity("1兆歐元", "1兆歐元", "1E+12", Unit.CURRENCY, currency="EUR", scale="兆")


@pytest.mark.parametrize("size", [10, 1_000_100])
def test_compound_with_a_huge_first_number(size: int) -> None:
    # The sum is exact whatever the length of the digits before 億.
    (quantity,) = parse_quantities("1" * size + "億5萬")
    assert quantity.value == Decimal("1" * size + "00050000")


@pytest.mark.parametrize(
    ("raw", "currency"),
    [
        ("NT$7", "TWD"),
        ("NTD 7", "TWD"),
        ("TWD7", "TWD"),
        ("US$7", "USD"),
        ("USD 7", "USD"),
        ("$7", "USD"),
        ("HK$7", "HKD"),
        ("HKD 7", "HKD"),
        ("RMB7", "CNY"),
        ("CNY 7", "CNY"),
        ("¥7", "CNY"),
        ("JP¥7", "JPY"),
        ("€7", "EUR"),
        ("£ 7", "GBP"),
        ("7元", None),
        ("7塊", None),
        ("7新台幣", "TWD"),
        ("7 台幣", "TWD"),
        ("7美元", "USD"),
        ("7美金", "USD"),
        ("7港幣", "HKD"),
        ("7港元", "HKD"),
        ("7人民幣", "CNY"),
        ("7日圓", "JPY"),
        ("7日元", "JPY"),
        ("7歐元", "EUR"),
        ("NT$7元", "TWD"),
    ],
)
def test_currency_markers(raw: str, currency: str | None) -> None:
    _check_quantity(f"價格 {raw}。", raw, "7", Unit.CURRENCY, currency=currency)


@pytest.mark.parametrize(
    ("scale", "value"),
    [
        ("千", "2500"),
        ("萬", "25000"),
        ("十萬", "250000"),
        ("百萬", "2500000"),
        ("千萬", "25000000"),
        ("億", "250000000"),
        ("兆", "2500000000000"),
        ("k", "2500"),
        ("K", "2500"),
        ("thousand", "2500"),
        ("M", "2500000"),
        ("m", "2500000"),
        ("mn", "2500000"),
        ("million", "2500000"),
        ("B", "2500000000"),
        ("bn", "2500000000"),
        ("billion", "2500000000"),
        ("tn", "2500000000000"),
        ("trillion", "2500000000000"),
    ],
)
@pytest.mark.parametrize("gap", ["", " "])
def test_scales(scale: str, value: str, gap: str) -> None:
    raw = f"2.5{gap}{scale}"
    unit = Unit.PLAIN if scale.isascii() else Unit.CURRENCY
    _check_quantity(f"共{raw}。", raw, value, unit, scale=scale)


@pytest.mark.parametrize(
    "hedge",
    [
        "約",
        "近",
        "逾",
        "超過",
        "將近",
        "大約",
        "約略",
        "~",
        "～",
        "about",
        "approx.",
        "approximately",
        "around",
        "nearly",
        "over",
        "more than",
        "About",
    ],
)
def test_hedges(hedge: str) -> None:
    raw = f"{hedge} 12%"
    _check_quantity(f"增幅 {raw}。", raw, "12", Unit.PERCENT, approx=True)


@pytest.mark.parametrize(
    ("text", "raw", "value", "unit"),
    [
        ("年減 -26.1%", "-26.1%", "-26.1", Unit.PERCENT),
        ("年減−30％", "−30％", "-30", Unit.PERCENT),
        ("年增 102%", "102%", "102", Unit.PERCENT),
        ("下滑48%", "48%", "48", Unit.PERCENT),
        ("年減 26%", "26%", "26", Unit.PERCENT),
        ("–12 percent", "–12 percent", "-12", Unit.PERCENT),
        ("—5.0%", "—5.0%", "-5", Unit.PERCENT),
        ("— 5.0%", "5.0%", "5", Unit.PERCENT),
        ("+5.5個百分點", "+5.5個百分點", "5.5", Unit.PERCENT_POINT),
        ("增加2百分點", "2百分點", "2", Unit.PERCENT_POINT),
        ("12 pp", "12 pp", "12", Unit.PERCENT_POINT),
        ("−1ppt", "−1ppt", "-1", Unit.PERCENT_POINT),
        ("+7 percentage points", "+7 percentage points", "7", Unit.PERCENT_POINT),
        ("3.2倍", "3.2倍", "3.2", Unit.MULTIPLE),
        ("×2.36", "×2.36", "2.36", Unit.MULTIPLE),
        ("3.23x", "3.23x", "3.23", Unit.MULTIPLE),
        ("X 4", "X 4", "4", Unit.MULTIPLE),
        ("2X", "2X", "2", Unit.MULTIPLE),
        ("4×", "4×", "4", Unit.MULTIPLE),
        ("三倍", "三倍", "3", Unit.MULTIPLE),
        ("(1,234)", "(1,234)", "-1234", Unit.PLAIN),
        ("(1,234 total)", "1,234", "1234", Unit.PLAIN),
        ("(12%)", "12%", "12", Unit.PERCENT),
        ("📊　＋１，２３４．５０", "＋１，２３４．５０", "1234.50", Unit.PLAIN),
        ("1，234,567.89", "1，234,567.89", "1234567.89", Unit.PLAIN),
        ("2  million", "2", "2", Unit.PLAIN),
        ("3MB", "3", "3", Unit.PLAIN),
        ("4 billionaires", "4", "4", Unit.PLAIN),
        ("12 months", "12", "12", Unit.PLAIN),
        ("Discover 7", "7", "7", Unit.PLAIN),
    ],
)
def test_units_and_boundaries(text: str, raw: str, value: str, unit: Unit) -> None:
    _check_quantity(text, raw, value, unit)


@pytest.mark.parametrize(
    ("text", "raw", "value", "counter", "scale"),
    [
        ("25家門市", "25家", "25", "家", None),
        ("兩家店", "兩家", "2", "家", None),
        ("1家", "1家", "1", "家", None),
        ("十二家店", "十二家", "12", "家", None),
        ("12 stores", "12 stores", "12", "stores", None),
        ("13 AI employees", "13 AI employees", "13", "employees", None),
        ("两名員工", "两名", "2", "名", None),
        ("零次", "零次", "0", "次", None),
        ("一百零九人", "一百零九人", "109", "人", None),
        ("二千三百四十五筆", "二千三百四十五筆", "2345", "筆", None),
        ("三萬人", "三萬人", "30000", "人", "萬"),
        ("1.5 million users", "1.5 million users", "1500000", "users", "million"),
    ],
)
def test_count_phrases(
    text: str,
    raw: str,
    value: str,
    counter: str,
    scale: str | None,
) -> None:
    _check_quantity(text, raw, value, Unit.COUNT, counter=counter, scale=scale)


@pytest.mark.parametrize(
    "counter",
    [
        "家",
        "店",
        "間",
        "門市",
        "人",
        "位",
        "名",
        "個",
        "筆",
        "次",
        "天",
        "日",
        "stores",
        "store",
        "outlets",
        "people",
        "users",
        "employees",
        "staff",
        "agents",
        "AIs",
    ],
)
def test_counters(counter: str) -> None:
    raw = f"10 {counter}"
    _check_quantity(raw, raw, "10", Unit.COUNT, counter=counter)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "2026年",
        "1900年",
        "2100年",
        "第15頁",
        "p.15",
        "P. 15",
        "v2.1",
        "1.2.3",
        "12:30",
        "０９：０５：２７",
        "一起努力",
        "一定成功",
        "統一",
        "2026/04/15",
        "2026-04-15",
        "2026年4月15日",
        "10/15/2026",
        "2026Q2",
        "Q2 2026",
        "2026月",
    ],
)
def test_no_quantity(text: str) -> None:
    assert parse_quantities(text) == []


@pytest.mark.parametrize(
    "date",
    ["Jan 15, 2026", "15 January 2026", "July 2026", "15/01/2026", "2026-01-15 11:45"],
)
def test_date_next_to_quantity(date: str) -> None:
    _check_quantity(f"{date}: 12 stores", "12 stores", "12", Unit.COUNT, counter="stores")


@pytest.mark.parametrize(
    ("raw", "year", "first", "last", "months"),
    [
        ("3–8月", None, 3, 8, 6),
        ("3-8月", None, 3, 8, 6),
        ("3~8月", None, 3, 8, 6),
        ("3至8月", None, 3, 8, 6),
        ("3月至8月", None, 3, 8, 6),
        ("3月–8月", None, 3, 8, 6),
        ("3月到8月", None, 3, 8, 6),
        ("3 — 8月", None, 3, 8, 6),
        ("３～８月", None, 3, 8, 6),
        ("3〜8月", None, 3, 8, 6),
        ("3 to 8月", None, 3, 8, 6),
        ("1-9月", None, 1, 9, 9),
        ("1~11月", None, 1, 11, 11),
        ("2026年1–11月", 2026, 1, 11, 11),
        ("2026年3月至8月", 2026, 3, 8, 6),
        ("2026/1-11", 2026, 1, 11, 11),
        ("2026/3–2026/8", 2026, 3, 8, 6),
        ("2025年12月–2026年2月", 2025, 12, 2, 3),
        ("２０２５／１２～２０２６／２", 2025, 12, 2, 3),
        ("12–2月", None, 12, 2, None),
        ("前8個月", None, 1, 8, 8),
        ("前八個月", None, 1, 8, 8),
        ("2026年前八個月", 2026, 1, 8, 8),
        ("first 8 months", None, 1, 8, 8),
        ("2026年 first 8 months", 2026, 1, 8, 8),
        ("Jan–Aug", None, 1, 8, 8),
        ("January to August 2026", 2026, 1, 8, 8),
        ("Mar-Aug 2026", 2026, 3, 8, 6),
        ("Jan-Nov", None, 1, 11, 11),
        ("Sept to DECEMBER", None, 9, 12, 4),
        ("Q1–Q3", None, 1, 9, 9),
        ("Q2", None, 4, 6, 3),
        ("H1", None, 1, 6, 6),
        ("H2", None, 7, 12, 6),
        ("2026Q4", 2026, 10, 12, 3),
        ("Q2 2026", 2026, 4, 6, 3),
        ("9月", None, 9, 9, 1),
        ("2026年9月", 2026, 9, 9, 1),
        ("Sep 2025", 2025, 9, 9, 1),
        ("Sept. 2025", 2025, 9, 9, 1),
        ("September, 2026", 2026, 9, 9, 1),
        ("MAY 2026", 2026, 5, 5, 1),
        ("全年", None, 1, 12, 12),
        ("2026年全年", 2026, 1, 12, 12),
    ],
)
def test_months(raw: str, year: int | None, first: int, last: int, months: int | None) -> None:
    text = f"📆 {raw} 報告"
    (period,) = parse_periods(text)
    assert period == Period(year, first, last, None, None, raw, 2, 2 + len(raw))
    assert text[period.start : period.end] == period.raw
    assert period.months == months
    assert period.days is None
    assert parse_quantities(text) == []


@pytest.mark.parametrize(
    ("raw", "year", "month", "first", "last", "days"),
    [
        ("12月1–8日", None, 12, 1, 8, 8),
        ("12月1日至8日", None, 12, 1, 8, 8),
        ("2026年12月5日至18日", 2026, 12, 5, 18, 14),
        ("前8天", None, None, 1, 8, 8),
        ("first 8 days", None, None, 1, 8, 8),
        ("前十二天", None, None, 1, 12, 12),
    ],
)
def test_days(
    *,
    raw: str,
    year: int | None,
    month: int | None,
    first: int,
    last: int,
    days: int,
) -> None:
    text = f"截至{raw}。"
    (period,) = parse_periods(text)
    assert period == Period(year, month, month, first, last, raw, 2, 2 + len(raw))
    assert text[period.start : period.end] == period.raw
    assert period.months == (1 if month else None)
    assert period.days == days
    assert parse_quantities(text) == []


@pytest.mark.parametrize(
    "text",
    ["", "1H26", "13月", "0月", "Q5", "H3", "2026年", "12 stores", "Sep sales", "may 2x by 2026"],
)
def test_no_period(text: str) -> None:
    assert parse_periods(text) == []


@pytest.mark.parametrize(
    ("text", "month"), [("Sep", 9), (" Sept. ", 9), ("MAY", 5), ("december", 12)]
)
def test_a_text_that_is_only_an_english_month_is_that_month(text: str, month: int) -> None:
    (period,) = parse_periods(text)
    assert (period.year, period.start_month, period.end_month, period.months) == (
        None,
        month,
        month,
        1,
    )
    assert text[period.start : period.end] == period.raw == text.strip()


def test_mixed_text() -> None:
    text = "📈 p.15 H2 2025年12月–2026年2月，營收約９６萬，年增102%，Q2 新增25家門市，12:30"
    periods = parse_periods(text)
    quantities = parse_quantities(text)
    assert [p.raw for p in periods] == ["H2", "2025年12月–2026年2月", "Q2"]
    assert [q.raw for q in quantities] == ["約９６萬", "102%", "25家"]
    assert [q.value for q in quantities] == [960000, 102, 25]
    assert periods[1].months == 3
    cursor = 0
    spans: list[Period | Quantity] = [*periods, *quantities]
    for item in sorted(spans, key=lambda item: item.start):
        assert cursor <= item.start < item.end
        assert text[item.start : item.end] == item.raw
        cursor = item.end


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("-12.5%", "5%", "-2.5"),
        ("0", "20", "0"),
        ("10", "0", None),
        ("12 stores", "2家", "6"),
        ("12%", "4個百分點", None),
        ("12", "2倍", None),
        ("US$1.2M", "USD 600k", "2"),
        ("NT$2", "US$1", None),
        ("96萬", "NT$120,000", "8"),
        ("€9", "3元", "3"),
    ],
)
def test_ratio(left: str, right: str, expected: str | None) -> None:
    (numerator,) = parse_quantities(left)
    (denominator,) = parse_quantities(right)
    assert ratio(numerator, denominator) == (Decimal(expected) if expected is not None else None)


@settings(database=None)
@given(number=st.integers(min_value=0), scaled=st.booleans())
def test_grouped_integer(number: int, scaled: bool) -> None:
    text = f"{number:,}" + ("萬" if scaled else "")
    _check_quantity(
        text,
        text,
        str(number * (10000 if scaled else 1)),
        Unit.CURRENCY if scaled else Unit.PLAIN,
        scale="萬" if scaled else None,
    )
