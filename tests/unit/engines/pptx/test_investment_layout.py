"""Financial figures in text boxes, separate lines, and running page labels."""

from __future__ import annotations

from datetime import date
from io import BytesIO
from zipfile import ZipFile

import pytest
from lxml import etree
from pptx import Presentation
from pptx.util import Inches

from hulansiao.core.models import SlideAnchor
from hulansiao.engines.pptx_forensics.cross_slide import cross_slide_findings
from hulansiao.engines.pptx_forensics.deck import NS, printed_page_value, read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao.engines.pptx_forensics.lexicon import Metric
from hulansiao.engines.pptx_forensics.windows import window_findings
from hulansiao_testkit.decks import SlideSpec, build_deck

TODAY = date(2026, 12, 30)


def _boxes(*boxes: tuple[float, float, float, str]) -> bytes:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.33), Inches(7.5)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    for x, y, height, text in boxes:
        box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(3.25), Inches(height))
        box.text_frame.text = text
    stream = BytesIO()
    prs.save(stream)
    return stream.getvalue()


def test_kpis_follow_columns_even_when_drawing_order_differs() -> None:
    data = _boxes(
        (1, 4.2, 0.8, "12.4%"),
        (5, 4.2, 0.8, "17.9%"),
        (9, 4.2, 0.8, "275 萬"),
        (5, 5.05, 0.4, "店端利潤率（1–7 月）"),
        (9, 5.05, 0.4, "1–10 月平均月營收"),
        (1, 5.05, 0.4, "店端利潤率（2–8 月）"),
        (1, 5.5, 0.8, "月營收約 80 萬；原料 23.4%、租金 10.6%"),
    )
    deck = read_deck(data)
    facts = extract_facts(deck, today=TODAY)
    (finding,) = window_findings(deck, facts)
    assert finding.trace == {
        "windows": ["1-7", "1-10", "2-8"],
        "metrics": ["revenue", "store_margin"],
    }
    assert [a.quote for a in finding.evidence if isinstance(a, SlideAnchor)] == [
        "17.9%\n店端利潤率（1–7 月）",
        "275 萬\n1–10 月平均月營收",
        "12.4%\n店端利潤率（2–8 月）",
    ]
    with ZipFile(BytesIO(data)) as source:
        for anchor in finding.evidence:
            assert isinstance(anchor, SlideAnchor)
            assert anchor.xpath
            root = etree.fromstring(source.read(anchor.part))
            nodes = root.xpath(anchor.xpath, namespaces=NS)
            assert ["".join(node.itertext()) for node in nodes] == anchor.quote.splitlines()


@pytest.mark.parametrize(
    "labels",
    [
        [(9, 5.05, 0.4, "毛利率")],  # another column
        [(1, 6.5, 0.4, "毛利率")],  # too far away
        [(1, 5.05, 0.4, "毛利率"), (1, 3.75, 0.4, "門市利潤率")],  # ambiguous
    ],
)
def test_do_not_guess_a_metric_for_unrelated_boxes(
    labels: list[tuple[float, float, float, str]],
) -> None:
    deck = read_deck(_boxes((1, 4.2, 0.8, "12.4%"), *labels))
    assert not extract_facts(deck, today=TODAY).facts


@pytest.mark.parametrize("separator", ["\n", "\v"], ids=["paragraph", "line-break"])
def test_kpis_in_one_text_box_preserve_the_line_break(separator: str) -> None:
    deck = read_deck(_boxes((1, 4.2, 0.8, f"毛利率（2–8 月）{separator}38.6%")))
    (fact,) = extract_facts(deck, today=TODAY).facts
    assert fact.metric is Metric.GROSS_MARGIN
    assert fact.when == "Feb–Aug"
    assert isinstance(fact.anchor, SlideAnchor)
    assert fact.anchor.quote == "毛利率（2–8 月）\n38.6%"


def test_parentheses_must_describe_the_period_of_the_figure() -> None:
    deck = read_deck(
        build_deck([SlideSpec("財務", body="2025 年營收（較 1–7 月增加）100 萬\n2–8 月毛利率 25%")])
    )
    facts = extract_facts(deck, today=TODAY)
    assert facts.facts[0].when == "2025"
    assert not window_findings(deck, facts)


@pytest.mark.parametrize(
    "sample",
    [
        "改良五店合計交易額年增率",
        "五家門市的營運表現，分店依下列期間統計",
        "啟動西區五店",
        "五店改推早午餐，9–10 月銷售額年增 23%",
    ],
)
def test_a_store_group_does_not_contradict_the_total(sample: str) -> None:
    deck = read_deck(
        build_deck([SlideSpec("2025 年進度", body=sample), SlideSpec("規模", body="2025 年共十店")])
    )
    facts = extract_facts(deck, today=TODAY)
    assert [f.raw for f in facts.facts if f.metric is Metric.STORES] == ["十店"]
    assert not cross_slide_findings(deck, facts)


def test_explicit_store_counts_remain_comparable() -> None:
    deck = read_deck(
        build_deck(
            [SlideSpec("2025 年", body="門市數 5 家"), SlideSpec("規模", body="2025 年共十店")]
        )
    )
    (finding,) = cross_slide_findings(deck, extract_facts(deck, today=TODAY))
    assert finding.trace["metric"] == "stores"
    assert finding.trace["values"] == ["5", "10"]


def test_printed_page_labels_and_ambiguous_edge_text() -> None:
    assert printed_page_value("營運說明｜第 １２ 頁／共 １９ 頁", explicit=True) == 12
    assert printed_page_value("Investor update | Page 08 of 19", explicit=True) == 8
    assert printed_page_value("１２／１９") == 12
    assert printed_page_value("１２／１９", explicit=True) is None
    for text in ("2025", "19 / 12", "-42", "第 0 頁", "3 萬", "Q2 | 15%"):
        assert printed_page_value(text) is None
