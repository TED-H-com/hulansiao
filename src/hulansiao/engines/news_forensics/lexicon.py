"""Word lists and patterns the news detectors share (Traditional Chinese and English).

Every list is matched literally or with a small regular expression; nothing here is learned.
Detectors that rely on these cues report Basis.PROBABILISTIC unless a number is compared.
"""

from __future__ import annotations

import re
from typing import Final

# --------------------------------------------------------------------------- hedges

#: Uncertainty markers. Negative lookarounds keep common compounds out (恐怖, 不可能, 模擬).
HEDGE_ZH: Final = re.compile(
    r"(?<!不)可能(?!性)|可望|有望|或將|或許|也許|恐將|恐怕|恐(?![怖懼慌龍嚇高])|"
    r"疑似|疑遭|疑因|疑為|疑是|涉嫌|傳出|據傳|傳聞|傳言|網傳|盛傳|謠傳|外傳|"
    r"據悉|據了解|據稱|據報導?|消息人士|知情人士|未經?證實|(?<!模)擬(?![定人真])|研議|"
    r"考慮|不排除|初步|預估|預計|估計|預期|料將|可能會"
)
HEDGE_EN: Final = re.compile(
    r"(?<![A-Za-z])(?:may|might|could|reportedly|allegedly|alleged|according to|"
    r"sources? (?:say|says|said)|(?:is|are|was|were) said to|expected to|plans? to|"
    r"planning to|considering|considers|preliminary|estimated|estimates?|unconfirmed|"
    r"rumou?red|possibly|likely|probably|suspected|appears? to|seems? to)(?![A-Za-z])",
    re.IGNORECASE,
)
QUESTION_MARK: Final = re.compile(r"[?？]")
#: Targets and forecasts: a figure stated as a goal is not compared with reported figures.
FORECAST: Final = re.compile(
    r"目標|上看|挑戰|可達|展望|財測|預估|預計|預期|估計|可望|有望|"
    r"(?<![A-Za-z])(?:target(?:s|ed)?|forecasts?|guidance|projected|projections?|outlook|"
    r"goals?|expects?|expected)(?![A-Za-z])",
    re.IGNORECASE,
)
#: Words with which an article itself frames a claim as false or disputed (it reports a
#: rumour instead of spreading it).
DEBUNK: Final = re.compile(
    r"假訊息|假消息|假新聞|謠言|不實|澄清|闢謠|查證|並非事實|錯誤訊息|誤傳|詐騙|"
    r"(?<![A-Za-z])(?:false|fake|hoax|debunk(?:ed|s)?|misinformation|disinformation|"
    r"rumou?rs?|not true|fact[- ]check(?:ed|s)?)(?![A-Za-z])",
    re.IGNORECASE,
)

# --------------------------------------------------------------------------- absolutes

#: Absolute quantifiers: canonical form -> pattern. A headline absolute is supported when a
#: body sentence uses any pattern of the same group.
ABSOLUTES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("首次", re.compile(r"首次|首度|第一次|首見|首創|頭一次|破天荒|首例")),
    ("史上", re.compile(r"史上|有史以來|歷史新[高低]|創紀錄|破紀錄|史無前例|前所未有")),
    ("唯一", re.compile(r"唯一|獨一無二")),
    ("全部", re.compile(r"全部|全數|所有|全體|一律|無一例外")),
    ("全面", re.compile(r"全面")),
    ("完全", re.compile(r"完全|百分之百|百分百|100\s*[%％]")),
    ("絕對", re.compile(r"絕對")),
    ("保證", re.compile(r"保證|穩賺|必定|一定會")),
    ("從未", re.compile(r"從未|從來沒有|從不|未曾")),
    ("永遠", re.compile(r"永遠|永久")),
    ("零", re.compile(r"零(?=[死傷事風失誤感確染污排])")),
    (
        "all",
        re.compile(
            r"(?<![A-Za-z])(?:all|every|everyone|everybody|entire)(?![A-Za-z])", re.IGNORECASE
        ),
    ),
    (
        "first",
        re.compile(
            r"(?<![A-Za-z])(?:first[- ]ever|for the first time|first(?! (?:quarter|half|"
            r"week|day|month|year|round|nine|six|three|two|place|lady|name|of)))(?![A-Za-z])",
            re.IGNORECASE,
        ),
    ),
    ("never", re.compile(r"(?<![A-Za-z])(?:never|not once)(?![A-Za-z])", re.IGNORECASE)),
    ("always", re.compile(r"(?<![A-Za-z])always(?![A-Za-z])", re.IGNORECASE)),
    (
        "record",
        re.compile(
            r"(?<![A-Za-z])(?:record(?:-breaking|-high|-low)?|all-time (?:high|low)|"
            r"unprecedented)(?![A-Za-z])",
            re.IGNORECASE,
        ),
    ),
    ("biggest", re.compile(r"(?<![A-Za-z])(?:biggest|largest)(?![A-Za-z])", re.IGNORECASE)),
    ("guaranteed", re.compile(r"(?<![A-Za-z])guarantee[sd]?(?![A-Za-z])", re.IGNORECASE)),
    (
        "completely",
        re.compile(
            r"(?<![A-Za-z])(?:completely|totally|entirely|100 ?percent)(?![A-Za-z])", re.IGNORECASE
        ),
    ),
    ("zero", re.compile(r"(?<![A-Za-z])(?:zero|nobody|no one)(?![A-Za-z])", re.IGNORECASE)),
)
#: 最 + adjective superlatives; each one is its own group (最高 is not supported by 最大).
SUPERLATIVE_ZH: Final = re.compile(r"最[高大多強快低少好佳貴長久便]")

# --------------------------------------------------------------------------- attribution

SPEECH_ZH: Final = (
    r"(?:表示|指出|強調|坦言|坦承|透露|直言|直指|回應|提到|認為|說道|說明|表明|宣稱|聲稱|"
    r"證實|承認|補充|解釋|提醒|呼籲|重申|分析|批評|質疑|說|稱)"
)
SPEECH_EN: Final = r"(?:said|says|told|added|noted|stated|claimed|explained|wrote)"
TITLES_ZH: Final = (
    "副董事長",
    "董事長",
    "副總經理",
    "總經理",
    "執行董事",
    "執行長",
    "財務長",
    "營運長",
    "技術長",
    "發言人",
    "副市長",
    "市長",
    "縣長",
    "部長",
    "次長",
    "局長",
    "處長",
    "院長",
    "校長",
    "副教授",
    "教授",
    "醫師",
    "醫生",
    "主任",
    "主委",
    "委員",
    "議員",
    "立委",
    "理事長",
    "秘書長",
    "副總統",
    "總統",
    "經理",
    "分析師",
    "研究員",
    "律師",
    "創辦人",
    "負責人",
    "署長",
    "司長",
    "總監",
    "協理",
    "副總",
    "主席",
    "會長",
    "社長",
    "記者",
    "董事",
)
TITLES_EN: Final = re.compile(
    r"^(?:Mr|Mrs|Ms|Dr|Prof|CEO|CFO|COO|CTO|Chairman|Chairwoman|Chair|Vice President|President|"
    r"Minister|Mayor|Governor|Senator|Spokesperson|Spokesman|Spokeswoman|Director|Analyst|"
    r"Professor|Commissioner|Secretary|Councill?or|Council (?:member|woman|man)|"
    r"Chief (?:executive|financial|operating|technology)(?: officer)?|Chief economist|"
    r"Executive director|Managing director|General manager)\.?\s+",
    re.IGNORECASE,
)

# --------------------------------------------------------------------------- metrics

#: Metric vocabulary: canonical key -> surface forms. Longer forms are tried first.
METRICS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("營收", ("營業收入", "營收", "營業額", "總收入")),
    ("淨利", ("稅後淨利", "淨利", "純益")),
    ("獲利", ("獲利", "盈餘", "利潤")),
    ("毛利率", ("毛利率",)),
    ("營益率", ("營業利益率", "營益率")),
    ("營業利益", ("營業利益",)),
    ("每股盈餘", ("每股盈餘", "EPS")),
    ("訂單", ("訂單量", "訂單金額", "訂單")),
    ("出貨", ("出貨量", "出貨")),
    ("銷量", ("銷售量", "銷量")),
    ("銷售額", ("銷售金額", "銷售額")),
    ("產能", ("產能",)),
    ("產量", ("產量",)),
    ("用戶", ("使用者", "用戶", "會員", "訂戶")),
    ("下載", ("下載次數", "下載量", "下載")),
    ("員工", ("員工", "職員")),
    ("人次", ("人次",)),
    ("旅客", ("觀光客", "遊客", "旅客")),
    ("病例", ("確診", "病例")),
    ("死亡", ("死亡", "罹難", "喪生")),
    ("受傷", ("受傷", "輕重傷")),
    ("失業率", ("失業率",)),
    ("成長率", ("經濟成長率", "成長率", "增長率", "年增率")),
    ("市占率", ("市場佔有率", "市場占有率", "市佔率", "市占率")),
    ("估值", ("估值", "市值")),
    ("募資", ("募資", "融資", "籌資")),
    ("投資", ("資本支出", "投資額", "投資")),
    ("預算", ("預算", "經費")),
    ("補助", ("補助", "補貼", "津貼")),
    ("價格", ("售價", "價格", "定價", "票價")),
    ("房價", ("房價",)),
    ("租金", ("租金",)),
    ("年薪", ("年薪",)),
    ("月薪", ("月薪", "起薪")),
    ("時薪", ("時薪",)),
    ("罰款", ("罰款", "罰鍰", "罰金")),
    ("損失", ("損失",)),
    ("賠償", ("賠償",)),
    ("得票", ("得票率", "得票數", "得票")),
    ("支持率", ("支持度", "支持率", "滿意度")),
    ("投票率", ("投票率",)),
    ("revenue", ("revenues", "revenue", "sales", "turnover")),
    ("profit", ("net income", "net profit", "profits", "profit", "earnings")),
    ("margin", ("gross margin", "operating margin", "margin")),
    ("orders", ("orders", "order book", "bookings")),
    ("shipments", ("shipments", "units sold", "deliveries")),
    ("users", ("users", "subscribers", "members", "customers")),
    ("downloads", ("downloads",)),
    ("employees", ("employees", "staff", "workers", "jobs", "headcount")),
    ("deaths", ("deaths", "fatalities", "dead", "killed")),
    ("cases", ("cases", "infections")),
    ("injuries", ("injuries", "injured")),
    ("visitors", ("visitors", "tourists", "passengers", "riders", "ridership")),
    ("price", ("prices", "price", "fares", "fare")),
    ("rent", ("rents", "rent")),
    ("salary", ("salaries", "salary", "wages", "wage", "pay")),
    ("fine", ("fines", "fine", "penalty", "penalties")),
    ("losses", ("losses", "loss", "damages")),
    ("votes", ("votes", "vote share", "turnout")),
    ("valuation", ("valuation", "market value", "market cap")),
    ("funding", ("funding", "financing", "investment", "raised")),
    ("budget", ("budget", "spending", "subsidies", "subsidy", "grant", "grants")),
    ("market share", ("market share",)),
    ("growth", ("growth rate", "growth")),
    ("unemployment", ("unemployment rate", "unemployment")),
    ("capacity", ("capacity", "output", "production")),
)


def _metric_pattern() -> re.Pattern[str]:
    forms = sorted({f for _, group in METRICS for f in group}, key=len, reverse=True)
    escaped = "|".join(re.escape(f) for f in forms)
    return re.compile(rf"(?<![A-Za-z])(?:{escaped})(?![A-Za-z])", re.IGNORECASE)


METRIC_RE: Final = _metric_pattern()
METRIC_KEY: Final[dict[str, str]] = {
    form.casefold(): key for key, group in METRICS for form in group
}

#: Qualifiers that change what a figure measures (per household, cumulative, year on year).
QUALIFIER: Final = re.compile(
    r"海外|國內|境外|境內|合併|個體|母公司|子公司|內銷|外銷|"
    r"每(?:戶|人|月|年|股|日|天|台|件|名|位|家|間|坪|公斤|單位)|平均|人均|累計|單日|單月|單季|"
    r"年增|月增|季增|年減|月減|季減|最高|最低|上限|下限|總額|總計|總數|總共|合計|共計|"
    r"(?<![A-Za-z])(?:per [a-z]+|each|average|avg|cumulative|total|daily|monthly|annual|"
    r"annually|year[- ]on[- ]year|yoy|quarter[- ]on[- ]quarter|up to|at least|at most|maximum|"
    r"domestic|overseas|international|consolidated|minimum)(?![A-Za-z])",
    re.IGNORECASE,
)

#: Verbs of change: a multiple after one of these can mean "times the old value" or
#: "more than the old value by that many times" (增加2倍 is read both ways in practice).
GROWTH: Final = re.compile(
    r"(?:增加|成長|增長|提升|提高|暴增|大增|激增|飆升|飆漲|狂飆|上漲|上升|擴大|增|漲|升|"
    r"(?<![A-Za-z])(?:rise|rises|rose|risen|increase[sd]?|grew|grow|grows|jump(?:ed|s)?|"
    r"surge[sd]?|soar(?:ed|s)?|climb(?:ed|s)?|up)(?![A-Za-z]))\s*(?:了|至|到|by|to)?\s*$",
    re.IGNORECASE,
)

# --------------------------------------------------------------------------- periods and events

YEAR_WORDS: Final[dict[str, int]] = {
    "今年": 0,
    "本年": 0,
    "本年度": 0,
    "去年": -1,
    "上年度": -1,
    "前年": -2,
    "明年": 1,
    "後年": 2,
    "this year": 0,
    "last year": -1,
    "next year": 1,
}
YEAR_RE: Final = re.compile(
    r"(?<![0-9])((?:19|20)[0-9]{2})\s*(?:年|年度)|(?<![A-Za-z0-9])(?:FY\s?|in |of )"
    r"((?:19|20)[0-9]{2})(?![0-9])|今年|本年度?|去年|上年度|前年|明年|後年|"
    r"(?<![A-Za-z])(?:this|last|next) year(?![A-Za-z])",
    re.IGNORECASE,
)
#: A year that names the comparison base (較去年同期, than last year), not the period.
BASELINE_BEFORE: Final = re.compile(
    r"(?:較|比|相較於?|相比|與|和|跟|than|from|over|versus|vs\.?|compared (?:with|to)"
    r"|same (?:period|quarter|month|time)(?: of| in)?)\s*$",
    re.IGNORECASE,
)
#: Applied with pattern.match(text, pos), which anchors at pos (so no "^" here).
BASELINE_AFTER: Final = re.compile(r"\s*(?:的)?同期|\s*(?:levels?|'s level)", re.IGNORECASE)
_CN_SMALL = "一二兩三四五六七八九十"
_EN_SMALL = "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
#: Reporting spans inside a year. Each alternative has named groups read by figures._span_key.
SPAN_RE: Final = re.compile(
    rf"前\s*(?P<first_n>1[0-2]|[1-9]|[{_CN_SMALL}]{{1,2}})\s*(?P<first_unit>季|個月|月)"
    r"|第\s*(?P<nth_q>[1-4一二三四])\s*季|(?P<first_q>首季)"
    r"|(?P<h1>上半年)|(?P<h2>下半年)|(?P<full>全年)"
    r"|(?<![A-Za-z])(?:Q(?P<q>[1-4])|H(?P<h>[12]))(?![A-Za-z0-9])"
    r"|(?<![0-9])(?P<m_from>1[0-2]|[1-9])\s*[-–~至到]\s*(?P<m_to>1[0-2]|[1-9])\s*月"
    r"|(?<![A-Za-z])(?:(?P<en_q>first|second|third|fourth) quarter"
    r"|(?P<en_h>first|second) half|(?P<en_full>full year)"
    rf"|first (?P<en_n>{_EN_SMALL}|1[0-2]|[1-9]) months)(?![A-Za-z])",
    re.IGNORECASE,
)

#: Scheduled or reported events whose dates an article might state twice: canonical key ->
#: surface forms.
EVENTS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("量產", ("量產", "投產", "mass production")),
    ("上市", ("上市", "掛牌", "IPO", "listing", "go public")),
    ("開幕", ("開幕", "開業", "開張", "open", "opening", "opens", "opened")),
    (
        "開工",
        (
            "開工",
            "動工",
            "破土",
            "groundbreaking",
            "break ground",
            "breaks ground",
            "broke ground",
            "construction starts",
            "construction begins",
        ),
    ),
    ("完工", ("完工", "落成", "completion", "completed")),
    ("啟用", ("啟用", "上線", "launch", "launches", "launched", "goes live")),
    ("實施", ("實施", "生效", "上路", "施行", "takes effect", "take effect", "in force")),
    ("開賣", ("開賣", "發售", "販售", "release", "released", "on sale")),
    ("交貨", ("交車", "交貨", "出貨", "deliveries", "delivery", "ships", "shipped")),
    ("舉行", ("舉行", "舉辦", "召開", "held", "hold", "holds")),
    ("成立", ("成立", "founded", "established")),
    ("進軍", ("進軍", "登陸", "expand into", "expands into", "expansion into")),
)


def _event_pattern() -> re.Pattern[str]:
    forms = sorted({f for _, group in EVENTS for f in group}, key=len, reverse=True)
    escaped = "|".join(re.escape(f) for f in forms)
    return re.compile(rf"(?<![A-Za-z])(?:{escaped})(?![A-Za-z])", re.IGNORECASE)


EVENT_RE: Final = _event_pattern()
EVENT_KEY: Final[dict[str, str]] = {form.casefold(): key for key, group in EVENTS for form in group}

#: Conjunctions that join two clauses in English headlines and sentences.
CONJUNCTION_EN: Final = re.compile(
    r"\s(?:as|while|after|amid|despite|but|though|although|because)\s", re.IGNORECASE
)
#: Clause boundaries, used when a figure, metric and period must sit in the same clause;
#: a comma or colon between digits (1,200 / 14:30) is not one.
CLAUSE_SPLIT: Final = re.compile(r"[，；;：。！？!?]|(?<![0-9])[,:]|[,:](?![0-9])|\s[-–—]\s")

#: Connectives stripped from the front of a clause before reading its explicit subject.
LEADING_CONNECTIVE: Final = re.compile(
    r"^(?:而且|而|但是|但|且|另外|另|其中|至於|此外|不過|根據|據|同時|並且|並|也|則|"
    r"(?:and|but|while|meanwhile|however|also|the)\b)\s*[，,、]?\s*",
    re.IGNORECASE,
)
#: Generic references to the article's main subject (the company, the city ...).
GENERIC_SUBJECT: Final = re.compile(
    r"^(?:公司|該公司|本公司|集團|該集團|其|他們|她|他|該|這家公司|"
    r"(?:the\s+)?(?:company|firm|group)|it|they|its)$",
    re.IGNORECASE,
)
#: Cues before a figure that it measures a part of the subject or another company
#: (其中, 旗下, 同業, 競爭對手, of which, rival), so it is not the subject's own total.
PART_OR_PEER: Final = re.compile(
    r"其中|旗下|子公司|相較之下|相比之下|對比之下|反觀|同業|對手|競爭者|友商|"
    r"(?<![A-Za-z])(?:of which|rivals?|competitors?|peers?|subsidiar(?:y|ies)|"
    r"by comparison|in comparison|by contrast|in contrast)(?![A-Za-z])",
    re.IGNORECASE,
)
