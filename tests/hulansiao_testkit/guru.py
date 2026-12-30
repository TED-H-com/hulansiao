"""Deterministic builder for tests/fixtures/guru_25d_office, a fictional guru post.

Everything in the fixture is invented: the company 番薯星球 AI 有限公司 (Yam Planet AI Co.,
Ltd.), its people and its figures. Real AI product names appear only because the fixture
exercises the AI tool registry.

The post claims a company of 13 AI employees and zero humans, has Jules writing and deploying
code every day (Jules was read-only on the post date) and a NotebookLM "manager" running the
other agents. Its 2.5D office picture labels both dashboard figures 示意 (Demo), shows a
nameplate for a different chairman than the post names, and fills seven org-chart boxes with
product names. A short GIF shows an agent stuck on "Waiting for approval" while its progress
bar jumps back and forth.

The OCR sidecars hold the exact boxes of the drawn text, so audits need no OCR engine. The
font is a subset of Noto Sans CJK TC (SIL Open Font License 1.1, see font/OFL.txt) holding
only the characters returned by `characters()`.

Regenerate from the repository root; the regression suite checks the output is identical:

    PYTHONPATH=tests uv run --frozen python -m hulansiao_testkit.guru tests/fixtures/guru_25d_office
"""

from __future__ import annotations

import base64
import functools
import hashlib
import io
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Final

from PIL import Image, ImageDraw, ImageFont

from hulansiao.core.models import MediaItem
from hulansiao.core.ports import OcrToken
from hulansiao.engines.social_guru.bundle import Clip, ClipFrame, Post, Still
from hulansiao.engines.social_guru.registry import load_registry
from hulansiao.engines.social_guru.view import PostView

FONT_FILE: Final = "font/NotoSansCJKtc-Regular-subset.otf"
POST_FILE: Final = "post.json"
OFFICE_FILE: Final = "office.png"
CLIP_FILE: Final = "agents.gif"
SIDECAR_SUFFIX: Final = ".ocr.json"
SIDECAR_ENGINE: Final = "hulansiao_testkit.guru (boxes of the drawn text)"

AUTHOR: Final = "王大明 (Wang Da-Ming)"
POSTED_AT: Final = "2026-12-20T09:30:00+08:00"
POST_TEXT: Final = (
    "番薯星球 AI 有限公司現在是 13 個 AI 員工、零真人的公司：Jules 每天自動寫程式、部署上線，"
    "NotebookLM 經理自動管理所有 AI 員工，我只負責喝咖啡！\n"
    "\n"
    "董事長王大明親自設計整套 AI 組織：\n"
    "・管理部：NotebookLM 經理\n"
    "・工程部：Jules\n"
    "・行銷部：ChatGPT\n"
    "・客服部：Claude\n"
    "・研究部：Perplexity\n"
    "・營運部：Manus\n"
    "・自動化部：n8n、Make、Zapier\n"
    "\n"
    "上個月營收 NT$1,280,000，客戶滿意度 98%，全部由 AI 員工完成。\n"
    "想要同一套 AI 組織圖？留言「AI」我私訊你完整流程，留言+1 拿模板！"
)
OFFICE_ALT: Final = "番薯星球 AI 辦公室的組織圖與營運儀表板"
CLIP_CAPTION: Final = "AI 員工 24 小時自動上班中"

# --------------------------------------------------------------------------- drawn text

OFFICE_TITLE: Final = "番薯星球 AI 有限公司 · AI 辦公室"
OFFICE_SUBTITLE: Final = "13 位 AI 員工 · 0 位真人"
ORG_TITLE: Final = "AI 員工組織圖"
CHAIRMAN_PLATE: Final = "董事長 李小華"
#: (department label, product name) per org-chart box, by floor position (column, row).
DEPARTMENTS: Final[tuple[tuple[tuple[int, int], str, str], ...]] = (
    ((0, 1), "管理部", "NotebookLM 經理"),
    ((1, 0), "工程部", "Jules"),
    ((0, 2), "行銷部", "ChatGPT"),
    ((1, 1), "客服部", "Claude"),
    ((2, 0), "研究部", "Perplexity"),
    ((1, 2), "營運部", "Manus"),
    ((2, 1), "自動化部", "n8n · Make · Zapier"),
)
DASHBOARD_TITLE: Final = "即時儀表板"
KPI_CARDS: Final = (("上月營收", "NT$1,280,000"), ("客戶滿意度", "98%"))
BADGE: Final = "示意 (Demo)"

CLIP_TITLE: Final = "AI 員工自動化流程"
CLIP_AGENT: Final = "Agent #07"
CLIP_STATUS: Final = "Waiting for approval"
CLIP_COUNTER: Final = "Tasks completed: 0"
CLIP_PROGRESS: Final = (34, 61, 12, 78, 45, 34)
CLIP_FRAME_MS: Final = 400

# --------------------------------------------------------------------------- geometry, colours

OFFICE_SIZE: Final = (1600, 860)
CLIP_SIZE: Final = (480, 270)
_PAD: Final = 3
_SCORE: Final = 0.98

Rgb = tuple[int, int, int]
_BACKGROUND: Final[Rgb] = (238, 242, 247)
_NAVY: Final[Rgb] = (31, 42, 68)
_INK: Final[Rgb] = (24, 32, 48)
_MUTED: Final[Rgb] = (90, 104, 128)
_WHITE: Final[Rgb] = (255, 255, 255)
_AMBER: Final[Rgb] = (247, 176, 64)
_GOLD: Final[Rgb] = (244, 201, 93)
_FLOOR: Final[Rgb] = (221, 227, 236)
_FLOOR_LINE: Final[Rgb] = (201, 210, 222)
_WALL_LEFT: Final[Rgb] = (199, 210, 227)
_WALL_RIGHT: Final[Rgb] = (180, 193, 214)
_DESK_TOP: Final[Rgb] = (236, 214, 178)
_DESK_LEFT: Final[Rgb] = (196, 168, 126)
_DESK_RIGHT: Final[Rgb] = (172, 145, 104)
_SCREEN: Final[Rgb] = (40, 52, 80)
_GLOW: Final[Rgb] = (96, 165, 250)
_SIGN_EDGE: Final[Rgb] = (59, 130, 246)
_PANEL: Final[Rgb] = (24, 34, 58)
_PANEL_SIDE: Final[Rgb] = (15, 22, 38)
_CARD: Final[Rgb] = (34, 48, 79)
_CARD_TEXT: Final[Rgb] = (201, 212, 232)
_LEAF: Final[Rgb] = (34, 160, 96)

#: GIF palette (index: colour); frames are drawn straight onto palette indices.
_CLIP_PALETTE: Final[tuple[Rgb, ...]] = (
    (16, 24, 40),
    (255, 255, 255),
    (152, 162, 179),
    (247, 144, 9),
    (52, 64, 84),
    (46, 144, 250),
)
_C_BACKGROUND, _C_WHITE, _C_GRAY, _C_AMBER, _C_TRACK, _C_BLUE = range(len(_CLIP_PALETTE))
#: Offsets of the eight spinner dots around their centre, clockwise from the top.
_SPINNER: Final = ((0, -10), (10, -10), (10, 0), (10, 10), (0, 10), (-10, 10), (-10, 0), (-10, -10))


@functools.cache
def _font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    # BASIC layout: the result must not depend on whether libraqm is installed.
    return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)


@dataclass
class _Sheet:
    """A drawing surface that records the box of every text drawn on it (the OCR sidecar)."""

    image: Image.Image
    font_path: Path
    tokens: list[dict[str, object]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.draw = ImageDraw.Draw(self.image)

    def text(
        self, xy: tuple[float, float], text: str, size: int, fill: Rgb | int, anchor: str = "la"
    ) -> tuple[int, int, int, int]:
        font = _font(self.font_path, size)
        self.draw.text(xy, text, font=font, fill=fill, anchor=anchor)
        left, top, right, bottom = (
            round(v) for v in self.draw.textbbox(xy, text, font=font, anchor=anchor)
        )
        box = (left - _PAD, top - _PAD, right - left + 2 * _PAD, bottom - top + 2 * _PAD)
        self.tokens.append({"text": text, "bbox": list(box), "score": _SCORE})
        return box


# --------------------------------------------------------------------------- office picture


def _floor_point(column: int, row: int) -> tuple[int, int]:
    return 520 + (column - row) * 150, 290 + (column + row) * 75


def _lerp(a: tuple[int, int], b: tuple[int, int], t: float) -> tuple[float, float]:
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t


def _room(sheet: _Sheet) -> None:
    draw = sheet.draw
    back, right, front, left = (520, 200), (980, 430), (520, 660), (60, 430)
    draw.polygon([left, back, (520, 140), (60, 370)], fill=_WALL_LEFT)
    draw.polygon([back, right, (980, 370), (520, 140)], fill=_WALL_RIGHT)
    draw.polygon([back, right, front, left], fill=_FLOOR, outline=_FLOOR_LINE, width=3)
    for step in (1 / 3, 2 / 3):
        draw.line([_lerp(back, left, step), _lerp(right, front, step)], fill=_FLOOR_LINE, width=2)
        draw.line([_lerp(back, right, step), _lerp(left, front, step)], fill=_FLOOR_LINE, width=2)


def _desk(sheet: _Sheet, x: int, y: int) -> None:
    draw = sheet.draw
    half_w, half_h, height = 56, 28, 22
    top = [(x, y - half_h - height), (x + half_w, y - height), (x, y + half_h - height)]
    top.append((x - half_w, y - height))
    draw.polygon(top, fill=_DESK_TOP)
    draw.polygon(
        [(x - half_w, y - height), (x, y + half_h - height), (x, y + half_h), (x - half_w, y)],
        fill=_DESK_LEFT,
    )
    draw.polygon(
        [(x, y + half_h - height), (x + half_w, y - height), (x + half_w, y), (x, y + half_h)],
        fill=_DESK_RIGHT,
    )
    draw.polygon(
        [(x - 26, y - 44), (x + 18, y - 66), (x + 18, y - 40), (x - 26, y - 18)], fill=_SCREEN
    )
    draw.polygon(
        [(x - 21, y - 42), (x + 13, y - 59), (x + 13, y - 43), (x - 21, y - 26)], fill=_GLOW
    )


def _sign(sheet: _Sheet, x: int, y: int, label: str, product: str) -> None:
    text_width = sheet.draw.textlength(product, font=_font(sheet.font_path, 24))
    half = max(110, round(text_width / 2) + 18)
    sheet.draw.line([(x, y - 66), (x, y - 48)], fill=_MUTED, width=3)
    sheet.draw.rounded_rectangle(
        (x - half, y - 130, x + half, y - 66), radius=10, fill=_WHITE, outline=_SIGN_EDGE, width=3
    )
    sheet.text((x, y - 113), label, 20, _MUTED, anchor="mm")
    sheet.text((x, y - 86), product, 24, _INK, anchor="mm")


def _chairman(sheet: _Sheet, x: int, y: int) -> None:
    sheet.draw.line([(x, y - 66), (x, y - 48)], fill=_MUTED, width=3)
    sheet.draw.rounded_rectangle(
        (x - 110, y - 130, x + 110, y - 66), radius=10, fill=_GOLD, outline=_INK, width=2
    )
    sheet.text((x, y - 98), CHAIRMAN_PLATE, 28, _INK, anchor="mm")


def _plant(sheet: _Sheet, x: int, y: int) -> None:
    sheet.draw.polygon([(x - 18, y - 30), (x + 18, y - 30), (x + 12, y), (x - 12, y)], fill=_MUTED)
    for dx, dy in ((-16, -52), (14, -56), (0, -70), (-4, -46), (10, -40)):
        sheet.draw.ellipse((x + dx - 14, y + dy - 14, x + dx + 14, y + dy + 14), fill=_LEAF)


def _kpi_card(sheet: _Sheet, top: int, label: str, value: str, trend: Sequence[int]) -> None:
    sheet.draw.rounded_rectangle((1070, top, 1530, top + 170), radius=14, fill=_CARD)
    label_box = sheet.text((1095, top + 22), label, 26, _CARD_TEXT)
    pill_left = label_box[0] + label_box[2] + 14
    font = _font(sheet.font_path, 20)
    width = round(sheet.draw.textlength(BADGE, font=font)) + 24
    sheet.draw.rounded_rectangle(
        (pill_left, top + 18, pill_left + width, top + 54), radius=17, fill=_AMBER
    )
    sheet.text((pill_left + width / 2, top + 36), BADGE, 20, _INK, anchor="mm")
    sheet.text((1095, top + 70), value, 56, _WHITE)
    points = [(1330 + i * 30, top + 162 - v // 4) for i, v in enumerate(trend)]
    sheet.draw.line(points, fill=_GLOW, width=3)


def _dashboard(sheet: _Sheet) -> None:
    draw = sheet.draw
    draw.polygon([(1560, 140), (1580, 156), (1580, 796), (1560, 780)], fill=_PANEL_SIDE)
    draw.polygon([(1040, 780), (1560, 780), (1580, 796), (1060, 796)], fill=_PANEL_SIDE)
    draw.rectangle((1040, 140, 1560, 780), fill=_PANEL)
    sheet.text((1070, 168), DASHBOARD_TITLE, 30, _WHITE)
    trends = ((20, 34, 30, 52, 60, 76, 70), (40, 44, 52, 50, 64, 70, 78))
    for (label, value), top, trend in zip(KPI_CARDS, (230, 430), trends, strict=True):
        _kpi_card(sheet, top, label, value, trend)
    for i, height in enumerate((50, 72, 64, 96, 88, 110, 104, 120)):
        x = 1090 + i * 54
        draw.rectangle((x, 750 - height, x + 34, 750), fill=_GLOW)


def office_picture(font: Path) -> tuple[bytes, list[dict[str, object]]]:
    """The 2.5D office PNG and the boxes of its text."""
    sheet = _Sheet(Image.new("RGB", OFFICE_SIZE, _BACKGROUND), font)
    sheet.draw.rectangle((0, 0, OFFICE_SIZE[0], 96), fill=_NAVY)
    sheet.text((40, 48), OFFICE_TITLE, 40, _WHITE, anchor="lm")
    sheet.text((1560, 48), OFFICE_SUBTITLE, 30, _AMBER, anchor="rm")
    _room(sheet)
    sheet.text((70, 122), ORG_TITLE, 30, _INK)
    places = {position: (label, product) for position, label, product in DEPARTMENTS}
    occupied = sorted([(0, 0), *places, (2, 2)], key=lambda p: (p[0] + p[1], p[0]))
    for column, row in occupied:
        x, y = _floor_point(column, row)
        if (column, row) == (2, 2):
            _plant(sheet, x, y)
        else:
            _desk(sheet, x, y)
    chairman_x, chairman_y = _floor_point(0, 0)
    _chairman(sheet, chairman_x, chairman_y)
    for column, row in occupied:
        if (column, row) in places:
            x, y = _floor_point(column, row)
            _sign(sheet, x, y, *places[(column, row)])
    _dashboard(sheet)
    buffer = io.BytesIO()
    sheet.image.save(buffer, format="PNG")
    return buffer.getvalue(), sheet.tokens


# --------------------------------------------------------------------------- animated clip


def _clip_frame(
    font: Path, index: int, percent: int
) -> tuple[Image.Image, list[dict[str, object]]]:
    image = Image.new("P", CLIP_SIZE, _C_BACKGROUND)
    image.putpalette([channel for colour in _CLIP_PALETTE for channel in colour])
    sheet = _Sheet(image, font)
    sheet.draw.fontmode = "1"  # no anti-aliasing: every pixel stays a palette entry
    sheet.text((16, 14), CLIP_TITLE, 24, _C_WHITE)
    sheet.text((16, 52), CLIP_AGENT, 18, _C_GRAY)
    for dot, (dx, dy) in enumerate(_SPINNER):
        colour = _C_AMBER if dot == index % len(_SPINNER) else _C_TRACK
        sheet.draw.ellipse((25 + dx, 97 + dy, 31 + dx, 103 + dy), fill=colour)
    sheet.text((52, 100), CLIP_STATUS, 22, _C_AMBER, anchor="lm")
    sheet.draw.rectangle((16, 140, 380, 162), fill=_C_TRACK)
    sheet.draw.rectangle((16, 140, 16 + round(364 * percent / 100), 162), fill=_C_BLUE)
    sheet.text((396, 151), f"{percent}%", 22, _C_WHITE, anchor="lm")
    sheet.text((16, 196), CLIP_COUNTER, 20, _C_GRAY)
    return image, sheet.tokens


def agents_clip(font: Path) -> tuple[bytes, list[dict[str, object]]]:
    """The animated GIF and, per frame, the boxes of its text."""
    frames: list[Image.Image] = []
    sidecar_frames: list[dict[str, object]] = []
    for index, percent in enumerate(CLIP_PROGRESS):
        image, tokens = _clip_frame(font, index, percent)
        frames.append(image)
        time_s = round(index * CLIP_FRAME_MS / 1000, 3)
        sidecar_frames.append({"index": index, "time_s": time_s, "tokens": tokens})
    buffer = io.BytesIO()
    frames[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=CLIP_FRAME_MS,
        loop=0,
        optimize=False,
    )
    return buffer.getvalue(), sidecar_frames


# --------------------------------------------------------------------------- files


def _json(data: dict[str, object]) -> bytes:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    # Keep each bbox on one line so the sidecars stay readable in a diff.
    text = re.sub(r"\[\s+(\d+),\s+(\d+),\s+(\d+),\s+(\d+)\s+\]", r"[\1, \2, \3, \4]", text)
    return (text + "\n").encode("utf-8")


def _sidecar(
    name: str,
    data: bytes,
    size: tuple[int, int],
    *,
    tokens: list[dict[str, object]] | None = None,
    frames: list[dict[str, object]] | None = None,
) -> bytes:
    sidecar: dict[str, object] = {
        "format": "hulansiao.ocr/1",
        "image": name,
        "image_sha256": hashlib.sha256(data).hexdigest(),
        "width": size[0],
        "height": size[1],
        "engine": SIDECAR_ENGINE,
    }
    if tokens is not None:
        sidecar["tokens"] = tokens
    if frames is not None:
        sidecar["frames"] = frames
    return _json(sidecar)


def post_json() -> bytes:
    return _json(
        {
            "format": "hulansiao.post/1",
            "platform": "Facebook",
            "author": AUTHOR,
            "posted_at": POSTED_AT,
            "post": POST_TEXT,
            "images": [
                {
                    "file": OFFICE_FILE,
                    "alt": OFFICE_ALT,
                    "ocr": OFFICE_FILE + SIDECAR_SUFFIX,
                }
            ],
            "video": {
                "file": CLIP_FILE,
                "caption": CLIP_CAPTION,
                "ocr": CLIP_FILE + SIDECAR_SUFFIX,
            },
        }
    )


def build(fixture_dir: Path) -> dict[str, bytes]:
    """Every generated file of the fixture (relative name -> bytes), drawn with its font."""
    font = fixture_dir / FONT_FILE
    office, office_tokens = office_picture(font)
    clip, clip_frames = agents_clip(font)
    return {
        POST_FILE: post_json(),
        OFFICE_FILE: office,
        OFFICE_FILE + SIDECAR_SUFFIX: _sidecar(
            OFFICE_FILE, office, OFFICE_SIZE, tokens=office_tokens
        ),
        CLIP_FILE: clip,
        CLIP_FILE + SIDECAR_SUFFIX: _sidecar(CLIP_FILE, clip, CLIP_SIZE, frames=clip_frames),
    }


def characters() -> str:
    """Every character drawn into the pictures (the glyphs the subset font must hold)."""
    texts = [
        OFFICE_TITLE,
        OFFICE_SUBTITLE,
        ORG_TITLE,
        CHAIRMAN_PLATE,
        DASHBOARD_TITLE,
        BADGE,
        CLIP_TITLE,
        CLIP_AGENT,
        CLIP_STATUS,
        CLIP_COUNTER,
        "0123456789%",
    ]
    texts += [label + product for _, label, product in DEPARTMENTS]
    texts += [label + value for label, value in KPI_CARDS]
    return "".join(sorted(set("".join(texts))))


# --------------------------------------------------------------------------- unit-test builders

AUDIT_DAY: Final = date(2026, 12, 30)


@functools.cache
def _pixel_png() -> str:
    """A one-pixel PNG (base64) standing in for the downscaled preview of a test picture."""
    output = io.BytesIO()
    Image.new("RGB", (1, 1), "white").save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode("ascii")


def token(text: str, x: int, y: int, w: int = 160, h: int = 28, *, score: float = 0.98) -> OcrToken:
    """An OCR token at (x, y) with width w and height h."""
    return OcrToken(text=text, bbox=(x, y, w, h), score=score)


def still(
    tokens: Sequence[OcrToken] | None,
    *,
    name: str = "office.png",
    index: int = 1,
    size: tuple[int, int] = (1600, 900),
    alt: str = "",
) -> Still:
    """A post image with the given OCR tokens (None: no OCR was available)."""
    image_id = f"image-{index}"
    media = MediaItem(
        id=image_id, mime="image/png", width=size[0], height=size[1], data_b64=_pixel_png()
    )
    return Still(
        image_id=image_id,
        name=name,
        width=size[0],
        height=size[1],
        alt=alt,
        caption="",
        tokens=None if tokens is None else tuple(tokens),
        media=media,
    )


def clip(
    frames: Sequence[Sequence[OcrToken]],
    *,
    name: str = "office.gif",
    size: tuple[int, int] = CLIP_SIZE,
    step_s: float = 0.4,
) -> Clip:
    """An animation whose sampled frames carry the given OCR tokens."""
    items: list[ClipFrame] = []
    for index, tokens in enumerate(frames):
        image_id = f"clip-1-frame-{index:04d}"
        media = MediaItem(
            id=image_id, mime="image/png", width=size[0], height=size[1], data_b64=_pixel_png()
        )
        items.append(
            ClipFrame(
                image_id=image_id,
                index=index,
                time_s=round(index * step_s, 3),
                tokens=tuple(tokens),
                signature=bytes([index * 40 % 256]) * 1024,
                media=media,
            )
        )
    return Clip("clip-1", name, "", tuple(items))


def post(
    text: str = "",
    *,
    posted_on: date | None = None,
    author: str = "",
    captions: Sequence[str] = (),
    links: Sequence[str] = (),
    stills: Sequence[Still] = (),
    clips: Sequence[Clip] = (),
) -> Post:
    """A loaded post, as the bundle loader would return it."""
    return Post(
        text=text,
        source="test post",
        author=author,
        posted_on=posted_on,
        captions=tuple(captions),
        links=tuple(links),
        stills=tuple(stills),
        clips=tuple(clips),
    )


def view(post: Post, *, audit_date: date = AUDIT_DAY) -> PostView:
    """The detectors' view of a post on an audit date, with the bundled registry."""
    return PostView(post, audit_date=audit_date, registry=load_registry())


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m hulansiao_testkit.guru FIXTURE_DIR", file=sys.stderr)
        return 2
    fixture_dir = Path(argv[0])
    for name, data in build(fixture_dir).items():
        (fixture_dir / name).write_bytes(data)
        print(f"wrote {fixture_dir / name} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
