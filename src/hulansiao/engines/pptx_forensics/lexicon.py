"""Closed bilingual vocabulary for deck facts: metric names, cues, statuses and assertions.

Matching is literal: width-normalised text, ASCII case-insensitive, ASCII terms only on word
boundaries, longest term first. A fact's metric is therefore what the deck itself calls it,
which keeps the detectors built on these facts deterministic.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from hulansiao.core.numbers import normalize_width


class Metric(StrEnum):
    REVENUE = "revenue"
    GMV = "gmv"
    SAME_STORE_SALES = "same_store_sales"
    GROSS_MARGIN = "gross_margin"
    STORE_MARGIN = "store_margin"
    GROSS_PROFIT = "gross_profit"
    NET_INCOME = "net_income"
    EBITDA = "ebitda"
    DEBT = "debt"
    CASH = "cash"
    CASH_FLOW = "cash_flow"
    STORES = "stores"
    MEMBERS = "members"
    CUSTOMERS = "customers"
    ORDERS = "orders"
    AOV = "average_order_value"
    REPEAT_RATE = "repeat_rate"
    VALUATION = "valuation"
    FUNDING = "funding"
    HEADCOUNT = "headcount"


METRIC_LABELS: Final[dict[Metric, str]] = {
    Metric.REVENUE: "revenue",
    Metric.GMV: "GMV",
    Metric.SAME_STORE_SALES: "same-store sales",
    Metric.GROSS_MARGIN: "gross margin",
    Metric.STORE_MARGIN: "store-level profit margin",
    Metric.GROSS_PROFIT: "gross profit",
    Metric.NET_INCOME: "net income",
    Metric.EBITDA: "EBITDA",
    Metric.DEBT: "debt",
    Metric.CASH: "cash",
    Metric.CASH_FLOW: "cash flow",
    Metric.STORES: "store count",
    Metric.MEMBERS: "members",
    Metric.CUSTOMERS: "customers",
    Metric.ORDERS: "orders",
    Metric.AOV: "average order value",
    Metric.REPEAT_RATE: "repeat rate",
    Metric.VALUATION: "valuation",
    Metric.FUNDING: "funding",
    Metric.HEADCOUNT: "headcount",
}

#: Metrics measured in money; a bare number needs a currency or a unit hint to count.
MONEY_METRICS: Final = frozenset(
    {
        Metric.REVENUE,
        Metric.GMV,
        Metric.SAME_STORE_SALES,
        Metric.GROSS_PROFIT,
        Metric.NET_INCOME,
        Metric.EBITDA,
        Metric.DEBT,
        Metric.CASH,
        Metric.CASH_FLOW,
        Metric.AOV,
        Metric.VALUATION,
        Metric.FUNDING,
    }
)
#: Metrics that are themselves ratios, so a percentage is their level, not a change.
RATIO_METRICS: Final = frozenset({Metric.GROSS_MARGIN, Metric.STORE_MARGIN, Metric.REPEAT_RATE})
#: Terms whose amount is a loss: the value is recorded as negative net income.
LOSS_TERMS: Final = frozenset(
    {"虧損", "淨損", "淨虧損", "net loss", "net losses", "loss", "losses"}
)

METRIC_TERMS: Final[dict[Metric, tuple[str, ...]]] = {
    Metric.SAME_STORE_SALES: (
        "同店營收",
        "同店銷售額",
        "同店銷售",
        "同店業績",
        "同店營業額",
        "同店",
        "既存店營收",
        "既存店",
        "same-store sales",
        "same-store revenue",
        "same-store",
        "like-for-like sales",
        "like-for-like",
        "comparable store sales",
        "comparable-store sales",
    ),
    Metric.GMV: (
        "GMV",
        "總交易額",
        "商品交易總額",
        "交易總額",
        "系統營業額",
        "全通路營業額",
        "系統銷售額",
        "gross merchandise value",
        "gross merchandise volume",
        "system-wide sales",
        "systemwide sales",
        "system sales",
    ),
    Metric.REVENUE: (
        "營業收入",
        "營收",
        "營業額",
        "銷售額",
        "銷售收入",
        "總收入",
        "收入",
        "revenue",
        "revenues",
        "sales",
        "turnover",
        "top line",
        "topline",
    ),
    Metric.GROSS_MARGIN: ("毛利率", "gross margin", "gross margins"),
    Metric.STORE_MARGIN: (
        "店端利潤率",
        "店端獲利率",
        "門市利潤率",
        "單店利潤率",
        "store-level profit margin",
        "store-level margin",
    ),
    Metric.GROSS_PROFIT: ("毛利", "gross profit"),
    Metric.NET_INCOME: (
        "稅後淨利",
        "稅後純益",
        "淨利",
        "純益",
        "淨虧損",
        "淨損",
        "虧損",
        "獲利",
        "盈利",
        "盈餘",
        "net income",
        "net profit",
        "net loss",
        "net losses",
        "profit",
        "profits",
        "loss",
        "losses",
    ),
    Metric.EBITDA: ("EBITDA",),
    Metric.DEBT: (
        "負債總額",
        "總負債",
        "負債",
        "借款",
        "貸款",
        "債務",
        "欠款",
        "total liabilities",
        "liabilities",
        "debt",
        "debts",
        "borrowings",
        "loans",
    ),
    Metric.CASH_FLOW: (
        "營運現金流",
        "自由現金流",
        "現金流量",
        "現金流",
        "operating cash flow",
        "free cash flow",
        "cash flow",
    ),
    Metric.CASH: (
        "現金餘額",
        "現金水位",
        "在手現金",
        "現金",
        "cash balance",
        "cash on hand",
        "cash",
    ),
    Metric.STORES: (
        "門市數",
        "門店數",
        "店數",
        "店家數",
        "據點數",
        "分店數",
        "門市",
        "門店",
        "分店",
        "據點",
        "店舖",
        "store count",
        "stores",
        "outlets",
        "locations",
        "branches",
        "shops",
    ),
    Metric.MEMBERS: ("會員人數", "會員數", "會員", "members", "membership", "subscribers"),
    Metric.CUSTOMERS: (
        "來客數",
        "來客量",
        "客流",
        "客數",
        "顧客數",
        "顧客",
        "消費者",
        "客人",
        "customers",
        "visitors",
        "foot traffic",
        "footfall",
        "active users",
        "users",
    ),
    Metric.ORDERS: ("訂單數", "訂單量", "訂單", "交易筆數", "orders", "transactions"),
    Metric.AOV: (
        "客單價",
        "平均客單",
        "average order value",
        "AOV",
        "average ticket",
        "ticket size",
        "basket size",
    ),
    Metric.REPEAT_RATE: ("回購率", "回客率", "回頭率", "repeat rate", "repurchase rate"),
    Metric.VALUATION: (
        "投前估值",
        "投後估值",
        "估值",
        "pre-money valuation",
        "post-money valuation",
        "valuation",
    ),
    Metric.FUNDING: ("募資金額", "募資", "融資", "增資", "fundraising", "funding round", "raise"),
    Metric.HEADCOUNT: ("員工人數", "員工數", "員工", "人力", "employees", "headcount", "staff"),
}


class Cue(StrEnum):
    UP = "up"
    DOWN = "down"
    SHARE = "share"
    TOTAL = "total"
    PART = "part"
    CORRECTION = "correction"
    TARGET = "target"
    BENCHMARK = "benchmark"
    MONTHLY = "monthly"
    DAILY = "daily"
    PER_UNIT = "per_unit"
    NEW_UNIT = "new_unit"
    ADDED = "added"
    NET_ADDED = "net_added"
    ANNUALIZE = "annualize"
    CLOSING = "closing"
    ACTIVE = "active"


CUE_TERMS: Final[dict[Cue, tuple[str, ...]]] = {
    Cue.UP: (
        "年成長率",
        "年增率",
        "年成長",
        "年增長",
        "年增",
        "月增",
        "季增",
        "成長率",
        "成長",
        "增長",
        "增加",
        "提升",
        "上升",
        "增幅",
        "翻倍",
        "倍增",
        "YoY",
        "MoM",
        "QoQ",
        "year over year",
        "year-over-year",
        "year-on-year",
        "growth",
        "grew",
        "grow",
        "grows",
        "increase",
        "increased",
        "rise",
        "rose",
        "jumped",
    ),
    Cue.DOWN: (
        "年減",
        "衰退",
        "下滑",
        "下降",
        "減少",
        "縮減",
        "縮水",
        "下跌",
        "decline",
        "declined",
        "declines",
        "dropped",
        "drop",
        "fell",
        "decrease",
        "decreased",
        "shrank",
        "contraction",
    ),
    Cue.SHARE: ("占比", "佔比", "比重", "佔", "占", "share of", "share", "mix", "of total"),
    Cue.TOTAL: (
        "全部合計",
        "合計",
        "總計",
        "總額",
        "總共",
        "共計",
        "合共",
        "加總",
        "總",
        "in total",
        "total",
        "overall",
        "combined",
        "altogether",
    ),
    # A figure that is one part of a larger one: 其中線上 300 萬元, "online contributed NT$3M".
    Cue.PART: (
        "其中",
        "貢獻",
        "of which",
        "contributed",
        "contributes",
        "contributing",
        "accounted for",
        "accounts for",
    ),
    Cue.CORRECTION: (
        "實際上",
        "實際",
        "實為",
        "其實",
        "真實",
        "實收",
        "經會計師",
        "會計師",
        "核算",
        "查核",
        "審計",
        "帳上",
        "帳面",
        "財報",
        "更正",
        "actual",
        "actually",
        "audited",
        "restated",
        "in fact",
        "corrected",
        "true figure",
        "per the accounts",
    ),
    Cue.TARGET: (
        "目標",
        "預計",
        "預估",
        "預期",
        "預測",
        "計畫",
        "計劃",
        "規劃",
        "將達",
        "可望",
        "力拚",
        "挑戰",
        "上看",
        "衝刺",
        "展望",
        "期望",
        "估計",
        "推估",
        "推算",
        "target",
        "targets",
        "goal",
        "plan",
        "planned",
        "plans",
        "projected",
        "projection",
        "forecast",
        "expected",
        "expect",
        "estimate",
        "estimated",
        "budget",
        "outlook",
        "guidance",
    ),
    Cue.BENCHMARK: (
        "對標",
        "標竿",
        "參考",
        "比照",
        "基準",
        "參照",
        "類比",
        "同業",
        "競品",
        "業界平均",
        "產業平均",
        "業界水準",
        "產業水準",
        "industry average",
        "market average",
        "benchmark",
        "benchmarked",
        "comparable",
        "comparables",
        "peer",
        "peers",
        "reference",
        "based on",
        "modelled on",
        "modeled on",
    ),
    Cue.MONTHLY: (
        "月營收",
        "月營業額",
        "月均",
        "平均月",
        "每月",
        "單月",
        "/月",
        "per month",
        "monthly",
        "a month",
        "/mo",
        "/month",
    ),
    Cue.DAILY: (
        "日營收",
        "日均",
        "每日",
        "單日",
        "/日",
        "/天",
        "per day",
        "daily",
        "a day",
        "/day",
    ),
    Cue.PER_UNIT: (
        "平均每店",
        "單店",
        "每店",
        "每家店",
        "每間店",
        "店均",
        "per store",
        "per location",
        "per outlet",
        "per shop",
        "per unit",
        "unit-level",
    ),
    Cue.NEW_UNIT: (
        "新開門市",
        "新開店",
        "新門市",
        "新據點",
        "新分店",
        "新店型",
        "新店",
        "新開",
        "新設",
        "展店",
        "new store",
        "new stores",
        "new location",
        "new locations",
        "new outlet",
        "new outlets",
        "new branch",
        "new branches",
        "next store",
        "new unit",
        "new units",
        "store opening",
        "store openings",
    ),
    # A figure for what a period brought in, not the level it reached: 新增會員 2 萬人, "new
    # members", "added".
    Cue.ADDED: (
        "新增",
        "新加入",
        "新註冊",
        "新會員",
        "新用戶",
        "新客戶",
        "新顧客",
        "新客",
        "拉新",
        "new members",
        "new member",
        "new users",
        "new user",
        "new customers",
        "new customer",
        "new subscribers",
        "new subscriber",
        "new sign-ups",
        "new signups",
        "sign-ups",
        "signups",
        "added",
    ),
    # What a period added net of what it lost, another flow: 會員淨增 2 萬人, "net adds".
    Cue.NET_ADDED: (
        "淨新增",
        "淨增加",
        "淨增",
        "net additions",
        "net addition",
        "net adds",
        "net add",
        "net new",
    ),
    Cue.ANNUALIZE: (
        "年化",
        "換算全年",
        "推估全年",
        "全年推估",
        "推算全年",
        "估算全年",
        "全年預估",
        "年度化",
        "乘以12",
        "乘以 12",
        "乘以365",
        "乘以 365",
        "×12",
        "×365",
        "x12",
        "x365",
        "annualized",
        "annualised",
        "annualizing",
        "run-rate",
        "run rate",
        "extrapolated",
        "full-year equivalent",
    ),
    Cue.CLOSING: (
        "預計關閉",
        "即將關閉",
        "將關閉",
        "計畫關閉",
        "計劃關閉",
        "擬關閉",
        "準備關閉",
        "規劃關閉",
        "關閉中",
        "已關閉",
        "關閉",
        "關店",
        "閉店",
        "停業",
        "歇業",
        "結束營業",
        "撤店",
        "撤櫃",
        "退租",
        "熄燈",
        "收店",
        "planned closure",
        "scheduled to close",
        "to be closed",
        "will close",
        "closing",
        "closure",
        "closed",
        "shutting down",
        "shut down",
        "winding down",
    ),
    Cue.ACTIVE: (
        "營運中",
        "營業中",
        "正常營運",
        "持續營運",
        "現有",
        "既有",
        "in operation",
        "currently open",
        "operating",
        "active",
        "trading",
    ),
}


class Assertion(StrEnum):
    """A yes/no statement about a risk: the slide may deny what the notes disclose."""

    DEBT_FREE = "debt_free"
    HAS_DEBT = "has_debt"
    PROFITABLE = "profitable"
    NO_LOSS = "no_loss"
    LOSS_MAKING = "loss_making"
    NO_CLOSURE = "no_closure"


#: Each denial and the disclosures that contradict it.
DENIALS: Final[dict[Assertion, frozenset[Assertion]]] = {
    Assertion.DEBT_FREE: frozenset({Assertion.HAS_DEBT}),
    Assertion.PROFITABLE: frozenset({Assertion.LOSS_MAKING}),
    Assertion.NO_LOSS: frozenset({Assertion.LOSS_MAKING}),
}

ASSERTION_TERMS: Final[dict[Assertion, tuple[str, ...]]] = {
    Assertion.DEBT_FREE: (
        "零負債",
        "無負債",
        "沒有負債",
        "負債為零",
        "負債為0",
        "負債為 0",
        "無借款",
        "零借款",
        "沒有借款",
        "無貸款",
        "零貸款",
        "沒有貸款",
        "無債務",
        "零債務",
        "debt-free",
        "debt free",
        "no debt",
        "zero debt",
        "no borrowings",
        "no loans",
        "no outstanding debt",
    ),
    Assertion.HAS_DEBT: (
        "仍有負債",
        "尚有負債",
        "有負債",
        "尚有借款",
        "仍有借款",
        "尚未償還",
        "outstanding loans",
        "outstanding loan",
        "outstanding debt",
        "carries debt",
    ),
    Assertion.PROFITABLE: (
        "已獲利",
        "獲利中",
        "轉虧為盈",
        "持續獲利",
        "穩定獲利",
        "全面獲利",
        "開始獲利",
        "已轉盈",
        "轉盈",
        "profitable",
        "in profit",
        "turned a profit",
        "turned profitable",
    ),
    Assertion.NO_LOSS: (
        "零虧損",
        "無虧損",
        "從未虧損",
        "沒有虧損",
        "未曾虧損",
        "不曾虧損",
        "no losses",
        "never lost money",
        "never made a loss",
    ),
    Assertion.LOSS_MAKING: (
        "仍在虧損",
        "仍虧損",
        "持續虧損",
        "尚未獲利",
        "尚未損益兩平",
        "還在虧",
        "虧錢",
        "未獲利",
        "營運虧損",
        "loss-making",
        "not yet profitable",
        "not profitable",
        "unprofitable",
        "operating at a loss",
        "still losing money",
    ),
    Assertion.NO_CLOSURE: (
        "零關店",
        "無關店",
        "沒有關店",
        "未曾關店",
        "從未關店",
        "不關店",
        "零閉店",
        "無閉店",
        "全數營運中",
        "全數營運",
        "全部營運中",
        "皆正常營運",
        "均正常營運",
        "no store closures",
        "no closures",
        "zero closures",
        "all stores open",
        "all stores operating",
    ),
}

#: Segment words that, attached to a metric name, narrow it to part of the business.
SEGMENT_TERMS: Final = (
    "企業團購",
    "門市",
    "店面",
    "電商",
    "線上",
    "網路",
    "官網",
    "外送",
    "外帶",
    "團購",
    "加盟",
    "直營",
    "批發",
    "通路",
    "海外",
    "國內",
    "禮盒",
    "B2B",
    "B2C",
    "online",
    "offline",
    "retail",
    "wholesale",
    "delivery",
    "franchise",
    "franchised",
    "e-commerce",
    "ecommerce",
    "catering",
    "corporate",
)

#: Column headers under which the first column names stores or locations.
ENTITY_HEADERS: Final = (
    "門市",
    "門店",
    "店名",
    "店別",
    "分店",
    "據點",
    "店舖",
    "店家",
    "store",
    "stores",
    "location",
    "locations",
    "outlet",
    "branch",
    "shop",
)
#: Column headers whose cells hold a store's status.
STATUS_HEADERS: Final = ("狀態", "營運狀態", "現況", "備註", "status", "state", "note", "notes")
#: Suffixes of store names in Chinese lists ("營運中門市：松丘本店、河灣店").
STORE_SUFFIXES: Final = ("旗艦店", "本店", "分店", "門市", "店")

REMOVAL_TERMS: Final = (
    "刪除",
    "刪掉",
    "刪了",
    "移除",
    "拿掉",
    "拿走",
    "隱藏",
    "藏起來",
    "不要放",
    "別放",
    "先不放",
    "不要秀",
    "別秀",
    "不要給",
    "別給",
    "不要讓",
    "改成",
    "改為",
    "改掉",
    "換成",
    "修改",
    "調整成",
    "舊數字",
    "舊的數字",
    "原本是",
    "原來是",
    "之前是",
    "remove",
    "removed",
    "delete",
    "deleted",
    "take out",
    "took out",
    "hide",
    "hidden",
    "don't show",
    "do not show",
    "dont show",
    "drop this",
    "changed",
    "change to",
    "replace",
    "replaced",
    "old number",
    "was originally",
)

_NEGATION: Final = re.compile(
    r"(?:零|無|沒有|沒|未曾|未|不曾|不|非|no|not|never|zero)\s*$", re.IGNORECASE
)


@dataclass(frozen=True)
class TermHit:
    label: str
    term: str
    start: int
    end: int


def _key(term: str) -> str:
    return re.sub(r"[\s\-]+", " ", normalize_width(term).casefold()).strip()


def _pattern(term: str) -> str:
    parts = [re.escape(p) for p in re.split(r"[\s\-]+", normalize_width(term)) if p]
    body = r"[\s\-]+".join(parts)
    if term.isascii() and term[:1].isalnum():
        return rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])"
    return body


class Vocabulary:
    """One compiled, longest-first alternation over labelled terms."""

    def __init__(self, terms: Mapping[str, Iterable[str]]) -> None:
        labels: dict[str, str] = {}
        patterns: dict[str, str] = {}
        for label, items in terms.items():
            for item in items:
                key = _key(item)
                if key and key not in labels:
                    labels[key] = label
                    patterns[key] = _pattern(item)
        ordered = sorted(labels, key=len, reverse=True)
        self._labels = labels
        self._regex = re.compile("|".join(patterns[k] for k in ordered), re.IGNORECASE)

    def find(self, text: str, start: int = 0, end: int | None = None) -> list[TermHit]:
        normalized = normalize_width(text)
        stop = len(normalized) if end is None else end
        return [
            TermHit(self._labels[_key(m.group(0))], text[m.start() : m.end()], m.start(), m.end())
            for m in self._regex.finditer(normalized, start, stop)
            if _key(m.group(0)) in self._labels
        ]


METRICS: Final = Vocabulary({metric.value: terms for metric, terms in METRIC_TERMS.items()})
CUES: Final = Vocabulary({cue.value: terms for cue, terms in CUE_TERMS.items()})
ASSERTIONS: Final = Vocabulary(
    {assertion.value: terms for assertion, terms in ASSERTION_TERMS.items()}
)
SEGMENTS: Final = Vocabulary({"segment": SEGMENT_TERMS})
REMOVALS: Final = Vocabulary({"removal": REMOVAL_TERMS})
ENTITY_COLUMNS: Final = Vocabulary({"entity": ENTITY_HEADERS})
STATUS_COLUMNS: Final = Vocabulary({"status": STATUS_HEADERS})


def negated(text: str, start: int) -> bool:
    """True when the term starting at `start` is directly preceded by a negation."""
    return _NEGATION.search(normalize_width(text[max(0, start - 6) : start])) is not None


def has_cue(text: str, cue: Cue) -> bool:
    return any(hit.label == cue.value for hit in CUES.find(text))
