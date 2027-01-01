"""Inline comparisons preserve page or slide evidence even without dated facts."""

from pathlib import Path

import pytest

from hulansiao.browser import audit_pptx
from hulansiao.core.models import (
    AuditReport,
    Basis,
    Finding,
    SlideAnchor,
    StageStatus,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics.change import change_findings
from hulansiao.engines.proportions import ProportionSource
from hulansiao_testkit.decks import SlideSpec, build_deck
from hulansiao_testkit.pdfs import text_pdf


def _check(text: str, *, include_verified: bool = False) -> list[Finding]:
    def anchor(start: int, end: int) -> TextSpanAnchor:
        return TextSpanAnchor(document="deck", start=start, end=end, quote=text[start:end])

    return change_findings([ProportionSource(text, anchor)], include_verified=include_verified)


@pytest.mark.parametrize(
    ("claim", "stated", "computed"),
    [
        ("由 2,000 筆降至 1,800 筆，減少了40%", "-40", "-10"),
        ("從１００萬增加至１２０萬，成長率５０％", "50", "20"),
        ("從100萬元增加至120萬元,成⻑率50%", "50", "20"),
        ("从100万增加至120万,增⻓率50%", "50", "20"),
        ("從新台幣120元降至新台幣90元（降幅為70%）", "-70", "-25"),
        ("rose by 60% from $100 to $120", "60", "20"),
        ("fell 10% from 80 to 60", "-10", "-25"),
        ("rose from 100 to 120, a 50% increase", "50", "20"),
        ("從1,000萬元上升至1,020萬元，成長幅度達30%", "30", "2"),
        ("fell from 80 million users to 60 million users (10% decline)", "-10", "-25"),
        ("grew from 1,000 users to 1,100 users, up 50%", "50", "10"),
        ("increased from USD 12.50 to USD 15.00 (an increase of 50%)", "50", "20"),
        ("grew by 15% from $1.00 million to $2.00 million", "15", "100"),
    ],
)
def test_rate_and_original_offsets(claim: str, stated: str, computed: str) -> None:
    text = f"數據，{claim}。"
    (finding,) = _check(text)
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.trace["reason"] == "rate"
    assert finding.trace["computed_change_percent"] == computed
    assert finding.trace["stated_change_percent"] == stated
    (anchor,) = finding.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert finding.claim.anchors == finding.evidence
    assert anchor.quote == finding.claim.text == text[anchor.start : anchor.end] == claim


@pytest.mark.parametrize(
    "claim",
    [
        "人數從250人下降到300人。",
        "轉換率由8.5%升至5.0%。",
        "Sales rose from 500 to 390.",
        "Sales decreased from 0 to 200.",
        "Orders dropped from 1,000 to 2,000 in December.",
    ],
)
def test_direction(claim: str) -> None:
    (finding,) = _check(claim)
    assert finding.trace["reason"] == "direction"


@pytest.mark.parametrize(
    "claim",
    [
        "從100人增至120人，增幅20%。",
        "人數由300人增至500人，增幅66.7%。",
        "市佔率從10%升至20%，成長10%。",
        "市佔率從10%升至20%，成長10個百分點。",
        "Sales fell by 25% from 120 to 90.",
        "Sales grew by 12% from 100 to 110.",
        "Sales grew by 70% from $1 million to $2 million.",
        "Sales grew by 70% from 0 to 20.",
        "Sales grew from 100 to 70 million.",
        "Sales grew from 100 to 70in.",
        "Sales grew from 10 to 13, an increase of 30%.",
        "Sales grew from 100 to 120, a 50% increase in costs.",
        "Sales fell from $1 million to $800,000.",
        "Sales dropped from USD 20 to TWD 160.",
        "營業額由1億元跌至9000萬元。",
        "基金從100萬元增加至120萬元,成⻑率20%。",
        "營業額從100萬增至20億。",
        "本月由250筆降至500人。",
        "用戶由20人漲到10人次。",
        "從100增加到80萬元。",
        "從100降至200-300。",
        "從100升至-20。",
        "從100升至約20。",
        "由100降至200人/天。",
        "從100人增至70人/月。",
        "由100人增加至90人以上。",
        "Entries fell from 2020 to 2025.",
        "Entries fell from 2020-01-01 to 2025-01-01.",
        "排名從10升至5。",
        "Rank rose from 10 to 5.",
        "It never rose from 100 to 80.",
        "Sales rose from 100 to 80?",
        "業績未從100增加至80。",
        "CAGR rose by 10% from 100 to 160.",
        "From 100 to 200, annualized growth was 14%.",
        "Orders grew by 15% from 100 to 150, YoY.",
        "業績從100成長至150，年增10%。",
        "業績從100成長至150，增幅10%（年化）。",
        "Sales grew by 15% from 100 to 150 on an adjusted basis.",
        "Sales grew by 15% from 100 to 150, adjusted for inflation.",
        "Sales grew by 15% from 100 to 150 per year.",
        "Sales fell from 1,000 to 1,20.",
        "Sales grew from 10\nto 5.",
        "Sales rose from " + "9" * 10_000 + " to 30.",
        "從" + " " * 10_000 + "100下降至200。",
    ],
)
def test_ignore_rounding_and_ambiguous_or_unlinked_comparisons(claim: str) -> None:
    assert not _check(claim)


def test_repeated_captions_and_limit() -> None:
    claim = "Sales rose from 100 to 80."
    more = [f"Sales rose from {i} to 80." for i in range(101, 110)]
    findings = _check(" ".join([claim, claim, *more]))
    assert len(findings) == 5
    assert [f.trace["before"] for f in findings] == ["100", "101", "102", "103", "104"]
    assert findings[-1].trace["limit_reached"]


def test_visible_slide_only_and_hidden_material(tmp_path: Path) -> None:
    claim = "從１００萬增加至１２０萬，成長率５０％"
    data = build_deck(
        [
            SlideSpec("營運", body=f"營收{claim}。", notes="從50人下降至80人。"),
            SlideSpec("草稿", body="從120人增至80人。", hidden=True),
        ]
    )
    result = PptxEngine().analyze_bytes(data, "report.pptx", EngineContext(workdir=tmp_path))
    assert result.material is not None
    assert [d.doc_id for d in result.material.documents if d.hidden] == ["slide-2"]
    (finding,) = [f for f in result.findings if f.detector == "pptx.change"]
    (anchor,) = finding.evidence
    assert isinstance(anchor, SlideAnchor)
    assert anchor.part == "ppt/slides/slide1.xml"
    assert anchor.slide_index == 1
    assert anchor.xpath
    assert anchor.quote == claim


def test_browser_pdf_page_and_offset() -> None:
    claim = "fell by 12% from $100 to $50"
    lines = ["Quarterly sales", f"Revenue {claim}."]
    data = text_pdf([["Operating report"], lines])
    report = AuditReport.model_validate_json(audit_pptx(data, "report.pdf")["json"])
    (stage,) = [s for s in report.stages if s.name == "pptx.change"]
    assert stage.status is StageStatus.RAN
    assert stage.detail == "1 finding"
    (finding,) = [f for f in report.findings if f.detector == "pptx.change"]
    (anchor,) = finding.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.document == "report.pdf"
    assert anchor.page == 2
    assert "\n".join(lines)[anchor.start : anchor.end] == anchor.quote == claim


@pytest.mark.parametrize(
    ("claim", "computed", "expected"),
    [
        ("年度出貨量從 2024 年的 360 件增至 2025 年的 450 件，年增率為 20%。", "25", False),
        ("訂單由２０２２年的１００筆減至２０２３年的８０筆，年減２０％。", "-20", True),
        (
            "Orders rose from 125 in 2024 to 150 in 2025, a year-over-year increase of 20%.",
            "20",
            True,
        ),
        ("Sales fell from $400 in 2020 to $300 in 2021, a YoY decline of 10%.", "-25", False),
        ("Sales grew from 90 units in 2023 to 120 units in 2024, up 33.3%.", "33.333333", True),
    ],
)
def test_year_over_year_preserves_both_periods_and_rate(
    tmp_path: Path, claim: str, computed: str, expected: bool
) -> None:
    deck = build_deck([SlideSpec("Results", body=claim)])
    result = PptxEngine().analyze_bytes(deck, "report.pptx", EngineContext(workdir=tmp_path))
    (item,) = (*result.findings, *result.verifications)
    assert item.detector == "pptx.change"
    assert item.trace["computed"] == computed
    assert (item.verdict == Verdict.VERIFIED) == expected
    (anchor,) = item.evidence
    assert isinstance(anchor, SlideAnchor)
    assert claim.rstrip("。.").endswith(anchor.quote)
    assert anchor.quote == item.claim.text
    assert any(prefix in anchor.quote for prefix in ("從", "由", "from"))


@pytest.mark.parametrize(
    "claim",
    [
        "從2024年的360件增至2026年的450件，年增率為20%。",
        "從2025年的360件增至2024年的450件，年增率為20%。",
        "從2024年的360件增至2025年的450箱，年增率為20%。",
        "從2024年的360件增至2025年的450件，年增率為20%（調整後）。",
        "從2024年的360件增至2025年的450件，年減率為20%。",
        "從2024年的360件增至2025年的450件，營收年增率為20%。",
        "Sales rose from 125 in 2021 to 150 in 2021, a YoY increase of 45%.",
        "Sales rose from 125 in 2021 to 150 in 2023, a YoY increase of 45%.",
        "Sales rose from 125 to 150 in 2025, a YoY increase of 45%.",
        "Sales rose from 125 in 2021 to 150, a YoY increase of 45%.",
        "Sales rose from 125 in 2021 to 150 in 2022, a YoY increase of 45% in orders.",
        "Adjusted sales rose from 125 in 2021 to 150 in 2022, a YoY increase of 45%.",
        "Sales rose from 125 in 2021 to 150 in 2022, a YoY increase of 45% (adjusted).",
        "Sales rose from 0 in 2021 to 150 in 2022, a YoY increase of 45%.",
        "Sales rose from $1 million in 2021 to $2 million in 2022, a YoY increase of 65%.",
        "Sales rose from 125 in 2021 to 150 in 2022, a YoY increase of 21%.",
    ],
)
def test_year_over_year_skips_uncertain_or_unlinked_rates(claim: str) -> None:
    assert not _check(claim, include_verified=True)
