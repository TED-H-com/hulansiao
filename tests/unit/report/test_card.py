"""Share card: sizes, colours, CJK font discovery, fallback, text wrapping and layout fit."""

from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import cast

import pytest
from PIL import Image, ImageDraw, ImageFont

from hulansiao.core.models import AuditReport, ScoreBand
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


def test_insufficient_card_does_not_reveal_the_score_in_the_badge_or_arc(
    report: AuditReport,
) -> None:
    def render(value: float) -> bytes:
        score = report.score.model_copy(
            update={"value": value, "raw": value, "band": ScoreBand.INSUFFICIENT}
        )
        return card.render_card(report.model_copy(update={"score": score})).png

    assert render(0) == render(90)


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


class _MonoDraw:
    """A stand-in for ImageDraw where every character is 10 px wide."""

    def textlength(self, text: str, font: object = None) -> float:
        return 10.0 * len(text)


def test_wrap_keeps_closing_punctuation_off_line_starts() -> None:
    draw = cast(ImageDraw.ImageDraw, _MonoDraw())
    font = ImageFont.load_default(24)
    assert card.wrap(draw, "一二三四五、六七", font, 50, 3) == ["一二三四", "五、六七"]
    assert card.wrap(draw, "甲乙丙丁戊，己", font, 50, 3) == ["甲乙丙丁", "戊，己"]
    # A line that is one word keeps it; nothing is carried.
    assert card.wrap(draw, "abcde，f", font, 50, 3) == ["abcde", "，f"]
    for text in ("番薯星球現在是十三個員工、零真人的公司：每天自動寫程式，部署上線。",):
        for line in card.wrap(draw, text, font, 70, 10)[1:]:
            assert line[0] not in card.NO_LINE_START


def _only_background(region: Image.Image) -> bool:
    colors = region.getcolors(1)
    return colors is not None and colors[0][1] == card.BACKGROUND


def _footer_y(layout: card.Layout) -> int:
    return card.CARD_SIZES[layout][1] - 56 + 6


def _long_report(report: AuditReport) -> AuditReport:
    """Two-line title and three smoking guns whose titles wrap and whose citations are long."""
    long_title = "霧角烘焙 A 輪募資簡報：門市營收、同店成長與明年展店計畫的完整說明"
    flagged = [f for f in report.findings if f.severity.value != "INFO"]
    assert flagged
    findings = tuple(
        f.model_copy(
            update={
                "title": f"Slide {i} and its notes disagree on revenue, gross margin and "
                "the number of stores open at the end of the quarter 營收與門市數不一致"
            }
        )
        for i, f in enumerate([flagged[0]] * 3, start=1)
    )
    findings = tuple(
        f.model_copy(update={"id": f"{f.id}-{i}"}) for i, f in enumerate(findings, start=1)
    )
    return report.model_copy(update={"title": long_title, "findings": findings})


@pytest.mark.parametrize("layout", ["landscape", "portrait"])
def test_smoking_guns_stay_clear_of_the_footer(report: AuditReport, layout: card.Layout) -> None:
    result = card.render_card(_long_report(report), layout=layout)
    image = Image.open(BytesIO(result.png)).convert("RGB")
    footer_y = _footer_y(layout)
    gap = image.crop((56, footer_y - card.FOOTER_CLEARANCE, result.width - 56, footer_y))
    assert _only_background(gap)


@pytest.mark.parametrize("band", list(ScoreBand))
def test_band_label_stays_inside_the_landscape_card(report: AuditReport, band: ScoreBand) -> None:
    score = report.score.model_copy(update={"band": band})
    result = card.render_card(report.model_copy(update={"score": score}))
    image = Image.open(BytesIO(result.png)).convert("RGB")
    right_margin = image.crop((result.width - 24, 0, result.width, result.height))
    assert _only_background(right_margin)


def test_band_label_splits_then_shrinks_to_fit() -> None:
    draw = cast(ImageDraw.ImageDraw, _MonoDraw())
    lines, _ = card.band_label_lines(draw, "Pure hulansiao", "純唬爛", None, 280)
    assert lines == ["Pure hulansiao · 純唬爛"]
    lines, _ = card.band_label_lines(draw, "Pure hulansiao", "純唬爛", None, 199)
    assert lines == ["Pure hulansiao", "純唬爛"]
    lines, _ = card.band_label_lines(draw, "Insufficient evidence", "證據不足", None, 120)
    assert len(lines) == 2
    assert all(len(line) * 10 <= 120 for line in lines)
    assert lines[0].endswith("…")


def test_fit_rows_uses_one_line_titles_then_drops_rows(report: AuditReport) -> None:
    flagged = [f for f in report.findings if f.severity.value != "INFO"][:1] * 3

    def two_lines(text: str, room: float, max_lines: int) -> list[str]:
        return ["line"] * min(max_lines, 2)

    def fit(available: float) -> list[int]:
        rows = card.fit_rows(
            flagged,
            lambda pill: 500.0,
            two_lines,
            available=available,
            line_step=30,
            cite_height=20,
            row_gap=10,
        )
        return [len(row.lines) for row in rows]

    # Two-line rows are 82 px, one-line rows 52 px, with 10 px between rows.
    assert fit(266) == [2, 2, 2]
    assert fit(265) == [1, 1, 1]
    assert fit(114) == [1, 1]
    assert fit(51) == []
