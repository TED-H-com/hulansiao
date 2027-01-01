"""Deck facts: (entity, metric, period, value, unit, source) tuples with the anchor of each.

Facts are read from slide text, tables, chart caches, the embedded workbooks behind charts,
speaker notes and comments. Each fact records the channel it came from, so a detector can tell
what the audience sees (slide text, tables, charts) from what only the file holds (workbook
cells, notes, comments). Reading is literal: quantities and periods come from core.numbers,
metric names and cues from the closed vocabulary in lexicon.py, and a fact is only recorded
when the deck names its metric. Text is split into clauses so that "2024 年營收 2,050 萬元 →
2025 年 3,800 萬元（年增 85%）" yields three facts with the right years; a clause without a
metric or a period inherits them from the clause it continues, its parenthesis, or the slide.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from typing import Final

from hulansiao.core.models import SlideAnchor, TableCellAnchor
from hulansiao.core.numbers import (
    Quantity,
    QuantityUnit,
    normalize_width,
    parse_periods,
    parse_quantities,
)
from hulansiao.core.text import truncate
from hulansiao.engines.pptx_forensics.charts import (
    ChartSeries,
    format_literal,
    parse_ref,
    readable_number,
)
from hulansiao.engines.pptx_forensics.deck import ChartRef, Deck, Paragraph, Slide, Table, TextBlock
from hulansiao.engines.pptx_forensics.lexicon import (
    ASSERTIONS,
    CUES,
    ENTITY_COLUMNS,
    LOSS_TERMS,
    METRIC_LABELS,
    METRICS,
    MONEY_METRICS,
    RATIO_METRICS,
    SEGMENTS,
    STATUS_COLUMNS,
    STORE_SUFFIXES,
    Assertion,
    Cue,
    Metric,
    TermHit,
    has_cue,
    negated,
)

#: Facts kept per deck; the rest are dropped and the table is marked truncated.
MAX_FACTS: Final = 20_000
#: Characters of one paragraph, cell or comment that are read.
MAX_TEXT: Final = 4_000
#: Longest quote copied into an anchor.
QUOTE_CHARS: Final = 300


class Aspect(StrEnum):
    LEVEL = "level"  # an amount, count or ratio
    CHANGE = "change"  # growth or decline (YoY 85%, -48%)
    SHARE = "share"  # part of a whole (占比 60%)
    RELATIVE = "relative"  # a multiple of something else (3.2 倍)


class Modality(StrEnum):
    ACTUAL = "actual"
    TARGET = "target"  # plans, forecasts, goals
    BENCHMARK = "benchmark"  # a reference the deck compares itself with


class Channel(StrEnum):
    SLIDE = "slide"
    TABLE = "table"
    CHART = "chart"
    WORKBOOK = "workbook"
    NOTES = "notes"
    COMMENT = "comment"


#: Channels the audience sees when the slide is shown.
SHOWN: Final = frozenset({Channel.SLIDE, Channel.TABLE, Channel.CHART})


class Status(StrEnum):
    ACTIVE = "active"
    CLOSING = "closing"  # a planned or announced closure
    CLOSED = "closed"


_MONTH_NAMES: Final = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
_RELATIVE_LABELS: Final = {-1: "last year", 0: "this year", 1: "next year"}

PeriodKey = tuple[int | None, int | None, int | None, int | None, int | None]


@dataclass(frozen=True)
class FactPeriod:
    """An inclusive reporting period; `inherited` marks parts taken from the slide context."""

    year: int | None = None
    start_month: int | None = None
    end_month: int | None = None
    days: int | None = None
    relative: int | None = None
    raw: str = ""
    inherited: bool = False
    estimate: bool = False

    @property
    def key(self) -> PeriodKey:
        return (self.year, self.relative, self.start_month, self.end_month, self.days)

    @property
    def months(self) -> int | None:
        if self.start_month is None or self.end_month is None:
            return None
        count = self.end_month - self.start_month + 1
        return count if count > 0 else None

    @property
    def window(self) -> bool:
        """A stated span shorter than a year: 3–8月, Q1, 前 8 天."""
        months = self.months
        return self.days is not None or (months is not None and months < 12)

    @property
    def dated(self) -> bool:
        return self.year is not None or self.relative is not None

    def label(self) -> str:
        if self.year is not None:
            year = str(self.year)
        elif self.relative is not None:
            year = _RELATIVE_LABELS.get(self.relative, f"year {self.relative:+d}")
        else:
            year = ""
        if self.days is not None:
            return f"{self.days} day{'' if self.days == 1 else 's'} {year}".strip()
        start, end = self.start_month, self.end_month
        if start is None or end is None or (start == 1 and end == 12):
            return year or "unspecified period"
        if end - start == 2 and start % 3 == 1:
            span = f"Q{(start + 2) // 3}"
        elif end - start == 5 and start in {1, 7}:
            span = "H1" if start == 1 else "H2"
        elif start == end:
            span = _MONTH_NAMES[start - 1]
        else:
            span = f"{_MONTH_NAMES[start - 1]}–{_MONTH_NAMES[end - 1]}"
        return f"{span} {year}".strip()


@dataclass(frozen=True)
class Fact:
    metric: Metric
    aspect: Aspect
    modality: Modality
    value: Decimal
    unit: QuantityUnit
    currency: str | None
    period: FactPeriod | None
    channel: Channel
    slide_index: int
    visible: bool
    raw: str
    context: str
    anchor: SlideAnchor | TableCellAnchor
    block: str
    precision: Decimal = Decimal(0)
    approx: bool = False
    entity: str | None = None
    qualifiers: frozenset[str] = frozenset()
    cues: frozenset[Cue] = frozenset()
    scale_word: str | None = None
    series: str | None = None
    point: int | None = None
    cell: tuple[int, int] | None = None
    #: False for a chart value whose unit the deck states nowhere: not in the series name, the
    #: chart or value-axis title, a number format or a unit line on the slide. Its scale is
    #: unknown (1.2 may mean 1.2億), so it is only set against figures of the same chart.
    unit_stated: bool = True

    @property
    def shown(self) -> bool:
        """On a visible slide, in text, a table or a chart the audience sees."""
        return self.visible and self.channel in SHOWN

    @property
    def subject(self) -> tuple[Metric, Aspect, str | None, frozenset[str]]:
        """What is measured, independent of when and where it is stated."""
        return (self.metric, self.aspect, self.entity, self.qualifiers)

    @property
    def period_key(self) -> PeriodKey:
        return self.period.key if self.period else (None, None, None, None, None)

    @property
    def label(self) -> str:
        text = " ".join([*sorted(self.qualifiers), METRIC_LABELS[self.metric]])
        if self.aspect is Aspect.CHANGE:
            text += " change"
        elif self.aspect is Aspect.SHARE:
            text += " share"
        elif self.aspect is Aspect.RELATIVE:
            text += " multiple"
        if self.entity:
            text += f" ({self.entity})"
        return text

    @property
    def when(self) -> str:
        return self.period.label() if self.period else "no stated period"

    def shows(self) -> str:
        """The value in the deck's own scale: 3,800萬, 62%, 3.2x."""
        return format_value(self.value, self)

    def tolerance(self, other: Fact) -> Decimal:
        """Rounding allowance when comparing two stated values."""
        scale = max(abs(self.value), abs(other.value))
        allowance = max(self.precision + other.precision, scale * Decimal("0.005"))
        if self.approx or other.approx:
            allowance = max(allowance, scale * Decimal("0.05"))
        return allowance

    def same_value(self, other: Fact) -> bool:
        return abs(self.value - other.value) <= self.tolerance(other)

    def comparable(self, other: Fact) -> bool:
        """Same unit, no conflicting currency, and a known scale unless both share a chart."""
        if self.unit is not other.unit:
            return False
        if not (self.unit_stated and other.unit_stated) and self.block != other.block:
            return False
        return self.currency is None or other.currency is None or self.currency == other.currency


@dataclass(frozen=True)
class Mention:
    """A status or a yes/no statement found in the deck, with its anchor."""

    term: str
    text: str
    slide_index: int
    channel: Channel
    visible: bool
    anchor: SlideAnchor
    block: str


@dataclass(frozen=True)
class StatusMention(Mention):
    entity: str
    status: Status


@dataclass(frozen=True)
class AssertionMention(Mention):
    assertion: Assertion


@dataclass(frozen=True)
class FactTable:
    facts: tuple[Fact, ...]
    statuses: tuple[StatusMention, ...] = ()
    assertions: tuple[AssertionMention, ...] = ()
    entities: tuple[str, ...] = ()
    contexts: Mapping[int, FactPeriod] = field(default_factory=dict)
    truncated: bool = False

    def document(self, limit: int = 400) -> str:
        """The fact table as text for the adversarial stage, one fact per line."""
        lines = [
            (
                "Facts read from the deck. Channels slide, table and chart are shown to the "
                "audience; workbook, notes and comment are only in the file."
            ),
            "slide | channel | metric | kind | period | value | source text",
        ]
        for fact in self.facts[:limit]:
            channel = fact.channel.value + ("" if fact.visible else " (not shown)")
            lines.append(
                " | ".join(
                    (
                        str(fact.slide_index),
                        channel,
                        fact.label,
                        fact.modality.value,
                        fact.when,
                        fact.raw,
                        truncate(fact.context, 160),
                    )
                )
            )
        if len(self.facts) > limit:
            lines.append(f"... {len(self.facts) - limit} more facts not listed")
        return "\n".join(lines)


# --------------------------------------------------------------------------- formatting

_POWERS: Final = {
    "千": 3,
    "萬": 4,
    "十萬": 5,
    "百萬": 6,
    "千萬": 7,
    "億": 8,
    "k": 3,
    "thousand": 3,
    "thousands": 3,
    "m": 6,
    "mn": 6,
    "million": 6,
    "millions": 6,
    "b": 9,
    "bn": 9,
    "billion": 9,
    "billions": 9,
}
_CADENCE_WORDS: Final = {Cue.MONTHLY: "monthly", Cue.DAILY: "daily"}
#: The qualifier of a figure for how much a level moved: 淨增 2 萬人, 營收增加 800 萬元.
_NET_CHANGE: Final = "net change in"
#: Qualifiers of figures for what a period brought in (新增會員, "new members") and for what
#: it added net of what it lost (淨增, "net adds"): flows, not the level reached.
_FLOW_WORDS: Final = {Cue.ADDED: "new", Cue.NET_ADDED: _NET_CHANGE}
#: Cues whose word may govern the amount right after it: 增加 2 萬人, "fell by NT$ 3M".
_CHANGE_CUES: Final = frozenset({Cue.UP.value, Cue.DOWN.value})
#: What may stand between a word of change and the amount it changed by: 增加 2 萬人, 成長了
#: 800 萬元, "increased by 20,000", "an increase of NT$ 8M". 至, 到, 達 and "to" lead to the
#: level reached instead.
_CHANGED_BY: Final = re.compile(
    r"\s*:?\s*(?:了\s*)?(?:(?:by|of)\s+)?"
    r"(?:(?:about|around|roughly|nearly|almost|approximately)\s+|[約近逾]\s*)?",
    re.IGNORECASE,
)


def _power(word: str | None) -> int:
    return _POWERS.get((word or "").strip().lower(), 0)


def block_id(part: str, xpath: str) -> str:
    """Identifies one text box, table or comment across the whole package."""
    return f"{part}#{xpath}"


#: Values of 10**_ROUNDED_DIGITS or more in magnitude are neither rounded nor written out.
_ROUNDED_DIGITS: Final = 21


def _huge(value: Decimal) -> bool:
    """Facts stay below 10**18 (charts.readable_number); only ratios and products of them can
    reach this, and rounding such a value to a few decimals would exceed the Decimal precision.
    """
    return not value.is_finite() or (not value.is_zero() and value.adjusted() >= _ROUNDED_DIGITS)


def rounded(value: Decimal, places: int = 0) -> Decimal:
    """`value` rounded half-even to `places` decimals (a huge value is returned unchanged)."""
    return value if _huge(value) else value.quantize(Decimal(1).scaleb(-places))


def plain_number(value: Decimal, places: int = 2) -> str:
    """12345.678 -> '12,345.68'; trailing zeros are dropped; a huge value in E notation."""
    if _huge(value):
        return f"{value:.3e}"
    text = f"{rounded(value, places):,f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def decimal_text(value: Decimal) -> str:
    """A value in plain notation for traces and reports: 38000000, never 3.800E+7."""
    text = f"{value:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def format_value(value: Decimal, like: Fact) -> str:
    """Format `value` the way `like` is written in the deck."""
    if like.unit is QuantityUnit.PERCENT:
        return f"{plain_number(value, 1)}%"
    if like.unit is QuantityUnit.PERCENT_POINT:
        return f"{plain_number(value, 1)} pp"
    if like.unit is QuantityUnit.MULTIPLE:
        return f"{plain_number(value, 2)}x"
    power = _power(like.scale_word)
    if power and like.scale_word:
        word = like.scale_word.strip()
        scaled = plain_number(value.scaleb(-power), 2)
        return f"{scaled}{word}" if not word.isascii() else f"{scaled} {word}"
    return plain_number(value, 2)


# --------------------------------------------------------------------------- text analysis

_SEPARATOR: Final = re.compile(
    r"->|[，,、；;。！？!?|｜\n→⇒➔➜]|(?<![A-Za-z])vs\.?(?![A-Za-z])", re.IGNORECASE
)
_HARD: Final = frozenset("；;。！？!?|｜\n")
_TRAILING: Final = " 　，,、；;。！？!?|｜→⇒➔➜->"
_OPENERS: Final = "(（【["
_CLOSERS: Final = ")）】]"
_YEAR_TOKEN: Final = re.compile(
    r"(?<![0-9A-Za-z$])(?:FY\s*(?P<fy>(?:19|20)[0-9]{2})|(?P<year>(?:19|20)[0-9]{2}))"
    r"(?P<suffix>\s*年度|\s*年|[EFA](?![A-Za-z]))?(?![0-9/\-:]|\.(?!\s*$))",
    re.IGNORECASE,
)
_EXTRA_PERIOD: Final = re.compile(
    r"第\s*(?P<q>[一二三四1-4])\s*季|(?P<h1>上半年|前半年)|(?P<h2>下半年|後半年)|(?P<q1>首季)"
    r"|(?P<rel>今年|本年度|本年|去年|上年度|前一年|明年|下年度|this\s+year|last\s+year|next\s+year)"
    r"|(?P<week>首週|首周|第一週|第一周|first\s+week)|(?P<day>首日|第一天|first\s+day)"
    r"|(?<![0-9月/.])(?P<days>[0-9]{1,3})\s*(?:天|days?(?![A-Za-z]))",
    re.IGNORECASE,
)
_QUARTERS: Final = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
_RELATIVE_WORDS: Final = {
    "今年": 0,
    "本年度": 0,
    "本年": 0,
    "this year": 0,
    "去年": -1,
    "上年度": -1,
    "前一年": -1,
    "last year": -1,
    "明年": 1,
    "下年度": 1,
    "next year": 1,
}
_DIGITS: Final = re.compile(r"[0-9][0-9,]*(?:\.([0-9]+))?")
_CJK: Final = re.compile(r"[㐀-鿿]")
_STORE_COUNTERS: Final = frozenset({"店", "門市", "store", "stores", "outlets", "outlet"})
_PLACE_COUNTERS: Final = frozenset({"家", "間"})
_STORE_WORD: Final = re.compile(r"\s*(?:店|門市|門店|分店|據點|店舖|stores?|outlets?|locations?)")
# A launch, promotion or sales comparison can cover just a subset of the stores.
_STORE_EVENT: Final = re.compile(
    r"(?:啟動|改裝|改版|試辦|試行|導入)\s*(?:[㐀-鿿]{1,4}[區市縣部])?\s*$"
)
_STORE_SAMPLE: Final = re.compile(
    r"\s*(?:[的之]\s*)?(?:合計|合併|平均|加總|營收|營業額|銷售|業績|交易額|損益|利潤|"
    r"績效|表現|(?:營運|經營)(?:表現|成果|數據|指標|概況)|"
    r"改推|推出|改版|改裝|試辦|試行|導入|參與|上線)"
)
_PEOPLE_COUNTERS: Final = frozenset({"人", "位", "名", "people", "users", "employees", "staff"})
_COUNT_METRICS: Final = frozenset(
    {Metric.STORES, Metric.MEMBERS, Metric.CUSTOMERS, Metric.ORDERS, Metric.HEADCOUNT}
)
_PEOPLE_METRICS: Final = frozenset({Metric.MEMBERS, Metric.CUSTOMERS, Metric.HEADCOUNT})
_CLOSED_TERMS: Final = frozenset(
    {"已關閉", "結束營業", "歇業", "停業", "熄燈", "closed", "shut down"}
)
_GENERIC_STORES: Final = frozenset(
    {
        "新店",
        "本店",
        "分店",
        "門市",
        "旗艦店",
        "該店",
        "此店",
        "各店",
        "每店",
        "單店",
        "全店",
        "舊店",
        "老店",
        "同店",
        "直營店",
        "加盟店",
        "實體店",
        "門店",
        "新門市",
        "旗艦門市",
        "總店",
        "首店",
        "店",
    }
)
_LIST_SPLIT: Final = re.compile(r"[、,，/]|以及|及|和|與|\band\b")
_ENTITY_CHARS: Final = re.compile(r"^[\w㐀-鿿'’&.\- ]{2,24}$")
#: What may stand between a segment word and the metric name or figure it narrows, besides
#: dates, other segment words and part-of cues: 電商通路在 2025 年的營收, "revenue from the
#: online channel", "the online channel contributed NT$ 12M".
_SEGMENT_FILLER: Final = re.compile(
    r"(?:\s|:|的|在|之|於|為|是|達|中|管道|渠道|事業部|部門"
    r"|(?<![a-z])(?:of|the|from|in|for|channels?|segments?|division)(?![a-z]))*",
    re.IGNORECASE,
)
#: Words that join two segments into one figure: 門市與電商, "online and retail".
_SEGMENT_JOINER: Final = re.compile(
    r"\s*(?:以及|加上|與|和|及|或|跟|[+&/]|(?<![a-z])(?:and|or|plus)(?![a-z]))\s*", re.IGNORECASE
)
#: A segment word or store name further than this from its metric name or figure is not read.
_REACH: Final = 40
#: What may stand between a store name and its metric name or figure, besides dates and terms.
_STORE_GAP: Final = frozenset(" :的在之於([【")
#: Characters of a store name read backwards from its suffix (松丘旗艦店, SOGO店).
_NAME_CHAR: Final = re.compile(r"[A-Za-z㐀-鿿]")
#: Characters at which a store name read backwards ends: 我們的松丘旗艦店, 以河灣店為例.
_NAME_STOPS: Final = frozenset("的之在於是為由從而以")
#: A store name read backwards ends within this many characters before its suffix.
_NAME_REACH: Final = 12
#: Store suffixes, longest first.
_SUFFIXES: Final = tuple(sorted(STORE_SUFFIXES, key=len, reverse=True))
#: Leading words that are not part of a store name: 包括松丘旗艦店, 旗艦店河灣店.
_NAME_LEADS: Final = tuple(
    sorted(
        {"我們", "本公司", "公司", "旗下", "包括", "包含", "例如", "像是", "尤其", "另外", "此外"}
        | _GENERIC_STORES,
        key=lambda w: (-len(w), w),
    )
)
#: Leading words with which a store word stands for many stores: 全台門市, 各分店, 所有門市.
_COLLECTIVE: Final = ("全", "各", "所有", "其他", "其餘", "實體", "自有")
#: Store words that name one store without a proper name: 旗艦店 2025 年營收, 首店.
_SINGLE_STORES: Final = frozenset({"旗艦店", "旗艦門市", "首店"})
#: An English noun for one store or site; not a plural or part of a longer word (stores,
#: in-store, storefront). A possessive 's may follow.
_EN_STORE_NOUN: Final = re.compile(
    r"(?<![\w'’-])(?:store|shop|branch|outlet|location|boutique)(?=['’]s\b|[^\w'’-]|$)",
    re.IGNORECASE,
)
#: The word that ends right before a position, and the spaces after it.
_EN_WORD_BEFORE: Final = re.compile(r"(?<![\w'’&.-])([A-Za-z][\w'’&.-]*) +$")
#: Determiners before an English store name that point at one store: our flagship store.
_EN_DEFINITE: Final = frozenset(
    {"the", "our", "its", "their", "this", "that", "my", "his", "her", "your"}
)
#: Words with which an English store noun stands for any store, not one: "a store", "each
#: store", "the average store"; a name read backwards that reaches one names no store.
_EN_ANY_STORE: Final = frozenset(
    {
        *("a", "an", "any", "each", "every", "per", "one", "another", "some", "no", "same"),
        *("average", "typical", "median", "single", "individual", "model", "standard"),
        *("sample", "hypothetical", "mature", "existing", "other"),
    }
)
#: Words that join store names into one figure: "our flagship store and airport outlet".
_EN_JOINERS: Final = frozenset({"and", "or", "plus", "nor", "&"})
#: Other words at which an English store name read backwards ends: prepositions, pronouns,
#: verbs and the like ("revenue at the Riverside branch", "after opening our first store").
_EN_NAME_STOPS: Final = (
    _EN_DEFINITE
    | _EN_ANY_STORE
    | _EN_JOINERS
    | {"of", "at", "in", "on", "for", "from", "by", "with", "to", "into", "across", "within"}
    | {"we", "us", "it", "they", "is", "are", "was", "were", "be", "been", "has", "had", "have"}
    | {"opened", "opening", "open", "opens", "after", "since", "before", "until", "than"}
)
#: An English store name followed by another one: "our flagship store and airport outlet".
_EN_JOINED: Final = re.compile(r"(?:['’]s)?\s+(?:and|or|plus|nor|&)(?![\w'’-])", re.IGNORECASE)
#: What comes before an English store name that opens its sentence, after masking dates: a
#: sentence, list or clause boundary, then perhaps a date phrase ("In 2025 our flagship ...").
_EN_OPENING: Final = re.compile(
    r"(?:^|(?P<mark>[.:;!?•·*–—]|(?<![\w'’-])(?:and|but|while|whereas)(?![\w'’-])))"
    r"[\W_]*(?:(?:in|during|for|by|through|throughout|as\s+of)(?![\w'’-])[\W_]*)?$",
    re.IGNORECASE,
)
#: What may stand between an English store name and the metric name or figure that follows
#: it for the figure to be the store's own: "Our flagship store had 2025 revenue of NT$ 20M",
#: "the airport outlet posted", "Our Taipei location: 2025 revenue".
_EN_STORE_VERB: Final = re.compile(
    r"(?:['’]s)?[\s:–—-]*(?:(?:alone|itself|had|has|have|generated|generates|posted|posts"
    r"|reached|reaches|recorded|records|made|makes|earned|earns|booked|books|grossed|grosses"
    r"|achieved|achieves|delivered|delivers|did|does|saw|sees|logged|logs|registered"
    r"|registers|produced|produces|hit|hits|topped|tops|totaled|totalled|totals"
    r"|(?:brought|brings|took|takes|pulled|pulls)\s+in)(?![\w'’-])[\s:–—-]*){0,2}",
    re.IGNORECASE,
)
#: What may stand between a metric name or figure and the English store name after it:
#: "revenue at the Riverside branch", "NT$ 20M in 2025 from our airport outlet".
_EN_STORE_PREP: Final = re.compile(
    r"\s*(?:(?:of|at|from|for|in)\s+)+(?:(?:the|our|its|their|this|that)\s+)?", re.IGNORECASE
)
#: Modifier words read before an English store noun: flagship store, Taipei Main Station branch.
_EN_NAME_WORDS: Final = 3
_HINT_BODY: Final = re.compile(
    r"[(\[]\s*(?:單位\s*[:：]\s*)?(?P<a>[^()\[\]\n]{1,24}?)\s*[)\]]"
    r"|單位\s*[:：]?\s*(?P<b>[^,，;；\n)）]{1,24})"
    r"|(?<![A-Za-z])in\s+(?P<c>(?:NT\$|US\$|HK\$|\$)?\s*(?:thousands|millions|billions))",
    re.IGNORECASE,
)
_HINT_TOKEN: Final = re.compile(
    r"\s*(?:(?P<cur>NT\$|US\$|HK\$|NTD|TWD|USD|HKD|RMB|CNY|新台幣|台幣|美元|美金|港幣|人民幣|\$)"
    r"|(?P<scale>千萬|百萬|十萬|千|萬|億|thousands?|millions?|billions?|mn|bn|[KMB](?![a-z]))"
    r"|(?P<yuan>元)|(?P<pct>%|percent))",
    re.IGNORECASE,
)
_HINT_CURRENCY: Final = {
    "NT$": "TWD",
    "NTD": "TWD",
    "TWD": "TWD",
    "新台幣": "TWD",
    "台幣": "TWD",
    "US$": "USD",
    "USD": "USD",
    "美元": "USD",
    "美金": "USD",
    "$": "USD",
    "HK$": "HKD",
    "HKD": "HKD",
    "港幣": "HKD",
    "RMB": "CNY",
    "CNY": "CNY",
    "人民幣": "CNY",
}


@dataclass(frozen=True)
class UnitHint:
    """A unit stated once for many numbers: 營收（萬元）, (NT$K), 單位：千元, (%)."""

    power: int
    word: str | None
    currency: str | None
    money: bool
    percent: bool


def _hint_from(body: str) -> UnitHint | None:
    position = 0
    power, word, currency, money, percent = 0, None, None, False, False
    while position < len(body):
        token = _HINT_TOKEN.match(body, position)
        if token is None or token.end() == position:
            if body[position:].strip():
                return None
            break
        if token["cur"]:
            currency = _HINT_CURRENCY.get(token["cur"].upper(), currency)
            money = True
        elif token["scale"]:
            word = token["scale"]
            power = _power(word) or _power(word.rstrip("sS"))
        elif token["yuan"]:
            money = True
        else:
            percent = True
        position = token.end()
    if power or money or percent:
        return UnitHint(power, word, currency, money, percent)
    return None


def unit_hint(text: str) -> UnitHint | None:
    for match in _HINT_BODY.finditer(normalize_width(text)):
        body = match["a"] or match["b"] or match["c"] or ""
        if body.strip() and (hint := _hint_from(body)) is not None:
            return hint
    return None


def _axis_hint(title: str) -> UnitHint | None:
    """The unit a value-axis title states: 單位：億元, 營收（億元）, a bare 億元, NT$ millions."""
    return unit_hint(title) or _hint_from(normalize_width(title))


def _format_hint(*codes: str) -> UnitHint | None:
    """The unit the first of these number formats prints next to its figures: 0.0"億元"."""
    for code in codes:
        literal = format_literal(code)
        if literal is not None and (hint := _hint_from(normalize_width(literal))) is not None:
            return hint
    return None


@dataclass(frozen=True)
class _PeriodHit:
    period: FactPeriod
    start: int
    end: int


@dataclass(frozen=True)
class _Clause:
    parent: int | None
    prev: int | None
    enumerated: bool
    start: int


@dataclass
class _Analysis:
    """One paragraph, cell or label split into clauses, with every hit assigned to a clause."""

    text: str
    clauses: list[_Clause]
    owner: list[int]
    quantities: list[Quantity]
    periods: list[_PeriodHit]
    metrics: list[TermHit]
    cues: list[TermHit]
    segments: list[TermHit]
    assertions: list[TermHit]
    entities: list[tuple[str, int, int]]
    texts: dict[int, str] = field(default_factory=dict)
    masks: dict[bool, str] = field(default_factory=dict)
    nouns: list[tuple[int, int]] | None = None
    plain: str | None = None

    def normalized(self) -> str:
        """The text with fullwidth characters mapped one-to-one, read once per text."""
        if self.plain is None:
            self.plain = normalize_width(self.text)
        return self.plain

    def store_nouns(self) -> list[tuple[int, int]]:
        """Spans of the singular English store nouns (store, branch, outlet) in the text."""
        if self.nouns is None:
            found = _EN_STORE_NOUN.finditer(self.normalized())
            self.nouns = [(match.start(), match.end()) for match in found]
        return self.nouns

    def masked(self, *, stores: bool) -> str:
        """The text with dates and terms blanked, to read what stands between them.

        For segment words: dates, segment words and part-of cues. For store names: dates,
        figures, cues, and metric names and segment words other than store words (門市, 分店).
        """
        if stores not in self.masks:
            spans = [(p.start, p.end) for p in self.periods]
            if stores:
                spans += [(q.start, q.end) for q in self.quantities]
                hits = [
                    h
                    for h in (*self.metrics, *self.segments)
                    if not normalize_width(h.term).endswith(_SUFFIXES)
                ]
                hits += self.cues
            else:
                hits = [*self.segments, *(h for h in self.cues if h.label == Cue.PART.value)]
            spans += [(h.start, h.end) for h in hits]
            chars = list(normalize_width(self.text))
            for start, end in spans:
                chars[start:end] = " " * (end - start)
            self.masks[stores] = "".join(chars)
        return self.masks[stores]

    def clause(self, position: int) -> int:
        if not self.owner:
            return 0
        return self.owner[min(max(position, 0), len(self.owner) - 1)]

    def own(self, hits: Iterable[TermHit], clause: int) -> list[TermHit]:
        return [h for h in hits if self.clause(h.start) == clause]

    def own_periods(self, clause: int) -> list[_PeriodHit]:
        return [p for p in self.periods if self.clause(p.start) == clause]

    def clause_text(self, clause: int) -> str:
        if not self.texts:
            parts: dict[int, list[str]] = {}
            for char, owner in zip(self.text, self.owner, strict=True):
                parts.setdefault(owner, []).append(char)
            self.texts.update({k: "".join(v).strip().rstrip(_TRAILING) for k, v in parts.items()})
        return self.texts.get(clause, "")

    def cue_set(self, clause: int, depth: int = 0) -> set[Cue]:
        """Cues of a clause, its parenthesis parents and the list it continues (A、B)."""
        info = self.clauses[clause]
        cues = {Cue(h.label) for h in self.own(self.cues, clause)}
        if depth > 16:
            return cues
        if info.parent is not None:
            cues |= self.cue_set(info.parent, depth + 1)
        if info.enumerated and info.prev is not None:
            cues |= self.cue_set(info.prev, depth + 1)
        return cues

    def carried_metric(
        self, clause: int, before: int | None = None, depth: int = 0
    ) -> TermHit | None:
        hits = self.own(self.metrics, clause)
        if before is not None:
            hits = [h for h in hits if h.start < before]
        if hits:
            return hits[-1]
        info = self.clauses[clause]
        if depth > 16:
            return None
        if info.prev is not None:
            return self.carried_metric(info.prev, None, depth + 1)
        if info.parent is not None:
            return self.carried_metric(info.parent, info.start, depth + 1)
        return None

    def carried_period(
        self, clause: int, before: int | None = None, depth: int = 0
    ) -> FactPeriod | None:
        hits = self.own_periods(clause)
        if before is not None:
            hits = [h for h in hits if h.start < before]
        if hits:
            return hits[-1].period
        info = self.clauses[clause]
        if depth > 16:
            return None
        if info.prev is not None:
            return self.carried_period(info.prev, None, depth + 1)
        if info.parent is not None:
            return self.carried_period(info.parent, info.start, depth + 1)
        return None


def _segment(text: str) -> tuple[list[_Clause], list[int]]:
    separators: dict[int, tuple[int, str]] = {}
    for match in _SEPARATOR.finditer(text):
        mark, start, end = match.group(0), match.start(), match.end()
        between_digits = start > 0 and end < len(text) and text[start - 1].isdigit()
        if mark == "," and between_digits and text[end].isdigit():
            continue
        separators[start] = (end, mark)
    clauses = [_Clause(parent=None, prev=None, enumerated=False, start=0)]
    stack = [0]
    owner = [0] * len(text)
    index = 0
    while index < len(text):
        current = stack[-1]
        if index in separators:
            end, mark = separators[index]
            for position in range(index, end):
                owner[position] = current
            clauses.append(
                _Clause(
                    parent=clauses[current].parent,
                    prev=None if mark in _HARD else current,
                    enumerated=mark == "、",
                    start=end,
                )
            )
            stack[-1] = len(clauses) - 1
            index = end
            continue
        char = text[index]
        if char in _OPENERS:
            clauses.append(_Clause(parent=current, prev=None, enumerated=False, start=index))
            stack.append(len(clauses) - 1)
            current = stack[-1]
        owner[index] = current
        if char in _CLOSERS and len(stack) > 1:
            stack.pop()
        index += 1
    return clauses, owner


def _year_like(quantity: Quantity) -> bool:
    raw = normalize_width(quantity.raw).strip()
    return (
        quantity.unit is QuantityUnit.PLAIN
        and quantity.scale_word is None
        and re.fullmatch(r"(?:19|20)[0-9]{2}", raw) is not None
    )


def _followed_by_cjk(text: str, end: int) -> bool:
    rest = text[end : end + 4].lstrip()
    return bool(rest) and _CJK.match(rest[0]) is not None


def _keep_quantity(text: str, quantity: Quantity) -> bool:
    counter = (quantity.counter or "").lower()
    if quantity.unit is QuantityUnit.COUNT and counter in {"天", "日"}:
        return False  # a duration or a date, read as a period instead
    if quantity.unit is QuantityUnit.COUNT and counter in {"個", "次"}:
        return not _followed_by_cjk(text, quantity.end)
    if quantity.unit is QuantityUnit.PLAIN:
        return not _followed_by_cjk(text, quantity.end)
    return True


def _overlaps(start: int, end: int, spans: Iterable[tuple[int, int]]) -> bool:
    return any(start < b and a < end for a, b in spans)


def _year_periods(text: str, taken: list[tuple[int, int]]) -> list[_PeriodHit]:
    out: list[_PeriodHit] = []
    for match in _YEAR_TOKEN.finditer(normalize_width(text)):
        start, end = match.span()
        if _overlaps(start, end, taken):
            continue
        suffix = (match["suffix"] or "").strip().upper()
        period = FactPeriod(
            year=int(match["fy"] or match["year"]),
            start_month=1,
            end_month=12,
            raw=text[start:end],
            estimate=suffix in {"E", "F"},
        )
        out.append(_PeriodHit(period, start, end))
    return out


def _extra_period(match: re.Match[str], raw: str) -> FactPeriod | None:
    if match["q"]:
        quarter = _QUARTERS[match["q"]]
        return FactPeriod(start_month=3 * quarter - 2, end_month=3 * quarter, raw=raw)
    if match["h1"]:
        return FactPeriod(start_month=1, end_month=6, raw=raw)
    if match["h2"]:
        return FactPeriod(start_month=7, end_month=12, raw=raw)
    if match["q1"]:
        return FactPeriod(start_month=1, end_month=3, raw=raw)
    if match["rel"]:
        word = re.sub(r"\s+", " ", match["rel"].lower())
        return FactPeriod(start_month=1, end_month=12, relative=_RELATIVE_WORDS[word], raw=raw)
    if match["week"]:
        return FactPeriod(days=7, raw=raw)
    if match["day"]:
        return FactPeriod(days=1, raw=raw)
    days = int(match["days"])
    return FactPeriod(days=days, raw=raw) if days >= 1 else None


def _periods(text: str, quantities: list[Quantity]) -> list[_PeriodHit]:
    hits: list[_PeriodHit] = []
    for period in parse_periods(text):
        if period.start_month is None:
            fact_period = FactPeriod(days=period.days, raw=period.raw)
        else:
            fact_period = FactPeriod(
                year=period.year,
                start_month=period.start_month,
                end_month=period.end_month,
                days=period.days,
                raw=period.raw,
            )
        hits.append(_PeriodHit(fact_period, period.start, period.end))
    taken = [(h.start, h.end) for h in hits] + [(q.start, q.end) for q in quantities]
    hits.extend(_year_periods(text, taken))
    taken = [(h.start, h.end) for h in hits] + [(q.start, q.end) for q in quantities]
    for match in _EXTRA_PERIOD.finditer(normalize_width(text)):
        start, end = match.span()
        if not _overlaps(start, end, taken):
            extra = _extra_period(match, text[start:end])
            if extra is not None:
                hits.append(_PeriodHit(extra, start, end))
    hits.sort(key=lambda h: h.start)
    return hits


def _find_entities(text: str, entities: Sequence[str]) -> list[tuple[str, int, int]]:
    found: list[tuple[str, int, int]] = []
    for name in entities:
        start = text.find(name)
        while start >= 0:
            end = start + len(name)
            if not _overlaps(start, end, [(a, b) for _, a, b in found]):
                found.append((name, start, end))
            start = text.find(name, end)
    found.sort(key=lambda item: item[1])
    return found


def analyze(text: str, entities: Sequence[str] = ()) -> _Analysis:
    """Split `text` into clauses and find its quantities, periods, terms and entities."""
    text = text[:MAX_TEXT]
    clauses, owner = _segment(text)
    quantities = [
        q for q in parse_quantities(text) if not _year_like(q) and _keep_quantity(text, q)
    ]
    periods = _periods(text, quantities)
    spans = [(p.start, p.end) for p in periods]
    cues = [
        h
        for h in CUES.find(text)
        if not _overlaps(h.start, h.end, spans)
        and not (h.label in {Cue.CLOSING.value, Cue.ACTIVE.value} and negated(text, h.start))
    ]
    return _Analysis(
        text=text,
        clauses=clauses,
        owner=owner,
        quantities=quantities,
        periods=periods,
        metrics=[h for h in METRICS.find(text) if not _overlaps(h.start, h.end, spans)],
        cues=cues,
        segments=SEGMENTS.find(text),
        assertions=[h for h in ASSERTIONS.find(text) if not negated(text, h.start)],
        entities=_find_entities(text, entities),
    )


# --------------------------------------------------------------------------- interpretation


@dataclass(frozen=True)
class _Reading:
    aspect: Aspect
    unit: QuantityUnit
    value: Decimal
    currency: str | None = None
    scale_word: str | None = None


_RATIOS: Final = frozenset(
    {QuantityUnit.PERCENT, QuantityUnit.PERCENT_POINT, QuantityUnit.MULTIPLE}
)


def _signed(quantity: Quantity) -> bool:
    return normalize_width(quantity.raw).lstrip("約近逾超過將大~ ").startswith(("+", "-"))


def _relative_reading(quantity: Quantity, cues: set[Cue]) -> _Reading | None:
    value, signed = quantity.value, _signed(quantity)
    up_or_down = Cue.UP in cues or Cue.DOWN in cues
    if Cue.SHARE in cues and not up_or_down:
        return _Reading(Aspect.SHARE, quantity.unit, value)
    if up_or_down or signed:
        if Cue.DOWN in cues and value > 0 and not signed:
            value = -value
        return _Reading(Aspect.CHANGE, quantity.unit, value)
    if quantity.unit is QuantityUnit.MULTIPLE:
        return _Reading(Aspect.RELATIVE, quantity.unit, value)
    return None


def _read(
    metric: Metric, quantity: Quantity, cues: set[Cue], hint: UnitHint | None
) -> _Reading | None:
    unit, value, currency, scale_word = (
        quantity.unit,
        quantity.value,
        quantity.currency,
        quantity.scale_word,
    )
    if unit is QuantityUnit.PLAIN and hint is not None:
        if hint.percent:
            unit = QuantityUnit.PERCENT
            quantity = replace(quantity, unit=unit)
        elif hint.money or hint.power:
            value = value.scaleb(hint.power)
            scale_word, currency = hint.word, currency or hint.currency
            unit = QuantityUnit.CURRENCY if metric in MONEY_METRICS else QuantityUnit.COUNT
    if unit in _RATIOS:
        if metric in RATIO_METRICS:
            if unit is QuantityUnit.MULTIPLE:
                return None
            aspect = Aspect.LEVEL if unit is QuantityUnit.PERCENT else Aspect.CHANGE
            return _Reading(aspect, unit, value)
        return _relative_reading(quantity, cues)
    if metric in RATIO_METRICS:
        return None
    if metric in MONEY_METRICS:
        if unit is QuantityUnit.CURRENCY:
            return _Reading(Aspect.LEVEL, unit, value, currency, scale_word)
        return None
    # Counts: 2 家, 4.2萬人, 42000.
    if unit is QuantityUnit.CURRENCY and currency is None and not re.search("[元塊]", quantity.raw):
        unit = QuantityUnit.COUNT
    if unit is QuantityUnit.PLAIN and value == value.to_integral_value():
        unit = QuantityUnit.COUNT
    if unit is QuantityUnit.COUNT:
        return _Reading(Aspect.LEVEL, unit, value, None, scale_word)
    return None


def _precision(quantity: Quantity, reading: _Reading) -> Decimal:
    digits = _DIGITS.search(normalize_width(quantity.raw))
    if digits is None:
        return abs(reading.value) * Decimal("0.05")
    step = Decimal(1).scaleb(-len(digits.group(1) or ""))
    if reading.unit in _RATIOS:
        return step / 2
    shown = Decimal(digits.group(0).replace(",", "") or "0")
    scale = abs(reading.value / shown) if shown else Decimal(1)
    return step * scale / 2


def _store_count(text: str, quantity: Quantity, near: Metric | None) -> bool:
    counter = (quantity.counter or "").lower()
    if quantity.unit is not QuantityUnit.COUNT:
        return False
    end = quantity.end
    if counter in _PLACE_COUNTERS:
        word = _STORE_WORD.match(text, end)
        if word is None:
            return near is Metric.STORES
        end = word.end()
    elif counter not in _STORE_COUNTERS:
        return False
    before = text[max(0, quantity.start - 16) : quantity.start]
    return _STORE_SAMPLE.match(text, end) is None and _STORE_EVENT.search(before) is None


def _foreign_counter(counter: str, metric: Metric | None) -> bool:
    """A number counted in people or places that does not belong to the metric beside it."""
    if counter in _PEOPLE_COUNTERS:
        return metric not in _PEOPLE_METRICS
    return counter in _PLACE_COUNTERS | _STORE_COUNTERS


def _metric_for(analysis: _Analysis, quantity: Quantity) -> TermHit | None:
    clause = analysis.clause(quantity.start)
    own = analysis.own(analysis.metrics, clause)
    before = [h for h in own if h.end <= quantity.start]
    if before:
        return before[-1]
    after = [h for h in own if h.start >= quantity.end]
    if after:
        return after[0]
    return analysis.carried_metric(clause, quantity.start)


def _period_for(analysis: _Analysis, quantity: Quantity) -> FactPeriod | None:
    clause = analysis.clause(quantity.start)
    own = analysis.own_periods(clause)
    before = [p for p in own if p.end <= quantity.start]
    after = [p for p in own if p.start >= quantity.end]
    chosen = before[-1] if before else (after[0] if after else None)
    period = chosen.period if chosen else analysis.carried_period(clause, quantity.start)
    # A single KPI often prints its measurement window in parentheses next to the label.
    # Exclude comparisons and explanatory text inside parentheses.
    if len(analysis.quantities) == 1 and len(analysis.metrics) == 1:
        windows = [
            p.period
            for p in analysis.periods
            if p.period.window
            and analysis.clauses[analysis.clause(p.start)].parent == clause
            and analysis.clause_text(analysis.clause(p.start)).strip("()（）[]【】 ")
            == p.period.raw.strip()
        ]
        if len(windows) == 1 and (period is None or not period.window):
            period = windows[0]
    if period is None or period.dated:
        return period
    years = [p.period for p in own if p.period.dated and p.period.months == 12]
    if not years:
        carried = analysis.carried_period(clause, quantity.start)
        years = [carried] if carried is not None and carried.dated else []
    if years:
        return replace(period, year=years[-1].year, relative=years[-1].relative)
    return period


def _bridged(masked: str, segment: TermHit, metric_hit: TermHit, quantity: Quantity) -> bool:
    """Only dates and filler words between a segment word and the metric name or the figure."""
    gaps = (
        (segment.end, metric_hit.start),
        (metric_hit.end, segment.start),
        (segment.end, quantity.start),
    )
    return any(
        0 <= end - start <= _REACH and _SEGMENT_FILLER.fullmatch(masked[start:end]) is not None
        for start, end in gaps
    )


def _segments_of(
    analysis: _Analysis, metric_hit: TermHit, quantity: Quantity, entity: str | None
) -> list[TermHit]:
    """Segment words that narrow a figure to part of the business.

    A segment word joined to the metric name (電商營收) always does. One in the figure's own
    clause does when only dates and filler words stand between it and the metric name or the
    figure (電商通路在 2025 年的營收, "revenue from the online channel", 其中電商 1,200 萬元),
    unless the clause joins two segments into one figure (門市與電商). The end of the figure's
    store name (河灣門市) is not a segment.
    """
    clause = analysis.clause(quantity.start)
    others = [
        s
        for s in analysis.segments
        if (
            metric_hit.start - _REACH <= s.end <= metric_hit.start
            or metric_hit.end <= s.start <= metric_hit.end + _REACH
            or quantity.start - _REACH <= s.end <= quantity.start
        )
        and not (s.start < metric_hit.end and metric_hit.start < s.end)
        and not (entity and analysis.text.endswith(entity, 0, s.end))
    ]
    own = [s for s in others if analysis.clause(s.start) == clause]
    combined = any(
        _SEGMENT_JOINER.fullmatch(normalize_width(analysis.text[a.end : b.start])) is not None
        for a, b in pairwise(own)
    )
    masked = analysis.masked(stores=False)
    bridged = set() if combined else {s for s in own if _bridged(masked, s, metric_hit, quantity)}
    return [s for s in others if 0 <= metric_hit.start - s.end <= 1 or s in bridged]


def _flows(cues: set[Cue]) -> frozenset[str]:
    """Qualifiers of a figure for what a period added (新增會員 2 萬人, "net adds").

    Such a figure is a flow, so it is neither read as the level reached nor compared with a
    flow of the other kind: what a period brought in differs from what it added net of losses.
    """
    return frozenset(word for cue, word in _FLOW_WORDS.items() if cue in cues)


def _changed_by(analysis: _Analysis, quantity: Quantity) -> bool:
    """A word of change governs the figure: 會員增加 2 萬人, "revenue increased by NT$ 8M".

    Such a figure is how much the level moved, not the level reached (增加至 7 萬人, "grew to
    NT$ 38M"), so it is not compared with the levels.
    """
    return any(
        0 <= quantity.start - hit.end <= _REACH
        and hit.label in _CHANGE_CUES
        and _CHANGED_BY.fullmatch(analysis.normalized(), hit.end, quantity.start) is not None
        for hit in analysis.cues
    )


def _qualifiers(
    analysis: _Analysis,
    metric_hit: TermHit | None,
    quantity: Quantity,
    cues: set[Cue],
    *,
    annualized: bool,
    entity: str | None,
) -> frozenset[str]:
    """What narrows a figure: segment, cadence, flow, new or per-unit scope, annualization.

    A figure presented as one part of a larger one (其中, "of which", "contributed") that names
    neither a store nor a segment is marked partial, so it is not compared with the whole.
    """
    out: set[str] = {"annualized"} if annualized else set()
    segments = [] if metric_hit is None else _segments_of(analysis, metric_hit, quantity, entity)
    out.update(normalize_width(s.term).casefold() for s in segments)
    if Cue.PART in cues and entity is None and not segments:
        out.add("partial")
    out.update(word for cue, word in _CADENCE_WORDS.items() if cue in cues)
    out.update(_flows(cues))
    if Cue.NEW_UNIT in cues:
        out.add("new-unit")
    if Cue.PER_UNIT in cues:
        out.add("per-unit")
    return frozenset(out)


def _entity_for(analysis: _Analysis, quantity: Quantity) -> str | None:
    clause = analysis.clause(quantity.start)
    before = [
        name
        for name, start, _ in analysis.entities
        if start < quantity.start and analysis.clause(start) == clause
    ]
    if before:
        return before[-1]
    parent = analysis.clauses[clause].parent
    if parent is not None:
        opening = analysis.clauses[clause].start
        inherited = [
            name
            for name, start, _ in analysis.entities
            if analysis.clause(start) == parent and start < opening
        ]
        if inherited:
            return inherited[-1]
    return None


def _store_name(analysis: _Analysis, end: int) -> str | None:
    """The store name that ends at `end`, read backwards from its suffix (店, 門市, 旗艦店)."""
    masked = analysis.masked(stores=True)
    suffix = next((s for s in _SUFFIXES if masked.endswith(s, 0, end)), None)
    if suffix is None:
        return None
    start = begin = end - len(suffix)
    while (
        begin > 0
        and start - begin <= _NAME_REACH
        and _NAME_CHAR.match(masked[begin - 1])
        and masked[begin - 1] not in _NAME_STOPS
    ):
        begin -= 1
    if start - begin > _NAME_REACH:
        return None
    if begin > 0 and masked[begin - 1] == "、" and masked.endswith(_SUFFIXES, 0, begin - 1):
        return None  # one of several stores listed for one figure: 松丘旗艦店、河灣店合計
    name = analysis.text[begin:end]
    lead = next((w for w in _NAME_LEADS if name.startswith(w) and len(name) > len(w)), None)
    while lead is not None:
        name = name[len(lead) :]
        lead = next((w for w in _NAME_LEADS if name.startswith(w) and len(name) > len(w)), None)
    if name.startswith(_COLLECTIVE) or CUES.find(name):
        return None
    if name in _SINGLE_STORES:
        return name
    return _clean_entity(name)


def _named_store(analysis: _Analysis, quantity: Quantity, metric_hit: TermHit | None) -> str | None:
    """A store named in prose for its figure: 松丘旗艦店 2025 年營收 2,000 萬元.

    The name must stand right before the metric name or the figure, with only dates, cues and
    function words between. 旗艦店 and 首店 name one store on their own; another generic store
    word (門市, 分店), one for many stores (全台門市, 各分店) or a store listed with others
    names no single store.
    """
    masked = analysis.masked(stores=True)
    targets = [quantity.start]
    if metric_hit is not None and metric_hit.start < quantity.start:
        targets.insert(0, metric_hit.start)
    for target in targets:
        end = target
        while end > 0 and target - end <= _REACH:
            char = masked[end - 1]
            if not (char.isspace() or char in _STORE_GAP):
                break
            end -= 1
        name = _store_name(analysis, end) if target - end <= _REACH else None
        if name is not None:
            return name
    return None


def _free_word(analysis: _Analysis, start: int, end: int) -> bool:
    """No date, figure, cue or metric name in text[start:end]; a segment word is free."""
    masked = analysis.masked(stores=True)
    if masked[start:end] == normalize_width(analysis.text[start:end]):
        return True
    return any(s.start == start and s.end == end for s in analysis.segments)


def _english_name(analysis: _Analysis, text: str, noun: int) -> tuple[int, int] | None:
    """(start of the name, start of it or of its determiner) for the English store noun at
    `noun`, read backwards over at most three words: "our flagship store", "Riverside branch".

    None when no word names the store, when more words run on before it, or when the store
    stands for any store ("a store", "each store", "the average store") or is joined to
    another one ("the flagship store and Riverside branch").
    """
    start, words, word = noun, 0, ""
    match: re.Match[str] | None = None
    while True:
        match = _EN_WORD_BEFORE.search(text, max(0, start - 64), start)
        word = match.group(1).casefold() if match is not None else ""
        if match is None or word in _EN_NAME_STOPS or not _free_word(analysis, *match.span(1)):
            break
        if words == _EN_NAME_WORDS:
            return None
        start, words = match.start(1), words + 1
    if words == 0 or word in _EN_ANY_STORE or word in _EN_JOINERS:
        return None
    lead = match.start(1) if match is not None and word in _EN_DEFINITE else start
    return start, lead


def _opens_sentence(masked: str, clause_start: int, lead: int) -> bool:
    """Only a boundary (and perhaps a date phrase) stands before `lead` in its clause."""
    start = max(clause_start, lead - 2 * _REACH)
    match = _EN_OPENING.search(masked[start:lead])
    return match is not None and (match["mark"] is not None or start == clause_start)


def _english_store(
    analysis: _Analysis, quantity: Quantity, metric_hit: TermHit | None
) -> str | None:
    """One store named in English for its figure: "Our flagship store had 2025 revenue of
    NT$ 20M", "revenue at the Riverside branch", "NT$ 20M in 2025 from our airport outlet".

    The name is one to three words before a singular store noun (store, shop, branch, outlet,
    location, boutique) in the figure's clause. The figure is the store's when the name opens
    its sentence and only a verb of having or earning (had, generated, posted) stands between
    it and the metric name or the figure, or when it follows either with only prepositions
    between (of, at, from). Stores in the plural, a noun for any store ("a store", "each
    store", "new store") and names joined by "and" name no single store.
    """
    clause = analysis.clause(quantity.start)
    text = analysis.normalized()
    masked = analysis.masked(stores=True)
    before, after = [quantity.start], [quantity.end]
    if metric_hit is not None:
        after.append(metric_hit.end)
        if metric_hit.start < quantity.start:
            before.append(metric_hit.start)
    low, high = min(before) - 2 * _REACH, max(after) + 2 * _REACH
    for noun, end in analysis.store_nouns():
        if not low <= noun <= high or analysis.clause(noun) != clause:
            continue
        found = _english_name(analysis, text, noun)
        if found is None or _EN_JOINED.match(masked, end):
            continue
        start, lead = found
        owns = any(
            end <= target and _EN_STORE_VERB.fullmatch(masked, end, target) for target in before
        ) and _opens_sentence(masked, analysis.clauses[clause].start, lead)
        follows = any(
            target <= start and _EN_STORE_PREP.fullmatch(masked, target, start) for target in after
        )
        if owns or follows:
            return analysis.text[start:end]
    return None


def _modality(cues: Iterable[Cue], period: FactPeriod | None, planned: bool) -> Modality:
    cue_set = set(cues)
    if Cue.BENCHMARK in cue_set:
        return Modality.BENCHMARK
    if Cue.CORRECTION in cue_set:
        return Modality.ACTUAL
    if Cue.TARGET in cue_set or planned or (period is not None and period.estimate):
        return Modality.TARGET
    return Modality.ACTUAL


def _quote(analysis: _Analysis, clause: int) -> str:
    if len(analysis.text) <= QUOTE_CHARS:
        return analysis.text.strip()
    return truncate(analysis.clause_text(clause), QUOTE_CHARS)


# --------------------------------------------------------------------------- extraction


@dataclass(frozen=True)
class _Source:
    slide: Slide
    channel: Channel
    part: str
    xpath: str
    block: str
    visible: bool
    planned: bool
    hint: UnitHint | None
    paired_quote: str | None = None


@dataclass(frozen=True)
class _Labels:
    """Table headers that qualify a cell: metric, period, cues, unit and entity."""

    texts: tuple[_Analysis, ...] = ()
    entity: str | None = None
    cell: tuple[int, int] | None = None

    def metric(self) -> TermHit | None:
        for analysis in self.texts:
            if analysis.metrics:
                return analysis.metrics[-1]
        return None

    def period(self) -> FactPeriod | None:
        for analysis in self.texts:
            if analysis.periods:
                return analysis.periods[-1].period
        return None

    def cues(self) -> set[Cue]:
        return {Cue(h.label) for analysis in self.texts for h in analysis.cues}

    def hint(self) -> UnitHint | None:
        for analysis in self.texts:
            hint = unit_hint(analysis.text)
            if hint is not None:
                return hint
        return None

    def describe(self) -> str:
        return " / ".join(a.text for a in self.texts if a.text)


def _slide_hint(slide: Slide) -> UnitHint | None:
    """A unit line that applies to the whole slide: 單位：萬元, (in NT$ thousands)."""
    for block in slide.content_blocks:
        lowered = block.text.lower()
        if "單位" in block.text or "unit" in lowered or " in " in lowered:
            hint = unit_hint(block.text)
            if hint is not None:
                return hint
    return None


def _aligned(a: TextBlock, b: TextBlock) -> bool:
    """Two nearby boxes in the same coordinate space, stacked or side by side."""
    if a.xpath.rpartition("/")[0] != b.xpath.rpartition("/")[0]:
        return False
    if a.x is None or b.x is None or a.y is None or b.y is None:
        return False
    if not (a.cx and b.cx and a.cy and b.cy):
        return False
    width, height = min(a.cx, b.cx), min(a.cy, b.cy)
    dx = abs((2 * a.x + a.cx) - (2 * b.x + b.cx))
    dy = abs((2 * a.y + a.cy) - (2 * b.y + b.cy))
    x_gap, y_gap = dx - a.cx - b.cx, dy - a.cy - b.cy
    # Distances are twice the center offset or gap, in slide units.
    return (dx <= width // 2 and 0 <= y_gap <= 2 * height) or (
        dy <= height // 2 and 0 <= x_gap <= 2 * height
    )


def _split_figures(slide: Slide) -> dict[str, Paragraph]:
    """Link a standalone figure to its label when both have exactly one possible partner.

    In a PowerPoint text box or extracted PDF, consider only consecutive lines. Separate
    PowerPoint shapes must be aligned, as their order in the XML is the drawing order.
    """
    lines: list[tuple[TextBlock, Paragraph]] = []
    for block in slide.content_blocks:
        if block.in_table or block.placeholder in {"title", "ctrTitle"}:
            continue
        for paragraph in block.paragraphs:
            if len(lines) >= 256:  # bound pair comparisons on dense pages
                return {}
            # A soft line break in PowerPoint keeps both lines in one paragraph.
            if len(paragraph.text) <= 80 and paragraph.text.count("\n") == 1:
                lines.extend(
                    (block, Paragraph(line, paragraph.xpath)) for line in paragraph.text.split("\n")
                )
            else:
                lines.append((block, paragraph))
    if len(lines) < 2:
        return {}
    values, labels = [], []
    for index, (_, paragraph) in enumerate(lines):
        text = paragraph.text.strip()
        if not text or len(paragraph.text) > 80 or "\n" in text:
            continue
        quantities = parse_quantities(text)
        if len(quantities) == 1 and quantities[0].raw.strip() == text:
            if quantities[0].unit is not QuantityUnit.PLAIN:
                values.append(index)
        elif not quantities:
            metrics = METRICS.find(text)
            if len(metrics) == 1 and not ASSERTIONS.find(text):
                labels.append(index)
    pairs: dict[int, list[int]] = {}
    xml = slide.part.endswith(".xml")
    for value in values:
        a, _ = lines[value]
        for label in labels:
            b, _ = lines[label]
            if a is b or not xml:
                if abs(value - label) != 1:
                    continue
            elif "\n" in a.text or "\n" in b.text or not _aligned(a, b):
                continue
            pairs.setdefault(value, []).append(label)
            pairs.setdefault(label, []).append(value)
    result: dict[str, Paragraph] = {}
    for value in values:
        partners = pairs.get(value, [])
        if len(partners) != 1 or len(pairs[partners[0]]) != 1:
            continue
        first, second = sorted([value, partners[0]])
        p, q = lines[first][1], lines[second][1]
        path = f"{p.xpath} | {q.xpath}" if xml and p.xpath != q.xpath else p.xpath
        result[lines[value][1].xpath] = Paragraph(f"{p.text}\n{q.text}", path)
    return result


class _Extractor:
    def __init__(self, deck: Deck, today: date) -> None:
        self.deck = deck
        self.today = today
        self.facts: list[Fact] = []
        self.statuses: list[StatusMention] = []
        self.assertions: list[AssertionMention] = []
        self.truncated = False
        self.entities = tuple(sorted(_entities(deck), key=lambda n: (-len(n), n)))

    def run(self) -> FactTable:
        for slide in self.deck.slides:
            self.slide(slide)
        contexts = self.contexts()
        return FactTable(
            facts=tuple(self.complete(contexts)),
            statuses=tuple(self.statuses),
            assertions=tuple(self.assertions),
            entities=self.entities,
            contexts=contexts,
            truncated=self.truncated,
        )

    # -- per slide

    def slide(self, slide: Slide) -> None:
        visible = not slide.hidden
        title = slide.title
        planned = has_cue(title, Cue.TARGET) and not has_cue(title, Cue.CORRECTION)
        hint = _slide_hint(slide)
        paired = _split_figures(slide)
        for block in slide.content_blocks:
            if block.table is not None:
                source = _Source(
                    slide,
                    Channel.TABLE,
                    slide.part,
                    block.xpath,
                    block_id(slide.part, block.xpath),
                    visible,
                    planned,
                    hint,
                )
                self.table(block.table, source)
                continue
            for paragraph in block.paragraphs:
                source = _Source(
                    slide,
                    Channel.SLIDE,
                    slide.part,
                    paragraph.xpath,
                    block_id(slide.part, block.xpath),
                    visible,
                    planned,
                    hint,
                )
                pair = paired.get(paragraph.xpath)
                if pair:
                    source = replace(source, xpath=pair.xpath, paired_quote=pair.text)
                    self.text(pair.text.replace("\n", " "), source)
                else:
                    self.text(paragraph.text, source)
        for chart in slide.charts:
            self.chart(slide, chart, hint)
        if slide.notes_part:
            for block in slide.notes_content_blocks:
                for paragraph in block.paragraphs:
                    source = _Source(
                        slide,
                        Channel.NOTES,
                        slide.notes_part,
                        paragraph.xpath,
                        block_id(slide.notes_part, block.xpath),
                        False,
                        planned,
                        hint,
                    )
                    self.text(paragraph.text, source)
        for comment in slide.comments:
            source = _Source(
                slide,
                Channel.COMMENT,
                comment.part,
                comment.xpath,
                block_id(comment.part, comment.xpath),
                False,
                False,
                hint,
            )
            self.text(comment.text, source)

    def anchor(self, source: _Source, quote: str) -> SlideAnchor:
        printed = source.slide.printed_number
        return SlideAnchor(
            slide_index=source.slide.index,
            part=source.part,
            quote=source.paired_quote or quote,
            xpath=source.xpath or None,
            printed_number=printed.raw if printed is not None else None,
        )

    def add(self, fact: Fact) -> None:
        if not readable_number(fact.value):
            return
        if len(self.facts) >= MAX_FACTS:
            self.truncated = True
            return
        self.facts.append(fact)

    # -- text

    def text(self, text: str, source: _Source, labels: _Labels | None = None) -> None:
        if not text.strip():
            return
        analysis = analyze(text, self.entities)
        self.mentions(analysis, source, labels)
        for quantity in analysis.quantities:
            self.quantity(analysis, quantity, source, labels or _Labels())

    def quantity(
        self, analysis: _Analysis, quantity: Quantity, source: _Source, labels: _Labels
    ) -> None:
        clause = analysis.clause(quantity.start)
        cues = analysis.cue_set(clause) | labels.cues()
        own_hit = _metric_for(analysis, quantity)
        hit = own_hit or labels.metric()
        metric = Metric(hit.label) if hit else None
        counter = (quantity.counter or "").lower()
        if _store_count(analysis.text, quantity, metric):
            metric = Metric.STORES
        elif _foreign_counter(counter, metric):
            return
        if metric is None:
            return
        hint = labels.hint() or unit_hint(analysis.clause_text(clause)) or source.hint
        reading = _read(metric, quantity, cues, hint)
        if reading is None:
            return
        value = reading.value
        if hit is not None and normalize_width(hit.term).casefold() in LOSS_TERMS:
            metric = Metric.NET_INCOME
            if reading.aspect is Aspect.LEVEL and value > 0:
                value = -value
        period = _period_for(analysis, quantity) or labels.period()
        segment_hit = own_hit if own_hit is not None and own_hit.label == metric.value else None
        annualized = any(
            h.label == Cue.ANNUALIZE.value for h in analysis.own(analysis.cues, clause)
        )
        context = analysis.clause_text(clause) or analysis.text
        if labels.texts:
            context = f"{labels.describe()}: {context}"
        entity = labels.entity or _entity_for(analysis, quantity)
        if entity is None and metric is not Metric.STORES:
            entity = _named_store(analysis, quantity, segment_hit) or _english_store(
                analysis, quantity, segment_hit
            )
        qualifiers = _qualifiers(
            analysis, segment_hit, quantity, cues, annualized=annualized, entity=entity
        )
        if reading.aspect is Aspect.LEVEL and _changed_by(analysis, quantity):
            qualifiers |= {_NET_CHANGE}
        self.add(
            Fact(
                metric=metric,
                aspect=reading.aspect,
                modality=_modality(cues, period, source.planned),
                value=value,
                unit=reading.unit,
                currency=reading.currency,
                period=period,
                channel=source.channel,
                slide_index=source.slide.index,
                visible=source.visible,
                raw=quantity.raw.strip(),
                context=context,
                anchor=self.anchor(source, _quote(analysis, clause)),
                block=source.block,
                precision=_precision(quantity, reading),
                approx=quantity.approx,
                entity=entity,
                qualifiers=qualifiers,
                cues=frozenset(cues),
                scale_word=reading.scale_word,
                cell=labels.cell,
            )
        )

    def mentions(self, analysis: _Analysis, source: _Source, labels: _Labels | None) -> None:
        for hit in analysis.assertions:
            clause = analysis.clause(hit.start)
            self.assertions.append(
                AssertionMention(
                    term=hit.term,
                    text=analysis.clause_text(clause) or analysis.text,
                    slide_index=source.slide.index,
                    channel=source.channel,
                    visible=source.visible,
                    anchor=self.anchor(source, _quote(analysis, clause)),
                    block=source.block,
                    assertion=Assertion(hit.label),
                )
            )
        named = [(name, start) for name, start, _ in analysis.entities]
        if labels is not None and labels.entity:
            named.append((labels.entity, 0))
        for name, start in named:
            clause = analysis.clause(start)
            status = _status_of(analysis, clause)
            if status is None:
                continue
            self.statuses.append(
                StatusMention(
                    term=status[0],
                    text=analysis.clause_text(clause) or analysis.text,
                    slide_index=source.slide.index,
                    channel=source.channel,
                    visible=source.visible,
                    anchor=self.anchor(source, _quote(analysis, clause)),
                    block=source.block,
                    entity=name,
                    status=status[1],
                )
            )

    # -- tables

    def table(self, table: Table, source: _Source) -> None:
        rows = table.rows
        if len(rows) < 2:
            for row in rows:
                for cell in row:
                    self.text(cell.text, replace(source, xpath=cell.xpath))
            return
        width = max(len(row) for row in rows)
        headers = [analyze(table.label(0, c), self.entities) for c in range(width)]
        entity_column = bool(ENTITY_COLUMNS.find(table.label(0, 0)))
        status_columns = {c for c in range(width) if STATUS_COLUMNS.find(table.label(0, c))}
        for r in range(1, len(rows)):
            row_label = table.label(r, 0)
            row_analysis = analyze(row_label, self.entities)
            entity = _clean_entity(row_label) if entity_column else None
            if entity is None and row_analysis.entities:
                entity = row_analysis.entities[0][0]
            for c in range(1, len(rows[r])):
                cell = rows[r][c]
                if not cell.text:
                    continue
                cell_source = replace(source, xpath=cell.xpath)
                labels = _Labels(texts=(headers[c], row_analysis), entity=entity, cell=(r, c))
                if c in status_columns and entity is not None:
                    self.mentions(analyze(cell.text, self.entities), cell_source, labels)
                    continue
                self.text(cell.text, cell_source, labels)

    # -- charts

    def chart(self, slide: Slide, chart: ChartRef, slide_hint: UnitHint | None) -> None:
        data = chart.data
        if data is None:
            return
        title = data.title or slide.title
        title_analysis = analyze(title, self.entities)
        context_year = next(
            (p.period for p in title_analysis.periods if p.period.dated and not p.period.window),
            None,
        )
        planned = has_cue(title, Cue.TARGET)
        workbook = self.deck.workbooks.get(chart.embedded_part or "")
        printed = slide.printed_number.raw if slide.printed_number else None
        for series in data.series:
            label = series.name or title
            label_analysis = analyze(label, self.entities)
            hit = next(iter(label_analysis.metrics), None) or next(
                iter(title_analysis.metrics), None
            )
            if hit is None:
                continue
            metric = Metric(hit.label)
            cues = {Cue(h.label) for h in [*label_analysis.cues, *title_analysis.cues]}
            # The unit is read where the chart states it: the series name, the chart title, the
            # value-axis title, the number format of the data labels, of the cached data or of
            # the axis, and last a unit line elsewhere on the slide.
            hint = (
                unit_hint(label)
                or unit_hint(title)
                or _axis_hint(series.axis_title)
                or _format_hint(series.label_format, series.format_code, series.axis_format)
                or slide_hint
            )
            reading = _chart_reading(metric, series, cues, hint)
            if reading is None:
                continue
            rng = parse_ref(series.value_ref)
            sheet = workbook.sheet(rng.sheet) if workbook is not None and rng is not None else None
            cells = series.value_cells()
            for point in series.values:
                if point.value is None:
                    continue
                category = series.category(point.idx)
                period, entity = self.category(category, context_year)
                quote = f"{label} / {category or point.idx}: {point.raw}"
                fact = Fact(
                    metric=metric,
                    aspect=reading.aspect,
                    modality=_modality(cues, period, planned),
                    value=point.value.scaleb(reading.power) * reading.factor,
                    unit=reading.unit,
                    currency=reading.currency,
                    period=period,
                    channel=Channel.CHART,
                    slide_index=slide.index,
                    visible=not slide.hidden,
                    raw=point.raw,
                    context=f"chart '{title}', series '{label}', category '{category}'",
                    anchor=SlideAnchor(
                        slide_index=slide.index,
                        part=chart.chart_part,
                        quote=quote,
                        xpath=point.xpath,
                        printed_number=printed,
                    ),
                    block=chart.chart_part,
                    entity=entity,
                    qualifiers=_flows(cues),
                    cues=frozenset(cues),
                    scale_word=reading.word,
                    series=label,
                    point=point.idx,
                    unit_stated=reading.stated,
                )
                self.add(fact)
                coordinate = cells.get(point.idx)
                cell = sheet.cell(coordinate) if sheet is not None and coordinate else None
                if workbook is None or sheet is None or cell is None or cell.number is None:
                    continue
                self.add(
                    replace(
                        fact,
                        value=cell.number.scaleb(reading.power) * reading.factor,
                        channel=Channel.WORKBOOK,
                        visible=False,
                        raw=cell.raw,
                        context=(
                            f"{sheet.name}!{cell.coordinate} in {workbook.part}, behind {quote}"
                        ),
                        anchor=TableCellAnchor(
                            part=workbook.part,
                            sheet=sheet.name,
                            cell=cell.coordinate,
                            value=cell.raw,
                            slide_index=slide.index,
                        ),
                    )
                )

    def category(
        self, category: str, context_year: FactPeriod | None
    ) -> tuple[FactPeriod | None, str | None]:
        if not category:
            return context_year, None
        if category in self.entities:
            return context_year, category
        periods = analyze(category, self.entities).periods
        if not periods:
            return context_year, None
        period = periods[0].period
        if not period.dated and context_year is not None:
            period = replace(
                period, year=context_year.year, relative=context_year.relative, inherited=True
            )
        return period, None

    # -- slide context

    def contexts(self) -> dict[int, FactPeriod]:
        """The single full-year period a slide is about: from its title, else its own facts."""
        out: dict[int, FactPeriod] = {}
        for slide in self.deck.slides:
            title = analyze(slide.title, self.entities) if slide.title else None
            stated = {p.period.key: p.period for p in title.periods} if title else {}
            dated = [p for p in stated.values() if p.dated and not p.window]
            if len(stated) == 1 and dated:
                out[slide.index] = dated[0]
                continue
            explicit = {
                f.period.key: f.period
                for f in self.facts
                if f.slide_index == slide.index
                and f.shown
                and f.modality is Modality.ACTUAL
                and f.period is not None
                and f.period.dated
                and not f.period.inherited
            }
            full_years = [p for p in explicit.values() if not p.window]
            if len(explicit) == 1 and full_years:
                out[slide.index] = full_years[0]
        return out

    def complete(self, contexts: Mapping[int, FactPeriod]) -> list[Fact]:
        out: list[Fact] = []
        for fact in self.facts:
            context = contexts.get(fact.slide_index)
            period = fact.period
            if period is None and context is not None:
                period = replace(context, inherited=True)
            elif period is not None and not period.dated and context is not None:
                period = replace(
                    period, year=context.year, relative=context.relative, inherited=True
                )
            modality = fact.modality
            future = (
                period is not None and period.year is not None and period.year > self.today.year
            )
            if modality is Modality.ACTUAL and future and Cue.CORRECTION not in fact.cues:
                modality = Modality.TARGET
            out.append(replace(fact, period=period, modality=modality))
        return out


def _status_of(analysis: _Analysis, clause: int) -> tuple[str, Status] | None:
    chain = [clause]
    info = analysis.clauses[clause]
    while info.enumerated and info.prev is not None and len(chain) < 32:
        chain.append(info.prev)
        info = analysis.clauses[info.prev]
    hits = [h for c in chain for h in analysis.own(analysis.cues, c)]
    closing = [h for h in hits if h.label == Cue.CLOSING.value]
    if closing:
        hit = closing[0]
        planned = any(h.label == Cue.TARGET.value for h in hits)
        closed = normalize_width(hit.term).casefold() in _CLOSED_TERMS and not planned
        return hit.term, Status.CLOSED if closed else Status.CLOSING
    active = [h for h in hits if h.label == Cue.ACTIVE.value]
    if active:
        return active[0].term, Status.ACTIVE
    return None


@dataclass(frozen=True)
class _ChartReading:
    aspect: Aspect
    unit: QuantityUnit
    power: int = 0
    word: str | None = None
    currency: str | None = None
    factor: Decimal = Decimal(1)
    stated: bool = True


def _chart_reading(
    metric: Metric, series: ChartSeries, cues: set[Cue], hint: UnitHint | None
) -> _ChartReading | None:
    percent_format = "%" in series.format_code
    factor = Decimal(100) if percent_format else Decimal(1)
    if percent_format or (hint is not None and hint.percent):
        if metric in RATIO_METRICS:
            return _ChartReading(Aspect.LEVEL, QuantityUnit.PERCENT, factor=factor)
        if Cue.SHARE in cues:
            return _ChartReading(Aspect.SHARE, QuantityUnit.PERCENT, factor=factor)
        if Cue.UP in cues or Cue.DOWN in cues:
            return _ChartReading(Aspect.CHANGE, QuantityUnit.PERCENT, factor=factor)
        return None
    power = hint.power if hint is not None else 0
    word = hint.word if hint is not None else None
    stated = hint is not None
    if metric in MONEY_METRICS:
        currency = hint.currency if hint is not None else None
        return _ChartReading(
            Aspect.LEVEL, QuantityUnit.CURRENCY, power, word, currency, stated=stated
        )
    if metric in _COUNT_METRICS:
        return _ChartReading(Aspect.LEVEL, QuantityUnit.COUNT, power, word, stated=stated)
    return None


def _clean_entity(label: str) -> str | None:
    name = label.strip()
    if not name or not _ENTITY_CHARS.match(name) or any(ch.isdigit() for ch in name):
        return None
    if name in _GENERIC_STORES or has_cue(name, Cue.TOTAL):
        return None
    return name


def _entities(deck: Deck) -> set[str]:
    """Store or location names: first-column labels of store tables and colon lists."""
    names: set[str] = set()
    for slide in deck.slides:
        for block in (*slide.content_blocks, *slide.notes_content_blocks):
            table = block.table
            if table is not None:
                if table.rows and ENTITY_COLUMNS.find(table.label(0, 0)):
                    for r in range(1, len(table.rows)):
                        name = _clean_entity(table.label(r, 0))
                        if name:
                            names.add(name)
                continue
            for paragraph in block.paragraphs:
                names.update(_listed_stores(paragraph.text))
    return names


def _listed_stores(text: str) -> set[str]:
    """Store names listed after a colon: 營運中門市 2 家：松丘本店、河灣店."""
    out: set[str] = set()
    for match in re.finditer(r"[:：]", text):
        rest = re.split(r"[。；;\n]", text[match.end() :], maxsplit=1)[0]
        for item in _LIST_SPLIT.split(rest):
            name = item.strip(" 　\t「」『』\"'")
            if (
                len(name) <= 12
                and name.endswith(STORE_SUFFIXES)
                and _clean_entity(name)
                and not CUES.find(name)
            ):
                out.add(name)
    return out


def slide_name(deck: Deck, index: int) -> str:
    """'slide 16 (printed page 20)' when the typed page number differs from the position."""
    if 1 <= index <= len(deck.slides):
        printed = deck.slides[index - 1].printed_number
        if printed is not None and printed.value != index:
            return f"slide {index} (printed page {printed.value})"
    return f"slide {index}"


def where(deck: Deck, fact: Fact) -> str:
    """Where a fact is stated, in words a reader can follow."""
    slide = slide_name(deck, fact.slide_index)
    places = {
        Channel.SLIDE: slide,
        Channel.TABLE: f"the table on {slide}",
        Channel.CHART: f"the chart on {slide}",
        Channel.WORKBOOK: f"the workbook embedded behind the chart on {slide}",
        Channel.NOTES: f"the speaker notes of {slide}",
        Channel.COMMENT: f"a comment on {slide}",
    }
    return places[fact.channel]


def extract_facts(deck: Deck, *, today: date) -> FactTable:
    """Read every fact of the deck; `today` is the audit date (never the wall clock)."""
    return _Extractor(deck, today).run()
