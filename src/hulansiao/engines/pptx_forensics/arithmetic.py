"""Recompute explicit arithmetic in short Chinese report sentences.

Require a relation between the operands, an explicit result and compatible units.
Never join quantities across sentences, lines or slides. Normalisation applies only
to the comparison copy so that evidence remains an exact slice of the document.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal

from hulansiao.core.models import EngineId, Finding
from hulansiao.core.numbers import normalize_width
from hulansiao.engines.equations import DECK_EQUATION_LIMIT, Equation
from hulansiao.engines.pptx_forensics.change import change_discrepancy, half_unit
from hulansiao.engines.pptx_forensics.totals import combined_amount
from hulansiao.engines.proportions import TOLERANCE_POINTS, ProportionSource

_SENTENCE = re.compile(r"[^。;\r\n!?]+")
_UNCERTAIN = re.compile(
    r"排名|排行|名次|未曾|沒有|固定匯率|同比|環比|加權|校正|調整|標準化|信賴區間|估[計算]|預[計估測]|假[設如]|若|可能|目標|"
    r"扣除|排除|剔除|不[含計是足到]|並非|是否|未達|權重|每年|年化|實質|複合|"
    r"超過|多於|少於|至少|至多|最多|以上|以下|逾|[近約](?=\s*[0-9])|第(?=\s*[0-9])|"
    r"[()<>~±≤≥/+#–—-]|[0-9]\s+[0-9]"
)
_NUMBER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3}|0|[1-9][0-9]{0,11})(?:\.[0-9]{1,6})?"
_AMOUNT = re.compile(
    rf"(?P<num>{_NUMBER})(?P<unit>(?:千萬|百萬|十萬|十億|[千萬億兆])?(?:美元|港元|元)"
    r"|人次|小時|分鐘|公噸|公斤|公里|[人名位戶店家間台筆個件次例份張杯本冊票輛套組項箱包支])"
)
_HAN = "零一二三四五六七八九十"
_ONE = f"[{_HAN}兩]"
_RATE = re.compile(rf"(?P<num>{_NUMBER})%|(?P<tenth>{_ONE})成|(?P<base>{_ONE})分之(?P<part>{_ONE})")


@dataclass(frozen=True)
class _Amount:
    value: Decimal
    unit: str


def _small(char: str) -> int:
    return 2 if char == "兩" else _HAN.index(char)


def _amount(match: re.Match[str]) -> _Amount:
    return _Amount(Decimal(match["num"].replace(",", "")), match["unit"])


def _percent(match: re.Match[str]) -> Decimal | None:
    if match["num"]:
        return Decimal(match["num"].replace(",", ""))
    if match["tenth"]:
        return Decimal(10 * _small(match["tenth"]))
    base = _small(match["base"])
    return Decimal(100 * _small(match["part"])) / base if base else None


# Permit a rate only when the same outcome is attached to the count (e.g.
# "48人及格，及格率..."). Don't match 合格 in 不合格 or a different population.
_OUTCOME = re.compile(
    r"(?<![不未無非])(不合格|不滿意|合格|及格|通過|核准|批准|錄取|出席|入住|回收|達成|成功|滿意)[率度]$"
)
_SHARE = re.compile(r"[占佔](?:比(?:例)?|(?:總|全體|全部|所有)(?P<noun>[^#,]{0,12}?)的?)?$")


def _linked_share(before: str, between: str, after: str) -> bool:
    if outcome := _OUTCOME.search(after):
        label = outcome[1]
        # In an application pool, approval can be described by a verb
        # while the percentage uses the noun for acceptance or admission.
        if (
            label in {"錄取", "核准", "批准"}
            and re.fullmatch(r"[^,]{0,8}(?:申請|報名)(?:書|表|案|資料)?,其中(?:有)?", between)
            and re.fullmatch(
                r"(?:獲准|獲批|獲得核准|獲錄取)(?:設攤|參加|入選|入學|入場|參展)?,",
                after[: outcome.start()],
            )
        ):
            return True
        subset = between.rsplit(",", maxsplit=1)[-1] + after.split(",", maxsplit=1)[0]
        return (
            "," in after
            and label in subset
            and not re.search(rf"[不未無非]{label}", subset)
            and ("," in between or "其中" in between)
        )
    if not (share := _SHARE.search(after)):
        return False
    # A named numerator must refer back to the stated subset, not a
    # different group mentioned only alongside the percentage.
    prefix = after[: share.start()].rstrip("約")
    if "," in prefix:
        detail, label = prefix.rsplit(",", 1)
        label = re.sub(r"^(當晚|當日|當天|本期)", "", label).split("的", 1)[0]
        if label and label not in between + detail:
            return False
    if noun := share["noun"]:
        source = before + between
        if noun not in source and not (
            noun in {"銷量", "銷售量"} and re.search("售出|賣出", source)
        ):
            return False
    # The subset must be identified as such, or repeat the same financial metric.
    if re.search(r"其中|[中裡內],(?:有)?$", between):
        return True
    if re.search(r"共有?$", before) and re.search(r",[^,]*有$", between):
        return True
    return any(
        metric in before and metric in between and metric in after[: share.start()]
        for metric in ("營收", "收入", "銷售額", "支出", "成本", "利潤")
    )


# A directly stated part can precede the total. Require either a denominator
# phrase or the same named outcome in the subset and the rate.
_DENOMINATOR = re.compile(r"#,?[占佔](?:整批|本批|全體|全部|整體|所有|總數)[^,#]{0,12}#的?$")
_RETURN = re.compile(
    r"(?:回收|收回|收到)了?#,(?:共)?(?:發出|發放|寄出|送出)了?#,(?:問卷)?(?:回收|回覆)(?:比例|率)[為達:]?$"
)
_EVENT = r"續約|續訂|通過|核准|錄取|出席|合格|成交|退貨|退回|完成|報名"
_BASED_ON = re.compile(
    rf"[中內]有?#(?P<event>{_EVENT}),以(?:全體|全部|總數|整體)#(?:計算|為基準|為分母),"
    r"(?P=event)(?:率|比例)[為達:]?$"
)
_EVENT_TOTAL = re.compile(
    rf"(?P<subject>[^,#]{{2,10}})(?P<event>{_EVENT})#,(?P=subject)(?:總數|總量|總計)[為:]?#,"
    r"(?P=event)(?:率|比例)[為達:]?$"
)


def _part_first(text: str) -> bool:
    periods = re.findall(r"去年|今年|本月|上月|本季|上季|前期|本期", text)
    if len(set(periods)) > 1 or re.search("未|不合格", text):
        return False
    return any(rule.search(text) for rule in (_DENOMINATOR, _RETURN, _BASED_ON, _EVENT_TOTAL))


def _share(
    part: Decimal, whole: Decimal, stated: Decimal, tolerance: int = TOLERANCE_POINTS
) -> Equation | None:
    if whole <= 0 or not 0 <= part <= whole or not 0 <= stated <= 100:
        return None
    computed = 100 * part / whole
    eq = Equation("proportion", f"{part} ÷ {whole} × 100", computed, stated, "%")
    return eq if eq.agrees or abs(computed - stated) > tolerance else None


_EN_UNCERTAIN = re.compile(
    r"\b(?:adjusted|reweighted|unweighted|weighted|weighting|weights?|eligible|valid|"
    r"estimated|about|approximately|nearly|around|roughly|almost|at least|at most|"
    r"more than|less than|fewer than|no|not|never|if|excluding|exclude|except|"
    r"projected|forecast|expected|planned|target|annualized|annualised|compound|"
    r"cagr|rank(?:ing)?|organic|real|nominal|inflation|constant currency)\b|n['’]t\b"
)
_EN_NUMBER = re.compile(_NUMBER)
_EN_COUNT = (
    r"units|items|samples|parcels|orders|packages|tickets|cases|surveys|responses|"
    r"proposals|applications|applicants|participants|subscribers|customers|clients|"
    r"households|respondents|employees|people|members|users|students|patients|stores|votes"
)
_EN_BATCH = re.compile(
    rf"# (?P<kind>{_EN_COUNT}) (?:from|in|out of) (?:a |the |our )?"
    r"(?P<group>batch|pool|shipment|set|cohort|sample|group) of #(?: (?P=kind))?, "
    r"(?:representing|making up|accounting for|or) #%(?: of (?:the |this )?(?P=group))?$"
)
_EN_SURVEY = re.compile(
    r"# (?:replies|responses) (?:to|from|for) # (?:surveys|questionnaires|invitations), "
    r"(?:for |with )?(?:a |the )?(?:response|reply) rate (?:of |was )?#%$"
)
_EN_PART = re.compile(
    rf"# (?:(?P<kind>{_EN_COUNT}) )?(?:out of|of) (?:the )?# (?P<group>{_EN_COUNT}), "
    r"(?:(?:or|representing|equivalent to|making up|accounting for) #%(?: of (?:the )?(?P=group))?"
    r"|(?:for |with )?(?:an? )?(?P<event>acceptance|approval|renewal|completion|pass|"
    r"response|rejection) rate of #%)$"
)
_EN_EVENT = {
    "acceptance": r"accepted|acceptances?",
    "approval": r"approved|approvals?",
    "renewal": r"renewed|renewals?",
    "completion": r"completed|completions?",
    "pass": r"passed|passes",
    "response": r"replied|responded|responses?",
    "rejection": r"rejected|rejections?",
}
_EN_AMONG = re.compile(
    rf"# (?P<part>[a-z]{{2,24}}) among # (?P<whole>{_EN_COUNT}), "
    r"(?P=part) (?:represent|make up|account for) #% of (?:the )?(?P<denominator>[a-z]+)$"
)


# A leading cohort reverses the two operands. Tie the verb to the printed
# rate and decline clauses that change the outcome or restrict the population.
_EN_COHORT = re.compile(
    rf"(?:of|among) (?:the )?# (?:{_EN_COUNT}|volunteers|trainees|candidates|delegates)"
    r"(?: (?:enrolled|registered|participating|taking part|invited|selected)"
    r"(?: (?:in|for|at|to) (?:the |a |an )?(?:[a-z]+ ){0,4}(?:course|workshop|trial|"
    r"training|program(?:me)?|class|survey|study|event|session|project))?)?, "
    r"# (?:were )?(?P<action>[a-z]+)(?: it| the (?:course|workshop|training|"
    r"program(?:me)?|survey|trial|class|session|project))?, "
    r"(?:for |with |giving |yielding )?(?:an? )?(?P<rate>[a-z]+) rate of #%"
)


def _english_share(pattern: str, numbers: list[Decimal]) -> Equation | None:
    if re.search(
        r"\b(?:grew|growth|rose|fell|increase|decrease|last|this year|previous|change)\b", pattern
    ):
        return None
    if match := _EN_COHORT.fullmatch(pattern):
        event = _EN_EVENT.get(match["rate"])
        if not event or not re.fullmatch(event, match["action"]):
            return None
        numbers = [numbers[1], numbers[0], numbers[2]]
    elif match := _EN_PART.search(pattern):
        if match["kind"] and match["kind"] != match["group"]:
            return None
        if (event := match["event"]) and not re.search(
            rf"\b(?:{_EN_EVENT[event]})\b", pattern[: match.start()]
        ):
            return None
    elif match := _EN_AMONG.search(pattern):
        whole, denominator = match["whole"], match["denominator"]
        if whole != denominator and {whole, denominator} != {"employees", "staff"}:
            return None
    elif not (_EN_BATCH.search(pattern) or _EN_SURVEY.search(pattern)):
        return None
    part, whole_value, stated = numbers
    if part != int(part) or whole_value != int(whole_value):
        return None
    return _share(part, whole_value, stated)


_EN_COMPARISON = re.compile(
    r"\b(year|week|month|quarter|period)[ -](?:on|over)[ -]\1\b", re.IGNORECASE
)
_EN_MOVE = re.compile(
    r"\b(?:(?P<rise>rose|grew|moved up|increased|expanded|climbed)"
    r"|fell|moved down|declined|decreased|dropped|contracted) from # to # "
    rf"(?:{_EN_COUNT}|crates|boxes|visitors|downloads|orders|deliveries|books|bottles), "
    r"(?:(?P<up>an increase of|a gain of|a rise of|up|growing by)"
    r"|a decrease of|a loss of|a drop of|down|shrinking by) #%$"
)
_EN_PERIOD = re.compile(
    r"\b(?:(?P<from>went from|moved from)|was|were|stood at) # "
    r"(?:last|the previous) (?P<period>period|year|quarter|month|week) "
    r"(?(from)to|and) # (?:this|the current) (?P=period), "
    r"(?:(?:(?P<up>up|an increase of|a gain of)|down|a decrease of|a loss of) #%"
    r"|an? #% (?P=period)[ -](?:on|over)[ -](?P=period)[ ]"
    r"(?:(?P<rise>rise|increase|growth|gain)|drop|fall|decrease|decline))$"
)


def _growth(first: Decimal, last: Decimal, *, up: bool, rate: Decimal) -> Equation | None:
    if first == 0:
        return None
    stated = rate if up else -rate
    eq = Equation("change", f"({last} ÷ {first} − 1) × 100", (last / first - 1) * 100, stated, "%")
    return eq if eq.agrees or change_discrepancy(first, last, up, stated) else None


def _english_growth(pattern: str, numbers: list[Decimal]) -> Equation | None:
    # A unit printed only after the second number must be an unscaled
    # count. Do not infer that a monetary scale applies to both values.
    if match := _EN_MOVE.search(pattern):
        if bool(match["rise"]) != bool(match["up"]):
            return None
    elif not (match := _EN_PERIOD.search(pattern)):
        return None
    first, last, rate = numbers
    if first != int(first) or last != int(last):
        return None
    return _growth(first, last, up=bool(match["up"] or match["rise"]), rate=rate)


def _english(text: str) -> Equation | None:
    clean = " ".join(text.casefold().split()).rstrip(".")
    if _EN_UNCERTAIN.search(clean):
        return None
    numbers = [Decimal(m[0].replace(",", "")) for m in _EN_NUMBER.finditer(clean)]
    if len(numbers) != 3:
        return None
    pattern = _EN_NUMBER.sub("#", clean)
    if pattern.count("%") != 1 or re.search(r"[0-9]|[$€£¥]|#(?:[.,]#|[a-z])", pattern):
        return None
    return _english_growth(pattern, numbers) or _english_share(pattern, numbers)


def _proportion(text: str) -> Equation | None:
    rates = list(_RATE.finditer(text))
    amounts = list(_AMOUNT.finditer(text))
    if len(rates) != 1 or len(amounts) != 2:
        return None
    rate = rates[0]
    total, subset = amounts
    whole, part = _amount(total), _amount(subset)
    if (
        whole.unit != part.unit
        and not {whole.unit, part.unit} <= {"人", "位", "名"}
        and not (
            whole.unit == "份" and part.unit == "人" and text[total.end() :].startswith("問卷")
        )
    ):
        return None
    # An age cutoff identifies the subgroup. Any other unexplained number may
    # indicate another candidate population or an unsupported unit.
    rest = _AMOUNT.sub("#", _RATE.sub("%", text))
    if re.search(r"[0-9]", re.sub(r"未滿[0-9]{1,3}歲", "", rest)):
        return None
    if (
        re.search(r"增加|減少|成長|下降|上升|(?:有效|實際)[^,]{0,6}[率占佔]|[增減]幅", text)
        or rest.count("%") != 1
    ):
        return None
    between = text[total.end() : subset.start()]
    if rate.start() > subset.end() and rate.end() == len(text):
        after = re.sub(r"[為達:]$", "", text[subset.end() : rate.start()])
        if _part_first(rest[:-1]):
            whole, part = part, whole
        elif not _linked_share(text[: total.start()], between, after):
            return None
    elif total.end() < rate.start() < subset.start() and subset.end() == len(text):
        if not re.fullmatch(
            r"[^,]*[裡中內],[^,]+[占佔](?:比)?(?:為)?", text[total.end() : rate.start()]
        ):
            return None
        if not re.fullmatch(r",共(?:有|計|售出|賣出)?", text[rate.end() : subset.start()]):
            return None
    else:
        return None
    stated = _percent(rate)
    if stated is None or stated > 100:
        return None
    tolerance = 5 if rate["tenth"] or "約" in text else TOLERANCE_POINTS
    return _share(part.value, whole.value, stated, tolerance)


_PAST = r"(?P<past>去年|上年|上季|上月|上週|上期|前期|年初|月初|季初)"
_CURRENT = r"(?P<current>今年|本年|本季|本月|本週|本期|年底|月底|季末)"
_INTERVALS = {
    ("去年", "今年"): "年",
    ("上年", "本年"): "年",
    ("上季", "本季"): "季",
    ("上月", "本月"): "月",
    ("上週", "本週"): "週",
    ("上期", "本期"): "期",
    ("前期", "本期"): "期",
    ("年初", "年底"): "全年",
    ("月初", "月底"): "全月",
    ("季初", "季末"): "全季",
}
_UP = r"擴增|增加|成長|增長|提升|提高|上升|上漲|增|升|漲"
_DOWN = r"減少|下降|降低|下跌|減|降|跌"
_MOVE = rf"(?P<move>{_UP}|{_DOWN})(?:至|到|為)"
_STATED_MOVE = rf"(?:(?P<up>{_UP})|{_DOWN})(?:率|幅)?(?:了|為|達)?"
_POINTS = re.compile(
    rf"[從由](?P<period>(?:去年同期|上季|上月|上期)的?)?(?P<first>{_NUMBER})%{_MOVE}"
    rf"(?P<last>{_NUMBER})%,{_STATED_MOVE}(?P<points>{_NUMBER})個?百分點$"
)
_PERIOD_RATE = re.compile(
    rf"(?P<interval>(?<![上前去])全?[年月季週期])?{_STATED_MOVE}(?P<rate>{_NUMBER})%$"
)
# '#' denotes one amount with a recognised unit. Require either an explicit
# directional comparison or the same subject in both period clauses.
_PERIOD_PAIR = re.compile(
    _PAST
    + r"(?P<subject>[^,#]{0,12})#(?P<object>[^,#]{0,12}),"
    + _CURRENT
    + rf"(?:(?P=subject)|{_MOVE})#(?P=object)?,"
    + r"(?:[比較](?P=past)|(?P=subject)(?P<count>[人家戶筆件張]數))?"
)
_FROM_PERIOD = re.compile(_CURRENT + r"[^,#]{0,12}[由從]" + _PAST + rf"的?#{_MOVE}#,")
_WITHIN_PERIOD = re.compile(r"[由從]" + _PAST + rf"的?#{_MOVE}" + _CURRENT + r"的?#,")
_REVERSE = re.compile(_CURRENT + r"[^,#]{0,12}#[^,#]{0,12},[較比]" + _PAST + r"的?#,?")
_DIFFERENCE = re.compile(
    _CURRENT
    + r"(?P<subject>[^,#]{0,12})#(?P<object>[^,#]{0,12}),"
    + _PAST
    + r"(?P=subject)#(?P=object)?,(?P=current)[比較](?P=past)(?P<direction>多|少)了?#$"
)


def _points(text: str) -> Equation | None:
    match = _POINTS.search(text)
    if not match:
        return None
    first, last, stated = (Decimal(match[k].replace(",", "")) for k in ("first", "last", "points"))
    up = bool(match["up"])
    if bool(re.fullmatch(_UP, match["move"])) != up or max(first, last) > 100:
        return None
    if (first > last if up else last > first) and not match["period"]:
        # The simpler direction check already reports "由70%升至60%".
        return None
    eq = Equation(
        "percentage_points",
        f"{last}% − {first}%",
        last - first,
        stated if up else -stated,
        " 個百分點",
    )
    tolerance = half_unit(first) + half_unit(last) + half_unit(stated)
    return eq if eq.agrees or abs(eq.computed - eq.stated) > tolerance else None


def _period_change(text: str) -> Equation | None:
    rate = _PERIOD_RATE.search(text)
    if rate is None:
        return None
    levels = text[: rate.start()]
    amounts = [_amount(m) for m in _AMOUNT.finditer(levels)]
    if len(amounts) != 2 or amounts[0].unit != amounts[1].unit:
        return None
    pattern = _AMOUNT.sub("#", levels)
    if re.search("[0-9%]", pattern):
        return None
    first, last = (item.value for item in amounts)
    up = bool(rate["up"])
    for rule in (_PERIOD_PAIR, _FROM_PERIOD, _WITHIN_PERIOD, _REVERSE):
        match = rule.search(pattern)
        if not match or match.end() != len(pattern):
            continue
        interval = _INTERVALS.get((match["past"], match["current"]))
        if not interval or rate["interval"] not in (interval, None):
            return None
        if rule is _PERIOD_PAIR and match["count"]:
            noun = match["count"][0]
            if not match["subject"] or (
                noun != amounts[0].unit and not (noun == "人" and amounts[0].unit in {"位", "名"})
            ):
                return None
        if rule is _REVERSE:
            first, last = last, first
        elif match["move"] and bool(re.fullmatch(_UP, match["move"])) != up:
            return None
        return _growth(first, last, up=up, rate=Decimal(rate["rate"].replace(",", "")))
    return None


_TOTAL = re.compile(rf",(?:(?P<count>{_ONE})[項場筆家組次種])?(?:合計|總計|總共)(?:為|達)?#$")
_AVERAGE = re.compile(
    rf"(?:(?<![{_HAN}百千萬兩])(?P<count>{_ONE})(?P<counter>[家間位人戶組場])|#)[^,#]{{0,12}}共[^,#]{{0,6}}"
    r"#[^,#]{0,10},平均每(?P<unit>[家間位人戶組場])[^,#]{0,6}#$"
)
_UNIT_PRICE = re.compile(
    r"每(?P<unit>[個件台張本冊杯套箱支包])#(?:的價格)?(?:採購|購買|買入|購進|買|售出|賣出)"
    r"了?#[^,#]{0,12},[^,#]{0,10}(?:總價|總金額|總額|合計)(?:為|達)?#$"
)


def _aggregate(text: str) -> Equation | None:
    if re.search(r"折[扣讓]|打折|優惠|免稅|含稅|另[計收]|運費|服務費|匯率|其中|累計|約", text):
        return None
    amounts = [_amount(m) for m in _AMOUNT.finditer(text)]
    if not 2 <= len(amounts) <= 11:
        return None
    pattern = _AMOUNT.sub("#", text)
    if re.search(r"[0-9%]", pattern):
        return None
    *inputs, result = amounts
    if match := _AVERAGE.search(pattern):
        if match["count"] and len(inputs) == 1 and match["unit"] == match["counter"]:
            count = Decimal(_small(match["count"]))
        elif not match["count"] and len(inputs) == 2 and match["unit"] == inputs[0].unit:
            count = inputs[0].value
        else:
            return None
        total = inputs[-1]
        if count <= 0 or count != int(count) or total.unit != result.unit:
            return None
        return Equation(
            "average", f"{total.value} ÷ {count}", total.value / count, result.value, result.unit
        )
    if len(inputs) == 2 and (match := _UNIT_PRICE.search(pattern)):
        price, qty = inputs
        if (
            price.unit != result.unit
            or not price.unit.endswith("元")
            or match["unit"] != qty.unit
            or qty.value != int(qty.value)
            or qty.value == 0
        ):
            return None
        return Equation(
            "unit_price",
            f"{price.value} × {qty.value}",
            price.value * qty.value,
            result.value,
            result.unit,
        )
    if len(inputs) < 2 or any(a.unit != result.unit for a in inputs):
        return None
    if len(inputs) == 2 and (match := _DIFFERENCE.search(pattern)):
        if (match["past"], match["current"]) not in _INTERVALS:
            return None
        first, second = (item.value for item in inputs)
        if match["direction"] == "少":
            first, second = second, first
        eq = Equation(
            "difference", f"{first} − {second}", first - second, result.value, result.unit
        )
    elif match := _TOTAL.search(pattern):
        entries = pattern[: match.start()].split("#")[1:-1]
        if not all(re.fullmatch(r"[^,、]*[,、][^,、]*", gap) for gap in entries):
            return None
        if match["count"]:
            if _small(match["count"]) != len(inputs):
                return None
        elif "、" not in pattern:
            return None
        eq = Equation(
            "sum",
            " + ".join(str(a.value) for a in inputs),
            sum((a.value for a in inputs), Decimal(0)),
            result.value,
            result.unit,
        )
    else:
        return None
    # Scaled currency may hide rounding. At the sum of all half-units
    # the intervals only touch at excluded upper boundaries.
    if result.unit.endswith("元") and result.unit not in {"元", "美元", "港元"}:
        tolerance = sum(half_unit(a.value) for a in amounts)
        if not eq.agrees and abs(eq.computed - result.value) < tolerance:
            return None
    return eq


def _check(text: str) -> Equation | None:
    if "百分點" in text:
        return _points(text)
    if text.endswith("%"):
        return _period_change(text) or _proportion(text)
    if ("成" in text or "分之" in text or "%" in text) and (share := _proportion(text)):
        return share
    if re.search("合計|總計|總共|平均|總價|總金額|總額|比|較", text):
        return _aggregate(text)
    return None


def arithmetic_equations(raw: str) -> Iterator[tuple[int, int, str, Equation]]:
    """Parse a displayed calculation without assigning it a verdict or creating evidence."""
    text = normalize_width(raw)
    for sentence in _SENTENCE.finditer(text):
        start, end = sentence.span()
        if end - start > 300 or text[end : end + 1] == "?":
            continue
        if _UNCERTAIN.search(
            _EN_COMPARISON.sub("", re.sub(r"(?<=[a-zA-Z])-(?=[a-zA-Z])", " ", sentence[0]))
        ):
            continue
        compact = "".join(sentence[0].split()).rstrip(".")
        eq = _check(compact)
        if eq is None and "%" in compact and re.search("[a-zA-Z]", compact):
            eq = _english(sentence[0])
        if eq is None and "%" not in compact:
            eq = combined_amount(sentence[0])
        if eq is not None:
            yield start, end, compact, eq


def arithmetic_findings(
    sources: Iterable[ProportionSource], *, engine: EngineId = EngineId.PPTX
) -> list[Finding]:
    findings: list[Finding] = []
    # Different subjects can share a calculation. Collapse repeated captions only.
    seen: set[str] = set()
    for source in sources:
        for start, end, compact, eq in arithmetic_equations(source.text):
            if compact in seen:
                continue
            seen.add(compact)
            findings.append(
                eq.finding(
                    engine,
                    f"{engine.name.lower()}.arithmetic",
                    source.text[start:end],
                    source.anchor(source.offset + start, source.offset + end),
                )
            )
            if len(seen) == DECK_EQUATION_LIMIT:
                return findings
    return findings
