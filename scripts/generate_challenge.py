"""Render a fixed bilingual synthetic challenge set as UTF-8 JSON Lines.

No project imports, detector outputs, example files or network access. Each document
has one designated check. The labels describe that check only. Arithmetic is exact
in integer units. A cross-page label records a conflict, not which source is true.
This exercise cannot measure performance on independently human-labelled material.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator
from pathlib import Path
from random import Random
from typing import Literal, NotRequired, TypedDict

Category = Literal["arithmetic", "cross_page", "clean", "incomplete"]
Outcome = Literal["discrepancy", "arithmetic_match", "unresolved"]


class Reference(TypedDict):
    page: int
    quote: str
    outcome: Outcome
    other_page: NotRequired[int]


class Document(TypedDict):
    id: str
    pages: list[str]
    expected: list[Reference]
    category: Category
    provenance: Literal["synthetic"]


# Five equivalent ways to express each operation. Place values in the order
# operand, operand, reported result so tests can reconstruct the check from text.
_SHARE = (
    (
        "送驗的 {a} 件占整批 {b} 件的 {r}%。",
        "Inspectors checked {a} units from a batch of {b}, representing {r}% of the batch.",
    ),
    (
        "回收 {a} 份，發出 {b} 份，回收率為 {r}%。",
        "We received {a} replies to {b} surveys, a response rate of {r}%.",
    ),
    (
        "訂閱戶中有 {a} 戶續約，以全體 {b} 戶計算，續約比例為 {r}%。",
        "Renewals numbered {a} out of {b} subscribers, or {r}%.",
    ),
    (
        "提案通過 {a} 件，提案總數 {b} 件，通過率 {r}%。",
        "Reviewers accepted {a} of the {b} proposals, for an acceptance rate of {r}%.",
    ),
    (
        "在職技師 {a} 人，占全部員工 {b} 人的 {r}%。",
        "With {a} technicians among {b} employees, technicians represent {r}% of staff.",
    ),
)
_GROWTH = (
    (
        "收件量從 {a} 件增加到 {b} 件，成長率為 {r}%。",
        "Intake rose from {a} to {b} parcels, an increase of {r}%.",
    ),
    (
        "產量由 {a} 箱升至 {b} 箱，增幅 {r}%。",
        "Output moved up from {a} to {b} crates, a gain of {r}%.",
    ),
    (
        "上期售票 {a} 張，本期售票 {b} 張，較上期增加 {r}%。",
        "Ticket sales were {a} last period and {b} this period, up {r}%.",
    ),
    (
        "門市數從 {a} 家擴增為 {b} 家，成長 {r}%。",
        "The store count expanded from {a} to {b}, growing by {r}%.",
    ),
    (
        "去年服務 {a} 人，今年服務 {b} 人，服務人數年增 {r}%。",
        "Clients served went from {a} last year to {b} this year, a {r}% year-on-year rise.",
    ),
)
_SUM = (
    (
        "早班包裝 {a} 盒，晚班包裝 {b} 盒，兩班合計 {r} 盒。",
        "The early shift packed {a} boxes and the late shift packed {b}, totaling {r} boxes.",
    ),
    (
        "北倉存貨 {a} 件，南倉存貨 {b} 件，兩倉共計 {r} 件。",
        "North held {a} items and South held {b} items, for a combined inventory of {r}.",
    ),
    (
        "甲廠交貨 {a} 台，乙廠交貨 {b} 台，交貨總數 {r} 台。",
        "Plant A delivered {a} machines and plant B delivered {b}, for a total of {r}.",
    ),
    (
        "紙本訂單有 {a} 筆，網路訂單有 {b} 筆，兩類加總為 {r} 筆。",
        "Paper orders numbered {a} and web orders numbered {b}, summing to {r} orders.",
    ),
    (
        "陸運 {a} 公斤加上海運 {b} 公斤，合計運送 {r} 公斤。",
        "The {a} kg sent by land plus {b} kg by sea amounted to {r} kg.",
    ),
)
_PRODUCT = (
    (
        "購入 {a} 張票，每張 {b} 元，票價合計 {r} 元。",
        "We bought {a} tickets at ${b} each for a total ticket price of ${r}.",
    ),
    (
        "每箱裝 {a} 瓶，裝滿 {b} 箱後共計 {r} 瓶。",
        "Each case holds {a} bottles, so {b} full cases contain {r} bottles.",
    ),
    (
        "印製 {a} 冊手冊，單價 {b} 元，總價為 {r} 元。",
        "Printing {a} manuals at ${b} per copy cost ${r} in total.",
    ),
    (
        "共設 {a} 排座位，每排 {b} 席，合計 {r} 席。",
        "The hall has {a} rows of {b} seats each, or {r} seats in all.",
    ),
    (
        "共有 {a} 棧板，每板 {b} 包，總計 {r} 包。",
        "Across {a} pallets with {b} bags per pallet, the total is {r} bags.",
    ),
)
_MEAN = (
    (
        "週六來客 {a} 人，週日來客 {b} 人，兩天平均每日 {r} 人。",
        "Saturday had {a} visitors and Sunday had {b}, an average of {r} per day.",
    ),
    (
        "上午場售出 {a} 張票，下午場售出 {b} 張票，平均每場 {r} 張。",
        "The morning show sold {a} tickets and the matinee sold {b}, averaging {r} per show.",
    ),
    (
        "甲組完成 {a} 件，乙組完成 {b} 件，平均每組完成 {r} 件。",
        "Team A completed {a} cases and team B completed {b}, with a mean of {r} per team.",
    ),
    (
        "東站收件 {a} 份，西站收件 {b} 份，兩站平均收件 {r} 份。",
        "East received {a} forms and West received {b}, averaging {r} forms per station.",
    ),
    (
        "首場入場 {a} 人，末場入場 {b} 人，這兩場的平均入場人數為 {r} 人。",
        "Opening attendance was {a} and closing attendance was {b}, a two-show mean of {r}.",
    ),
)
_MATH = (_SHARE, _GROWTH, _SUM, _PRODUCT, _MEAN)

# Keep wording identical on the two source pages to pin down period, unit,
# scope and metric. The two values alone differ.
_CONFLICTS = (
    (
        "{firm}在 {year} 年底的直營門市總數為 {n} 家。",
        "{firm} operated {n} company-owned stores at the end of {year}.",
    ),
    (
        "{year} 年度，{firm}全部倉庫合計出貨 {n} 箱。",
        "All warehouses of {firm} shipped a combined {n} cases in {year}.",
    ),
    (
        "{firm}於 {year} 年底共有 {n} 名全職員工。",
        "{firm} had {n} full-time employees at year-end {year}.",
    ),
    (
        "{year} 年全年，{firm}付費訂單共 {n} 筆。",
        "During {year}, {firm} recorded {n} paid orders in total.",
    ),
    (
        "{firm}的 {year} 年度合併營收為新台幣 {n} 萬元。",
        "Consolidated revenue for {firm} in {year} was USD {n} thousand.",
    ),
    (
        "{year} 年度，{firm}的客服結案件數合計 {n} 件。",
        "The support team at {firm} closed {n} cases in {year}.",
    ),
    (
        "截至 {year} 年底，{firm}在營車輛共 {n} 輛。",
        "At the close of {year}, {firm} had {n} vehicles in active service.",
    ),
    (
        "{firm}在 {year} 年累計生產 {n} 台設備。",
        "For the full year {year}, {firm} built {n} machines.",
    ),
    (
        "{firm}在 {year} 年底持有 {n} 張有效執照。",
        "At the end of {year}, {firm} held {n} current licenses.",
    ),
    (
        "{year} 年底，{firm}的有效付費會員合計 {n} 人。",
        "The year-end {year} count of active paid members at {firm} was {n}.",
    ),
)
_PARTIAL = (
    (
        "原料耗損率為 {n}%。",
        "Raw material loss was {n}% of input.",
        "無原料投入與耗損量明細。",
        "No input or loss quantities supplied.",
    ),
    (
        "會員續訂率為 {n}%。",
        "The member renewal rate was {n}%.",
        "缺少到期及續訂人數。",
        "The eligible and renewed counts are missing.",
    ),
    (
        "本期營收較上期成長 {n}%。",
        "Revenue grew {n}% from the previous period.",
        "兩期營收金額均留白。",
        "Neither revenue figure was attached.",
    ),
    (
        "生產效率較去年提高 {n}%。",
        "Productivity rose by {n}% year over year.",
        "缺少基期效率及工時資料。",
        "Baseline and hours worked are unavailable.",
    ),
    (
        "平均每批檢驗 {n} 件。",
        "The mean number of items tested per batch was {n}.",
        "未附批次檢驗清冊。",
        "Batch records are absent.",
    ),
    (
        "每位技師平均服務 {n} 戶。",
        "Each technician served an average of {n} households.",
        "服務戶數及技師名冊未列。",
        "No caseload or technician roster accompanies the summary.",
    ),
    (
        "本期材料費共計 {n} 萬元。",
        "Materials cost a total of USD {n} thousand.",
        "採購數量與單價待補。",
        "Quantities and unit prices are pending.",
    ),
    (
        "合約期內總交貨量為 {n} 噸。",
        "Total deliveries under the contract reached {n} tonnes.",
        "缺少交貨批次紀錄。",
        "Individual delivery records are not included.",
    ),
    (
        "市場占有率達 {n}%。",
        "Market share reached {n}%.",
        "未列市場規模及銷售量。",
        "Market size and sales volumes are absent.",
    ),
    (
        "案件準時完成率為 {n}%。",
        "On-time completion reached {n}%.",
        "結案數與期限檢核表缺漏。",
        "Completion counts and deadline checks are missing.",
    ),
)
_SECTION = (
    ("營運摘要", "Operations summary"),
    ("年度摘錄", "Annual highlights"),
    ("管理報表", "Management report"),
    ("業務附表", "Business schedule"),
    ("查核附件", "Supporting schedule"),
)
_CONTEXT = (
    ("本冊按曆年彙整，金額均採原幣。", "The reporting period follows the calendar year."),
    ("本表採用已完成的作業紀錄。", "The register covers completed operations."),
    ("本文中的名詞沿用營運手冊定義。", "Terms follow the definitions in the operations handbook."),
    ("資料以期末歸檔版本為準。", "Entries refer to the archived year-end edition."),
    ("營運單位依業務別整理報表。", "Schedules are filed by business area."),
)


def _firm(number: int, lang: int) -> str:
    # An arbitrary permutation of 100 synthetic company names in each language.
    i, j = divmod((number * 37 + 11) % 100, 10)
    if lang:
        prefixes = [
            "Nuvori",
            "Qalume",
            "Teylix",
            "Osvira",
            "Zelmor",
            "Vyntra",
            "Doveki",
            "Pireva",
            "Kelmiy",
            "Jorune",
        ]
        suffixes = [
            "Dapple",
            "Polder",
            "Fallow",
            "Marrow",
            "Spire",
            "Tern",
            "Wicket",
            "Saffron",
            "Quill",
            "Oaklet",
        ]
        return f"{prefixes[i]} {suffixes[j]} Works"
    left = ["棲弦", "鏡粟", "喬笛", "鳴嶼", "荷弧", "冉藍", "潭紋", "沐帆", "霧辰", "栖沫"]
    right = ["砌光", "霽木", "紙織", "松棱", "青垣", "雨棠", "流砂", "綿波", "岩簾", "環羽"]
    return f"{left[i]}{right[j]}實業"


def _calculation(rng: Random, index: int, lang: int, *, accurate: bool) -> str:
    operation, variant = divmod(index, 5)
    if operation == 0:
        result = rng.randint(15, 80)
        b = rng.randint(4, 45) * 100
        a = b * result // 100
    elif operation == 1:
        result = rng.randint(12, 78)
        a = rng.randint(2, 38) * 100
        b = a * (100 + result) // 100
    elif operation == 2:
        a, b = rng.randint(70, 960), rng.randint(80, 1200)
        result = a + b
    elif operation == 3:
        a, b = rng.randint(12, 64), rng.randint(9, 82)
        result = a * b
    else:
        a, b = rng.randint(30, 300) * 2, rng.randint(325, 700) * 2
        result = (a + b) // 2
    if not accurate:
        delta = rng.randint(4, 9) if operation < 2 else max(10, result // 7)
        result += rng.choice((-delta, delta))
    return _MATH[operation][variant][lang].format(a=a, b=b, r=result)


def documents() -> Iterator[Document]:
    rng = Random(40_172_026)  # noqa: S311 - a reproducible fixture, no credentials
    categories: tuple[Category, ...] = ("arithmetic", "cross_page", "clean", "incomplete")
    for group, category in enumerate(categories):
        for case in range(50):
            index, lang = divmod(case, 2)
            number = 25 * group + index
            firm = _firm(number, lang)
            year = rng.randint(2018, 2025)
            count = rng.randint(3, 5)
            pages = [
                f"{firm} · {year}\n{_SECTION[p][lang]}\n{_CONTEXT[p][lang]}" for p in range(count)
            ]
            page = rng.randrange(count)
            other_page = None
            label: Outcome = "discrepancy"
            if category == "cross_page":
                earlier = rng.randrange(count - 2)
                page = rng.randrange(earlier + 2, count)
                other_page = earlier + 1
                template = _CONFLICTS[index % len(_CONFLICTS)][lang]
                amount = rng.randint(105, 914)
                other = amount + rng.choice((-41, -25, 33, 49))
                pages[earlier] += "\n" + template.format(firm=firm, year=year, n=amount)
                quote = template.format(firm=firm, year=year, n=other)
            elif category == "incomplete":
                fields = _PARTIAL[index % len(_PARTIAL)]
                quote = fields[lang].format(n=16 + (index * 37 + lang * 11) % 71)
                pages[(page + 1) % count] += "\n" + fields[2 + lang]
                label = "unresolved"
            else:
                accurate = category == "clean"
                quote = _calculation(rng, index, lang, accurate=accurate)
                label = "arithmetic_match" if accurate else "discrepancy"
            pages[page] += "\n" + quote
            reference = Reference(page=page + 1, quote=quote, outcome=label)
            if other_page is not None:
                reference["other_page"] = other_page
            yield Document(
                id=f"synthetic-{((group * 50 + case) * 73 + 131) % 200 + 1:03}",
                pages=pages,
                expected=[reference],
                category=category,
                provenance="synthetic",
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="UTF-8 JSONL destination")
    path: Path = parser.parse_args().out
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as output:
        for document in documents():
            output.write(json.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
