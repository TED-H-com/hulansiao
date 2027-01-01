"""Reconcile an explicit rise or fall with the two levels in the same clause.

The annual cross-slide check needs dated facts. Here the wording itself links the
values, so no metric classification, date inference or unit conversion is needed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from decimal import Decimal
from itertools import chain
from typing import Final

from hulansiao.core.models import Basis, EngineId, Finding, ImpactTier, Verdict
from hulansiao.core.numbers import normalize_width
from hulansiao.engines.base import make_finding
from hulansiao.engines.equations import DECK_EQUATION_LIMIT, Equation
from hulansiao.engines.pptx_forensics.facts import decimal_text, plain_number
from hulansiao.engines.proportions import ProportionSource

_LIMIT: Final = 5
_NUMBER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3}|0|[1-9][0-9]{0,11})(?:\.[0-9]{1,6})?"
# Bound spaces and avoid repartitioning a gap across optional unit and currency tokens.
_GAP = r"[ ]{0,4}+"
_SPACE = r"[ ]{1,4}+"
_YEAR = r"(?:19|20)[0-9]{2}"
_RATE = r"[0-9]{1,5}(?:\.[0-9]{1,6})?"
# Require identical explicit prefixes and suffixes. A scale on just one side
# (e.g. "from 500 to 1 million") could apply to one or both levels.
_END = r"(?=[ ]{0,4}(?:$|[!;。:()」]|[.,](?![0-9])))"
_MOVE = re.compile(
    rf"""
    (?:
        \b(?:(?P<up>rose|grew|increased|climbed|expanded|moved{_SPACE}up)
           |fell|dropped|declined|decreased|contracted|moved{_SPACE}down)
        {_SPACE}(?:(?:by{_SPACE})?(?P<rate>{_RATE}){_GAP}%{_SPACE})?from{_SPACE}
      | (?P<zh>[從从由自]){_GAP}(?:(?P<zh_from>{_YEAR}){_GAP}年的{_GAP})?
    )
    (?P<prefix>NT\$|US\$|HK\$|USD|NTD|TWD|HKD|CNY|RMB|[$€£¥]|新台幣|台幣|人民幣|){_GAP}
    (?P<first>{_NUMBER})(?:{_SPACE})?
    (?P<unit>
        (?:(?:千萬|百萬|十萬|十億|[千萬万億亿兆]|thousand|million|billion|mn|bn|[kMB])[ ]?)?
        (?:美元|元|港元|日圓|[家名人件次筆個位間店份票例台輛項張戶箱盒封套本支包]|公斤|公噸|公里|小時|分鐘|秒
          |users|people|stores|employees|cases|visitors|subscribers|orders|downloads|customers
          |participants|respondents|patients|students|households|votes|units|tonnes
          |parcels|crates|packages|tickets|items|boxes|%)?
    )
    (?(zh)
        {_GAP}(?:(?P<zh_up>擴增|增加|增長|增长|成長|提高|上升|上漲|增|升|漲)
        |減少|减少|下降|降低|下跌|減|降|跌)(?:至|到|為|为){_GAP}
        (?(zh_from){_GAP}(?P<zh_to>{_YEAR}){_GAP}年的{_GAP})
      | (?:{_SPACE}in{_SPACE}(?P<en_from>{_YEAR}))?{_SPACE}to{_SPACE}
    )
    (?P=prefix){_GAP}(?P<last>{_NUMBER})(?:{_SPACE})?(?P=unit)
    (?(en_from){_SPACE}in{_SPACE}(?P<en_to>{_YEAR}))
    (?:{_END}|(?={_SPACE}(?:in|during|over)[ ]))
    """,
    re.IGNORECASE | re.ASCII | re.VERBOSE,
)
# Exclude a second subject by taking only an immediately attached rate.
_AFTER = re.compile(
    rf"""
    {_GAP}(?:,|\(){_GAP}
    (?:
      (?:(?P<up>(?:成長|增長|增长)(?:率|幅度)?|增加|增幅|上升|漲幅
        |up{_SPACE}|an{_SPACE}increase{_SPACE}of{_SPACE}
        |growing{_SPACE}by{_SPACE}|a{_SPACE}gain{_SPACE}of{_SPACE})
      |減少|减少|下降|降幅|減幅|跌幅|down{_SPACE}|a{_SPACE}decrease{_SPACE}of{_SPACE}
        |shrinking{_SPACE}by{_SPACE}|a{_SPACE}loss{_SPACE}of{_SPACE})
      {_GAP}(?:了|為|为|達|:)?{_GAP}(?P<rate>{_RATE}){_GAP}%
      | (?:a{_SPACE})?(?P<amount>{_RATE}){_GAP}%{_SPACE}
        (?:(?P<rise>increase|growth)|decrease|decline)
    )\)?{_END}
    """,
    re.IGNORECASE | re.ASCII | re.VERBOSE,
)
# A YoY rate can be tied to the levels only when both consecutive years are explicit.
_ANNUAL_AFTER = re.compile(
    rf"""
    {_GAP}(?:,|\(){_GAP}
    (?:
        (?:a{_SPACE})?(?:year[ -]over[ -]year|YoY){_SPACE}
        (?:(?P<up>increase|growth)|decrease|decline){_SPACE}of{_SPACE}
      | (?:(?P<zh_up>年增|年成長)|年減|年降)(?:率|幅)?{_GAP}(?:為|为|達|:)?{_GAP}
    )
    (?P<rate>{_RATE}){_GAP}%\)?{_END}
    """,
    re.IGNORECASE | re.ASCII | re.VERBOSE,
)
# Ranks can improve when their numbers fall. Adjusted, annualized and YoY
# percentages need not be the simple change between the two printed levels.
_QUALIFIER = re.compile(
    r"\b(?:rank(?:ing)?s?|position|not|never|no|neither|if|adjusted|organic|real|"
    r"projected|expected|forecast|target|estimated|approximately|roughly|"
    r"annualized|annualised|compound|cagr|yoy|qoq|mom|per (?:year|month)|"
    r"(?:year|quarter|month)[ -]over[ -](?:year|quarter|month)|constant currency)\b|"
    r"n['’]t\b|排名|名次|排行|未|不|沒有|並非|是否|若|假設|調整|调整|複合|复合|年化|"
    r"同比|環比|环比|[年月季][增減]|每年|實質|固定匯率|預計|預估|估算|目標",
    re.IGNORECASE | re.ASCII,
)


def half_unit(value: Decimal) -> Decimal:
    """Half of one unit in the last displayed decimal place, including trailing zeros."""
    return Decimal("0.5").scaleb(int(value.as_tuple().exponent))


def change_discrepancy(first: Decimal, last: Decimal, up: bool, rate: Decimal | None) -> str | None:
    left, right = half_unit(first), half_unit(last)
    if (first - last if up else last - first) > left + right:
        return "direction"
    if rate is None or first <= left:
        return None
    # Bound the change over both rounding intervals. Allow a further point
    # of slack in addition to the rounding of the printed percentage.
    low = (last - right) / (first + left) * 100 - 100
    high = (last + right) / (first - left) * 100 - 100
    slack = 1 + half_unit(rate)
    if not low - slack <= rate <= high + slack:
        return "rate"
    return None


# Current level first, followed by comparisons to one or two explicitly priced bases.
# Each from-clause must carry its own rate. A preceding quarter alone has no value.
_MONEY = rf"""
    (?P<currency>NT\$|US\$|HK\$|USD|NTD|TWD|HKD|CNY|RMB|[$€£¥])?{_GAP}
    (?P<value>{_NUMBER})
    (?:{_GAP}(?P<scale>thousand|million|billion|trillion|mn|bn))?
"""
_REPORTED = re.compile(
    rf"""
    \b(?:(?:net|gross|operating|total|consolidated){_SPACE})?
    (?:revenues?|sales|income|profits?|expenses?)
    {_SPACE}(?:was|were|reached|totaled|totalled|stood{_SPACE}at){_SPACE}
    {_MONEY}{_GAP},{_GAP}(?:representing{_SPACE})?
    """,
    re.IGNORECASE | re.ASCII | re.VERBOSE,
)
_COMPARISON = re.compile(
    rf"""
    (?:an?{_SPACE})?(?P<rate>{_RATE}){_GAP}%{_SPACE}
    (?:(?P<up>increase|growth|gain)|decrease|decline|drop)
    {_SPACE}from{_SPACE}{_MONEY}
    (?:{_SPACE}(?:in|for){_SPACE}(?:[1-4]Q[0-9]{{2,4}}|Q[1-4]{_SPACE}{_YEAR}|{_YEAR}))?
    (?:{_END}|(?={_SPACE}and{_SPACE}))
    """,
    re.IGNORECASE | re.ASCII | re.VERBOSE,
)
_ANOTHER = re.compile(rf"(?:{_GAP},)?{_SPACE}and{_SPACE}", re.IGNORECASE)
type _Change = tuple[int, int, Decimal, Decimal, bool, Decimal | None]


def _money(match: re.Match[str]) -> Decimal:
    return Decimal(match["value"].replace(",", ""))


def _reported_changes(text: str) -> Iterator[_Change]:
    for current in _REPORTED.finditer(text):
        if not current["currency"] and not current["scale"]:
            continue
        cursor = current.end()
        for _ in range(2):
            base = _COMPARISON.match(text, cursor)
            if not base:
                break
            end = base.end()
            if _QUALIFIER.search(text, max(0, current.start() - 80), end + 80):
                break
            if (
                all(
                    (current[k] or "").casefold() == (base[k] or "").casefold()
                    for k in ("currency", "scale")
                )
                and _money(base) > 0
            ):
                up = bool(base["up"])
                rate = Decimal(base["rate"]) * (1 if up else -1)
                yield current.start(), end, _money(base), _money(current), up, rate
            another = _ANOTHER.match(text, end)
            if not another:
                break
            cursor = another.end()


def _forward_changes(text: str) -> Iterator[_Change]:
    for match in _MOVE.finditer(text):
        start, end = match.span()
        year = match["zh_from"] or match["en_from"]
        if year and int(match["zh_to"] or match["en_to"]) != int(year) + 1:
            continue
        first = Decimal(match["first"].replace(",", ""))
        last = Decimal(match["last"].replace(",", ""))
        if (
            not match["unit"]
            and not match["prefix"]
            and any(
                re.fullmatch(r"(?:19|20)[0-9]{2}|2100", n) for n in (match["first"], match["last"])
            )
        ):
            continue
        up = bool(match["up"] or match["zh_up"])
        stated = match["rate"]
        context_end = end
        if year and not stated and (annual := _ANNUAL_AFTER.match(text, end)):
            if bool(annual["up"] or annual["zh_up"]) != up:
                continue
            stated = annual["rate"]
            end = annual.end()
        elif (
            not stated
            and (after := _AFTER.match(text, end))
            and bool(after["up"] or after["rise"]) == up
        ):
            stated = after["rate"] or after["amount"]
            context_end = end = after.end()
        # "10% to 20%" is +10 points or +100%. Only check its direction.
        rate = Decimal(stated) * (1 if up else -1) if stated and "%" not in match["unit"] else None
        # Exempt only the matched annual rate wording, never surrounding qualifiers.
        if _QUALIFIER.search(text, max(0, start - 80), context_end) or _QUALIFIER.search(
            text, end, end + 80
        ):
            continue
        end = start + len(text[start:end].rstrip())
        yield start, end, first, last, up, rate


def change_findings(
    sources: Iterable[ProportionSource],
    *,
    include_verified: bool = False,
    engine: EngineId = EngineId.PPTX,
    join_wrapped_lines: bool = False,
) -> list[Finding]:
    detector = f"{engine.name.lower()}.change"
    limit = DECK_EQUATION_LIMIT if include_verified else _LIMIT
    findings: list[Finding] = []
    seen: set[tuple[Decimal, Decimal, bool, Decimal | None]] = set()
    for source in sources:
        text = normalize_width(source.text)
        if join_wrapped_lines:
            text = text.replace("\n", " ")
        for start, end, first, last, up, rate in chain(
            _forward_changes(text), _reported_changes(text)
        ):
            key = (first, last, up, rate)
            if key in seen:
                continue
            reason = change_discrepancy(*key)
            equation = (
                Equation(
                    "change", f"({last} ÷ {first} − 1) × 100", (last / first - 1) * 100, rate, "%"
                )
                if rate is not None and first > 0
                else None
            )
            if reason is None:
                if not include_verified or equation is None or not equation.agrees:
                    continue
                seen.add(key)
                findings.append(
                    equation.finding(
                        engine,
                        detector,
                        source.text[start:end],
                        source.anchor(source.offset + start, source.offset + end),
                    )
                )
                if len(seen) == limit:
                    return findings
                continue
            seen.add(key)
            anchor = source.anchor(source.offset + start, source.offset + end)
            direction = "increase" if up else "decrease"
            computed = None
            if reason == "direction":
                claim = "an increase" if up else "a decrease"
                title = f"The report describes the change from {first} to {last} as {claim}"
                detail = f"The second figure is {'lower' if up else 'higher'} than the first."
            else:
                computed = (last / first - 1) * 100
                percent = plain_number(computed, 3)
                title = f"The computed change of {percent}% differs from the stated {rate}%"
                detail = f"({last} ÷ {first} − 1) × 100 ≈ {percent}% after rounding."
            at_limit = len(seen) == limit
            note = (
                f" This check stopped at {_LIMIT} distinct discrepancies."
                if at_limit and not include_verified
                else ""
            )
            findings.append(
                make_finding(
                    engine=engine,
                    detector=detector,
                    title=title,
                    claim_text=source.text[start:end],
                    impact=ImpactTier.QUANTITATIVE_METRIC,
                    verdict=Verdict.INTERNAL_CONTRADICTION,
                    basis=Basis.DETERMINISTIC,
                    confidence=0.9,
                    explanation=f"{detail} Check the units, period and baseline.{note}",
                    evidence=[anchor],
                    claim_anchors=[anchor],
                    trace={
                        **(equation.trace() if equation and reason == "rate" else {}),
                        "reason": reason,
                        "before": str(first),
                        "after": str(last),
                        "direction": direction,
                        "stated_change_percent": str(rate) if rate is not None else None,
                        "computed_change_percent": decimal_text(computed)
                        if computed is not None
                        else None,
                        "limit_reached": at_limit,
                    },
                )
            )
            if at_limit:
                return findings
    return findings
