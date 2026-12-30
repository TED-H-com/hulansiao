"""Deleted-slide ghost detector and hidden slides."""

from __future__ import annotations

from pathlib import Path

from hulansiao.core.models import (
    Basis,
    FindingTag,
    ImpactTier,
    ReportLabel,
    Severity,
    SlideAnchor,
    Verdict,
)
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.pagination import (
    analyze_numbering,
    hidden_slide_findings,
    pagination_findings,
)
from hulansiao_testkit.decks import SlideSpec, build_deck, numbered


def test_jump_15_to_20_reports_pages_16_to_19() -> None:
    deck = read_deck(build_deck(numbered(20, skip=range(16, 20))))
    findings = pagination_findings(deck)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.title == "Printed page numbers jump 15 → 20: pages 16–19 missing"
    assert finding.verdict is Verdict.CHERRY_PICKED
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.confidence == 0.95
    assert finding.confirmed
    assert finding.severity is Severity.CRITICAL
    assert finding.claim.impact is ImpactTier.QUANTITATIVE_METRIC
    assert set(finding.tags) == {FindingTag.DELETED_SLIDES, FindingTag.CRITICAL_OMISSION}
    assert finding.trace["missing_pages"] == [16, 17, 18, 19]
    anchors = [a for a in finding.evidence if isinstance(a, SlideAnchor)]
    assert [(a.slide_index, a.printed_number) for a in anchors] == [(15, "15"), (16, "20")]
    assert all(a.xpath for a in anchors)


def test_single_missing_page_is_not_a_critical_omission() -> None:
    deck = read_deck(build_deck(numbered(8, skip=[5])))
    (finding,) = pagination_findings(deck)
    assert finding.title.endswith("page 5 missing")
    assert set(finding.tags) == {FindingTag.DELETED_SLIDES}
    assert finding.claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert finding.severity is Severity.MEDIUM


def test_unnumbered_slides_in_between_are_not_gaps() -> None:
    specs = numbered(6)
    specs[2] = SlideSpec("Section break")
    deck = read_deck(build_deck(specs))
    numbering = analyze_numbering(deck)
    assert numbering.gaps == ()
    assert numbering.consistent_steps == numbering.steps == 4
    assert pagination_findings(deck) == []


def test_irregular_numbering_lowers_confidence() -> None:
    deck = read_deck(build_deck([SlideSpec("A", printed="3"), SlideSpec("B", printed="9")]))
    (finding,) = pagination_findings(deck)
    assert finding.confidence == 0.7
    assert not finding.confirmed


def test_slide_number_fields_never_count_as_gaps() -> None:
    specs = [SlideSpec("A", slidenum_field="1"), SlideSpec("B", slidenum_field="7")]
    assert pagination_findings(read_deck(build_deck(specs))) == []


def test_hidden_slides_are_reported_as_withheld_content() -> None:
    deck = read_deck(
        build_deck(
            [
                SlideSpec("Visible"),
                SlideSpec("Real numbers", body="同店營收 -48%", hidden=True, notes="do not show"),
                SlideSpec("Thanks", body="Questions", hidden=True),
            ]
        )
    )
    with_numbers, without = hidden_slide_findings(deck)
    assert with_numbers.basis is Basis.PROBABILISTIC
    assert with_numbers.confidence == 0.6
    assert with_numbers.severity is Severity.MEDIUM
    assert FindingTag.HIDDEN_CONTENT in with_numbers.tags
    assert with_numbers.trace["notes"] == "do not show"
    assert without.confidence == 0.4
    assert without.severity is Severity.LOW
    assert not with_numbers.confirmed


def test_engine_labels_financial_decks_and_reports_inventory(tmp_path: Path) -> None:
    specs = numbered(20, skip=range(16, 20))
    specs[0] = SlideSpec("營收", body="2026 營收 3,800萬", printed="1", notes="負債 2,100萬")
    data = build_deck(specs)
    result = PptxEngine().analyze_bytes(data, "deck.pptx", EngineContext(workdir=tmp_path))
    assert ReportLabel.FINANCIAL_DECK in result.labels
    assert result.target_sha256 is not None
    assert result.target_size == len(data)
    assert result.notices[0].startswith("Inspected 20 slides (0 hidden), 1 with speaker notes")
    assert result.material is not None
    assert {d.doc_id for d in result.material.documents} >= {"slide-1", "notes-1"}
    assert [f.detector for f in result.findings] == ["pptx.pagination"]


def test_engine_without_money_terms_is_not_financial(tmp_path: Path) -> None:
    data = build_deck([SlideSpec("Team", body="We like hiking")])
    result = PptxEngine().analyze_bytes(data, "team.pptx", EngineContext(workdir=tmp_path))
    assert result.labels == ()
    assert result.findings == ()
