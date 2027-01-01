"""Compare explicitly dated report rows without inferring a subject from nearby text.

Native tables supply the row, column and value separately. PDF rows need an explicit
separator or a self-contained, labelled figure. Preserve all cells used to read a value.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Final

from hulansiao.core.models import (
    Basis,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    SlideAnchor,
    Verdict,
)
from hulansiao.core.numbers import normalize_width
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck, Slide, Table
from hulansiao.engines.pptx_forensics.facts import MAX_FACTS, Fact, decimal_text
from hulansiao.engines.pptx_forensics.lexicon import METRICS

REPORT_LIMIT: Final = 128
_PERIOD = re.compile(
    r"(?P<year>(?:19|20)[0-9]{2})(?:年度?)?(?:(?:[Qq]([1-4])|第([一二三四1-4])季)|(1[0-2]|0?[1-9])月)?"
)
_SCALE = {"": 1, "千": 1000, "萬": 10_000, "百萬": 1_000_000, "億": 100_000_000}
_UNIT = (
    r"(?:(?:百萬|千|萬|億)?(?:美元|港元|元|人次|人|戶|件|筆|間|家|本|份|台|張|次"
    r"|噸|公斤|度|公噸|公里|小時|箱|輛|名|位|個|套|批|冊|組|杯|支|棟|款)|%)"
)
_NUMBER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3}|0|[1-9][0-9]{0,11})(?:\.[0-9]{1,6})?"
_VALUE = re.compile(rf"(?P<num>{_NUMBER})(?P<unit>{_UNIT})?$")
_AMOUNT = re.compile(_NUMBER)
_CLASSIFIER = re.compile(_UNIT)
_DATED = re.compile(r"(?<![0-9])" + _PERIOD.pattern + r"(?![0-9])")
_YEAR_CONTEXT = re.compile(
    r"\b(?:in|for|during|year|year-end|as of|as at|end of|close of|fy|fiscal)\s*$",
    re.IGNORECASE,
)
# Only a single count noun with up to two modifiers can introduce an English quantity.
# Retain the full clause in the grouping key, including modifiers and date qualifiers.
_COUNT_NOUN = re.compile(
    r"(?:(?!(?:and|at|for|per|in|of|to|by|or)\b)[a-z]{2,20}(?:-[a-z]{2,16})? ){0,2}?"
    r"(?P<unit>[a-z]{2,24}s|people|staff|personnel|children|head)(?:$|\s)",
    re.IGNORECASE,
)
_UNCERTAIN = re.compile(
    r"預期|估計|推估|可能|依照假設|不超過|以下|以上|以內|低於|高於|至少|最多|不足|"
    r"不到|少於|多於|將有|預定|不含|若|假如|並非|不等於|[~<>≈±≤≥?;；]|"
    r"\b(?:not|no|if|may|might|would|could|will|planned|plans?|potential|expected|"
    r"up to|more than|less than|at least|at most|about|around|over|under|nearly|"
    r"approximately|roughly|revised|projected|estimated|between|minimum|maximum)\b",
    re.IGNORECASE,
)
_HINT = re.compile(rf"\((?P<unit>{_UNIT})\)")
_IGNORE = re.compile(
    r"預估|預計|預測|目標|估算|預算|假設|計畫|上限|下限|調整|修正|更正|"
    r"約|超過|至多|至少|逾|未達|近[0-9]|estimate|forecast|target|adjusted|budget",
    re.IGNORECASE,
)
_GENERIC = re.compile(
    r"總計|小計|合計|平均|其他|全部|全體|總額|總數|[東西南北中]區|total|other|average",
    re.IGNORECASE,
)
_LABEL = re.compile(r"[a-zA-Z\u3400-\u9fff]{2,32}")
_COLUMN = re.compile(
    r"(?:年度?|年份|期間|項目|指標|類別|地區|區域|名稱|單位|metric|item|region|year)", re.IGNORECASE
)


@dataclass(frozen=True)
class _Reading:
    label: str
    period: str
    unit: str
    amount: Decimal
    precision: Decimal
    cells: tuple[SlideAnchor, ...]

    @property
    def location(self) -> tuple[int, str | None]:
        return self.cells[0].slide_index, self.cells[0].xpath

    @property
    def key(self) -> tuple[str, str, str]:
        return self.label, self.period, self.unit


def _period(match: re.Match[str]) -> str:
    year, quarter, ordinal, month = match.groups()
    if month:
        return f"{year}-{int(month):02}"
    if ordinal and not ordinal.isascii():
        ordinal = str("一二三四".index(ordinal) + 1)
    return f"{year} Q{quarter or ordinal}" if quarter or ordinal else year


def _read(text: str, cells: tuple[SlideAnchor, ...]) -> _Reading | None:
    if len(text) > 180 or re.search(r"[0-9]\s+[0-9]", text):
        return None
    text = "".join(normalize_width(text).split()).rstrip("。.")
    if _IGNORE.search(text) or not (value := _VALUE.search(text)):
        return None
    prefix = text[: value.start()].rstrip(":為達")
    hints = _HINT.findall(prefix)
    if len(hints) > 1 or (hints and value["unit"] and value["unit"] != hints[0]):
        return None
    unit = value["unit"] or (hints[0] if hints else None)
    if not unit:
        return None
    prefix = _HINT.sub("", prefix).rstrip(":")
    period = _PERIOD.search(prefix)
    if not period:
        return None
    label = (prefix[: period.start()] + prefix[period.end() :]).strip(":")
    if not _LABEL.fullmatch(label) or _GENERIC.fullmatch(label):
        return None
    # Don't merge $ amounts or physical quantities on matching digits alone.
    scale = next((s for s in ("百萬", "億", "萬", "千") if unit.startswith(s)), "")
    unit = unit[len(scale) :]
    number = Decimal(value["num"].replace(",", ""))
    precision = Decimal(0)
    if scale or unit == "%" or "." in value["num"]:
        precision = Decimal("0.5").scaleb(int(number.as_tuple().exponent)) * _SCALE[scale]
    return _Reading(label, _period(period), unit, number * _SCALE[scale], precision, cells)


def _statement(text: str, cells: tuple[SlideAnchor, ...]) -> _Reading | None:
    """Match repeated dated prose by the exact words surrounding one printed quantity.

    The date may come before or after the measurement. Requiring all remaining words
    on both pages to match keeps entities, metrics, regions and units separate without
    inferring an entity from a page heading or a nearby sentence.
    """
    text = re.sub(r"((?:19|20)[0-9]{2}) +(?=年|[Qq][1-4]\b)", r"\1", text)
    periods = list(_DATED.finditer(text))
    if len(periods) != 1:
        return None
    period = periods[0]
    # A quantity such as "2010 parcels" is not a date just because it has four digits.
    if period[0] == period["year"] and not (
        _YEAR_CONTEXT.search(text[: period.start()])
        or (period.start() == 0 and text[period.end() :].startswith((",", ":")))
    ):
        return None
    clause = text[: period.start()] + " " + text[period.end() :]
    amount = _AMOUNT.search(clause)
    if not amount:
        return None
    before = clause[: amount.start()].strip()
    after = clause[amount.end() :].strip()
    if re.search(r"[0-9]", before + after) or before.endswith(("-", "+", "/", ".")):
        return None
    if not before or _GENERIC.fullmatch(before.strip(" ,:")):
        return None
    if re.search(
        r"(?:^|\s)(?:item|page|version|id|section|chapter|figure|table)\s*$", before, re.IGNORECASE
    ):
        return None
    if classifier := _CLASSIFIER.match(after):
        unit = classifier[0]
    elif (
        clause[amount.end() :].startswith(" ")
        and (noun := _COUNT_NOUN.match(after))
        and re.search(r"[A-Za-z]{2,} [A-Za-z]{2,}", before)
    ):
        unit = noun["unit"].casefold()
    elif not after and re.search(r"\b(?:count|number) of .+ (?:was|is)$", before, re.IGNORECASE):
        unit = "count"
    else:
        return None
    label = " ".join(f"{before} … {after}".casefold().split()).strip(", ")
    if not re.search(r"[A-Za-z\u3400-\u9fff]{2}", before):
        return None
    number = Decimal(amount[0].replace(",", ""))
    precision = Decimal(0)
    if unit == "%" or "." in amount[0] or unit.startswith(("百萬", "億", "萬", "千")):
        precision = Decimal("0.5").scaleb(int(number.as_tuple().exponent))
    return _Reading(label, _period(period), unit, number, precision, cells)


# These surface variants change word order, never the scope or type of the date.
_EN_YEAR_AT_END = re.compile(
    r" (in (?:(?:calendar|fiscal) year )?(?:19|20)[0-9]{2})$", re.IGNORECASE
)
_YEAR_END = re.compile(r"(?:截至|於)?((?:19|20)[0-9]{2})年[底末](?:,|的)?")
_STOCK = re.compile(
    rf"(?P<subject>[\u3400-\u9fff]{{2,32}}?)(?:共有|共計|共|合計|總數(?:為)?|數為)"
    rf"(?P<amount>{_NUMBER})(?P<unit>[家間輛件台戶人個張本箱份冊座所])"
    r"(?P<item>[\u3400-\u9fff]{2,16})?"
)
_ACCOUNT = re.compile(r"(營業收入|營收|銷售額|支出|收入)(?:合計|總計|為)(?=(?:新[臺台]幣)?[0-9])")


# Both the year and company can lead the sentence. Carry the accounting basis
# into the scope key: fiscal and calendar years need not cover the same dates.
_FINANCIAL_YEAR = r"(?:in|for) (?P<basis>fiscal|calendar)(?: year)? (?P<year>(?:19|20)[0-9]{2})"
_COMPANY = r"(?P<company>[a-z][a-z&.'-]{1,29}(?: [a-z&.'-]{1,30}){0,6})"
_MEASURE = r"(?P<metric>(?:consolidated )?(?:net |gross )?(?:sales|revenue|income|profit))"
_PRICE = (
    rf"(?P<currency>US\$|NT\$|HK\$|\$|USD|TWD|HKD|EUR|GBP) ?(?P<price>{_NUMBER})"
    r"(?: (?P<scale>thousand|million|billion))?"
)
_DECLARATION = re.compile(
    rf"{_COMPANY} (?:reported|recorded) {_MEASURE} of {_PRICE} {_FINANCIAL_YEAR}", re.IGNORECASE
)
_SUMMARY = re.compile(
    rf"{_FINANCIAL_YEAR}, {_MEASURE} (?:at|of|for) {_COMPANY} (?:totall?ed|was|were) {_PRICE}",
    re.IGNORECASE,
)


def _financial(text: str, cells: tuple[SlideAnchor, ...]) -> _Reading | None:
    match = _DECLARATION.fullmatch(text) or _SUMMARY.fullmatch(text)
    if not match:
        return None
    scale = {"thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000}.get(
        (match["scale"] or "").lower(), 1
    )
    price = Decimal(match["price"].replace(",", ""))
    precision = (
        Decimal("0.5").scaleb(int(price.as_tuple().exponent))
        if scale > 1 or "." in match["price"]
        else Decimal(0)
    )
    label = f"{match['company']} {match['metric']} ({match['basis']})".casefold()
    return _Reading(
        label, match["year"], match["currency"].upper(), price * scale, precision * scale, cells
    )


def _prose(text: str, cells: tuple[SlideAnchor, ...]) -> _Reading | None:
    if len(text) > 180:
        return None
    text = " ".join(normalize_width(text).split()).rstrip(".。")
    if re.search(r"[0-9] [0-9]", text) or _IGNORE.search(text) or _UNCERTAIN.search(text):
        return None
    if re.search(r"[a-zA-Z]", text):
        if financial := _financial(text, cells):
            return financial
        if suffix := _EN_YEAR_AT_END.search(text):
            text = f"{suffix[1]}, {text[: suffix.start()]}"
        text = re.sub(r"\ba total of (?=[0-9])", "", text, flags=re.IGNORECASE)
    else:
        text = text.replace(" ", "")
        # A year-end inventory is a point in time. Keep it distinct from
        # yearly flows, and retain the entire company, region and item label.
        if date := _YEAR_END.search(text):
            rest = text[: date.start()] + text[date.end() :]
            if stock := _STOCK.fullmatch(rest):
                label = stock["subject"]
                if stock["item"]:
                    label += "的" + stock["item"]
                label = re.sub(r"(在役|營運中|使用中|啟用中)的", r"\1", label)
                value = _read(f"{date[1]}年{label}{stock['amount']}{stock['unit']}", cells)
                if value:
                    return replace(value, label=f"{value.label}（年底）")
        if _ACCOUNT.search(text):
            text = re.sub(r"^(?:依|依據|根據)(?:結算紀錄|決算紀錄|財務報表),", "", text)
            text = _ACCOUNT.sub(r"\1", text).replace("新臺幣", "新台幣")
    return _read(text, cells) or _statement(text, cells)


def _anchor(slide: Slide, text: str, xpath: str) -> SlideAnchor:
    return SlideAnchor(
        slide_index=slide.index,
        part=slide.part,
        quote=text,
        xpath=xpath,
        printed_number=slide.printed_number.raw if slide.printed_number else None,
    )


def _row(row: str, col: str, cells: tuple[SlideAnchor, ...], value: str) -> _Reading | None:
    # Row and column labels are both significant and both names
    # contribute to the subject (e.g. 北區 + 2025年營收).
    return _read(f"{row}{col}:{value}", cells)


def _table(slide: Slide, table: Table) -> Iterator[_Reading]:
    if len(table.rows) < 2 or not 2 <= len(table.rows[0]) <= 64:
        return
    headings = table.rows[0]
    if any(c.merged or len(c.text) > 80 for c in headings):
        return
    for row in table.rows[1:]:
        if len(row) != len(headings) or not row[0].text.strip() or len(row[0].text) > 80:
            continue
        for col, cell in zip(headings[1:], row[1:], strict=True):
            if (
                row[0].merged
                or cell.merged
                or not col.text.strip()
                or not cell.text.strip()
                or len(cell.text) > 48
            ):
                continue
            cells = tuple(_anchor(slide, item.text, item.xpath) for item in (cell, row[0], col))
            if reading := _row(row[0].text, col.text, cells, cell.text):
                yield reading


def _page(slide: Slide) -> Iterator[_Reading]:
    header: tuple[list[str], SlideAnchor] | None = None
    for block in slide.content_blocks:
        if block.table:
            header = None
            yield from _table(slide, block.table)
            continue
        for paragraph in block.paragraphs:
            text = paragraph.text
            if len(text) > 300:
                header = None
                continue
            fields = re.split(r"[|｜\t]", text.strip("|｜"))
            if len(fields) > 1:
                anchor = _anchor(slide, text, paragraph.xpath)
                if _COLUMN.fullmatch(fields[0].strip()):
                    header = (fields, anchor)
                elif header and len(fields) == len(header[0]):
                    for col, value in zip(header[0][1:], fields[1:], strict=True):
                        if reading := _row(fields[0], col, (anchor, header[1]), value):
                            yield reading
                else:
                    header = None
                continue
            header = None
            if not _PERIOD.search(normalize_width(text)):
                continue
            cells = (_anchor(slide, text, paragraph.xpath),)
            if reading := _prose(text, cells):
                yield reading


class ReportValues:
    """Index once by literal label, date and base unit; compare one value per page."""

    def __init__(self, deck: Deck) -> None:
        self.groups: dict[tuple[str, str, str], list[_Reading]] = defaultdict(list)
        self.scopes: dict[tuple[int, str | None], str] = {}
        self.tabled: set[tuple[int, str | None]] = set()
        self.truncated = False
        count = 0
        for slide in deck.slides:
            if slide.hidden:
                continue
            for reading in _page(slide):
                if count == MAX_FACTS:
                    self.truncated = True
                    return
                count += 1
                self.groups[reading.key].append(reading)
                if len(reading.cells) > 1:
                    self.tabled.add(reading.location)
                # The financial fact extractor already unifies bare metric aliases.
                # Keep specific entities/areas separate even if it knows only
                # the generic metric in the label.
                hits = METRICS.find(reading.label)
                if hits and not any(
                    hit.start == 0 and hit.end == len(reading.label) for hit in hits
                ):
                    self.scopes[reading.location] = reading.label

    def tabulated(self, fact: Fact) -> bool:
        return (
            isinstance(fact.anchor, SlideAnchor)
            and (fact.slide_index, fact.anchor.xpath) in self.tabled
        )

    def scope(self, fact: Fact) -> str:
        if isinstance(fact.anchor, SlideAnchor):
            return self.scopes.get((fact.slide_index, fact.anchor.xpath), "")
        return ""

    def compare(self, prior: Sequence[Finding], *, include_verified: bool) -> list[Finding]:
        compared = {
            (a.slide_index, a.xpath)
            for f in prior
            for a in f.evidence
            if isinstance(a, SlideAnchor)
        }
        results: list[Finding] = []
        matches: list[tuple[_Reading, _Reading]] = []
        for group in self.groups.values():
            pages: dict[int, _Reading] = {}
            ambiguous: set[int] = set()
            for reading in group:
                page = reading.location[0]
                first = pages.setdefault(page, reading)
                if first.amount != reading.amount:
                    ambiguous.add(page)
            candidates = [r for page, r in pages.items() if page not in ambiguous]
            # A financial comparison may already cite two other members
            # of this same group. Do not score the discrepancy twice.
            if len(candidates) < 2 or sum(r.location in compared for r in candidates) >= 2:
                continue
            # Find disjoint rounding intervals in linear time. An overlap is
            # not evidence of an exact match between different printed numbers.
            low = min(candidates, key=lambda r: r.amount + r.precision)
            high = max(candidates, key=lambda r: r.amount - r.precision)
            if all(r.amount == low.amount for r in candidates):
                # An unresolved value elsewhere in this group prevents an
                # agreement. Keep matching pairs cheap until all conflicts
                # have had a chance to take the limited output slots.
                if include_verified and not ambiguous:
                    if len(matches) < REPORT_LIMIT:
                        matches.append((candidates[0], candidates[1]))
                    else:
                        self.truncated = True
                continue
            if low.amount + low.precision >= high.amount - high.precision:
                continue
            results.append(_comparison(low, high))
            if len(results) == REPORT_LIMIT:
                self.truncated = True
                break
        available = REPORT_LIMIT - len(results)
        if len(matches) > available:
            self.truncated = True
        results.extend(_comparison(left, right) for left, right in matches[:available])
        return results


def _comparison(left: _Reading, right: _Reading) -> Finding:
    label, period, unit = left.key
    matched = left.amount == right.amount
    first, second = decimal_text(left.amount), decimal_text(right.amount)
    suffix = f" {unit}" if unit.isascii() and unit.isalpha() else unit
    formula = f"{first}{suffix} {'=' if matched else '≠'} {second}{suffix}"
    title = f"{label} ({period}): {formula}"
    detail = (
        "Only the repeated values agree. Their source was not verified."
        if matched
        else "The printed values differ beyond rounding. Check whether both use the same scope."
    )
    return make_finding(
        engine=EngineId.PPTX,
        detector="pptx.report_values",
        title=title,
        claim_text=" | ".join(cell.quote for cell in left.cells),
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.VERIFIED if matched else Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=0.9,
        explanation=f"{title}. {detail}",
        evidence=(*left.cells, *right.cells),
        claim_anchors=left.cells,
        tags=(FindingTag.CROSS_SLIDE_MATH,),
        trace={
            "operation": "cross_page",
            "formula": formula,
            "stated": first,
            "computed": second,
            "unit": unit,
            "label": label,
            "period": period,
        },
        key=f"{period}|{label}|{unit}|{first}|{second}",
    )
