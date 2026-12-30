"""hulan-card.png: a share card with the score, the band and the top three smoking guns.

Rendered with Pillow at 1200x630 (link previews) or 1080x1350 (portrait feeds). Chinese text
needs a CJK font: HULANSIAO_FONT (path or path:index) wins, then fontconfig, then well-known
install paths. Without one the card still renders with Pillow's built-in font and
`CardResult.notices` says that CJK glyphs may be missing.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Final, Literal

from PIL import Image, ImageDraw, ImageFont

from hulansiao.core.models import AuditReport, EvidenceAnchor, Finding
from hulansiao.report.anchors import short_citation
from hulansiao.report.labels import BAND_COLORS, BAND_LABELS, SEVERITY_COLORS, SEVERITY_LABELS

Layout = Literal["landscape", "portrait"]
CARD_SIZES: Final[dict[Layout, tuple[int, int]]] = {
    "landscape": (1200, 630),
    "portrait": (1080, 1350),
}

BACKGROUND: Final = (15, 23, 42)
PANEL: Final = (30, 41, 59)
TEXT: Final = (241, 245, 249)
MUTED: Final = (148, 163, 184)

#: fontconfig families tried in order; the first one that really has CJK glyphs wins.
FONT_FAMILIES: Final = (
    "Noto Sans CJK TC",
    "Source Han Sans TC",
    "Noto Sans TC",
    "Microsoft JhengHei",
    "PingFang TC",
    "WenQuanYi Zen Hei",
    "Droid Sans Fallback",
)
FONT_PATHS: Final = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    "C:/Windows/Fonts/msjhbd.ttc",
    "C:/Windows/Fonts/msjh.ttc",
)
#: Traditional Chinese face index inside the Noto Sans CJK collections (JP, KR, SC, TC, HK).
_NOTO_TC_INDEX: Final = 3


@dataclass(frozen=True)
class FontSpec:
    path: str
    index: int = 0


@dataclass(frozen=True)
class CardResult:
    png: bytes
    width: int
    height: int
    font: FontSpec | None
    notices: tuple[str, ...] = ()


def _parse_spec(value: str) -> FontSpec:
    path, sep, index = value.rpartition(":")
    if sep and index.isdigit() and path:
        return FontSpec(path, int(index))
    return FontSpec(value)


def has_cjk_glyphs(spec: FontSpec) -> bool:
    """True when the font draws distinct shapes for two CJK characters (not tofu boxes)."""
    try:
        font = ImageFont.truetype(spec.path, 32, index=spec.index)
    except OSError:
        return False
    shapes = []
    for char in ("唬", "爛"):
        mask = font.getmask(char)
        shapes.append((mask.size, bytes(mask)))
    return shapes[0] != shapes[1] and all(size[0] > 0 and size[1] > 0 for size, _ in shapes)


def _fontconfig(family: str) -> FontSpec | None:
    fc_match = shutil.which("fc-match")
    if fc_match is None:
        return None
    try:
        out = subprocess.run(
            [fc_match, "-f", "%{file}:%{index}", f"{family}:bold"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return _parse_spec(out) if out else None


def find_font(env: Mapping[str, str] | None = None) -> FontSpec | None:
    """The first available font with CJK glyphs, or None.

    HULANSIAO_FONT is honoured on every call; the system-wide search runs once per process,
    since fonts are not installed while an audit runs.
    """
    source = os.environ if env is None else env
    override = source.get("HULANSIAO_FONT", "").strip()
    if override and _usable(spec := _parse_spec(override)):
        return spec
    return _system_font()


def _usable(spec: FontSpec) -> bool:
    return Path(spec.path).is_file() and has_cjk_glyphs(spec)


def _system_candidates() -> Iterator[FontSpec]:
    for family in FONT_FAMILIES:
        if spec := _fontconfig(family):
            yield spec
    for path in FONT_PATHS:
        yield FontSpec(path, _NOTO_TC_INDEX if "NotoSansCJK" in path else 0)


@lru_cache(maxsize=1)
def _system_font() -> FontSpec | None:
    return next((spec for spec in _system_candidates() if _usable(spec)), None)


@lru_cache(maxsize=64)
def _font(spec: FontSpec | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if spec is not None:
        try:
            return ImageFont.truetype(spec.path, size, index=spec.index)
        except OSError:
            pass
    return ImageFont.load_default(size)


def _hex(color: str) -> tuple[int, int, int]:
    value = color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _width(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont
) -> float:
    return draw.textlength(text, font=font)


_WIDE = "\u3000-\u9fff\uf900-\ufaff\uff00-\uffef"
_TOKEN = re.compile(rf"[{_WIDE}]|\s+|[^\s{_WIDE}]+")
#: The card shows at most three lines of any text; longer input is cut before wrapping.
MAX_WRAP_CHARS: Final = 400


def _tokens(text: str) -> list[str]:
    """Words for Latin text, single characters for CJK, so both wrap naturally."""
    return _TOKEN.findall(text)


def wrap(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: float,
    max_lines: int,
) -> list[str]:
    """Greedy wrap within max_width; the last kept line ends with an ellipsis if cut."""
    lines: list[str] = []
    current = ""
    for token in _tokens(" ".join(text.split())[:MAX_WRAP_CHARS]):
        candidate = current + token
        if not current.strip():
            current = candidate.lstrip()
        elif _width(draw, candidate.rstrip(), font) <= max_width:
            current = candidate
        else:
            lines.append(current.strip())
            current = token.lstrip()
        # A single token wider than the line (a long URL or path) is hard-broken.
        while len(current) > 1 and _width(draw, current, font) > max_width:
            cut = len(current) - 1
            while cut > 1 and _width(draw, current[:cut], font) > max_width:
                cut -= 1
            lines.append(current[:cut].strip())
            current = current[cut:].lstrip()
        if len(lines) > max_lines:
            break
    if current.strip():
        lines.append(current.strip())
    if len(lines) <= max_lines:
        return lines
    kept = lines[:max_lines]
    last = kept[-1]
    while last and _width(draw, last + "…", font) > max_width:
        last = last[:-1]
    kept[-1] = last.rstrip() + "…"
    return kept


def _pill(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    color: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> float:
    x, y = xy
    width = _width(draw, text, font) + 24
    draw.rounded_rectangle((x, y, x + width, y + 34), radius=17, fill=_hex(color))
    draw.text((x + 12, y + 17), text, font=font, fill=(255, 255, 255), anchor="lm")
    return width


def _citation(finding: Finding) -> str:
    anchors: Sequence[EvidenceAnchor] = finding.evidence
    return " · ".join(dict.fromkeys(short_citation(a) for a in anchors[:2]))


def render_card(
    report: AuditReport, *, layout: Layout = "landscape", font: FontSpec | None = None
) -> CardResult:
    """Render the share card. `font=None` discovers a CJK font (see find_font)."""
    spec = font if font is not None else find_font()
    width, height = CARD_SIZES[layout]
    image = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    band_color = BAND_COLORS[report.score.band]
    band_en, band_zh = BAND_LABELS[report.score.band]
    portrait = layout == "portrait"
    pad = 56
    draw.rectangle((0, 0, 14, height), fill=_hex(band_color))

    small = _font(spec, 24)
    draw.text((pad, pad - 8), "hulansiao 唬爛洨 · evidence-grounded audit", font=small, fill=MUTED)

    # Score badge: right column in landscape, under the title in portrait.
    radius = 132 if portrait else 112
    if portrait:
        badge_center = (width // 2, 440)
        title_width = width - 2 * pad
    else:
        badge_center = (width - pad - radius, pad + 40 + radius)
        title_width = width - 3 * pad - 2 * radius
    cx, cy = badge_center
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=PANEL)
    draw.arc(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        start=-90,
        end=-90 + 360 * max(0.0, min(100.0, report.score.value)) / 100,
        fill=_hex(band_color),
        width=16,
    )
    draw.text(
        (cx, cy - 18),
        f"{report.score.value:.0f}",
        font=_font(spec, 96 if portrait else 88),
        fill=_hex(band_color),
        anchor="mm",
    )
    label_font = _font(spec, 19)
    draw.text((cx, cy + 40), "Hulan Score", font=label_font, fill=MUTED, anchor="mm")
    draw.text((cx, cy + 64), "唬爛指數", font=label_font, fill=MUTED, anchor="mm")
    band_font = _font(spec, 30)
    draw.text(
        (cx, cy + radius + 34),
        f"{band_en} · {band_zh}",
        font=band_font,
        fill=_hex(band_color),
        anchor="mm",
    )

    title_font = _font(spec, 46 if portrait else 42)
    y = pad + 34
    for line in wrap(draw, report.title, title_font, title_width, 3 if portrait else 2):
        draw.text((pad, y), line, font=title_font, fill=TEXT)
        y += 58 if portrait else 54
    count = len(report.findings)
    meta = (
        f"{report.target.display_name} · {report.engine.value} · "
        f"{report.finished_at:%Y-%m-%d} · {count} finding{'' if count == 1 else 's'}"
    )
    meta_lines = wrap(draw, meta, small, title_width, 1)
    draw.text((pad, y + 6), meta_lines[0], font=small, fill=MUTED)

    # Top three smoking guns.
    top = [f for f in report.findings if f.severity.value != "INFO"][:3]
    list_top = 700 if portrait else 300
    list_width = width - 2 * pad if portrait else title_width
    heading = _font(spec, 26)
    draw.text((pad, list_top), "Top smoking guns 關鍵疑點", font=heading, fill=TEXT)
    row_y = list_top + 48
    item_font = _font(spec, 30 if portrait else 26)
    cite_font = _font(spec, 22 if portrait else 20)
    pill_font = _font(spec, 18)
    if not top:
        draw.text((pad, row_y), "No flagged claims in this target.", font=item_font, fill=MUTED)
    for finding in top:
        sev_en, sev_zh = SEVERITY_LABELS[finding.severity]
        pill_w = _pill(
            draw, (pad, row_y), f"{sev_en} {sev_zh}", SEVERITY_COLORS[finding.severity], pill_font
        )
        text_x = pad + pill_w + 14
        lines = wrap(draw, finding.title, item_font, list_width - (text_x - pad), 2)
        line_y = row_y
        for line in lines:
            draw.text((text_x, line_y), line, font=item_font, fill=TEXT)
            line_y += 36 if portrait else 32
        citation = wrap(draw, _citation(finding), cite_font, list_width - (text_x - pad), 1)
        draw.text((text_x, line_y + 2), citation[0], font=cite_font, fill=MUTED)
        row_y = line_y + (52 if portrait else 40)

    footer = "Findings flag claims for human review; they are not legal conclusions."
    draw.text((pad, height - pad + 6), footer, font=_font(spec, 18), fill=MUTED)

    notices: list[str] = []
    if spec is None:
        # The card always carries Chinese labels (brand, band, severity), so say so.
        notices.append(
            "No CJK font found for hulan-card.png; Chinese text may render as boxes. "
            "Install Noto Sans CJK (fonts-noto-cjk) or set HULANSIAO_FONT=/path/font.ttc."
        )
    buffer = BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return CardResult(buffer.getvalue(), width, height, spec, tuple(notices))
