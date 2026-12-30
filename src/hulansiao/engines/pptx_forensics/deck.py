"""Raw .pptx reader built on zipfile + lxml (not a lossy text converter).

It keeps what decks lose when flattened to text: physical slide order from p:sldIdLst,
hidden slides (p:sld/@show="0"), printed page-number text versus physical index, speaker
notes per slide, legacy and modern comments, chart parts and the workbooks embedded behind
them, picture crops (a:srcRect), and docProps metadata. Browser-safe (no network imports).
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from typing import Final, Literal

from lxml import etree

from hulansiao.core.errors import InputError
from hulansiao.core.ids import sha256_hex
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.xmlsafe import parse_xml
from hulansiao.core.zipsafe import SafeZip

NS: Final = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
    "ep": "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
    "p188": "http://schemas.microsoft.com/office/powerpoint/2018/8/main",
}
_R_ID = f"{{{NS['r']}}}id"
_R_EMBED = f"{{{NS['r']}}}embed"

_PAGE_NUMBER = re.compile(
    r"^\s*(?:[-–—]\s*)?(?:p(?:age)?\.?\s*|第\s*|頁\s*)?(\d{1,3})(?:\s*頁)?(?:\s*/\s*\d{1,3})?(?:\s*[-–—])?\s*$",
    re.IGNORECASE,
)
_FOOTER_TRAILING_NUMBER = re.compile(r"[|｜·•]\s*(\d{1,3})\s*$")


@dataclass(frozen=True)
class TextBlock:
    shape_id: str
    shape_name: str
    placeholder: str | None
    text: str
    xpath: str
    x: int | None = None
    y: int | None = None
    cx: int | None = None
    cy: int | None = None
    is_slidenum_field: bool = False
    in_table: bool = False


@dataclass(frozen=True)
class Picture:
    shape_name: str
    media_part: str | None
    crop: tuple[int, int, int, int] | None
    xpath: str
    descr: str = ""


@dataclass(frozen=True)
class ChartRef:
    chart_part: str
    embedded_part: str | None
    xpath: str


@dataclass(frozen=True)
class PrintedNumber:
    value: int
    raw: str
    block: TextBlock
    source: Literal["static_text", "field_cache"]


@dataclass(frozen=True)
class Comment:
    part: str
    slide_index: int | None
    author: str
    text: str


@dataclass(frozen=True)
class Slide:
    index: int
    part: str
    hidden: bool
    blocks: tuple[TextBlock, ...]
    notes_part: str | None = None
    notes_blocks: tuple[TextBlock, ...] = ()
    pictures: tuple[Picture, ...] = ()
    charts: tuple[ChartRef, ...] = ()
    comments: tuple[Comment, ...] = ()
    printed_number: PrintedNumber | None = None

    @property
    def text(self) -> str:
        skip = self.printed_number.block.xpath if self.printed_number else None
        return "\n".join(b.text for b in self.blocks if b.text and b.xpath != skip)

    @property
    def notes_text(self) -> str:
        return "\n".join(
            b.text
            for b in self.notes_blocks
            if b.text and b.placeholder not in {"sldNum", "sldImg"}
        )

    @property
    def title(self) -> str:
        for block in self.blocks:
            if block.placeholder in {"title", "ctrTitle"} and block.text.strip():
                return block.text.strip().splitlines()[0]
        for block in self.blocks:
            if block.text.strip() and (
                self.printed_number is None or block is not self.printed_number.block
            ):
                return block.text.strip().splitlines()[0]
        return ""


@dataclass(frozen=True)
class Deck:
    slides: tuple[Slide, ...]
    slide_width: int
    slide_height: int
    core: dict[str, str] = field(default_factory=dict)
    app: dict[str, str] = field(default_factory=dict)
    embeddings: tuple[str, ...] = ()
    orphan_comments: tuple[Comment, ...] = ()
    sha256: str = ""
    size: int = 0

    @property
    def title(self) -> str:
        if self.core.get("title"):
            return self.core["title"]
        for slide in self.slides:
            if slide.title:
                return slide.title
        return ""


# --------------------------------------------------------------------------- parsing


def read_deck(data: bytes, *, limits: Limits = DEFAULT_LIMITS, name: str = "deck.pptx") -> Deck:
    with SafeZip(data, limits=limits, label=name) as archive:
        if not archive.has("ppt/presentation.xml"):
            raise InputError(f"{name} has no ppt/presentation.xml; it is not a PowerPoint deck")
        reader = _Reader(archive, limits)
        return reader.deck(sha256_hex(data), len(data))


class _Reader:
    def __init__(self, archive: SafeZip, limits: Limits) -> None:
        self.archive = archive
        self.limits = limits

    def xml(self, part: str) -> etree._Element:
        return parse_xml(self.archive.read(part), part=part, max_bytes=self.limits.xml_max_bytes)

    def rels(self, part: str) -> dict[str, tuple[str, str]]:
        """Relationship id -> (type suffix, absolute target part or external URL)."""
        folder, base = posixpath.split(part)
        rels_part = posixpath.join(folder, "_rels", base + ".rels")
        if not self.archive.has(rels_part):
            return {}
        root = self.xml(rels_part)
        out: dict[str, tuple[str, str]] = {}
        for rel in root.findall("pr:Relationship", NS):
            rid = rel.get("Id") or ""
            rtype = (rel.get("Type") or "").rsplit("/", 1)[-1]
            target = rel.get("Target") or ""
            if rel.get("TargetMode") == "External":
                out[rid] = (rtype, target)
            else:
                out[rid] = (rtype, posixpath.normpath(posixpath.join(folder, target)))
        return out

    def deck(self, digest: str, size: int) -> Deck:
        pres = self.xml("ppt/presentation.xml")
        sld_sz = pres.find("p:sldSz", NS)
        width = int(sld_sz.get("cx", "9144000")) if sld_sz is not None else 9144000
        height = int(sld_sz.get("cy", "6858000")) if sld_sz is not None else 6858000
        pres_rels = self.rels("ppt/presentation.xml")
        slide_parts: list[str] = []
        for sld_id in pres.findall("p:sldIdLst/p:sldId", NS):
            rel = pres_rels.get(sld_id.get(_R_ID) or "")
            if rel and rel[0] == "slide" and self.archive.has(rel[1]):
                slide_parts.append(rel[1])
        slide_index = {part: i for i, part in enumerate(slide_parts, start=1)}
        slides = [self.slide(i, part, width, height) for i, part in enumerate(slide_parts, start=1)]
        orphans = self.orphan_comments(slide_index, slides)
        embeddings = tuple(sorted(n for n in self.archive.names if n.startswith("ppt/embeddings/")))
        return Deck(
            slides=tuple(slides),
            slide_width=width,
            slide_height=height,
            core=self.core_props(),
            app=self.app_props(),
            embeddings=embeddings,
            orphan_comments=orphans,
            sha256=digest,
            size=size,
        )

    def slide(self, index: int, part: str, width: int, height: int) -> Slide:
        root = self.xml(part)
        tree = root.getroottree()
        rels = self.rels(part)
        blocks = tuple(_text_blocks(root, tree))
        pictures = tuple(_pictures(root, tree, rels))
        charts = tuple(self.charts(root, tree, rels))
        notes_part = next(
            (target for rtype, target in rels.values() if rtype == "notesSlide"), None
        )
        notes_blocks: tuple[TextBlock, ...] = ()
        if notes_part and self.archive.has(notes_part):
            notes_root = self.xml(notes_part)
            notes_blocks = tuple(_text_blocks(notes_root, notes_root.getroottree()))
        comments = tuple(self.comments_for(index, rels))
        return Slide(
            index=index,
            part=part,
            hidden=root.get("show") == "0",
            blocks=blocks,
            notes_part=notes_part,
            notes_blocks=notes_blocks,
            pictures=pictures,
            charts=charts,
            comments=comments,
            printed_number=_printed_number(blocks, width, height),
        )

    def charts(
        self, root: etree._Element, tree: etree._ElementTree, rels: dict[str, tuple[str, str]]
    ) -> list[ChartRef]:
        out: list[ChartRef] = []
        for chart in root.iter(f"{{{NS['c']}}}chart"):
            rel = rels.get(chart.get(_R_ID) or "")
            if not rel or rel[0] != "chart" or not self.archive.has(rel[1]):
                continue
            chart_part = rel[1]
            embedded: str | None = None
            chart_rels = self.rels(chart_part)
            chart_root = self.xml(chart_part)
            ext = chart_root.find("c:externalData", NS)
            if ext is not None:
                target = chart_rels.get(ext.get(_R_ID) or "")
                if target and self.archive.has(target[1]):
                    embedded = target[1]
            out.append(
                ChartRef(chart_part=chart_part, embedded_part=embedded, xpath=tree.getpath(chart))
            )
        return out

    def comments_for(self, index: int, rels: dict[str, tuple[str, str]]) -> list[Comment]:
        out: list[Comment] = []
        for rtype, target in rels.values():
            if rtype == "comments" and self.archive.has(target):
                out.extend(self.parse_comments(target, index))
        return out

    def parse_comments(self, part: str, slide_index: int | None) -> list[Comment]:
        root = self.xml(part)
        authors = self.comment_authors()
        out: list[Comment] = []
        for cm in root.findall("p:cm", NS):
            text = "".join(cm.findtext("p:text", default="", namespaces=NS))
            author = authors.get(cm.get("authorId") or "", "")
            out.append(
                Comment(part=part, slide_index=slide_index, author=author, text=text.strip())
            )
        for cm in root.findall("p188:cm", NS):
            text = "\n".join("".join(t.itertext()) for t in cm.iter(f"{{{NS['a']}}}p"))
            author = authors.get(cm.get("authorId") or "", "")
            out.append(
                Comment(part=part, slide_index=slide_index, author=author, text=text.strip())
            )
        return out

    def comment_authors(self) -> dict[str, str]:
        authors: dict[str, str] = {}
        for part in ("ppt/commentAuthors.xml", "ppt/authors.xml"):
            if self.archive.has(part):
                root = self.xml(part)
                for author in root.iter():
                    if author.get("id") is not None and author.get("name") is not None:
                        authors[author.get("id") or ""] = author.get("name") or ""
        return authors

    def orphan_comments(
        self, slide_index: dict[str, int], slides: list[Slide]
    ) -> tuple[Comment, ...]:
        seen = {c.part for s in slides for c in s.comments}
        out: list[Comment] = []
        for name in self.archive.names:
            if name.startswith("ppt/comments/") and name.endswith(".xml") and name not in seen:
                out.extend(self.parse_comments(name, None))
        del slide_index
        return tuple(out)

    def core_props(self) -> dict[str, str]:
        if not self.archive.has("docProps/core.xml"):
            return {}
        root = self.xml("docProps/core.xml")
        fields = {
            "title": "dc:title",
            "creator": "dc:creator",
            "last_modified_by": "cp:lastModifiedBy",
            "revision": "cp:revision",
            "created": "dcterms:created",
            "modified": "dcterms:modified",
            "subject": "dc:subject",
        }
        out: dict[str, str] = {}
        for key, tag in fields.items():
            value = root.findtext(tag, default="", namespaces=NS).strip()
            if value:
                out[key] = value
        return out

    def app_props(self) -> dict[str, str]:
        if not self.archive.has("docProps/app.xml"):
            return {}
        root = self.xml("docProps/app.xml")
        out: dict[str, str] = {}
        for key in ("Slides", "Notes", "HiddenSlides", "Application", "AppVersion", "Company"):
            value = root.findtext(f"ep:{key}", default="", namespaces=NS).strip()
            if value:
                out[key] = value
        return out


def _paragraph_text(paragraph: etree._Element) -> tuple[str, bool]:
    parts: list[str] = []
    slidenum = False
    for child in paragraph:
        tag = etree.QName(child).localname
        if tag in {"r", "fld"}:
            parts.append(child.findtext("a:t", default="", namespaces=NS))
            if tag == "fld" and (child.get("type") or "").lower() == "slidenum":
                slidenum = True
        elif tag == "br":
            parts.append("\n")
    return "".join(parts), slidenum


def _text_blocks(root: etree._Element, tree: etree._ElementTree) -> list[TextBlock]:
    blocks: list[TextBlock] = []
    for shape in root.iter(f"{{{NS['p']}}}sp"):
        tx = shape.find("p:txBody", NS)
        if tx is None:
            continue
        paragraphs = [_paragraph_text(p) for p in tx.findall("a:p", NS)]
        text = "\n".join(t for t, _ in paragraphs).strip()
        c_nv = shape.find("p:nvSpPr/p:cNvPr", NS)
        ph = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
        placeholder = (ph.get("type") or "body") if ph is not None else None
        x, y, cx, cy = _geometry(shape.find("p:spPr/a:xfrm", NS))
        blocks.append(
            TextBlock(
                shape_id=c_nv.get("id", "") if c_nv is not None else "",
                shape_name=c_nv.get("name", "") if c_nv is not None else "",
                placeholder=placeholder,
                text=text,
                xpath=tree.getpath(shape),
                x=x,
                y=y,
                cx=cx,
                cy=cy,
                is_slidenum_field=any(flag for _, flag in paragraphs),
            )
        )
    for frame in root.iter(f"{{{NS['p']}}}graphicFrame"):
        table = frame.find(".//a:tbl", NS)
        if table is None:
            continue
        rows: list[str] = []
        for tr in table.findall("a:tr", NS):
            cells = []
            for tc in tr.findall("a:tc", NS):
                cell_text = " ".join(
                    _paragraph_text(p)[0] for p in tc.findall(".//a:p", NS)
                ).strip()
                cells.append(cell_text)
            rows.append(" | ".join(cells))
        c_nv = frame.find("p:nvGraphicFramePr/p:cNvPr", NS)
        x, y, cx, cy = _geometry(frame.find("p:xfrm", NS))
        blocks.append(
            TextBlock(
                shape_id=c_nv.get("id", "") if c_nv is not None else "",
                shape_name=c_nv.get("name", "") if c_nv is not None else "",
                placeholder=None,
                text="\n".join(rows).strip(),
                xpath=tree.getpath(frame),
                x=x,
                y=y,
                cx=cx,
                cy=cy,
                in_table=True,
            )
        )
    return blocks


def _geometry(xfrm: etree._Element | None) -> tuple[int | None, int | None, int | None, int | None]:
    if xfrm is None:
        return None, None, None, None
    off = xfrm.find("a:off", NS)
    ext = xfrm.find("a:ext", NS)

    def num(element: etree._Element | None, key: str) -> int | None:
        if element is None:
            return None
        value = element.get(key)
        try:
            return int(value) if value is not None else None
        except ValueError:
            return None

    return num(off, "x"), num(off, "y"), num(ext, "cx"), num(ext, "cy")


def _pictures(
    root: etree._Element, tree: etree._ElementTree, rels: dict[str, tuple[str, str]]
) -> list[Picture]:
    out: list[Picture] = []
    for pic in root.iter(f"{{{NS['p']}}}pic"):
        c_nv = pic.find("p:nvPicPr/p:cNvPr", NS)
        blip = pic.find("p:blipFill/a:blip", NS)
        media: str | None = None
        if blip is not None:
            rel = rels.get(blip.get(_R_EMBED) or "")
            media = rel[1] if rel else None
        src = pic.find("p:blipFill/a:srcRect", NS)
        crop: tuple[int, int, int, int] | None = None
        if src is not None:
            values = tuple(int(src.get(k, "0") or 0) for k in ("l", "t", "r", "b"))
            if any(values):
                crop = (values[0], values[1], values[2], values[3])
        out.append(
            Picture(
                shape_name=c_nv.get("name", "") if c_nv is not None else "",
                media_part=media,
                crop=crop,
                xpath=tree.getpath(pic),
                descr=(c_nv.get("descr", "") if c_nv is not None else ""),
            )
        )
    return out


def _printed_number(blocks: tuple[TextBlock, ...], width: int, height: int) -> PrintedNumber | None:
    """Find the page number a reader sees on the slide, if any.

    Static text in a small box near the top or bottom edge (or a slide-number / footer
    placeholder) that is only a 1-3 digit number. Slide-number fields are recorded as
    "field_cache": PowerPoint recomputes them, so they cannot reveal deleted slides.
    """
    candidates: list[tuple[int, PrintedNumber]] = []
    for block in blocks:
        text = block.text.strip()
        if not text or "\n" in text or block.in_table:
            continue
        match = _PAGE_NUMBER.match(text) or _FOOTER_TRAILING_NUMBER.search(text)
        if match is None:
            continue
        value = int(match.group(1))
        near_edge = False
        small = True
        if block.y is not None and block.cy is not None:
            near_edge = block.y + block.cy >= 0.85 * height or block.y <= 0.08 * height
            small = block.cy <= 0.15 * height
        if block.x is not None and block.cx is not None:
            small = small and block.cx <= 0.5 * width
        rank = 0
        if block.placeholder == "sldNum":
            rank = 3
        elif block.placeholder == "ftr" and near_edge:
            rank = 2
        elif near_edge and small:
            rank = 1
        if rank == 0:
            continue
        source: Literal["static_text", "field_cache"] = (
            "field_cache" if block.is_slidenum_field else "static_text"
        )
        candidates.append((rank, PrintedNumber(value=value, raw=text, block=block, source=source)))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], -(item[1].block.y or 0), -(item[1].block.x or 0)))
    return candidates[0][1]
