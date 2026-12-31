"""Evidence for operating models, monthly targets and growth after expansion."""

from datetime import date

import pytest

from hulansiao.core.models import SlideAnchor
from hulansiao.engines.pptx_forensics.benchmark import benchmark_findings
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao.engines.pptx_forensics.same_store import same_store_findings
from hulansiao_testkit.decks import SlideSpec, build_deck

TODAY = date(2026, 12, 30)
HEADER = ("門店", "經營模式", "月營收目標")
MODEL = "春露茶屋｜雪溪\n18.3%\n門市利潤率\n月營收約 80 萬；食材 28%"
TARGET = ("月谷分店", "春露茶屋雪溪店模式", "200 萬元")


def test_explicit_model_in_target_row_refers_to_another_slide() -> None:
    deck = read_deck(
        build_deck(
            [
                SlideSpec("門市比較", body=MODEL + "\nSnow Garden｜北湖\n月均營收 70 萬"),
                SlideSpec(
                    "展店", table=(HEADER, TARGET, ("光野分店", "Snow Garden 模式", "140 萬元"))
                ),
            ]
        )
    )
    first, second = benchmark_findings(deck, extract_facts(deck, today=TODAY))
    assert [f.trace["ratio"] for f in (first, second)] == [2.5, 2.0]
    assert first.trace["target"] == "2000000"
    assert first.trace["reference"] == "800000"
    assert first.claim.anchors == first.evidence[:1]
    assert [a.quote for a in first.evidence if isinstance(a, SlideAnchor)] == [
        " | ".join(TARGET),
        " | ".join(HEADER),
        "春露茶屋｜雪溪",
        "月營收約 80 萬；食材 28%",
    ]
    assert all(isinstance(a, SlideAnchor) and a.xpath for a in first.evidence)
    assert [a.slide_index for a in first.evidence if isinstance(a, SlideAnchor)] == [2, 2, 1, 1]


@pytest.mark.parametrize(
    ("body", "heading", "row"),
    [
        (MODEL, HEADER, ("月谷分店", "春露茶屋雪溪店模式", "105 萬元")),
        (MODEL, HEADER, ("月谷分店", "春露茶屋雪溪店模式", "200 萬港元")),
        (MODEL, HEADER, ("月谷分店", "未指定模式", "200 萬元")),
        (MODEL, ("門店", "經營模式", "年營收目標"), TARGET),
        (MODEL.replace("80 萬", "80 萬至 150 萬"), HEADER, TARGET),
        (MODEL.replace("月營收", "月營收目標"), HEADER, TARGET),
        (
            MODEL + "\n春露茶屋｜西谷\n月均營收 130 萬至 180 萬",
            HEADER,
            ("月谷分店", "春露茶屋模式", "200 萬元"),
        ),
        (MODEL.replace("80 萬", "80 萬，才達損益兩平"), HEADER, TARGET),
        (
            MODEL + "\n春露茶屋｜西谷\n月均營收 200 萬",
            HEADER,
            ("月谷分店", "春露茶屋模式", "200 萬元"),
        ),
    ],
)
def test_no_comparison_if_unclear_or_below_threshold(
    body: str, heading: tuple[str, ...], row: tuple[str, ...]
) -> None:
    deck = read_deck(
        build_deck([SlideSpec("基準", body=body), SlideSpec("計畫", table=(heading, row))])
    )
    assert not benchmark_findings(deck, extract_facts(deck, today=TODAY))


NOTES = "林野店開幕後，舊店月均由 80.5 萬降至 42 萬，兩店合計仍年增 65%。"


def test_notes_compare_monthly_levels_without_inferring_a_same_store_rate() -> None:
    deck = read_deck(build_deck([SlideSpec("東區交易額年增 65%", notes=NOTES)]))
    (finding,) = same_store_findings(deck, extract_facts(deck, today=TODAY))
    assert finding.trace["monthly_change_percent"] == -47.8
    assert "same_store_change" not in finding.trace
    assert [a.part for a in finding.evidence if isinstance(a, SlideAnchor)] == [
        deck.slides[0].part,
        deck.slides[0].notes_part,
    ]
    assert isinstance(finding.evidence[1], SlideAnchor)
    assert finding.evidence[1].quote == NOTES
    assert finding.claim.anchors == finding.evidence[:1]


@pytest.mark.parametrize(
    "notes",
    [
        "",
        NOTES.replace("65%", "45%"),
        NOTES.replace("開幕", "裝修"),
        NOTES.replace("開幕", "尚未開幕"),
        NOTES.replace("65%", "65%～80%"),
        NOTES.replace("42 萬", "85 萬"),
        NOTES.replace("兩店合計", "另一區"),
        NOTES.replace("月均", "成本"),
    ],
)
def test_the_notes_must_link_the_drop_to_the_headline_growth(notes: str) -> None:
    deck = read_deck(build_deck([SlideSpec("東區交易額年增 65%", notes=notes)]))
    assert not same_store_findings(deck, extract_facts(deck, today=TODAY))


@pytest.mark.parametrize("change", ["人力成本", "租金", "虧損"])
def test_a_lower_expense_does_not_indicate_a_drop_in_sales(change: str) -> None:
    notes = NOTES.replace("月均", change + "月均")
    deck = read_deck(build_deck([SlideSpec("交易額年增 65%", notes=notes)]))
    assert not same_store_findings(deck, extract_facts(deck, today=TODAY))


@pytest.mark.parametrize("headline", ["預計交易額年增 65%", "交易額年增 65% 至 90%"])
def test_estimates_and_ranges_are_not_realized_growth(headline: str) -> None:
    deck = read_deck(build_deck([SlideSpec(headline, notes=NOTES)]))
    assert not same_store_findings(deck, extract_facts(deck, today=TODAY))


def test_hidden_slides_are_excluded_from_visible_comparisons() -> None:
    deck = read_deck(
        build_deck(
            [
                SlideSpec("交易額年增 65%", notes=NOTES, hidden=True),
                SlideSpec("門店", body=MODEL, hidden=True),
                SlideSpec("展店", table=(HEADER, TARGET)),
            ]
        )
    )
    facts = extract_facts(deck, today=TODAY)
    assert not same_store_findings(deck, facts)
    assert not benchmark_findings(deck, facts)


def test_the_high_end_of_a_range_is_not_a_point_target() -> None:
    deck = read_deck(
        build_deck(
            [
                SlideSpec(
                    "展店規劃",
                    body="新店首年目標月營收 105 萬至 210 萬\n對標門市：雪溪店月營收 80 萬元",
                )
            ]
        )
    )
    assert not benchmark_findings(deck, extract_facts(deck, today=TODAY))
