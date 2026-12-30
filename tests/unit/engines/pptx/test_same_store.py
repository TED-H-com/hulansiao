"""Same-store illusion: headline growth from added stores while comparable sales fall."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Basis, Finding, FindingTag, SlideAnchor, Verdict
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao.engines.pptx_forensics.same_store import SAME_STORE, same_store_findings
from hulansiao_testkit.decks import SlideSpec, build_deck

STORES = SlideSpec(
    "附錄：門市明細",
    table=(
        ("門市", "狀態", "2025 同店營收 YoY"),
        ("松丘本店", "營運中", "-48%"),
        ("河灣店", "營運中", "新店"),
    ),
)


def _audit(*specs: SlideSpec) -> list[Finding]:
    deck = read_deck(build_deck(list(specs)))
    return same_store_findings(deck, extract_facts(deck, today=date(2026, 12, 30)))


def test_growth_from_an_added_store_with_the_arithmetic() -> None:
    (finding,) = _audit(
        SlideSpec(
            "2025 年營收成長",
            body="2024 年營收 2,050 萬元 → 2025 年 3,800 萬元（年增 85%）\n門市數 1 → 2 家",
        ),
        STORES,
    )
    assert finding.detector == SAME_STORE
    assert finding.title == (
        "Slide 1: revenue up 85% while stores went 1 → 2 and same-store sales were -48%"
    )
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.CHERRY_PICKED,
        Basis.DETERMINISTIC,
        0.9,
    )
    assert finding.tags == (FindingTag.SAME_STORE_ILLUSION,)
    assert finding.trace["same_store_revenue"] == "10660000"
    assert finding.trace["added_store_revenue"] == "27340000"
    assert finding.trace["added_share_percent"] == 71.9
    assert finding.trace["per_store_change_percent"] == -7.3
    assert "about 1,066萬 (2,050萬 × (1 - 48%))" in finding.explanation
    assert "about 2,734萬 (71.9% of 2025 revenue) came from the added stores" in (
        finding.explanation
    )
    assert "for 松丘本店" in finding.explanation
    table_cells = [
        a.xpath
        for a in finding.evidence
        if isinstance(a, SlideAnchor) and a.xpath and "a:tbl" in a.xpath
    ]
    assert table_cells == [
        "/p:sld/p:cSld/p:spTree/p:graphicFrame/a:graphic/a:graphicData/a:tbl/a:tr[2]/a:tc[3]"
    ]


def test_all_three_on_one_slide_without_levels() -> None:
    (finding,) = _audit(
        SlideSpec("2025 年營收成長", body="2025 年營收年增 85%\n門市數 1 → 2 家\n同店營收 -48%")
    )
    assert finding.confidence == 0.85
    assert "revenue_before" not in finding.trace
    assert len(finding.evidence) == 3


def test_store_counts_for_consecutive_years_on_another_slide() -> None:
    (finding,) = _audit(
        SlideSpec("2025 年營收成長", body="2025 年營收年增 85%"),
        SlideSpec("門市", body="2024 年門市 1 家\n2025 年門市 2 家\n2025 年同店營收 -48%"),
    )
    assert (finding.trace["stores_before"], finding.trace["stores_after"]) == ("1", "2")


def test_a_decline_from_another_year_is_not_set_against_this_years_growth() -> None:
    growth = (
        "2025 年營收成長 40%\n門市數 2024 年 3 家 → 2025 年 5 家\n"
        "營收 2024 年 5,000 萬元，2025 年 7,000 萬元"
    )
    history = "2022 年疫情期間同店銷售 -12%，2023 年起恢復成長"
    # Same-store sales grew in 2025; the 2022 dip is history, on a slide or in the notes.
    grew = SlideSpec("2025 年營運成果", body=f"{growth}\n2025 年同店銷售成長 8%")
    assert not _audit(grew, SlideSpec("公司沿革", body=history))
    assert not _audit(grew, SlideSpec("公司沿革", body="2019 年成立", notes=history))
    # With no same-store figure for 2025, a dated or undated decline from the past says nothing.
    unstated = SlideSpec("2025 年營運成果", body=growth)
    assert not _audit(unstated, SlideSpec("公司沿革", body=history))
    assert not _audit(unstated, SlideSpec("公司沿革", body="疫情期間同店銷售 -12%"))


def test_an_undated_claim_is_only_set_against_an_undated_decline() -> None:
    growth = SlideSpec("營運成果", body="營收年增 85%\n門市數 1 → 2 家")
    assert not _audit(growth, SlideSpec("公司沿革", body="2022 年第一季同店銷售 -12%"))
    assert not _audit(growth, SlideSpec("公司沿革", body="去年同店銷售 -12%"))
    (finding,) = _audit(SlideSpec("營運成果", body="營收年增 85%\n門市數 1 → 2 家\n同店營收 -48%"))
    assert finding.trace["same_store_change"] == "-48"


def test_a_quarters_growth_is_set_against_the_same_quarters_decline() -> None:
    growth = "Q3 營收年增 85%\n門市數 1 → 2 家"
    (finding,) = _audit(SlideSpec("營運成果", body=f"{growth}\nQ3 同店營收 -48%"))
    assert finding.trace["same_store_change"] == "-48"
    assert not _audit(SlideSpec("營運成果", body=f"{growth}\nQ1 同店營收 -48%"))
    assert not _audit(SlideSpec("營運成果", body=growth), SlideSpec("門市", body="同店營收 -48%"))


def test_a_same_store_gain_for_the_year_means_the_base_did_not_shrink() -> None:
    growth = "2024 年營收 2,050 萬元 → 2025 年 3,800 萬元（年增 85%）\n門市數 2 → 3 家"
    stores = SlideSpec(
        "附錄：門市明細",
        table=(
            ("門市", "狀態", "2025 同店營收 YoY"),
            ("松丘本店", "營運中", "-8%"),
            ("霧橋店", "營運中", "+15%"),
            ("河灣店", "營運中", "新店"),
        ),
    )
    # One comparable store fell and the other grew, so the base as a whole may not have shrunk.
    assert not _audit(SlideSpec("2025 年營收成長", body=growth), stores)
    overall = SlideSpec("2025 年營收成長", body=f"{growth}\n2025 年同店營收成長 4%")
    assert not _audit(overall, stores)
    # A company-wide decline speaks for the comparable base even when one store grew.
    overall = SlideSpec("2025 年營收成長", body=f"{growth}\n2025 年同店營收 -6%")
    (finding,) = _audit(overall, stores)
    assert finding.trace["same_store_change"] == "-6"


def test_no_finding_without_added_stores_or_a_decline() -> None:
    assert not _audit(
        SlideSpec("2025 年營收成長", body="2025 年營收年增 85%\n門市數 3 → 2 家\n同店營收 -48%")
    )
    assert not _audit(
        SlideSpec("2025 年營收成長", body="2025 年營收年增 85%\n門市數 1 → 2 家\n同店營收 +12%")
    )
    assert not _audit(
        SlideSpec("2025 年營收成長", body="2025 年營收年增 85%\n門市數 2 家\n同店營收 -48%")
    )
