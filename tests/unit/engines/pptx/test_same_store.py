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
