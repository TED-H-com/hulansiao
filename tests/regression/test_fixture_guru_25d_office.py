"""Regression: the guru_25d_office fixture post and what the social engine reports on it.

The fixture is a fictional guru post (tests/fixtures/guru_25d_office/README.md). With no LLM,
no OCR engine and no network the audit must report the four checks the post was built for
(retired tool, demo badge, persona mismatch, box-stuffing) and score at least 75.
"""

from __future__ import annotations

import base64
import io
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from hulansiao.core.models import (
    AuditReport,
    Basis,
    Finding,
    FindingTag,
    ImageRegionAnchor,
    RegistryAnchor,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.ports import FixedClock
from hulansiao.service.audit import AuditService
from hulansiao_testkit import guru

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "guru_25d_office"
CLOCK = FixedClock(datetime(2026, 12, 30, 9, 0, tzinfo=UTC))


@pytest.fixture(scope="module")
def report() -> AuditReport:
    return AuditService(clock=CLOCK).audit(str(FIXTURE))


def _found(report: AuditReport, detector: str) -> list[Finding]:
    return [finding for finding in report.findings if finding.detector == detector]


def test_score_without_any_llm(report: AuditReport) -> None:
    assert report.score.value >= 75
    assert report.score.raw >= 75
    findings = {finding.id: finding for finding in report.findings}
    for floor in report.score.floors:
        for finding_id in floor.triggered_by:
            assert findings[finding_id].basis is not Basis.PROBABILISTIC


def test_retired_tool(report: AuditReport) -> None:
    (finding,) = _found(report, "social.retired_tool")
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert finding.basis is Basis.REGISTRY
    assert FindingTag.RETIRED_TOOL in finding.tags
    spans = [a for a in finding.evidence if isinstance(a, TextSpanAnchor)]
    notices = [a for a in finding.evidence if isinstance(a, RegistryAnchor)]
    assert "Jules 每天自動寫程式" in spans[0].quote
    assert {(a.entry_id, a.as_of) for a in notices} == {("jules", date(2026, 12, 30))}
    assert [a.quote for a in notices] == [
        "After November 11, 2026, we will be turning Jules to read-only until the end of the year.",
        "Jules will wind down on December 31, 2026.",
    ]
    assert "The post, dated 2026-12-20" in finding.explanation


def test_demo_badges(report: AuditReport) -> None:
    findings = _found(report, "social.demo_badge")
    assert len(findings) == len(guru.KPI_CARDS)
    for finding, (label, value) in zip(findings, guru.KPI_CARDS, strict=True):
        assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
        assert finding.basis is Basis.DETERMINISTIC
        badge, kpi, text = finding.evidence
        assert isinstance(badge, ImageRegionAnchor)
        assert badge.quote == guru.BADGE
        assert isinstance(kpi, ImageRegionAnchor)
        assert kpi.quote == f"{label} {value}"
        assert isinstance(text, TextSpanAnchor)
        assert value in text.quote


def test_persona_mismatch(report: AuditReport) -> None:
    (finding,) = _found(report, "social.persona_mismatch")
    assert finding.trace["names"] == ["李小華", "王大明"]
    image = finding.evidence[-1]
    assert isinstance(image, ImageRegionAnchor)
    assert image.quote == guru.CHAIRMAN_PLATE


def test_box_stuffing(report: AuditReport) -> None:
    (finding,) = _found(report, "social.box_stuffing")
    assert finding.title == f"{len(guru.DEPARTMENTS)} org-chart roles filled with 9 AI products"
    assert finding.basis is Basis.PROBABILISTIC
    assert all(isinstance(anchor, ImageRegionAnchor) for anchor in finding.evidence)


def test_other_checks(report: AuditReport) -> None:
    detectors = {finding.detector for finding in report.findings}
    assert {
        "social.capability_mismatch",
        "social.stuck_animation",
        "social.cosmetic_progress",
        "social.engagement_bait",
        "social.zero_artifact",
    } <= detectors
    for finding in report.findings:
        if finding.basis is Basis.PROBABILISTIC:
            assert finding.confidence <= 0.85


def test_media_cover_every_image_anchor(report: AuditReport) -> None:
    media = {item.id: item for item in report.media}
    office = media["image-1"]
    assert (office.width, office.height) == guru.OFFICE_SIZE
    with Image.open(io.BytesIO(base64.b64decode(office.data_b64))) as preview:
        assert preview.format == "PNG"
        assert max(preview.size) <= 1280
    for finding in report.findings:
        for anchor in finding.evidence:
            if isinstance(anchor, ImageRegionAnchor):
                assert anchor.image_id in media


def test_fixture_is_reproducible() -> None:
    for name, data in guru.build(FIXTURE).items():
        assert (FIXTURE / name).read_bytes() == data, f"regenerate {name}: see README.md"


def _glyph(font: ImageFont.FreeTypeFont, character: str) -> bytes:
    image = Image.new("L", (48, 48))
    ImageDraw.Draw(image).text((4, 4), character, font=font, fill=255)
    return image.tobytes()


def test_font_covers_every_drawn_character() -> None:
    """The subset font renders every character the builder draws (none falls back to .notdef)."""
    font = ImageFont.truetype(
        str(FIXTURE / guru.FONT_FILE), 32, layout_engine=ImageFont.Layout.BASIC
    )
    notdef = _glyph(font, chr(0xE000))
    drawn = [character for character in guru.characters() if character.strip()]
    assert len(drawn) > 100
    assert [c for c in drawn if _glyph(font, c) == notdef] == []
