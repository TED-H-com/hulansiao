"""Cropped pictures: part of a chart or table image is in the file but hidden on the slide.

PowerPoint crops a picture with <a:srcRect> in p:blipFill; the full image stays in ppt/media,
so whatever was cropped away (a total row, the latest quarter, an axis) is still in the file.
The crop is read from the XML. Whether the hidden strip holds data cannot be told without
looking at the image, so these findings are probabilistic: stronger for pictures named or
described as charts, tables or screenshots, or stored as EMF/WMF (pasted Excel charts), weaker
for other pictures on slides that state figures.
"""

from __future__ import annotations

import re
from typing import Final

from hulansiao.core.models import (
    Basis,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    SlideAnchor,
    Verdict,
)
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck, Picture, Slide
from hulansiao.engines.pptx_forensics.facts import FactTable, slide_name

CROP: Final = "pptx.crop"
#: srcRect values are in 1/1000 of a percent of the image size.
_FULL: Final = 100_000
#: A side cropped by less than this share is treated as trimming a border.
MIN_DATA_CROP: Final = 0.02
#: Pictures that do not look like data are reported only from this crop on.
MIN_OTHER_CROP: Final = 0.10
_DATA_NAME: Final = re.compile(
    r"chart|graph|plot|table|screenshot|screen shot|excel|sheet|dashboard|report|data"
    r"|圖表|表格|截圖|報表|數據|資料|營收|財報|試算表",
    re.IGNORECASE,
)
_VECTOR_MEDIA: Final = (".emf", ".wmf")
_PHOTO_MEDIA: Final = (".jpg", ".jpeg")
_SIDES: Final = ("left", "top", "right", "bottom")


def _data_like(picture: Picture) -> bool:
    media = (picture.media_part or "").lower()
    return bool(_DATA_NAME.search(f"{picture.shape_name} {picture.descr}")) or media.endswith(
        _VECTOR_MEDIA
    )


def crop_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    stating = {f.slide_index for f in facts.facts if f.shown}
    findings: list[Finding] = []
    for slide in deck.slides:
        for picture in slide.pictures:
            if picture.crop is None:
                continue
            shares = [max(0, side) / _FULL for side in picture.crop]
            largest = max(shares)
            if _data_like(picture):
                if largest >= MIN_DATA_CROP:
                    findings.append(_finding(deck, slide, picture, shares, 0.6))
                continue
            media = (picture.media_part or "").lower()
            if (
                slide.index in stating
                and largest >= MIN_OTHER_CROP
                and not media.endswith(_PHOTO_MEDIA)
            ):
                findings.append(_finding(deck, slide, picture, shares, 0.45))
    return findings


def _finding(
    deck: Deck, slide: Slide, picture: Picture, shares: list[float], confidence: float
) -> Finding:
    cropped = [
        f"{round(share * 100, 1):g}% from the {side}"
        for side, share in zip(_SIDES, shares, strict=True)
        if share > 0
    ]
    what = picture.descr or picture.shape_name or "a picture"
    name = slide_name(deck, slide.index)
    anchor = SlideAnchor(
        slide_index=slide.index,
        part=slide.part,
        quote=f"{picture.shape_name or 'picture'}: srcRect crops " + ", ".join(cropped),
        xpath=f"{picture.xpath}/p:blipFill/a:srcRect",
        printed_number=slide.printed_number.raw if slide.printed_number else None,
    )
    stored = f" The full image is stored as {picture.media_part}." if picture.media_part else ""
    return make_finding(
        engine=EngineId.PPTX,
        detector=CROP,
        title=f"Slide {slide.index}: picture '{what}' is cropped ({', '.join(cropped)})",
        claim_text=what,
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.CHERRY_PICKED,
        basis=Basis.PROBABILISTIC,
        confidence=confidence,
        explanation=(
            f"On {name}, the picture '{what}' is shown cropped: {', '.join(cropped)} of the "
            f"image is outside the visible area.{stored} Whether the hidden part holds data "
            "(for example a total row or a later period) was not checked; open the original "
            "image and compare it with what the slide shows."
        ),
        evidence=[anchor],
        claim_anchors=[anchor],
        tags=[FindingTag.HIDDEN_CONTENT],
        trace={
            "media_part": picture.media_part,
            "crop_left": shares[0],
            "crop_top": shares[1],
            "crop_right": shares[2],
            "crop_bottom": shares[3],
            "data_like": confidence >= 0.6,
        },
        key=f"{slide.part}|{picture.xpath}",
    )
