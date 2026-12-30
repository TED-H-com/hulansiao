"""Figures in news text and the context that says what they measure.

core.numbers reads amounts, percentages, multiples and counts. News headlines add change words
it does not know: 三成 (30%), 翻倍 (doubled), 腰斬 (halved), 百分之三十, 三分之一, tripled,
two-fold. A figure keeps every reading a careful reader could take, because 增加2倍 is used
for both x2 and x3 in practice: a headline figure is "supported" when any reading matches the
body, and "larger" only when every reading is larger.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Final, Literal

from hulansiao.core.numbers import Quantity, QuantityUnit, normalize_width, parse_quantities
from hulansiao.engines.news_forensics.lexicon import (
    BASELINE_AFTER,
    BASELINE_BEFORE,
    CLAUSE_SPLIT,
    CONJUNCTION_EN,
    GENERIC_SUBJECT,
    GROWTH,
    LEADING_CONNECTIVE,
    METRIC_KEY,
    METRIC_RE,
    QUALIFIER,
    SPAN_RE,
    SPEECH_ZH,
    YEAR_RE,
    YEAR_WORDS,
)
from hulansiao.engines.news_forensics.similarity import cjk_ratio

Bound = Literal["exact", "at_least", "at_most", "about"]
Comparison = Literal["supports", "larger", "smaller", "incomparable"]

_CN: Final = {
    "零": 0,
    "一": 1,
    "二": 2,
    "兩": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}
_EN_NUMBERS: Final = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_COUNTER_CLASS: Final = {
    "人": "people",
    "名": "people",
    "位": "people",
    "people": "people",
    "users": "people",
    "employees": "people",
    "staff": "people",
    "agents": "people",
    "家": "venues",
    "間": "venues",
    "店": "venues",
    "門市": "venues",
    "store": "venues",
    "stores": "venues",
    "outlets": "venues",
    "個": "items",
    "筆": "records",
    "次": "times",
    "天": "days",
    "日": "days",
}
_CHENG: Final = re.compile(
    r"(?<![0-9.])(?P<a>[0-9](?:\.[0-9])?|十|[一二兩三四五六七八九])\s*成"
    r"(?P<b>[0-9一二三四五六七八九](?![0-9]))?"
    r"(?![長立為功本員交果分熟年績就效品敗形真型行群像])"
)
_IDIOM_CHENG: Final = re.compile(r"八成(?=[是會要在不沒就])|一成不變")
_DOUBLE: Final = re.compile(r"翻(?P<n>[一二兩三四五六七八九十]|[0-9]{1,2})?\s*倍|倍增")
_HALVE: Final = re.compile(r"腰斬|減半|砍半|少一半|剩一半|對半砍")
_PERCENT_CN: Final = re.compile(
    r"百分之(?P<n>[0-9]+(?:\.[0-9]+)?|[零一二兩三四五六七八九十百]+)(?:點(?P<d>[零一二三四五六七八九]+))?"
)
_FRACTION: Final = re.compile(
    r"(?P<den>[0-9]+|[一二兩三四五六七八九十]+)\s*分之\s*(?P<num>[0-9]+|[一二兩三四五六七八九十]+)"
)
_EN_CHANGE: Final = re.compile(
    r"(?<![A-Za-z])(?:(?P<word>doubl|tripl|quadrupl)(?:e|ed|es|ing)"
    r"|(?P<fold>two|three|four|five|ten|[0-9]{1,2})[- ]?fold"
    r"|(?P<halve>halv(?:e|ed|es|ing)|cut in half))(?![A-Za-z])",
    re.IGNORECASE,
)
_AT_LEAST_BEFORE: Final = re.compile(
    r"(?:逾|超過|超逾|多達|高達|至少|突破|破|more than|over|at least|above)\s*$", re.IGNORECASE
)
_AT_MOST_BEFORE: Final = re.compile(
    r"(?:將近|接近|近|不到|未滿|nearly|almost|under|below)\s*$", re.IGNORECASE
)
_ABOUT_BEFORE: Final = re.compile(
    r"(?:約|大約|約略|估計|預估|about|approximately|approx\.?|around|roughly|~)\s*$", re.IGNORECASE
)
_AFTER_BOUND: Final = re.compile(r"^\s*(?:以上|多|餘|有餘|\+)")
_AFTER_UPPER: Final = re.compile(r"^\s*(?:以下|以內|左右)")
_DATE_TAIL: Final = re.compile(r"^\s*[)）]?\s*[日號月年時點分]")
_ATTRIBUTION: Final = re.compile(rf"^[^，,]{{0,16}}?{SPEECH_ZH}\s*")


@dataclass(frozen=True)
class Reading:
    """One way to read a figure. `base` is 1 for a growth factor derived from a change
    (成長25% read as x1.25), so tolerances apply to the change and not to the factor."""

    unit: str
    value: Decimal
    precision: Decimal = Decimal(0)
    base: Decimal = Decimal(0)


@dataclass(frozen=True)
class Figure:
    raw: str
    start: int
    end: int
    unit: QuantityUnit
    currency: str | None
    counter: str | None
    bound: Bound
    readings: tuple[Reading, ...]

    @property
    def primary(self) -> Reading:
        return self.readings[0]


@dataclass(frozen=True)
class FigureContext:
    """What a figure measures: metric, qualifiers, period and the clause's explicit subject.

    `subject_stated` is False when the figure's clause names no subject at all, not even
    公司 or it; `subject` is then the first explicit subject of an earlier clause of the
    sentence (松丘食品今日公布財報，2025年營收3.5億元), or "" when there is none.
    """

    metric: str | None
    qualifiers: frozenset[str]
    year: str | None
    span: str | None
    subject: str
    clause: tuple[int, int]
    metric_word: str = ""
    subject_stated: bool = True

    @property
    def period(self) -> str | None:
        parts = [p for p in (self.year, self.span) if p]
        return " ".join(parts) if parts else None


def cn_number(token: str) -> int | None:
    """Arabic digits or a small Chinese numeral (up to 九百九十九)."""
    if token.isdigit():
        return int(token)
    total, digit = 0, None
    for char in token:
        if char == "百":
            total += (digit if digit is not None else 1) * 100
            digit = None
        elif char == "十":
            total += (digit if digit is not None else 1) * 10
            digit = None
        elif char in _CN:
            digit = _CN[char]
        else:
            return None
    return total + (digit or 0)


def _precision(quantity: Quantity) -> Decimal:
    """Quantum of a stated value: 8.2億 -> 1e7, 24億 -> 1e8, 1,200 -> 100, 30% -> 1."""
    value = quantity.value
    digits = re.sub(r"[^0-9.]", "", normalize_width(quantity.raw).split("e")[0])
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int):
        return Decimal(0)
    if "." not in digits and abs(value) >= 1000:
        normalized = value.normalize().as_tuple().exponent
        if isinstance(normalized, int):
            exponent = max(exponent, normalized)
    return Decimal(1).scaleb(exponent)


def _bound(text: str, start: int, end: int, raw: str) -> Bound:
    before = normalize_width(text[max(0, start - 8) : start])
    after = text[end : end + 4]
    head = normalize_width(raw)
    if re.match(r"(?:逾|超過|over|more\s+than)", head, re.IGNORECASE) or _AT_LEAST_BEFORE.search(
        before
    ):
        return "at_least"
    if _AFTER_BOUND.match(after):
        return "at_least"
    if re.match(r"(?:將近|近|nearly)", head, re.IGNORECASE) or _AT_MOST_BEFORE.search(before):
        return "at_most"
    if (
        re.match(r"(?:約|大約|約略|about|approx|around|~)", head, re.IGNORECASE)
        or _ABOUT_BEFORE.search(before)
        or _AFTER_UPPER.match(after)
    ):
        return "about"
    return "exact"


def _growth_before(text: str, start: int) -> bool:
    return bool(GROWTH.search(text[max(0, start - 6) : start]))


def _unit_key(unit: QuantityUnit, counter: str | None) -> str:
    if unit is QuantityUnit.COUNT:
        return f"COUNT:{_COUNTER_CLASS.get((counter or '').lower(), counter or '')}"
    return unit.value


def _special(text: str) -> list[Figure]:
    """Change words and Chinese percent forms that core.numbers does not read."""
    out: list[Figure] = []
    hundred = Decimal(100)
    for match in _CHENG.finditer(text):
        if _IDIOM_CHENG.match(text, match.start()):
            continue
        a, b = match["a"], match["b"]
        tens = Decimal(a) if a[0].isdigit() else Decimal(_CN.get(a, 10))
        ones = Decimal(0)
        if b:
            ones = Decimal(b) if b.isdigit() else Decimal(_CN[b])
        percent = tens * 10 + ones
        readings = [Reading("PERCENT", percent, Decimal(1) if b else Decimal(10))]
        if _growth_before(text, match.start()):
            readings.append(Reading("MULTIPLE", 1 + percent / hundred, base=Decimal(1)))
        out.append(_figure(text, match, QuantityUnit.PERCENT, readings))
    for match in _DOUBLE.finditer(text):
        n_raw = match["n"]
        n = cn_number(n_raw) if n_raw else 1
        if match.group(0) == "倍增" or not n or n == 1:
            readings = [Reading("MULTIPLE", Decimal(2)), Reading("PERCENT", hundred)]
        else:
            readings = [
                Reading("MULTIPLE", Decimal(n + 1), base=Decimal(1)),
                Reading("MULTIPLE", Decimal(n)),
                Reading("MULTIPLE", Decimal(2**n)),
                Reading("PERCENT", Decimal(n) * hundred),
            ]
        out.append(_figure(text, match, QuantityUnit.MULTIPLE, readings))
    for match in _HALVE.finditer(text):
        readings = [Reading("PERCENT", Decimal(50)), Reading("MULTIPLE", Decimal("0.5"))]
        out.append(_figure(text, match, QuantityUnit.PERCENT, readings))
    for match in _PERCENT_CN.finditer(text):
        number = match["n"]
        whole = Decimal(number) if number[0].isdigit() else Decimal(cn_number(number) or 0)
        decimals = match["d"]
        if decimals:
            whole += Decimal("0." + "".join(str(_CN[c]) for c in decimals))
        out.append(_figure(text, match, QuantityUnit.PERCENT, [Reading("PERCENT", whole)]))
    for match in _FRACTION.finditer(text):
        den, num = cn_number(match["den"]), cn_number(match["num"])
        if not den or num is None or num > den:
            continue
        share = (Decimal(num) / Decimal(den) * hundred).quantize(Decimal("0.1"))
        out.append(_figure(text, match, QuantityUnit.PERCENT, [Reading("PERCENT", share)], "about"))
    for match in _EN_CHANGE.finditer(text):
        if match["halve"]:
            readings = [Reading("PERCENT", Decimal(50)), Reading("MULTIPLE", Decimal("0.5"))]
        else:
            word = (match["word"] or "").lower()
            fold = (match["fold"] or "").lower()
            factor = {"doubl": 2, "tripl": 3, "quadrupl": 4}.get(word) or (
                int(fold) if fold.isdigit() else _EN_NUMBERS.get(fold, 0)
            )
            if not factor:
                continue
            readings = [
                Reading("MULTIPLE", Decimal(factor)),
                Reading("PERCENT", Decimal(factor - 1) * hundred),
            ]
        out.append(_figure(text, match, QuantityUnit.MULTIPLE, readings))
    return out


def _figure(
    text: str,
    match: re.Match[str],
    unit: QuantityUnit,
    readings: list[Reading],
    bound: Bound | None = None,
) -> Figure:
    start, end = match.span()
    return Figure(
        raw=text[start:end],
        start=start,
        end=end,
        unit=unit,
        currency=None,
        counter=None,
        bound=bound or _bound(text, start, end, text[start:end]),
        readings=tuple(readings),
    )


def _skip(text: str, quantity: Quantity) -> bool:
    """Numbers that are labels rather than measurements (days, years, model names)."""
    if quantity.unit is QuantityUnit.COUNT and quantity.counter == "日":
        return True
    if quantity.unit is not QuantityUnit.PLAIN:
        return False
    if quantity.scale_word:
        return False
    before = text[max(0, quantity.start - 1) : quantity.start]
    after = text[quantity.end : quantity.end + 2]
    if _DATE_TAIL.match(after) or quantity.raw.lstrip().startswith(("(", "（")):
        return True
    if before[-1:].isascii() and before[-1:].isalpha():
        return True
    if quantity.raw.lstrip().startswith("-") and before[-1:].isalpha():
        return True
    value = abs(quantity.value)
    return value == value.to_integral_value() and 1900 <= value <= 2100


def extract_figures(text: str) -> list[Figure]:
    """Every measured figure in `text`, in source order, with offsets into `text`."""
    special = _special(text)
    taken = [(f.start, f.end) for f in special]
    figures = list(special)
    for quantity in parse_quantities(text):
        if any(quantity.start < e and s < quantity.end for s, e in taken):
            continue
        if _skip(text, quantity):
            continue
        value = abs(quantity.value)
        readings = [
            Reading(_unit_key(quantity.unit, quantity.counter), value, _precision(quantity))
        ]
        growth = _growth_before(text, quantity.start)
        if quantity.unit is QuantityUnit.MULTIPLE:
            if growth:
                readings.append(Reading("MULTIPLE", value + 1, base=Decimal(1)))
                readings.append(Reading("PERCENT", value * 100))
            elif value > 1:
                readings.append(Reading("PERCENT", (value - 1) * 100))
        elif quantity.unit is QuantityUnit.PERCENT and growth:
            readings.append(Reading("MULTIPLE", 1 + value / 100, base=Decimal(1)))
        figures.append(
            Figure(
                raw=quantity.raw.strip(),
                start=quantity.start,
                end=quantity.end,
                unit=quantity.unit,
                currency=quantity.currency,
                counter=quantity.counter,
                bound=_bound(text, quantity.start, quantity.end, quantity.raw),
                readings=tuple(readings),
            )
        )
    figures.sort(key=lambda f: f.start)
    return figures


def measured(figure: Figure) -> bool:
    """A figure worth comparing: not a bare small number without unit or scale."""
    if figure.unit is not QuantityUnit.PLAIN:
        return True
    return figure.primary.value >= 100


# --------------------------------------------------------------------------- comparison


_RATIO_UNITS: Final = frozenset({"PERCENT", "MULTIPLE"})


def same_unit(a: str, b: str) -> bool:
    """Equal units; a bare number (1,200) also matches an amount or a count (1,200元)."""
    if a == b:
        return True
    if "PLAIN" in (a, b):
        return a not in _RATIO_UNITS and b not in _RATIO_UNITS
    if a.startswith("COUNT:") and b.startswith("COUNT:"):
        return a == "COUNT:" or b == "COUNT:"
    return False


def compatible(a: Figure, b: Figure) -> bool:
    if a.currency and b.currency and a.currency != b.currency:
        return False
    return any(same_unit(ra.unit, rb.unit) for ra in a.readings for rb in b.readings)


def _round_to(value: Decimal, quantum: Decimal) -> Decimal:
    try:
        return (value / quantum).quantize(Decimal(1), rounding=ROUND_HALF_UP) * quantum
    except InvalidOperation:
        return value


def _close(head: Reading, body: Reading, h: Figure, b: Figure, primary: bool) -> bool:
    hv, bv = head.value, body.value
    # Relative tolerances are taken on the change part of a growth factor: x1.28 against
    # "about x1.25" differs by 12 % of the change, not by 2.4 % of the factor.
    base = max(head.base, body.base)
    scale_h, scale_b = abs(hv - base), abs(bv - base)
    if abs(hv - bv) <= scale_b * Decimal("0.005"):
        return True
    # Rounding to the headline's precision is accepted only while it stays within 5 %.
    if (
        primary
        and head.precision > 0
        and _round_to(bv, head.precision) == hv
        and abs(hv - bv) <= scale_b * Decimal("0.05")
    ):
        return True
    if h.bound == "at_least" and bv >= hv:
        return True
    if h.bound == "at_most" and hv - scale_h * Decimal("0.15") <= bv <= hv:
        return True
    if h.bound == "about" and abs(hv - bv) <= scale_h * Decimal("0.1"):
        return True
    return b.bound != "exact" and abs(hv - bv) <= scale_b * Decimal("0.1")


def compare(head: Figure, body: Figure) -> Comparison:
    """How a headline (or earlier) figure relates to a body (or later) figure."""
    if not compatible(head, body):
        return "incomparable"
    pairs = [
        (rh, rb, ih == 0 and ib == 0)
        for ih, rh in enumerate(head.readings)
        for ib, rb in enumerate(body.readings)
        if same_unit(rh.unit, rb.unit)
    ]
    if any(_close(rh, rb, head, body, primary) for rh, rb, primary in pairs):
        return "supports"
    if pairs and all(rh.value > rb.value for rh, rb, _ in pairs):
        return "larger"
    if pairs and all(rh.value < rb.value for rh, rb, _ in pairs):
        return "smaller"
    return "incomparable"


def ratio_text(head: Figure, body: Figure) -> str | None:
    """'2.0x' when the primary readings share a unit and the body value is not zero."""
    if not same_unit(head.primary.unit, body.primary.unit) or body.primary.value == 0:
        return None
    return f"{(head.primary.value / body.primary.value):.1f}x"


def derived(head: Figure, base: Figure, current: Figure) -> bool:
    """True when a percentage or multiple equals the change from `base` to `current`
    (營收由6.4億元增至8億元 supports 營收成長25%)."""
    if not (compatible(base, current) and base.primary.value > 0):
        return False
    factor = current.primary.value / base.primary.value
    change = abs(factor - 1) * 100
    for reading in head.readings:
        if reading.unit == "MULTIPLE" and abs(reading.value - factor) <= reading.value * Decimal(
            "0.05"
        ):
            return True
        tolerance = max(Decimal(1), reading.value * Decimal("0.03"), reading.precision / 2)
        if reading.unit == "PERCENT" and abs(reading.value - change) <= tolerance:
            return True
    return False


# --------------------------------------------------------------------------- context


def clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    left = 0
    for match in CLAUSE_SPLIT.finditer(text, 0, start):
        left = match.end()
    right_match = CLAUSE_SPLIT.search(text, end)
    right = right_match.start() if right_match else len(text)
    return left, right


def _span_key(match: re.Match[str]) -> str:
    groups = match.groupdict()
    first_n = groups["first_n"]
    if first_n:
        n = cn_number(first_n) or 0
        months = n * 3 if groups["first_unit"] == "季" else n
        return f"M1-{min(months, 12)}"
    quarter = groups["nth_q"] or groups["q"]
    if quarter:
        q = cn_number(quarter) or 1
        return f"M{3 * q - 2}-{3 * q}"
    if groups["first_q"]:
        return "M1-3"
    if groups["h1"] or (groups["h"] == "1") or (groups["en_h"] or "").lower() == "first":
        return "M1-6"
    if groups["h2"] or (groups["h"] == "2") or (groups["en_h"] or "").lower() == "second":
        return "M7-12"
    if groups["full"] or groups["en_full"]:
        return "M1-12"
    if groups["m_from"]:
        return f"M{groups['m_from']}-{groups['m_to']}"
    if groups["en_q"]:
        q = ["first", "second", "third", "fourth"].index(groups["en_q"].lower()) + 1
        return f"M{3 * q - 2}-{3 * q}"
    n_raw = (groups["en_n"] or "").lower()
    n = int(n_raw) if n_raw.isdigit() else _EN_NUMBERS.get(n_raw, 12)
    return f"M1-{n}"


def _year_key(match: re.Match[str], published_year: int | None) -> str:
    numeric = match.group(1) or match.group(2)
    if numeric:
        return numeric
    offset = YEAR_WORDS.get(match.group(0).lower(), YEAR_WORDS.get(match.group(0), 0))
    if published_year is not None:
        return str(published_year + offset)
    return f"year{offset:+d}"


def _is_baseline(text: str, match: re.Match[str]) -> bool:
    before = text[max(0, match.start() - 14) : match.start()]
    return bool(BASELINE_BEFORE.search(before) or BASELINE_AFTER.match(text, match.end()))


def period_in(
    text: str,
    published_year: int | None,
    start: int = 0,
    end: int | None = None,
    *,
    first: bool = False,
) -> tuple[str | None, str | None]:
    """Reporting year and span stated in text[start:end], comparison bases skipped: the last
    ones (nearest to a figure that follows) or, with `first`, the first ones (nearest to a
    figure that precedes, as in "rose 48% in the first half of 2026")."""
    stop = len(text) if end is None else end
    years = [
        _year_key(m, published_year)
        for m in YEAR_RE.finditer(text, start, stop)
        if not _is_baseline(text, m)
    ]
    spans = [_span_key(m) for m in SPAN_RE.finditer(text, start, stop)]
    pick = 0 if first else -1
    return (years[pick] if years else None), (spans[pick] if spans else None)


def figure_context(text: str, figure: Figure, published_year: int | None) -> FigureContext:
    """Metric, qualifiers, period and subject of the clause around a figure."""
    left, right = clause_bounds(text, figure.start, figure.end)
    metric_match = None
    for match in METRIC_RE.finditer(text, left, figure.start):
        metric_match = match
    if metric_match is None:
        metric_match = METRIC_RE.search(text, figure.end, right)
    metric_word = metric_match.group(0) if metric_match else ""
    metric = METRIC_KEY.get(metric_word.casefold()) if metric_match else None
    qualifiers = frozenset(m.group(0).lower() for m in QUALIFIER.finditer(text, left, figure.start))
    sentence_left = max(text.rfind(c, 0, figure.start) for c in "。！？!?\n") + 1
    # The clause before the figure, then (English only, up to a conjunction) the clause after
    # it ("rose 48% in the first half of 2026"), then the sentence before it. Chinese states
    # the period first; a year after a Chinese figure belongs to something else (3倍 明年登陸).
    windows = [(left, figure.start, False)]
    if cjk_ratio(text[left:right]) < 0.3:
        join = CONJUNCTION_EN.search(text, figure.end, right)
        windows.append((figure.end, join.start() if join else right, True))
    windows.append((sentence_left, figure.start, False))
    year: str | None = None
    span: str | None = None
    for lo, hi, after in windows:
        found_year, found_span = period_in(text, published_year, lo, hi, first=after)
        year, span = year or found_year, span or found_span
        if year and span:
            break
    anchors = [figure.start]
    if metric_match is not None and metric_match.start() < figure.start:
        anchors.append(metric_match.start())
    for pattern in (SPAN_RE, YEAR_RE):
        found = pattern.search(text, left, figure.start)
        if found:
            anchors.append(found.start())
    opening = text[left : min(anchors)]
    stated = bool(_subject_words(opening))
    return FigureContext(
        metric,
        qualifiers,
        year,
        span,
        clause_subject(opening) if stated else _earlier_subject(text, sentence_left, left),
        (left, right),
        metric_word,
        stated,
    )


def _earlier_subject(text: str, start: int, end: int) -> str:
    """The first explicit subject among the clauses of text[start:end]."""
    pos = start
    for match in CLAUSE_SPLIT.finditer(text, start, end):
        subject = clause_subject(text[pos : match.start()])
        if subject:
            return subject
        pos = match.end()
    return ""


def _subject_words(raw: str) -> str:
    """The opening of a clause without lead-ins, an attribution and a comparison word."""
    subject = LEADING_CONNECTIVE.sub("", raw.strip())
    attribution = _ATTRIBUTION.match(subject)
    if attribution:
        subject = subject[attribution.end() :]
    subject = BASELINE_BEFORE.sub("", subject.strip()).rstrip("的之 ")
    return re.sub(r"['’]s$", "", subject).strip()


def clause_subject(raw: str) -> str:
    """Explicit subject at the start of a clause; "" for 公司 / it / the company and the like.

    Lead-ins such as 另外 and an attribution (周品妤指出) are removed first.
    """
    subject = _subject_words(raw)
    return "" if GENERIC_SUBJECT.match(subject) else subject
