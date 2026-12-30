"""Share card: sizes, colours, CJK font discovery, fallback and text wrapping."""

from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from hulansiao.core.models import AuditReport
from hulansiao.core.ports import FixedClock
from hulansiao.report import card
from hulansiao.report.labels import BAND_COLORS
from hulansiao.service.audit import AuditService
from hulansiao_testkit.decks import build_deck, numbered

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


@pytest.fixture
def report(tmp_path: Path) -> AuditReport:
    path = tmp_path / "deck.pptx"
    path.write_bytes(
        build_deck(numbered(20, skip=range(16, 20)), title="營收翻倍的烘焙品牌募資簡報")
    )
    return AuditService(clock=FixedClock(AT)).audit(str(path))


def _hex(color: str) -> tuple[int, int, int]:
    return tuple(int(color.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


@pytest.mark.parametrize(
    ("layout", "size"), [("landscape", (1200, 630)), ("portrait", (1080, 1350))]
)
def test_card_sizes_and_band_strip(
    report: AuditReport, layout: card.Layout, size: tuple[int, int]
) -> None:
    result = card.render_card(report, layout=layout)
    image = Image.open(BytesIO(result.png))
    assert image.format == "PNG"
    assert image.size == size == (result.width, result.height)
    assert image.convert("RGB").getpixel((5, size[1] // 2)) == _hex(BAND_COLORS[report.score.band])


def test_card_without_cjk_font_still_renders_and_says_why(
    report: AuditReport, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(card, "find_font", lambda env=None: None)
    result = card.render_card(report)
    assert result.font is None
    assert Image.open(BytesIO(result.png)).size == (1200, 630)
    assert any("CJK font" in notice for notice in result.notices)


def test_font_override_and_glyph_check(tmp_path: Path) -> None:
    found = card.find_font()
    if found is None:
        pytest.skip("no CJK font installed on this machine")
    assert card.has_cjk_glyphs(found)
    spec = f"{found.path}:{found.index}"
    assert card.find_font({"HULANSIAO_FONT": spec}) == found
    assert not card.has_cjk_glyphs(card.FontSpec(str(tmp_path / "missing.ttf")))


def test_cjk_card_uses_real_glyphs(report: AuditReport) -> None:
    result = card.render_card(report)
    if result.font is None:
        pytest.skip("no CJK font installed on this machine")
    assert result.notices == ()


def test_parse_spec_with_and_without_index() -> None:
    assert card._parse_spec("/fonts/a.ttc:3") == card.FontSpec("/fonts/a.ttc", 3)
    assert card._parse_spec("/fonts/a.ttf") == card.FontSpec("/fonts/a.ttf", 0)


def test_wrap_cjk_and_long_tokens_stay_within_width() -> None:
    draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    font = ImageFont.load_default(24)
    lines = card.wrap(draw, "https://example.org/" + "a" * 300, font, 300, 3)
    assert len(lines) == 3
    assert lines[-1].endswith("…")
    assert all(draw.textlength(line, font=font) <= 300 for line in lines)
    words = card.wrap(draw, "alpha beta gamma delta", font, 10_000, 2)
    assert words == ["alpha beta gamma delta"]
    assert card._tokens("營收 up 3倍") == ["營", "收", " ", "up", " ", "3", "倍"]


def test_wrap_respects_line_budget_with_ellipsis() -> None:
    draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    font = ImageFont.load_default(24)
    lines = card.wrap(draw, " ".join(["word"] * 200), font, 200, 2)
    assert len(lines) == 2
    assert lines[1].endswith("…")
