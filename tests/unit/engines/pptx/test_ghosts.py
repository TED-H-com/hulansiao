"""Ghosts of removed slides, reviewer comments and file metadata notices."""

from __future__ import annotations

from datetime import UTC, date, datetime

from hulansiao.core.models import Basis, FindingTag, ImpactTier, TextSpanAnchor
from hulansiao.engines.pptx_forensics.deck import Deck, read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao.engines.pptx_forensics.ghosts import (
    COMMENTS,
    GHOSTS,
    comment_findings,
    ghost_findings,
    metadata_notices,
    recorded_titles,
)
from hulansiao_testkit.decks import AppStats, CoreProps, PackageSpec, SlideSpec, build_deck

AUDIT_DAY = date(2026, 12, 30)


def _deck(*specs: SlideSpec, package: PackageSpec | None = None) -> Deck:
    return read_deck(build_deck(list(specs), package=package))


def _core(created: datetime, modified: datetime) -> CoreProps:
    return CoreProps(title="Deck", author="Fixture Author", created=created, modified=modified)


def test_removed_slides_leave_their_count_titles_sections_and_comments() -> None:
    package = PackageSpec(
        app=AppStats(slides=5, titles=("Cover", "Plan", "Debt detail", "R&D", "Contact")),
        sections=(("Main", (256, 257)), ("Appendix", (258, 999))),
        orphan_comments=("This page showed the loan schedule",),
    )
    deck = _deck(SlideSpec("Cover"), SlideSpec("Plan"), SlideSpec("Contact"), package=package)
    assert recorded_titles(deck) == ("Cover", "Plan", "Debt detail", "R&D", "Contact")
    stale, section, orphan = ghost_findings(deck, extract_facts(deck, today=AUDIT_DAY))
    assert {stale.detector, section.detector, orphan.detector} == {GHOSTS}
    assert stale.title == "docProps/app.xml records 5 slides; the file has 3"
    assert stale.trace["ghost_titles"] == ["Debt detail", "R&D"]
    assert "which indicates that 2 slide(s) were removed" in stale.explanation
    count, first, second = stale.evidence
    assert isinstance(count, TextSpanAnchor)
    assert count.quote == "<Slides>5</Slides>"
    assert isinstance(first, TextSpanAnchor)
    assert isinstance(second, TextSpanAnchor)
    assert (first.quote, second.quote) == ("Debt detail", "R&amp;D")
    text = deck.part_text["docProps/app.xml"]
    assert text[second.start : second.end] == "R&amp;D"
    assert section.title == 'Section "Appendix" lists 1 slide id(s) that are not in the deck'
    assert section.trace["missing_ids"] == [999]
    assert orphan.title.endswith("holds comments on a slide that is no longer in the deck")
    assert 'They read: "This page showed the loan schedule".' in orphan.explanation
    for finding in (stale, section, orphan):
        assert finding.basis is Basis.DETERMINISTIC
        assert finding.tags == (FindingTag.DELETED_SLIDES,)
        assert finding.claim.impact is ImpactTier.SUPPORTING_DETAIL


def test_a_plain_deck_has_no_ghosts() -> None:
    deck = _deck(SlideSpec("Cover"), SlideSpec("Plan"))
    assert not ghost_findings(deck, extract_facts(deck, today=AUDIT_DAY))
    assert not comment_findings(deck, extract_facts(deck, today=AUDIT_DAY))


def test_reviewer_comments_that_ask_to_remove_content() -> None:
    deck = _deck(SlideSpec("營收", comments=("把負債那頁刪掉", "營收數字先別放", "OK")))
    pages, figures = comment_findings(deck, extract_facts(deck, today=AUDIT_DAY))
    assert pages.detector == COMMENTS
    assert pages.title == 'A comment on slide 1 asks to change or remove slides: "把負債那頁刪掉"'
    assert (pages.basis, pages.confidence) == (Basis.PROBABILISTIC, 0.6)
    assert pages.tags == (FindingTag.DELETED_SLIDES,)
    assert figures.tags == (FindingTag.HIDDEN_CONTENT,)
    assert figures.claim.impact is ImpactTier.QUANTITATIVE_METRIC
    assert "Fixture Reviewer" not in pages.explanation


def test_metadata_is_reported_as_notices_without_names() -> None:
    created = datetime(2025, 11, 3, 9, tzinfo=UTC)
    package = PackageSpec(
        app=AppStats(slides=2, titles=("A", "B"), hidden=0),
        core=_core(created, datetime(2025, 10, 1, 9, tzinfo=UTC)),
    )
    deck = _deck(SlideSpec("A"), SlideSpec("B", hidden=True), package=package)
    notices = metadata_notices(deck, AUDIT_DAY)
    assert notices[0].startswith("File metadata: created 2025-11-03T09:00:00Z")
    assert any("earlier than the creation time" in n for n in notices)
    assert "docProps/app.xml records 0 hidden slides; the file has 1." in notices
    assert not any("Fixture Author" in n for n in notices)


def test_a_timestamp_without_a_zone_is_compared_as_utc() -> None:
    core = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        b'<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
        b'core-properties" xmlns:dcterms="http://purl.org/dc/terms/" '
        b'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        b'<dcterms:created xsi:type="dcterms:W3CDTF">2025-11-03T09:00:00</dcterms:created>'
        b'<dcterms:modified xsi:type="dcterms:W3CDTF">2025-11-03T08:00:00Z</dcterms:modified>'
        b"</cp:coreProperties>"
    )
    deck = _deck(SlideSpec("A"), package=PackageSpec(extra={"docProps/core.xml": core}))
    notices = metadata_notices(deck, AUDIT_DAY)
    assert notices[0].startswith(
        "File metadata: created 2025-11-03T09:00:00, last modified 2025-11-03T08:00:00Z, "
    )
    assert any("earlier than the creation time" in n for n in notices)


def test_future_modification_and_stale_statistics() -> None:
    created = datetime(2025, 11, 3, 9, tzinfo=UTC)
    package = PackageSpec(
        app=AppStats(slides=1, titles=("A",)),
        core=_core(created, datetime(2027, 2, 1, 9, tzinfo=UTC)),
    )
    notices = metadata_notices(_deck(SlideSpec("A"), SlideSpec("B"), package=package), AUDIT_DAY)
    assert any("is after the audit date (2026-12-30)" in n for n in notices)
    assert any("records 1 slides but the file has 2" in n for n in notices)
