"""Cross-slide arithmetic: repeated figures, growth rates, period sums, totals, allocations."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Basis, Finding, FindingTag, SlideAnchor, Verdict
from hulansiao.engines.pptx_forensics.cross_slide import CROSS_SLIDE, cross_slide_findings
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao_testkit.decks import ChartSpec, SlideSpec, build_deck

QUARTERS = SlideSpec(
    "2025 各季營收",
    body="Q1 營收 760 萬元\nQ2 營收 880 萬元\nQ3 營收 1,050 萬元\nQ4 營收 1,110 萬元",
)


def _audit(*specs: SlideSpec) -> list[Finding]:
    deck = read_deck(build_deck(list(specs)))
    return cross_slide_findings(deck, extract_facts(deck, today=date(2026, 12, 30)))


def _store_table(total: str) -> SlideSpec:
    return SlideSpec(
        "2025 門市營收",
        table=(
            ("門市", "2025 營收（萬元）"),
            ("松丘本店", "1,066"),
            ("河灣店", "2,734"),
            ("合計", total),
        ),
    )


def test_the_same_figure_differs_between_slides() -> None:
    (finding,) = _audit(
        SlideSpec("2025 成果", body="2025 年營收 3,800 萬元"),
        SlideSpec("財務摘要", body="2025 年營收 3,500 萬元"),
    )
    assert finding.detector == CROSS_SLIDE
    assert finding.title == "Slides 1 and 2 give different revenue for 2025: 3,800萬 vs 3,500萬"
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.INTERNAL_CONTRADICTION,
        Basis.DETERMINISTIC,
        0.9,
    )
    assert finding.tags == (FindingTag.CROSS_SLIDE_MATH,)
    assert finding.trace["values"] == ["38000000", "35000000"]
    assert [a.slide_index for a in finding.evidence if isinstance(a, SlideAnchor)] == [1, 2]


def test_stated_growth_that_the_levels_do_not_give() -> None:
    (finding,) = _audit(
        SlideSpec(
            "營收", body="2024 年營收 2,050 萬元\n2025 年營收 3,800 萬元\n2025 年營收年增 120%"
        )
    )
    assert finding.title == (
        "Slide 1 states revenue change of 120% for 2025; the stated levels give 85.4%"
    )
    assert finding.trace["computed_growth"] == 85.37
    assert "3,800萬 / 2,050萬 - 1 = 85.4%, not 120%" in finding.explanation


def test_quarters_that_do_not_add_up_to_the_year() -> None:
    (finding,) = _audit(QUARTERS, SlideSpec("年度", body="2025 年營收 3,600 萬元"))
    assert finding.title == (
        "Revenue for Q1 2025, Q2 2025, Q3 2025, Q4 2025 adds up to 3,800萬, "
        "not the 3,600萬 stated for 2025"
    )
    assert finding.trace["sum"] == "38000000"
    assert len(finding.evidence) == 5


def test_table_rows_that_do_not_add_up_to_the_total_row() -> None:
    (finding,) = _audit(_store_table("3,900"))
    assert finding.title == "Slide 1: the table rows add up to 3,800萬, not the total of 3,900萬"
    total = finding.evidence[0]
    assert isinstance(total, SlideAnchor)
    assert total.quote == "3,900"
    assert total.xpath is not None
    assert total.xpath.endswith("a:tbl/a:tr[4]/a:tc[2]")


def _table(title: str, header: tuple[str, str], *rows: tuple[str, str]) -> SlideSpec:
    return SlideSpec(title, table=(header, *rows))


def test_a_row_named_with_the_character_for_total_is_a_part() -> None:
    # 總部 is the headquarters and 總經理室 the general manager's office: rows, not totals.
    team = (("總部", "30"), ("門市", "50"), ("中央工廠", "20"))
    assert not _audit(_table("團隊配置", ("單位", "員工數"), *team))
    offices = (("總經理室", "3"), ("業務部", "12"), ("研發部", "15"))
    assert not _audit(_table("2025 人力", ("部門", "員工數"), *offices))
    assert not _audit(_table("團隊配置", ("單位", "員工數"), *team, ("合計", "100")))
    (finding,) = _audit(_table("團隊配置", ("單位", "員工數"), *team, ("合計", "90")))
    assert finding.title == "Slide 1: the table rows add up to 100, not the total of 90"


def test_subtotal_rows_are_not_summed_with_the_rows_they_add_up() -> None:
    channels = ("通路", "2025 年營收（萬元）")
    assert not _audit(
        _table(
            "2025 年各通路營收",
            channels,
            ("松丘本店", "2,000"),
            ("河灣店", "1,800"),
            ("門市小計", "3,800"),
            ("電商", "1,200"),
            ("合計", "5,000"),
        )
    )
    assert not _audit(
        _table(
            "2025 revenue by channel",
            ("Channel", "2025 revenue (NT$ M)"),
            ("Store A", "20"),
            ("Store B", "18"),
            ("Stores subtotal", "38"),
            ("Online", "12"),
            ("Total", "50"),
        )
    )
    # A subtotal may stand for rows the table does not show, so it is not dropped either.
    assert not _audit(
        _table(
            "2025 年各通路營收",
            channels,
            ("門市小計", "3,800"),
            ("電商", "1,200"),
            ("團購", "500"),
            ("合計", "5,500"),
        )
    )


def test_an_average_row_is_left_out_of_the_sum() -> None:
    def stores(total: str) -> SlideSpec:
        return _table(
            "2025 年門市營收",
            ("門市", "2025 年營收（萬元）"),
            ("松丘本店", "2,000"),
            ("河灣店", "1,800"),
            ("平均", "1,900"),
            ("合計", total),
        )

    assert not _audit(stores("3,800"))
    (finding,) = _audit(stores("3,900"))
    assert finding.title == "Slide 1: the table rows add up to 3,800萬, not the total of 3,900萬"
    assert finding.trace["rows"] == ["20000000", "18000000"]


def test_allocation_listed_one_item_per_paragraph() -> None:
    (finding,) = _audit(
        SlideSpec(
            "募資計畫",
            body="本輪募資 NT$5,000 萬\n資金用途：\n展店 60%\n中央廚房 35%\n營運週轉 15%",
        )
    )
    assert finding.title == "Slide 1: the listed shares add up to 110%"
    assert (finding.basis, finding.confidence) == (Basis.PROBABILISTIC, 0.7)
    assert finding.trace == {"shares": ["60", "35", "15"], "sum": "110"}
    assert [a.quote for a in finding.evidence if isinstance(a, SlideAnchor)] == [
        "資金用途：",
        "展店 60%",
        "中央廚房 35%",
        "營運週轉 15%",
    ]


def test_inline_allocation_and_its_end() -> None:
    (finding,) = _audit(
        SlideSpec("募資計畫", body="資金用途：展店 50%、工廠 25%、週轉 15%\n毛利率 62%")
    )
    assert finding.trace["sum"] == "90"
    assert len(finding.evidence) == 1


def test_consistent_figures_produce_nothing() -> None:
    assert not _audit(
        SlideSpec("2025 成果", body="2025 年營收 3,800 萬元"),
        SlideSpec("財務摘要", body="2025 年營收 3,800 萬元"),
    )
    assert not _audit(
        SlideSpec(
            "營收", body="2024 年營收 2,050 萬元\n2025 年營收 3,800 萬元\n2025 年營收年增 85%"
        )
    )
    assert not _audit(QUARTERS, SlideSpec("年度", body="2025 年營收 3,800 萬元"))
    assert not _audit(_store_table("3,800"))
    assert not _audit(
        SlideSpec(
            "募資計畫",
            body="資金用途：\n展店 60%\n中央廚房 25%\n營運週轉 15%\n毛利率 62%",
        )
    )
    assert not _audit(SlideSpec("營收組成", body="營收組成：\n門市成長 60%\n團購成長 80%\n其他 5%"))


def test_a_zero_level_does_not_break_the_growth_arithmetic() -> None:
    (finding,) = _audit(
        SlideSpec("2024 成果", body="2024 年營收 100 萬元"),
        SlideSpec("2025 成果", body="2025 年營收 0 萬元\n2025 年營收年增 50%"),
    )
    assert finding.title.endswith("the stated levels give -100%")
    assert finding.trace["computed_growth"] == -100.0


# A chart that states its unit nowhere (series, titles, number formats, a unit line) is drawn
# at a scale the reader cannot know: 1.2 next to "1.2 億元" is the same figure, not a conflict.
UNITLESS = SlideSpec("營收趨勢", chart_spec=ChartSpec("營收", ("2024", "2025"), (1.2, 3.8)))
STATED = SlideSpec("營運成果", body="2024 年營收 1.2 億元，2025 年營收 3.8 億元")


def test_a_chart_without_a_unit_is_not_set_against_stated_figures() -> None:
    assert not _audit(STATED, UNITLESS)
    assert not _audit(SlideSpec("Results", body="Revenue was NT$1.2 億 in 2024."), UNITLESS)


def test_a_chart_with_its_unit_in_the_series_name_is_still_compared() -> None:
    chart = SlideSpec("營收趨勢", chart_spec=ChartSpec("營收（億元）", ("2024", "2025"), (2, 3.8)))
    (finding,) = _audit(STATED, chart)
    assert finding.title == "Slides 1 and 2 give different revenue for 2024: 1.2億 vs 2億"


def test_growth_is_not_computed_across_a_chart_without_a_unit() -> None:
    chart = SlideSpec("營收趨勢", chart_spec=ChartSpec("營收", ("2025",), (1.68,)))
    assert not _audit(
        SlideSpec("營運成果", body="2024 年營收 1.2 億元\n2025 年營收年增 40%"), chart
    )


def test_a_chart_without_a_unit_still_checks_growth_against_its_own_levels() -> None:
    (finding,) = _audit(UNITLESS, SlideSpec("成長", body="2025 年營收年增 40%"))
    assert finding.title.endswith("the stated levels give 216.7%")


def test_quarters_of_a_chart_without_a_unit_are_not_summed_against_the_year() -> None:
    chart = SlideSpec(
        "2025 各季營收", chart_spec=ChartSpec("營收", ("Q1", "Q2", "Q3", "Q4"), (0.3,) * 4)
    )
    assert not _audit(chart, SlideSpec("年度", body="2025 年營收 1.2 億元"))
