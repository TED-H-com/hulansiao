"""Extract quantities and inclusive reporting periods with source offsets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, Context, Decimal
from enum import StrEnum


class QuantityUnit(StrEnum):
    CURRENCY = "CURRENCY"
    PERCENT = "PERCENT"
    PERCENT_POINT = "PERCENT_POINT"
    MULTIPLE = "MULTIPLE"
    COUNT = "COUNT"
    PLAIN = "PLAIN"


@dataclass(frozen=True)
class Quantity:
    value: Decimal
    unit: QuantityUnit
    currency: str | None
    approx: bool
    scale_word: str | None
    counter: str | None
    raw: str
    start: int
    end: int


@dataclass(frozen=True)
class Period:
    year: int | None
    start_month: int | None
    end_month: int | None
    start_day: int | None
    end_day: int | None
    raw: str
    start: int
    end: int

    @property
    def months(self) -> int | None:
        """Count inclusive months, wrapping only for an explicit later year."""
        if self.start_month is None or self.end_month is None:
            return None
        count = self.end_month - self.start_month + 1
        if count > 0:
            return count
        if self.year is not None:
            years = re.findall(_YEAR, normalize_width(self.raw))
            if len(years) == 2 and int(years[1]) > self.year:
                return count + 12
        return None

    @property
    def days(self) -> int | None:
        """Count inclusive days."""
        if self.start_day is None or self.end_day is None:
            return None
        return self.end_day - self.start_day + 1


_WIDTH = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
_WIDTH.update({0x3000: 0x20, 0x2212: 0x2D})
# Chromium PDF exports can map 長/长 in growth labels to CJK radicals.
# NFKC leaves these unchanged. Fold only the comparison copy, preserving quote offsets.
_WIDTH.update({0x2ED1: ord("長"), 0x2ED3: ord("长")})


def normalize_width(text: str) -> str:
    """Normalise number and growth label glyphs one-to-one for matching."""
    return text.translate(_WIDTH)


_DIGITS = {char: i for i, char in enumerate("零一二三四五六七八九")}
_DIGITS.update({"兩": 2, "两": 2})
_PLACES = {"十": 10, "百": 100, "千": 1000}
_HAN = r"[零一二兩两三四五六七八九十百千]"


def _small_number(token: str) -> int:
    """Read a small Arabic or Chinese numeral."""
    if token.isascii():
        return int(token)
    total = 0
    digit = None
    for char in token:
        if char in _PLACES:
            total += (1 if digit is None else digit) * _PLACES[char]
            digit = None
        else:
            digit = _DIGITS[char]
    return total + (digit or 0)


_YEAR = r"(?:19[0-9]{2}|20[0-9]{2}|2100)"
_MONTH = r"(?:1[0-2]|0?[1-9])"
_DAY = r"(?:3[01]|[12][0-9]|0?[1-9])"
_TO = r"\s*(?:[-–—~〜至到]|to)\s*"
_MONTH_NAMES = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_MONTH_NUMBERS = {name[:3]: n for n, name in enumerate(_MONTH_NAMES, 1)}
_EN_MONTH = "(?:" + "|".join([*_MONTH_NAMES, "sept", *_MONTH_NUMBERS]) + ")"

# Match a whole expression before considering its shorter constituents.
_PERIOD = re.compile(
    rf"""
    (?<![0-9])
    (?:(?P<year>{_YEAR})\s*年\s*)?
    (?:
        (?P<slash_year>{_YEAR})/(?P<slash_start>{_MONTH}){_TO}
        (?:{_YEAR}/)?(?P<slash_end>{_MONTH})(?![0-9/])
      | (?P<month>{_MONTH})
        (?:
            (?:\s*月)?{_TO}(?:{_YEAR}\s*年\s*)?(?P<last_month>{_MONTH})\s*月
          | \s*月(?:\s*(?P<day>{_DAY})(?:(?:\s*日)?{_TO}(?P<last_day>{_DAY}))?\s*日)?
        )
      | 前\s*(?P<first>[0-9]{{1,3}}|{_HAN}{{1,5}})\s*(?P<span>個月|天)
      | (?<![a-z])first\s+(?P<count>[0-9]{{1,3}})\s+(?P<duration>months?|days?)(?![a-z])
      | 全年
      | (?<![a-z])(?P<en_start>{_EN_MONTH}){_TO}(?P<en_end>{_EN_MONTH})(?![a-z])
        (?:\s+(?P<en_year>{_YEAR})(?![0-9年/]))?
      | (?<![a-z])(?P<en_month>{_EN_MONTH})\.?,?\s+(?P<month_year>{_YEAR})(?![0-9年/])
      | (?<![a-z])(?:(?P<q_year>{_YEAR})\s*)?
        (?:Q(?P<quarter>[1-4])(?:{_TO}Q(?P<last_quarter>[1-4]))?|H(?P<half>[12]))
        (?![0-9a-z])(?:\s+(?P<after_year>{_YEAR})(?![0-9年/]))?
    )
    """,
    re.IGNORECASE | re.ASCII | re.VERBOSE,
)


def _period(text: str, match: re.Match[str]) -> Period | None:
    groups = match.groupdict()
    year_text = (
        groups["year"]
        or groups["slash_year"]
        or groups["en_year"]
        or groups["month_year"]
        or groups["q_year"]
        or groups["after_year"]
    )
    year = int(year_text) if year_text else None
    start_month: int | None = 1
    end_month: int | None = 12
    start_day = end_day = None
    if groups["month"]:
        start_month = int(groups["month"])
        end_month = int(groups["last_month"] or groups["month"])
        if groups["day"]:
            start_day = int(groups["day"])
            end_day = int(groups["last_day"] or groups["day"])
    elif groups["slash_start"]:
        start_month = int(groups["slash_start"])
        end_month = int(groups["slash_end"])
    elif groups["first"] or groups["count"]:
        count = _small_number(groups["first"] or groups["count"])
        duration = groups["span"] or groups["duration"]
        if count < 1:
            return None
        if duration.lower() in {"天", "day", "days"}:
            start_month = end_month = None
            start_day, end_day = 1, count
        elif count <= 12:
            end_month = count
        else:
            return None
    elif groups["en_start"]:
        start_month = _MONTH_NUMBERS[groups["en_start"][:3].lower()]
        end_month = _MONTH_NUMBERS[groups["en_end"][:3].lower()]
    elif groups["en_month"]:
        start_month = end_month = _MONTH_NUMBERS[groups["en_month"][:3].lower()]
    elif groups["quarter"]:
        start_month = 3 * int(groups["quarter"]) - 2
        end_month = 3 * int(groups["last_quarter"] or groups["quarter"])
    elif groups["half"]:
        end_month = 6 * int(groups["half"])
        start_month = end_month - 5
    start, end = match.span()
    return Period(year, start_month, end_month, start_day, end_day, text[start:end], start, end)


_LONE_EN_MONTH = re.compile(rf"{_EN_MONTH}\.?", re.IGNORECASE | re.ASCII)


def parse_periods(text: str) -> list[Period]:
    """Return reporting periods in source order.

    A text that is nothing but an English month name ("Sep", "September") is that month,
    as in a table's column header. Inside prose a month name needs a year ("Sep 2025"),
    because words such as "may" and "march" are ambiguous there.
    """
    normalized = normalize_width(text)
    lone = normalized.strip()
    if _LONE_EN_MONTH.fullmatch(lone):
        month = _MONTH_NUMBERS[lone[:3].lower()]
        start = len(normalized) - len(normalized.lstrip())
        end = start + len(lone)
        return [Period(None, month, month, None, None, text[start:end], start, end)]
    return [
        period
        for match in _PERIOD.finditer(normalized)
        if (period := _period(text, match)) is not None
    ]


_CURRENCIES = {
    "NT$": "TWD",
    "NTD": "TWD",
    "TWD": "TWD",
    "新台幣": "TWD",
    "台幣": "TWD",
    "US$": "USD",
    "USD": "USD",
    "$": "USD",
    "美元": "USD",
    "美金": "USD",
    "HK$": "HKD",
    "HKD": "HKD",
    "港幣": "HKD",
    "港元": "HKD",
    "RMB": "CNY",
    "CNY": "CNY",
    "¥": "CNY",
    "人民幣": "CNY",
    "JP¥": "JPY",
    "日圓": "JPY",
    "日元": "JPY",
    "€": "EUR",
    "歐元": "EUR",
    "£": "GBP",
}
# Construct the Decimal with an exponent to avoid rounding long inputs.
_POWERS = {
    "千": 3,
    "萬": 4,
    "十萬": 5,
    "百萬": 6,
    "千萬": 7,
    "億": 8,
    "十億": 9,
    "百億": 10,
    "千億": 11,
    "萬億": 12,
    "兆": 12,
    "k": 3,
    "thousand": 3,
    "m": 6,
    "mn": 6,
    "million": 6,
    "b": 9,
    "bn": 9,
    "billion": 9,
    "tn": 12,
    "trillion": 12,
}
# Before a unit, 兆 is the prefix mega (300兆瓦 is 300 MW, 300兆寬頻 300 Mbps), not 10**12.
_NOT_MEGA = "(?!瓦|赫|位|比特|字節|字节|焦耳|帕|伏|歐(?!元)|像素|畫素|寬頻|頻寬|宽带|带宽)"
# The second and third part of a compound amount (1兆2,000億 / 3億5,000萬 / 3億5千萬): a
# number of fewer than 10,000 units of the 億 or 萬 that follows it.
_PART = rf"""
    (?:[0-9](?:\.[0-9]+)?[ ]?千|[0-9]{{1,2}}(?:\.[0-9]+)?[ ]?百|[0-9]{{1,3}}(?:\.[0-9]+)?[ ]?十
      | (?:[0-9],[0-9]{{3}}|[0-9]{{1,4}})(?:\.[0-9]+)?|{_HAN}+)
"""
# Exact arithmetic for the parts of a compound amount, whatever the number of digits.
_EXACT = Context(prec=MAX_PREC, Emax=MAX_EMAX, Emin=MIN_EMIN)

_QUANTITY = re.compile(
    rf"""
    (?:(?P<hedge>將近|大約|約略|超過|約|近|逾|~|
        (?<![a-z])(?:about|approx\.?|approximately|around|nearly|over|more\s+than)(?![a-z])
    )\s*)?
    (?:(?P<open>\()\s*|(?P<times>倍|×|(?<![a-z])x)\s*)?
    (?:(?P<prefix>NT\$|US\$|HK\$|NTD|TWD|USD|HKD|RMB|CNY|JP¥|[¥€£$])\s*)?
    (?P<sign>[+–—-])?
    (?:
        (?P<number>(?:[0-9]{{1,3}}(?:,[0-9]{{3}})+|[0-9]+)(?P<fraction>\.[0-9]+)?)
      | (?P<han>(?:(?!百分點){_HAN})+)
    )
    (?:[ ]?(?P<scale>十萬|百萬|千萬|十億|百億|千億|萬億|[千萬億]|兆{_NOT_MEGA}|
        (?:thousand|million|billion|trillion|mn|bn|tn|k|m|(?-i:B))(?![a-z])))?
    (?(fraction)|
        (?:(?<=兆)[ ]?(?P<yi>{_PART})[ ]?億)?
        (?:(?<=[兆億])[ ]?(?P<wan>{_PART})[ ]?萬)?
    )
    (?:\s*(?P<suffix>新台幣|台幣|美元|美金|港幣|港元|人民幣|日圓|日元|歐元|元|塊))?
    (?(open)\s*\)|
        (?:\s*(?:
            (?P<points>個?百分點|(?:ppt?|percentage\s+points?)(?![a-z]))
          | (?P<percent>%|percent(?![a-z]))
          | (?P<multiple>倍|×|x(?![a-z]))
          | (?:AI\s+)?(?P<counter>門市|[家店間人位名個筆次天日]|
                (?:stores?|outlets|people|users|employees|staff|agents|AIs)(?![a-z]))
        ))?
    )
    """,
    re.IGNORECASE | re.ASCII | re.VERBOSE,
)

# Other numeric spans which do not describe a metric.
_EXCLUDED = re.compile(
    rf"""
        (?<![a-z])p\.\s*[0-9]+|第\s*[0-9]+\s*頁
      | (?<![a-z])v[0-9]+(?:\.[0-9]+)*|(?<![0-9])[0-9]+(?:\.[0-9]+){{2,}}
      | [0-9]{{1,2}}:[0-9]{{2}}(?::[0-9]{{2}})?
      | (?<![a-z0-9])(?:{_DAY}\s+)?{_EN_MONTH}\.?
        (?:\s+{_DAY},?)?\s+{_YEAR}(?![0-9])
      | (?<![0-9])(?:
            {_YEAR}[-/]{_MONTH}(?:[-/]{_DAY})?
          | {_MONTH}[-/]{_DAY}[-/]{_YEAR}
          | {_DAY}[-/]{_MONTH}[-/]{_YEAR}
          | [0-9]{{4}}(?=\s*年)
          | {_YEAR}(?=\s*[月Q])
        )(?![0-9])
    """,
    re.IGNORECASE | re.ASCII | re.VERBOSE,
)


def _unit(match: re.Match[str], scale: str | None) -> QuantityUnit:
    if match["points"]:
        return QuantityUnit.PERCENT_POINT
    if match["percent"]:
        return QuantityUnit.PERCENT
    if match["multiple"] or match["times"]:
        return QuantityUnit.MULTIPLE
    if match["prefix"] or match["suffix"]:
        return QuantityUnit.CURRENCY
    if match["counter"]:
        return QuantityUnit.COUNT
    if scale and not scale.isascii():
        return QuantityUnit.CURRENCY
    return QuantityUnit.PLAIN


def _part(raw: str, power: int) -> Decimal:
    """One later part of a compound amount: 2,000 (億) -> 2E+11, 5千 (萬) -> 5E+7."""
    raw = raw.replace(" ", "")
    if raw[0] not in "0123456789":
        return Decimal(f"{_small_number(raw)}e{power}")
    place = {"十": 1, "百": 2, "千": 3}.get(raw[-1], 0)
    return Decimal(f"{raw.rstrip('十百千').replace(',', '')}e{power + place}")


def _quantity(text: str, match: re.Match[str]) -> Quantity | None:
    scale = match["scale"]
    scale_word = text[match.start("scale") : match.end("scale")] if scale else None
    if han := match["han"]:
        # In 三百萬 the scale is 百萬, but in 三百八十萬 the coefficient is 380.
        if len(han) == 2 and han[0] in _DIGITS and han[1] + (scale or "") in _POWERS:
            scale = scale_word = han[1] + (scale or "")
            han = han[0]
        digits = str(_small_number(han))
    else:
        digits = match["number"].replace(",", "")
    unit = _unit(match, scale)
    if han and len(han) == 1 and not scale and unit is QuantityUnit.PLAIN:
        return None
    if scale:
        digits += f"e{_POWERS[scale.lower()]}"
    value = Decimal(digits)
    for part, power in (("yi", 8), ("wan", 4)):
        if match[part]:
            value = _EXACT.add(value, _part(match[part], power))
    if match["open"] or match["sign"] in {"-", "–", "—"}:
        value = value.copy_negate()
    marker = match["prefix"] or match["suffix"] or ""
    currency = _CURRENCIES.get(marker.upper())
    start, end = match.span()
    counter = text[match.start("counter") : match.end("counter")] if match["counter"] else None
    return Quantity(
        value,
        unit,
        currency,
        bool(match["hedge"]),
        scale_word,
        counter if unit is QuantityUnit.COUNT else None,
        text[start:end],
        start,
        end,
    )


def parse_quantities(text: str) -> list[Quantity]:
    """Read quantities in the gaps between dates, periods and other numeric labels."""
    normalized = normalize_width(text)
    excluded = [(p.start, p.end) for p in parse_periods(text)]
    excluded.extend(m.span() for m in _EXCLUDED.finditer(normalized))
    excluded.sort()
    excluded.append((len(text), len(text)))

    result: list[Quantity] = []
    cursor = 0
    for start, end in excluded:
        if cursor < start:
            result.extend(
                quantity
                for match in _QUANTITY.finditer(normalized, cursor, start)
                if (quantity := _quantity(text, match)) is not None
            )
        cursor = max(cursor, end)
    return result


def ratio(numerator: Quantity, denominator: Quantity) -> Decimal | None:
    """Divide compatible quantities with a nonzero denominator."""
    if denominator.value == 0 or numerator.unit != denominator.unit:
        return None
    if (
        numerator.unit is QuantityUnit.CURRENCY
        and numerator.currency is not None
        and denominator.currency is not None
        and numerator.currency != denominator.currency
    ):
        return None
    return numerator.value / denominator.value
