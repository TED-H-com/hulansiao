"""Read bounded two-input totals, means and products with explicit units.

Only a single sentence is eligible. No implied periods, exchange rates, weighted
means, part-of amounts or forecasts. Enforce shared measure and aggregation cues.
"""

from __future__ import annotations

import re
from decimal import Decimal

from hulansiao.engines.equations import Equation

_QUANTITY = re.compile(
    r"(?<![\w.,])(?P<money>\$)?(?P<num>(?:\d{1,3}(?:,\d{3})+|\d{1,10})(?:\.\d{1,4})?)"
    r"(?!\d|[.,]\d)"
)
_MEASURE = re.compile(
    r"\s*(?:(?:full|identical|matching)\s+)?(棧板|公斤|公噸|公里|小時|分鐘|元|人次|[件盒台張冊箱瓶席包筆人名戶輛組位份個支本排]|"
    r"(?:kg|kilograms?|litres?|meters?|kilometers?|[a-z]{2,24}s)\b)"
)
_HEDGE = re.compile(
    r"平均值?每(?:年|月)|估計|累計|約|含稅|費用|原價|運費|折[扣讓]|其中|加權|另外|成本|降低|"
    r"另[計收付]|附加|加收|服務費|手續費|優惠|稅金|至少|預估|額外|"
    r"上限|折抵|小計|年增|轉換|其餘|其他|比例|不含|分別為|之外|利潤|退款|漲幅|加上其他|各自|各有|"
    r"\b(?:nearly|around|at least|about|almost|estimated?|approximately|up to|"
    r"roughly|over|under|between|additional|other|including|above|below|"
    r"weighted|median|tax(?:es)?|fees?|discount|shipping|expected|projected|forecast|"
    r"extra|surcharges?|delivery charges?|potential|"
    r"may|might|could|more than|less than|not|each of|respectively|excluding|"
    r"million|billion|thousand|hundred|dozen|net|profit|compared|elsewhere)\b"
)
_SUM = re.compile(
    r"(?:合計|共計|總計|總數|總共|加總|總量|總和)|\b(?:total(?:s|l?ing|led)?|combined|"
    r"sum(?:ming)?(?: to| of)?|amounted to|altogether)\b"
)
_MEAN = re.compile(r"平均|\b(?:mean|average|averaging)\b")
_EACH = re.compile(r"單價|每[\u4e00-\u9fff]|\b(?:each|per|apiece)\b")
_END = re.compile(
    r"\s*(?:元|人次|公斤|公噸|公里|[件盒台張冊箱瓶席包筆人名戶輛組位份個支本排]|"
    r"kg|[a-z]{2,24}s)?\s*(?:in (?:all|total)|per [a-z]+)?\s*\.?$"
)
_PAIR = re.compile(r"兩[項種天組場座班類家倉批站部次]|二者|兩者|加上|\b(?:both|plus|two)\b")
_SEPARATE = re.compile(r"\b(?:and|plus|with)\b|[,、]|以及|加上|和")
_PRICE = re.compile(
    r"票價|總金額|總價|合計|總計|共計|共花|總額|\b(?:cost|price|total|amount|paid)\b"
)
_ZH_PAIR = re.compile(r"(?:甲|乙|東|西|南|北|早|晚|前|後|第|上|下|首|末|週|星期|平日|假日)")


def _unit(suffix: str, money: str | None) -> str:
    if money:
        return "$"
    match = _MEASURE.match(suffix)
    if not match:
        return ""
    word = match[1]
    return {"kilograms": "kg", "kilogram": "kg", "名": "人"}.get(word, word)


def _parallel(left: str, right: str) -> bool:
    """Require comparable clauses when the list does not explicitly count its groups."""
    a = left.rstrip()
    b = right.rstrip()
    if len(a) > 1 and a[-2:] == b[-2:] and re.search(r"[\u3400-\u9fff]", a[-2:]):
        return True
    if _ZH_PAIR.search(a) and _ZH_PAIR.search(b):
        return True
    words_a = set(re.findall(r"[a-z]{3,}", a))
    words_b = set(re.findall(r"[a-z]{3,}", b))
    return bool((words_a & words_b) - {"the", "and", "with", "for", "per"})


def _price_first(prefix: str, mid: str, tail: str, currency: str, unit: str) -> bool:
    """Require an explicit rate and a matching billed quantity before the cost."""
    if currency == "元":
        return bool(
            re.search(r"每" + re.escape(unit) + r"\s*$", prefix)
            and re.fullmatch(
                r"元(?:計費|收費|計價)?,(?:本期|本月|本次)?共?(?:使用|租用|購買|採購|租借)",
                "".join(mid.split()),
            )
            and re.fullmatch(
                re.escape(unit) + r",(?:場租|租金|價款|金額)?(?:合計|總計|總價|總額)(?:為)?",
                "".join(tail.split()),
            )
        )
    rate = re.fullmatch(r"\s*per ([a-z]{2,24}), (?:the )?(?:charge|price|cost|total) for ", mid)
    return bool(
        rate
        and unit == rate[1] + "s"
        and re.fullmatch(
            r" " + re.escape(unit) + r" (?:came to|was|amounted to|totaled|totalled) ", tail
        )
    )


def _product(prefix: str, mid: str, tail: str, suffix: str, units: tuple[str, str, str]) -> bool:
    a, b, c = units
    if not c or not a or not b or a == b:
        return False
    if c in ("$", "元"):
        if c == a:
            return _price_first(prefix, mid, tail, c, b)
        if c != b or not _PRICE.search(tail + suffix):
            return False
        if not re.search(r"單價|每" + re.escape(a) + r"|\bat\s*$", mid):
            return False
        if c == "元":
            return True
        per = re.search(r"\bper ([a-z]+)\b", tail)
        if per:
            return per[1] in {a.rstrip("s"), "copy", "item", "unit"}
        return bool(re.search(r"\b(?:each|apiece)\b", tail))
    if c == a and re.search(r"每" + re.escape(b), prefix) and _SUM.search(tail):
        return True
    if c == a and re.search(r"\beach (\w+)\b", prefix):
        return bool(
            re.search(r"\beach " + re.escape(b.rstrip("s")) + r"\b", prefix)
            and re.search(r"\b(?:hold|contain|carry|make)\b", tail)
        )
    if c != b:
        return False
    if re.search(r"每" + re.escape(a[-1]), mid) and _SUM.search(tail):
        return True
    return bool(
        re.search(r"\b(?:with|of)\s*$", mid)
        and re.search(r"\beach\b|\bper " + re.escape(a.rstrip("s")) + r"\b", tail)
        and (_SUM.search(tail) or "in all" in suffix)
    )


def combined_amount(raw: str) -> Equation | None:
    """Require three numbers and an explicit relation between the same measured units."""
    text = raw.lower().strip().rstrip(".")
    if len(text) > 300 or _HEDGE.search(text) or re.search(r"[%;!?。/±<>=]|\.\s|\d\s*年", text):
        return None
    # CJK counters can touch the numbers. Spaces are inserted only into the parse copy.
    text = (
        re.sub(r"(?<=[\u3400-\u9fff,])(?=\$?\d)", " ", text)
        if not re.search(r"\d,\d", text)
        else re.sub(r"(?<=[\u3400-\u9fff])(?=\$?\d)", " ", text)
    )
    values = list(_QUANTITY.finditer(text))
    if len(values) != 3 or re.search(r"\d", _QUANTITY.sub("", text)):
        return None
    x, y, z = values
    prefix = text[: x.start()]
    middle = text[x.end() : y.start()]
    tail = text[y.end() : z.start()]
    suffix = text[z.end() :]
    if not _END.fullmatch(suffix):
        return None
    a, b, c = (_unit(t, m["money"]) for t, m in zip((middle, tail, suffix), values, strict=True))
    first, second, stated = (Decimal(m["num"].replace(",", "")) for m in values)
    if _EACH.search(prefix + middle + tail) and not _MEAN.search(tail):
        if not _product(prefix, middle, tail, suffix, (a, b, c)):
            return None
        return Equation("product", f"{first} × {second}", first * second, stated, c)
    if any(
        word in text
        for word in (
            "庫存增加",
            "陸續",
            "期初",
            "期末",
            "excluding",
            "another",
            "weekly",
            "monthly",
        )
    ):
        return None
    if re.search(
        r"去年|今年|前年|明年|上期|本期|上季|本季|上月|本月|first quarter|last year|this year", text
    ):
        return None
    action = re.search(
        r"入庫|存入|買進|進貨|售出|退回|退貨|\b(?:bought|sold|returned|spent|lost)\b", prefix
    )
    if action is not None and action[0] not in middle:
        return None
    if not _SEPARATE.search(middle) or not (_PAIR.search(text) or _parallel(prefix, middle)):
        return None
    if not (a or b or c or re.search(r"\battendance\b", prefix)):
        return None
    if len({unit for unit in (a, b, c) if unit}) > 1 or ("$" in (a, b, c) and not a == b == c):
        return None
    if re.search(r"[\u3400-\u9fff]", text) and not a == b == c:
        return None
    if re.search(r"[三四五六七八九十多各][天場班批組次月年家座站]", tail):
        return None
    if _MEAN.search(tail):
        return Equation(
            "average", f"({first} + {second}) ÷ 2", (first + second) / 2, stated, a or b or c
        )
    if _SUM.search(tail):
        return Equation("sum", f"{first} + {second}", first + second, stated, a or b or c)
    return None
