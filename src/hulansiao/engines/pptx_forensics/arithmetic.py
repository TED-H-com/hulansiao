"""Recompute explicit arithmetic in short Chinese report sentences.

Require a relation between the operands, an explicit result and compatible units.
Never join quantities across sentences, lines or slides. Normalisation applies only
to the comparison copy so that evidence remains an exact slice of the document.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from hulansiao.core.models import EngineId, Finding
from hulansiao.core.numbers import normalize_width
from hulansiao.engines.equations import DECK_EQUATION_LIMIT, Equation
from hulansiao.engines.proportions import TOLERANCE_POINTS, ProportionSource

_SENTENCE = re.compile(r"[^。;\r\n!?]+")
_UNCERTAIN = re.compile(
    r"加權|校正|調整|標準化|信賴區間|估[計算]|預[計估測]|假[設如]|若|可能|目標|"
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
    r"(不合格|合格|及格|通過|核准|批准|錄取|出席|入住|回收|達成|成功|滿意)[率度]$"
)
_SHARE = re.compile(r"[占佔](?:比(?:例)?|(?:總|全體|全部|所有)(?P<noun>[^#,]{0,12}?)的?)?$")


def _linked_share(before: str, between: str, after: str) -> bool:
    if outcome := _OUTCOME.search(after):
        label = outcome[1]
        subset = between.rsplit(",", maxsplit=1)[-1] + after.split(",", maxsplit=1)[0]
        return (
            "," in after
            and label in subset
            and not re.search(rf"[不未無非]{label}", subset)
            and ("," in between or "其中" in between)
        )
    if not (share := _SHARE.search(after)):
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


def _proportion(text: str) -> Equation | None:
    rates = list(_RATE.finditer(text))
    amounts = list(_AMOUNT.finditer(text))
    if len(rates) != 1 or len(amounts) != 2:
        return None
    rate = rates[0]
    total, subset = amounts
    whole, part = _amount(total), _amount(subset)
    if not 0 <= part.value <= whole.value or whole.value == 0:
        return None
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
        if not _linked_share(text[: total.start()], between, after):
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
    computed = 100 * part.value / whole.value
    eq = Equation("proportion", f"{part.value} ÷ {whole.value} × 100", computed, stated, "%")
    tolerance = 5 if rate["tenth"] or "約" in text else TOLERANCE_POINTS
    return eq if eq.agrees or abs(computed - stated) > tolerance else None


def arithmetic_findings(sources: Iterable[ProportionSource]) -> list[Finding]:
    findings: list[Finding] = []
    # Different subjects can share a calculation. Collapse repeated captions only.
    seen: set[str] = set()
    for source in sources:
        text = normalize_width(source.text)
        for sentence in _SENTENCE.finditer(text):
            start, end = sentence.span()
            if end - start > 300 or text[end : end + 1] == "?" or _UNCERTAIN.search(sentence[0]):
                continue
            compact = "".join(sentence[0].split()).rstrip(".")
            eq = _proportion(compact)
            if eq is None or compact in seen:
                continue
            seen.add(compact)
            findings.append(
                eq.finding(
                    EngineId.PPTX,
                    "pptx.arithmetic",
                    source.text[start:end],
                    source.anchor(source.offset + start, source.offset + end),
                )
            )
            if len(seen) == DECK_EQUATION_LIMIT:
                return findings
    return findings
