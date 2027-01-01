"""Fact tuples read from slide text, tables, charts, workbooks, notes and comments."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

from hulansiao.core.models import SlideAnchor, TableCellAnchor
from hulansiao.core.numbers import QuantityUnit
from hulansiao.core.ports import FixedClock
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics import facts as facts_module
from hulansiao.engines.pptx_forensics.deck import Deck, read_deck
from hulansiao.engines.pptx_forensics.facts import (
    Aspect,
    Channel,
    Fact,
    FactTable,
    Modality,
    Status,
    extract_facts,
    format_value,
    plain_number,
    rounded,
    slide_name,
    unit_hint,
    where,
)
from hulansiao.engines.pptx_forensics.lexicon import Assertion, Cue, Metric
from hulansiao_testkit.decks import ChartSpec, SlideSpec, build_deck

AUDIT_DAY = date(2026, 12, 30)


def _read(*specs: SlideSpec) -> tuple[Deck, FactTable]:
    deck = read_deck(build_deck(list(specs)))
    return deck, extract_facts(deck, today=AUDIT_DAY)


def _one(table: FactTable, metric: Metric, **match: object) -> Fact:
    found = [
        f
        for f in table.facts
        if f.metric is metric and all(getattr(f, k) == v for k, v in match.items())
    ]
    assert len(found) == 1, found
    return found[0]


def test_clauses_carry_years_into_their_own_figures() -> None:
    _, table = _read(
        SlideSpec("營收成長", body="2024 年營收 2,050 萬元 → 2025 年 3,800 萬元（年增 85%）")
    )
    levels = [f for f in table.facts if f.aspect is Aspect.LEVEL]
    assert [(f.when, f.value) for f in levels] == [
        ("2024", Decimal(20_500_000)),
        ("2025", Decimal(38_000_000)),
    ]
    growth = _one(table, Metric.REVENUE, aspect=Aspect.CHANGE)
    assert (growth.value, growth.when, growth.unit) == (Decimal(85), "2025", QuantityUnit.PERCENT)
    assert growth.context == "（年增 85%）"
    assert all(f.channel is Channel.SLIDE and f.shown for f in table.facts)
    assert levels[1].shows() == "3,800萬"
    assert levels[1].precision == Decimal(5000)


def test_notes_figures_are_not_shown_and_keep_their_cues() -> None:
    _, table = _read(
        SlideSpec(
            "2025 年營運成果",
            body="2025 年營收 NT$3,800 萬\n零負債經營",
            notes="經會計師核算的營收為 2,950 萬元。銀行貸款 1,500 萬元，負債合計 2,100 萬元。",
        )
    )
    shown = _one(table, Metric.REVENUE, channel=Channel.SLIDE)
    assert (shown.currency, shown.when, shown.visible) == ("TWD", "2025", True)
    noted = _one(table, Metric.REVENUE, channel=Channel.NOTES)
    assert not noted.shown
    assert Cue.CORRECTION in noted.cues
    assert noted.modality is Modality.ACTUAL
    assert noted.period is not None
    assert noted.period.inherited
    assert noted.anchor.part.startswith("ppt/notesSlides/")
    total = _one(table, Metric.DEBT, value=Decimal(21_000_000))
    assert Cue.TOTAL in total.cues
    (claim,) = table.assertions
    assert (claim.assertion, claim.term, claim.channel) == (
        Assertion.DEBT_FREE,
        "零負債",
        Channel.SLIDE,
    )


def test_table_rows_name_entities_and_statuses() -> None:
    _, table = _read(
        SlideSpec(
            "附錄：門市明細",
            table=(
                ("門市", "狀態", "2025 同店營收 YoY"),
                ("松丘本店", "營運中", "-48%"),
                ("河灣店", "預計 2026/03 關閉", "新店"),
            ),
        )
    )
    assert set(table.entities) == {"松丘本店", "河灣店"}
    decline = _one(table, Metric.SAME_STORE_SALES)
    assert (decline.value, decline.entity, decline.when) == (Decimal(-48), "松丘本店", "2025")
    assert decline.channel is Channel.TABLE
    assert decline.cell == (1, 2)
    statuses = {(s.entity, s.status) for s in table.statuses}
    assert statuses == {("松丘本店", Status.ACTIVE), ("河灣店", Status.CLOSING)}


def test_chart_points_and_workbook_cells_are_twins() -> None:
    chart = ChartSpec("營收（萬元）", ("Q1", "Q2"), (760, 980), cached=((1, "1110"),))
    deck, table = _read(SlideSpec("2025 各季營收", chart_spec=chart))
    drawn = [f for f in table.facts if f.channel is Channel.CHART]
    cells = [f for f in table.facts if f.channel is Channel.WORKBOOK]
    assert [(f.when, f.value) for f in drawn] == [
        ("Q1 2025", Decimal(7_600_000)),
        ("Q2 2025", Decimal(11_100_000)),
    ]
    assert [f.value for f in cells] == [Decimal(7_600_000), Decimal(9_800_000)]
    assert all(not f.shown for f in cells)
    anchor = cells[1].anchor
    assert isinstance(anchor, TableCellAnchor)
    assert (anchor.sheet, anchor.cell, anchor.value) == ("Sheet1", "B3", "980")
    point = drawn[1].anchor
    assert isinstance(point, SlideAnchor)
    assert point.part.startswith("ppt/charts/")
    assert point.xpath is not None
    assert point.xpath.endswith("c:pt[2]/c:v")
    assert (drawn[1].series, drawn[1].point) == ("營收（萬元）", 1)
    assert where(deck, cells[1]) == "the workbook embedded behind the chart on slide 1"


def _unit_chart_deck(
    body: str,
    series: str,
    values: tuple[float, float],
    *,
    axis_title: str = "",
    label_format: str = "",
    cache_format: str = "",
    axis_format: str = "",
) -> bytes:
    """Slide 1 states two years of revenue; slide 2 charts them, with the unit where given."""
    prs = Presentation()
    text = prs.slides.add_slide(prs.slide_layouts[1])
    text.shapes.title.text = "營運成果"
    text.placeholders[1].text_frame.text = body
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "營收趨勢"
    data = CategoryChartData(number_format=cache_format or "General")  # type: ignore[no-untyped-call]
    data.categories = ["2024", "2025"]
    data.add_series(series, values)  # type: ignore[no-untyped-call]
    chart = slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1.5), Inches(7), Inches(4.5), data
    ).chart
    if axis_title:
        chart.value_axis.has_title = True
        chart.value_axis.axis_title.text_frame.text = axis_title
    if axis_format:
        chart.value_axis.tick_labels.number_format = axis_format
        chart.value_axis.tick_labels.number_format_is_linked = False
    if label_format:
        plot = chart.plots[0]
        plot.has_data_labels = True
        plot.data_labels.number_format = label_format
        plot.data_labels.number_format_is_linked = False
    buffer = BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


REVENUE_ZH = "2024 年營收 1.2 億元，2025 年營收 3.8 億元"
REVENUE_EN = "2024 revenue NT$ 12M, 2025 revenue NT$ 38M"
#: Charts of REVENUE_ZH (1.2 and 3.8) or REVENUE_EN (12 and 38) that state the unit once.
UNIT_CHARTS = [
    pytest.param(REVENUE_ZH, "營收", (1.2, 3.8), {"axis_title": "單位：億元"}, id="axis-unit-line"),
    pytest.param(REVENUE_ZH, "營收", (1.2, 3.8), {"axis_title": "億元"}, id="axis-bare-unit"),
    pytest.param(REVENUE_ZH, "營收", (1.2, 3.8), {"label_format": '0.0"億元"'}, id="labels"),
    pytest.param(REVENUE_ZH, "營收", (1.2, 3.8), {"cache_format": '0.0"億元"'}, id="data"),
    pytest.param(REVENUE_ZH, "營收", (1.2, 3.8), {"axis_format": '#,##0.0"億元"'}, id="axis"),
    pytest.param(REVENUE_ZH, "營收（億元）", (1.2, 3.8), {}, id="series-name"),
    pytest.param(REVENUE_EN, "Revenue", (12, 38), {"axis_title": "NT$ millions"}, id="axis-en"),
]


@pytest.mark.parametrize(("body", "series", "values", "chart"), UNIT_CHARTS)
def test_a_chart_reads_its_unit_from_the_value_axis_title_and_number_formats(
    body: str, series: str, values: tuple[float, float], chart: dict[str, str]
) -> None:
    deck = read_deck(_unit_chart_deck(body, series, values, **chart))
    table = extract_facts(deck, today=AUDIT_DAY)
    drawn = [(f.when, f.value, f.currency) for f in table.facts if f.channel is Channel.CHART]
    stated = [(f.when, f.value, f.currency) for f in table.facts if f.channel is Channel.SLIDE]
    assert len(drawn) == 2
    assert drawn == stated


def test_a_chart_unit_does_not_hide_a_figure_that_differs() -> None:
    deck = read_deck(_unit_chart_deck(REVENUE_ZH, "營收", (1.2, 2.8), axis_title="單位：億元"))
    table = extract_facts(deck, today=AUDIT_DAY)
    drawn = [(f.when, f.value) for f in table.facts if f.channel is Channel.CHART]
    assert drawn == [("2024", Decimal(120_000_000)), ("2025", Decimal(280_000_000))]


@pytest.mark.parametrize(("body", "series", "values", "chart"), UNIT_CHARTS)
def test_a_chart_that_states_its_unit_once_matches_the_same_figures_in_text(
    body: str, series: str, values: tuple[float, float], chart: dict[str, str], tmp_path: Path
) -> None:
    clock = FixedClock(datetime(2026, 12, 30, 12, tzinfo=UTC))
    result = PptxEngine().analyze_bytes(
        _unit_chart_deck(body, series, values, **chart),
        "deck.pptx",
        EngineContext(tmp_path, clock=clock),
    )
    assert not result.findings


def test_targets_benchmarks_and_qualifiers() -> None:
    _, table = _read(
        SlideSpec(
            "2026 展店計畫",
            body="2026 年預計新開 4 家門市\n新店首年目標月營收 320 萬元\n"
            "對標門市：松丘本店月營收 100 萬元",
        ),
        SlideSpec("營運", body="2027 年營收 1.2 億元"),
    )
    stores = _one(table, Metric.STORES)
    assert (stores.value, stores.modality, stores.qualifiers) == (
        Decimal(4),
        Modality.TARGET,
        frozenset({"new-unit"}),
    )
    target = _one(table, Metric.REVENUE, modality=Modality.TARGET, slide_index=1)
    assert target.qualifiers == frozenset({"monthly", "new-unit"})
    reference = _one(table, Metric.REVENUE, modality=Modality.BENCHMARK)
    assert (reference.value, reference.qualifiers) == (Decimal(1_000_000), frozenset({"monthly"}))
    future = _one(table, Metric.REVENUE, slide_index=2)
    assert future.modality is Modality.TARGET  # 2027 is after the audit date


@pytest.mark.parametrize(
    ("text", "entity", "qualifiers"),
    [
        ("其中松丘旗艦店 2025 年營收 2,000 萬元", "松丘旗艦店", set()),
        ("松丘旗艦店：2025 年營收 2,000 萬元", "松丘旗艦店", set()),
        ("旗艦店河灣店 2025 年營收 1,500 萬元，占全公司四成", "河灣店", set()),
        ("我們的河灣門市在 2025 年的營收為 1,500 萬元", "河灣門市", set()),
        ("營收：松丘旗艦店 2,000 萬元、河灣店 1,500 萬元", "河灣店", set()),
        ("電商通路在 2025 年的營收為 1,200 萬元", None, {"電商", "通路"}),
        ("2025 年營收 3,800 萬元，其中電商 1,200 萬元", None, {"電商"}),
        ("Revenue from the online channel in 2025: NT$ 12M", None, {"online"}),
        ("Of the 2025 revenue, the online channel contributed NT$ 12M", None, {"online"}),
        ("其中外銷營收 2025 年為 1,200 萬元", None, {"partial"}),
        ("Our biggest customer contributed NT$ 12M of 2025 revenue", None, {"partial"}),
        ("全台門市 2025 年營收 3,800 萬元", None, {"門市"}),
        # Company-wide figures: a total, a sum over segments or stores, a store that drove it.
        ("2025 年營收 3,800 萬元", None, set()),
        ("2025 年門市與電商合計營收 3,800 萬元", None, set()),
        ("2025 revenue from online and retail: NT$ 38M", None, set()),
        ("松丘旗艦店開幕帶動 2025 年營收 3,800 萬元", None, set()),
        ("松丘旗艦店、河灣店 2025 年合計營收 3,500 萬元", None, set()),
    ],
)
def test_stores_parts_and_segments_named_in_prose_narrow_the_figure(
    text: str, entity: str | None, qualifiers: set[str]
) -> None:
    _, table = _read(SlideSpec("2025 年營運成果", body=text))
    last = [f for f in table.facts if f.metric is Metric.REVENUE][-1]
    assert (last.entity, last.qualifiers) == (entity, frozenset(qualifiers))


@pytest.mark.parametrize(
    ("text", "entity"),
    [
        ("旗艦店 2025 年營收 2,000 萬元，坪效全台第一", "旗艦店"),
        ("首店 2025 年營收 2,000 萬元", "首店"),
        ("Our flagship store had 2025 revenue of NT$ 20M", "flagship store"),
        ("Our first store generated NT$ 20M in revenue in 2025", "first store"),
        ("The Riverside branch reached 2025 revenue of NT$ 20M", "Riverside branch"),
        ("Our Taipei location: 2025 revenue NT$ 20M", "Taipei location"),
        ("The airport outlet's 2025 revenue was NT$ 20M", "airport outlet"),
        ("Revenue at the Riverside branch reached NT$ 20M in 2025", "Riverside branch"),
        ("2025 revenue of NT$ 20M at our airport outlet", "airport outlet"),
        ("In 2025 our online store had revenue of NT$ 12M", "online store"),
        # The company, its stores together, any one store, or a store behind the company figure.
        ("The company had 2025 revenue of NT$ 20M", None),
        ("Our stores had 2025 revenue of NT$ 20M", None),
        ("Our store had 2025 revenue of NT$ 20M", None),
        ("Each store generated NT$ 5M in 2025 revenue", None),
        ("The average store had 2025 revenue of NT$ 5M", None),
        ("Our flagship store drove 2025 revenue to NT$ 38M", None),
        ("After opening our flagship store revenue grew to NT$ 38M in 2025", None),
        ("Our flagship store and airport outlet had 2025 revenue of NT$ 30M", None),
        ("2025 revenue reached NT$ 38M, led by our flagship store", None),
    ],
)
def test_one_store_named_in_english_or_by_a_single_store_word_narrows_the_figure(
    text: str, entity: str | None
) -> None:
    _, table = _read(SlideSpec("2025 results", body=text))
    last = [f for f in table.facts if f.metric is Metric.REVENUE][-1]
    assert last.entity == entity


def _engine_findings(tmp_path: Path, *specs: SlideSpec) -> list[str]:
    clock = FixedClock(datetime(2026, 12, 30, 12, tzinfo=UTC))
    result = PptxEngine().analyze_bytes(
        build_deck(list(specs)), "deck.pptx", EngineContext(tmp_path, clock=clock)
    )
    return [f"{f.detector}: {f.title}" for f in result.findings]


COMPANY_ZH = SlideSpec("2025 年營運成果", body="2025 年營收 3,800 萬元")
COMPANY_EN = SlideSpec("2025 results", body="2025 revenue NT$ 38M")


@pytest.mark.parametrize(
    ("company", "store"),
    [
        pytest.param(COMPANY_ZH, "松丘旗艦店 2025 年營收 2,000 萬元，坪效全台第一", id="named-zh"),
        pytest.param(COMPANY_ZH, "旗艦店 2025 年營收 2,000 萬元，坪效全台第一", id="flagship-zh"),
        pytest.param(
            COMPANY_EN, "Our flagship store had 2025 revenue of NT$ 20M", id="flagship-en"
        ),
        pytest.param(
            COMPANY_EN, "Revenue at the Riverside branch reached NT$ 20M in 2025", id="branch-en"
        ),
    ],
)
def test_a_store_figure_is_not_compared_with_the_company_figure_on_another_slide(
    company: SlideSpec, store: str, tmp_path: Path
) -> None:
    assert not _engine_findings(tmp_path, company, SlideSpec("Flagship", body=store))


def test_a_company_figure_on_another_slide_is_still_compared(tmp_path: Path) -> None:
    summary = SlideSpec("Summary", body="The company had 2025 revenue of NT$ 20M")
    findings = _engine_findings(tmp_path, COMPANY_EN, summary)
    assert [f for f in findings if f.startswith("pptx.cross_slide: ")], findings


@pytest.mark.parametrize(
    ("text", "qualifiers"),
    [
        ("2025 年新增會員 2 萬人", {"new"}),
        ("2025 年會員新增 2 萬人", {"new"}),
        ("2025 年新註冊會員 2 萬人", {"new"}),
        ("2025 年新加入會員 2 萬人", {"new"}),
        ("We added 20,000 members in 2025", {"new"}),
        ("2025 new subscribers: 20,000", {"new"}),
        ("2025 年會員淨增 2 萬人", {"net change in"}),
        ("2025 net adds: 20,000 members", {"net change in"}),
        # The level reached.
        ("2025 年會員數 7 萬人", set()),
        ("Members reached 70,000 in 2025", set()),
    ],
)
def test_a_figure_for_what_a_year_added_is_not_the_level_it_reached(
    text: str, qualifiers: set[str]
) -> None:
    _, table = _read(SlideSpec("會員經營", body=text))
    assert _one(table, Metric.MEMBERS).qualifiers == frozenset(qualifiers)


NEW_MEMBERS_TABLE = SlideSpec("會員", table=(("年度", "新增會員"), ("2025", "2 萬人")))
NEW_MEMBERS_CHART = SlideSpec(
    "會員成長", chart_spec=ChartSpec("新增會員（人）", ("2024", "2025"), (15000, 20000))
)


def test_a_table_column_or_chart_series_of_new_members_is_a_flow() -> None:
    _, table = _read(NEW_MEMBERS_TABLE, NEW_MEMBERS_CHART)
    members = [f for f in table.facts if f.metric is Metric.MEMBERS]
    assert {Channel.TABLE, Channel.CHART} <= {f.channel for f in members}
    assert all(f.qualifiers == frozenset({"new"}) for f in members), members


MEMBERS_GROWTH = "2025 年會員數成長 40%\n2024 年會員數 5 萬人\n"
MEMBERS_LEVEL = SlideSpec("會員", body="2025 年會員數 7 萬人")


@pytest.mark.parametrize(
    "specs",
    [
        pytest.param([SlideSpec("會員", body=MEMBERS_GROWTH + "2025 年新增會員 2 萬人")], id="new"),
        pytest.param(
            [
                SlideSpec("會員", body="2024 年會員數 5 萬人\n2025 年會員數成長 40%"),
                SlideSpec("2025 成果", body="2025 年新增會員 2 萬人"),
            ],
            id="new-on-another-slide",
        ),
        pytest.param([SlideSpec("會員", body=MEMBERS_GROWTH + "2025 年會員淨增 2 萬人")], id="net"),
        pytest.param(
            [
                SlideSpec(
                    "Membership",
                    body="Members grew 40% in 2025\n2024 members: 50,000\n"
                    "We added 20,000 members in 2025",
                )
            ],
            id="added-en",
        ),
        pytest.param(
            [
                SlideSpec("會員", body="2025 年新增會員 3.2 萬人"),
                SlideSpec("2025 成果", body="2025 年會員淨增 2.5 萬人"),
            ],
            id="new-and-net",
        ),
        pytest.param([MEMBERS_LEVEL, NEW_MEMBERS_TABLE], id="table"),
        pytest.param([MEMBERS_LEVEL, NEW_MEMBERS_CHART], id="chart"),
        pytest.param([SlideSpec("會員", body=MEMBERS_GROWTH + "2025 年會員數 7 萬人")], id="level"),
    ],
)
def test_members_added_in_a_year_are_not_read_as_the_members_level(
    specs: list[SlideSpec], tmp_path: Path
) -> None:
    assert not _engine_findings(tmp_path, *specs)


def test_levels_and_flows_that_disagree_are_still_reported(tmp_path: Path) -> None:
    levels = SlideSpec("會員", body=MEMBERS_GROWTH + "2025 年新增會員 2 萬人\n2025 年會員數 9 萬人")
    growth = "Slide 1 states members change of 40% for 2025; the stated levels give 80%"
    assert _engine_findings(tmp_path, levels) == [f"pptx.cross_slide: {growth}"]
    flows = [
        SlideSpec("會員", body="2025 年新增會員 3.2 萬人"),
        SlideSpec("2025 成果", body="2025 年新增會員 2.5 萬人"),
    ]
    assert _engine_findings(tmp_path, *flows) == [
        "pptx.cross_slide: Slides 1 and 2 give different new members for 2025: 3.2萬 vs 2.5萬"
    ]


@pytest.mark.parametrize(
    ("text", "qualifiers"),
    [
        ("2025 年營收增加 800 萬元", {"net change in"}),
        ("2025 年營收成長了 800 萬元", {"net change in"}),
        ("2025 年營收減少 300 萬元", {"net change in"}),
        ("2025 revenue increased by NT$ 8M", {"net change in"}),
        ("2025 revenue: NT$ 38M, an increase of NT$ 8M", {"net change in"}),
        # The level reached.
        ("2025 年營收成長至 3,800 萬元", set()),
        ("2025 年營收增加到 3,800 萬元", set()),
        ("2025 年營收年增 27% 達 3,800 萬元", set()),
        ("2025 revenue grew to NT$ 38M", set()),
        ("2025 revenue increased 27% to NT$ 38M", set()),
    ],
)
def test_how_much_a_level_moved_is_not_the_level_it_reached(
    text: str, qualifiers: set[str]
) -> None:
    _, table = _read(SlideSpec("2025 results", body=text))
    last = [f for f in table.facts if f.metric is Metric.REVENUE][-1]
    assert (last.aspect, last.qualifiers) == (Aspect.LEVEL, frozenset(qualifiers))


@pytest.mark.parametrize(
    "specs",
    [
        pytest.param([COMPANY_ZH, SlideSpec("成長", body="2025 年營收增加 800 萬元")], id="zh"),
        pytest.param(
            [COMPANY_EN, SlideSpec("Growth", body="2025 revenue increased by NT$ 8M")], id="en"
        ),
        pytest.param(
            [COMPANY_ZH, SlideSpec("成長", body="2025 年營收減少 300 萬元")], id="decrease"
        ),
        pytest.param(
            [
                SlideSpec("損益", body="2025 年淨虧損 1,200 萬元"),
                SlideSpec("改善", body="2025 年虧損減少 500 萬元"),
            ],
            id="loss",
        ),
        pytest.param(
            [SlideSpec("會員", body=MEMBERS_GROWTH + "2025 年會員增加 2 萬人")], id="members"
        ),
    ],
)
def test_how_much_a_level_moved_is_not_compared_with_the_level(
    specs: list[SlideSpec], tmp_path: Path
) -> None:
    assert not _engine_findings(tmp_path, *specs)


def test_the_level_reached_after_a_change_is_still_compared(tmp_path: Path) -> None:
    reached = SlideSpec("成長", body="2025 年營收增加 800 萬元至 3,000 萬元")
    assert _engine_findings(tmp_path, COMPANY_ZH, reached) == [
        "pptx.cross_slide: Slides 1 and 2 give different revenue for 2025: 3,800萬 vs 3,000萬"
    ]


def test_short_samples_and_annualized_figures() -> None:
    _, table = _read(SlideSpec("快閃店", body="8 天快閃活動營收 96 萬元，年化 4,380 萬元"))
    sample = _one(table, Metric.REVENUE, value=Decimal(960_000))
    assert sample.period is not None
    assert sample.period.days == 8
    annual = _one(table, Metric.REVENUE, value=Decimal(43_800_000))
    assert "annualized" in annual.qualifiers


def test_slide_title_period_is_inherited() -> None:
    _, table = _read(SlideSpec("2025 各季營收", body="Q4 單季營收 1,110 萬元，創歷史新高"))
    quarter = _one(table, Metric.REVENUE)
    assert quarter.when == "Q4 2025"
    assert quarter.period is not None
    assert quarter.period.inherited
    assert table.contexts[1].year == 2025


def test_people_and_places_are_not_attached_to_other_metrics() -> None:
    _, table = _read(SlideSpec("團隊", body="營收團隊 12 人，服務 3 家門市"))
    assert [f.metric for f in table.facts] == [Metric.STORES]


@pytest.mark.parametrize(
    ("text", "power", "currency", "percent"),
    [
        ("營收（萬元）", 4, None, False),
        ("Revenue (NT$M)", 6, "TWD", False),
        ("毛利率 (%)", 0, None, True),
        ("單位：千元", 3, None, False),
        ("Figures in US$ thousands", 3, "USD", False),
    ],
)
def test_unit_hints(text: str, power: int, currency: str | None, percent: bool) -> None:
    hint = unit_hint(text)
    assert hint is not None
    assert (hint.power, hint.currency, hint.percent) == (power, currency, percent)


def test_unit_hint_ignores_other_parentheses() -> None:
    assert unit_hint("會員數 (人)") is None
    assert unit_hint("No units here") is None


def test_formatting_follows_the_deck() -> None:
    _, table = _read(SlideSpec("營運", body="2025 年營收 3,800 萬元\n毛利率 62%"))
    revenue = _one(table, Metric.REVENUE)
    margin = _one(table, Metric.GROSS_MARGIN)
    assert format_value(Decimal(8_500_000), revenue) == "850萬"
    assert format_value(Decimal("22.44"), margin) == "22.4%"
    assert plain_number(Decimal("12345.678")) == "12,345.68"
    assert plain_number(Decimal("-0.001")) == "0"


def test_huge_values_are_written_in_e_notation_and_left_unrounded() -> None:
    assert plain_number(Decimal("9E+28"), 2) == "9.000e+28"
    assert plain_number(Decimal("-1.23456E+40"), 0) == "-1.235e+40"
    assert rounded(Decimal("2.345"), 2) == Decimal("2.34")
    assert rounded(Decimal("1E+40"), 2) == Decimal("1E+40")


def test_figures_beyond_deck_size_are_not_read() -> None:
    _, table = _read(
        SlideSpec("規模", body="2025 年營收 999,999,999,999,999,999,999 億\n2025 年營收 3,800 萬")
    )
    assert [f.raw for f in table.facts] == ["3,800 萬"]


def test_document_lists_facts_and_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = SlideSpec("營運", body="2025 年營收 3,800 萬元\n毛利率 62%", notes="負債 100 萬元")
    deck, table = _read(spec)
    text = table.document()
    assert "1 | notes (not shown) | debt | actual | 2025 | 100 萬元 | 負債 100 萬元" in text
    assert table.document(limit=1).endswith("... 2 more facts not listed")
    monkeypatch.setattr(facts_module, "MAX_FACTS", 1)
    limited = extract_facts(deck, today=AUDIT_DAY)
    assert limited.truncated
    assert len(limited.facts) == 1


def test_slide_names_mention_typed_page_numbers() -> None:
    deck = read_deck(build_deck([SlideSpec("A", printed="1"), SlideSpec("B", printed="20")]))
    assert slide_name(deck, 1) == "slide 1"
    assert slide_name(deck, 2) == "slide 2 (printed page 20)"
    assert slide_name(deck, 7) == "slide 7"


def test_year_at_final_full_stop_without_header() -> None:
    _, table = _read(
        SlideSpec(
            "Financial summary",
            body="Wintercap Tools reported sales of $4.5 million for fiscal 2024.",
        )
    )
    fact = _one(table, Metric.REVENUE)
    assert fact.period is not None
    assert fact.period.year == 2024
    assert not fact.period.inherited
    assert not facts_module.analyze("Sales of $2024.55.", ()).periods
