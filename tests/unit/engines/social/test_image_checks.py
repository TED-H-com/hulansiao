"""Image checks: dashboards that label their own figures as demo data, and box-stuffed charts."""

from __future__ import annotations

import pytest

from hulansiao.core.models import (
    Basis,
    FindingTag,
    ImageRegionAnchor,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.ports import OcrToken
from hulansiao.engines.social_guru.image_checks import (
    badge_findings,
    box_stuffing_findings,
    gap,
    staffed_boxes,
)
from hulansiao.engines.social_guru.lexicon import badge_kind
from hulansiao_testkit import guru

token = guru.token

_CARD = [
    token("上月營收", 100, 100, 120, 26),
    token("示意 (Demo)", 230, 100, 120, 28),
    token("NT$1,280,000", 100, 140, 300, 56),
]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("示意", "badge"),
        ("示意 (Demo)", "badge"),
        ("【範例】", "badge"),
        ("Sample Data", "badge"),
        ("測試資料", "badge"),
        ("PLACEHOLDER", "badge"),
        ("Lorem ipsum dolor sit amet", "lorem"),
        ("Demo Day 2026", None),
        ("營收 NT$1,280,000", None),
    ],
)
def test_badge_wording(text: str, kind: str | None) -> None:
    assert badge_kind(text) == kind


def test_gap_between_boxes() -> None:
    assert gap((0, 0, 10, 10), (5, 5, 10, 10)) == 0
    assert gap((0, 0, 10, 10), (13, 0, 5, 5)) == 3
    assert gap((0, 0, 10, 10), (13, 14, 5, 5)) == 5


def test_badged_figure_repeated_in_the_post() -> None:
    view = guru.view(
        guru.post("上個月營收 NT$1,280,000，全部由 AI 完成。", stills=[guru.still(_CARD)])
    )
    (finding,) = badge_findings(view)
    assert finding.title == "Post states a figure its own image labels “示意 (Demo)”"
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.confidence == 0.92
    assert finding.claim.impact is ImpactTier.QUANTITATIVE_METRIC
    assert finding.tags == (FindingTag.SELF_INCRIMINATING_BADGE,)
    badge, kpi, text = finding.evidence
    assert badge == ImageRegionAnchor(
        image_id="image-1", bbox=(230, 100, 120, 28), quote="示意 (Demo)"
    )
    assert kpi == ImageRegionAnchor(
        image_id="image-1", bbox=(100, 100, 300, 96), quote="上月營收 NT$1,280,000"
    )
    assert isinstance(text, TextSpanAnchor)
    assert text.quote == "上個月營收 NT$1,280,000，全部由 AI 完成。"
    assert finding.trace["repeated_value"] == "NT$1,280,000"


def test_badged_figure_only_in_the_image() -> None:
    view = guru.view(guru.post("我們的 AI 團隊很努力", stills=[guru.still(_CARD)]))
    (finding,) = badge_findings(view)
    assert finding.title == "Dashboard figure labelled “示意 (Demo)” in the image"
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.confidence == 0.85
    assert len(finding.evidence) == 2
    assert finding.claim.text == "上月營收 NT$1,280,000"


def test_badge_far_from_any_figure() -> None:
    tokens = [token("上月營收 NT$1,280,000", 100, 100, 300, 40), token("示意", 1400, 800, 60, 28)]
    assert badge_findings(guru.view(guru.post(stills=[guru.still(tokens)]))) == []


def test_each_figure_belongs_to_its_nearest_badge() -> None:
    tokens = [
        token("營收 NT$900,000", 100, 100, 300, 40),
        token("示意", 420, 100, 60, 28),
        token("滿意度 98%", 100, 170, 300, 40),
        token("Sample", 420, 170, 90, 28),
    ]
    findings = badge_findings(guru.view(guru.post(stills=[guru.still(tokens)])))
    assert [(f.trace["badge"], f.trace["kpi"]) for f in findings] == [
        ("示意", "營收 NT$900,000"),
        ("Sample", "滿意度 98%"),
    ]


def test_figure_and_badge_read_as_one_token() -> None:
    tokens = [token("本月營收 NT$520,000 (示意)", 100, 100, 400, 40)]
    (finding,) = badge_findings(guru.view(guru.post(stills=[guru.still(tokens)])))
    assert finding.title == "Dashboard figure labelled “(示意)” in the image"
    assert finding.evidence == (
        ImageRegionAnchor(
            image_id="image-1", bbox=(100, 100, 400, 40), quote="本月營收 NT$520,000 (示意)"
        ),
    )


def test_lorem_ipsum_in_an_image() -> None:
    tokens = [token("Lorem ipsum dolor sit amet", 10, 10, 300, 20, score=0.9)]
    (finding,) = badge_findings(guru.view(guru.post(stills=[guru.still(tokens)])))
    assert finding.title == "Placeholder text (lorem ipsum) in a post image"
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence == 0.7
    assert finding.claim.impact is ImpactTier.SUPPORTING_DETAIL


# --------------------------------------------------------------------------- box-stuffing


def _chart(products: list[tuple[str, str]]) -> list[OcrToken]:
    tokens = [token("AI 員工組織圖", 100, 0, 300, 40)]
    for column, (role, product) in enumerate(products):
        x = 100 + 200 * column
        tokens += [token(role, x, 100, 100, 28), token(product, x, 132, 100, 28)]
    return tokens


_FOUR = [("工程部", "Jules"), ("行銷部", "ChatGPT"), ("客服部", "Claude"), ("研究部", "Perplexity")]


def test_org_chart_filled_with_products() -> None:
    view = guru.view(guru.post("我們的組織", stills=[guru.still(_chart(_FOUR))]))
    (finding,) = box_stuffing_findings(view)
    assert finding.title == "4 org-chart roles filled with 4 AI products"
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.confidence == 0.6
    assert finding.tags == (FindingTag.BOX_STUFFING,)
    assert finding.claim.text == "工程部 Jules; 行銷部 ChatGPT; 客服部 Claude; 研究部 Perplexity"
    first = finding.evidence[0]
    assert first == ImageRegionAnchor(
        image_id="image-1", bbox=(100, 100, 100, 60), quote="工程部 Jules"
    )
    assert finding.trace["tools"] == ["jules", "chatgpt", "claude", "perplexity"]


def test_three_products_are_not_box_stuffing() -> None:
    view = guru.view(guru.post("我們的組織", stills=[guru.still(_chart(_FOUR[:3]))]))
    assert box_stuffing_findings(view) == []


def test_linked_work_answers_box_stuffing() -> None:
    post = guru.post(
        "我們的組織",
        links=["https://github.com/yam-planet-fictional/agents"],
        stills=[guru.still(_chart(_FOUR))],
    )
    assert box_stuffing_findings(guru.view(post)) == []
    assert guru.view(post).artifacts == ("https://github.com/yam-planet-fictional/agents",)


def test_funnel_links_are_not_work() -> None:
    post = guru.post(
        "我們的組織", links=["https://lin.ee/fictional"], stills=[guru.still(_chart(_FOUR))]
    )
    assert len(box_stuffing_findings(guru.view(post))) == 1


def test_one_box_holding_several_products_is_one_role() -> None:
    products = [*_FOUR[:3], ("自動化部", "n8n · Make · Zapier")]
    (finding,) = box_stuffing_findings(guru.view(guru.post(stills=[guru.still(_chart(products))])))
    assert finding.title == "4 org-chart roles filled with 6 AI products"
    assert finding.confidence == 0.66
    assert len(finding.evidence) == 4


def test_staffing_lines_in_the_post_text() -> None:
    text = "\n".join(
        [
            "我們是 5 個 AI 員工的公司：",
            "・工程部：Jules",
            "・行銷部：ChatGPT",
            "・客服部：Claude",
            "・研究部：Perplexity",
        ]
    )
    view = guru.view(guru.post(text))
    boxes = staffed_boxes(view)
    assert [(box.entry.id, box.label) for box in boxes] == [
        ("jules", "・工程部：Jules"),
        ("chatgpt", "・行銷部：ChatGPT"),
        ("claude", "・客服部：Claude"),
        ("perplexity", "・研究部：Perplexity"),
    ]
    anchor = boxes[0].anchor
    assert isinstance(anchor, TextSpanAnchor)
    assert text[anchor.start : anchor.end] == "・工程部：Jules"
    assert len(box_stuffing_findings(view)) == 1


def test_common_names_in_a_post_without_ai_context() -> None:
    text = "・工程部：Jules\n・客服部：Claude\n・研究部：Devin\n・業務部：Manus"
    assert staffed_boxes(guru.view(guru.post(text))) == []
