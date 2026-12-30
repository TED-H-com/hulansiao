"""Cross-slide arithmetic: repeated figures, growth rates, period sums, totals, allocations."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Basis, Finding, FindingTag, SlideAnchor, Verdict
from hulansiao.engines.pptx_forensics.cross_slide import CROSS_SLIDE, cross_slide_findings
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao_testkit.decks import SlideSpec, build_deck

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
