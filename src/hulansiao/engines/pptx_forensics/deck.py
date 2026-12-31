"""Raw .pptx reader built on SafeZip + lxml (not a lossy text converter).

It keeps what decks lose when flattened to text: physical slide order from p:sldIdLst,
hidden slides (p:sld/@show="0"), printed page-number text versus physical index, speaker
notes per slide, legacy and modern comments, chart caches and the workbooks embedded behind
them, picture crops (a:srcRect), sections, and docProps metadata. Every paragraph, table
cell and chart point keeps the XPath a reader can open. Browser-safe (no network imports).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, Literal

from lxml import etree

from hulansiao.core.errors import InputError
from hulansiao.core.ids import sha256_hex
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.numbers import normalize_width
from hulansiao.core.xmlsafe import parse_xml
from hulansiao.core.zipsafe import SafeZip
from hulansiao.engines.pptx_forensics.charts import ChartData, parse_chart
from hulansiao.engines.pptx_forensics.workbook import WORKBOOK_SUFFIXES, Workbook, read_workbook

NS: Final = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
    "ep": "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties",
    "vt": "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
    "p14": "http://schemas.microsoft.com/office/powerpoint/2010/main",
    "p188": "http://schemas.microsoft.com/office/powerpoint/2018/8/main",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
}
_R_ID = f"{{{NS['r']}}}id"
_R_EMBED = f"{{{NS['r']}}}embed"
_FALLBACK = f"{{{NS['mc']}}}Fallback"

APP_XML: Final = "docProps/app.xml"
CORE_XML: Final = "docProps/core.xml"
PRESENTATION_XML: Final = "ppt/presentation.xml"
#: Embedded workbooks parsed per deck; more are listed but not opened.
MAX_WORKBOOKS: Final = 64
#: Placeholders that never carry deck claims (slide number, date, slide image on notes pages).
NON_CONTENT_PLACEHOLDERS: Final = frozenset({"sldNum", "sldImg", "dt", "hdr", "ftr"})

_PAGE_NUMBER = re.compile(
    r"(?P<dash>[-–—]\s*)?(?P<prefix>p(?:age)?\.?|第|頁)?\s*(?P<page>[0-9]{1,3})"
    r"(?:\s*(?P<suffix>頁))?(?:\s*(?:/\s*(?:共\s*)?|of\s+|共\s*)"
    r"(?P<total>[0-9]{1,3})(?:\s*頁)?)?(?(dash)\s*[-–—])",
    re.IGNORECASE,
)
_FOOTER_DIVIDER = re.compile(r"[|·•]")


def printed_page_value(text: str, *, explicit: bool = False) -> int | None:
    """Parse a printed page label, possibly after a divider in a running footer.

    Require a page word when the layout cannot distinguish a page number from a count.
    Keep any total as a sanity check only.
    """
    if len(text) > 200 or "\n" in text:
        return None
    label = _FOOTER_DIVIDER.split(normalize_width(text))[-1].strip()
    match = _PAGE_NUMBER.fullmatch(label)
    if match is None or (explicit and not (match["prefix"] or match["suffix"])):
        return None
    page = int(match["page"])
    if page == 0 or (match["total"] and int(match["total"]) < page):
        return None
    return page


@dataclass(frozen=True)
class Paragraph:
    text: str
    xpath: str


@dataclass(frozen=True)
class TableCell:
    row: int
    col: int
    text: str
    xpath: str
    merged: bool = False


@dataclass(frozen=True)
class Table:
    rows: tuple[tuple[TableCell, ...], ...]

    def row_text(self, row: int) -> str:
        return " | ".join(cell.text for cell in self.rows[row])

    def label(self, row: int, col: int) -> str:
        """Text of a cell, or of the merged cell that covers it."""
        cells = self.rows[row]
        if col >= len(cells):
            return ""
        cell = cells[col]
        if cell.text or not cell.merged:
            return cell.text
        for left in range(col - 1, -1, -1):
            if cells[left].text:
                return cells[left].text
        for up in range(row - 1, -1, -1):
            above = self.rows[up]
            if col < len(above) and above[col].text:
                return above[col].text
        return ""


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
    paragraphs: tuple[Paragraph, ...] = ()
    table: Table | None = None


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
    data: ChartData | None = None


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
    xpath: str = ""
    created: str = ""


@dataclass(frozen=True)
class Section:
    name: str
    slide_ids: tuple[int, ...]
    missing: tuple[int, ...]
    xpath: str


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
    slide_id: int | None = None

    @property
    def text(self) -> str:
        skip = self.printed_number.block.xpath if self.printed_number else None
        return "\n".join(b.text for b in self.blocks if b.text and b.xpath != skip)

    @property
    def notes_text(self) -> str:
        return "\n".join(b.text for b in self.notes_content_blocks if b.text)

    @property
    def content_blocks(self) -> tuple[TextBlock, ...]:
        """Slide text that can carry claims: no page number, date or slide-number boxes."""
        skip = self.printed_number.block.xpath if self.printed_number else None
        return tuple(
            b
            for b in self.blocks
            if b.xpath != skip and b.placeholder not in NON_CONTENT_PLACEHOLDERS
        )

    @property
    def notes_content_blocks(self) -> tuple[TextBlock, ...]:
        return tuple(b for b in self.notes_blocks if b.placeholder not in NON_CONTENT_PLACEHOLDERS)

    @property
    def title(self) -> str:
        block = self.title_block
        if block is not None:
            return block.text.strip().splitlines()[0]
        for candidate in self.blocks:
            if candidate.text.strip() and (
                self.printed_number is None or candidate is not self.printed_number.block
            ):
                return candidate.text.strip().splitlines()[0]
        return ""

    @property
    def title_block(self) -> TextBlock | None:
        for block in self.blocks:
            if block.placeholder in {"title", "ctrTitle"} and block.text.strip():
                return block
        return None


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
    app_headings: tuple[tuple[str, int], ...] = ()
    app_titles: tuple[str, ...] = ()
    sections: tuple[Section, ...] = ()
    workbooks: Mapping[str, Workbook] = field(default_factory=dict)
    part_text: Mapping[str, str] = field(default_factory=dict)
    problems: tuple[str, ...] = ()

    @property
    def title(self) -> str:
        if self.core.get("title"):
            return self.core["title"]
        for slide in self.slides:
            if slide.title:
                return slide.title
        return ""


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


# --------------------------------------------------------------------------- parsing


def read_deck(data: bytes, *, limits: Limits = DEFAULT_LIMITS, name: str = "deck.pptx") -> Deck:
    with SafeZip(data, limits=limits, label=name) as archive:
        if not archive.has(PRESENTATION_XML):
            raise InputError(f"{name} has no ppt/presentation.xml; it is not a PowerPoint deck")
        reader = _Reader(archive, limits)
        return reader.deck(sha256_hex(data), len(data))


class _Reader:
    def __init__(self, archive: SafeZip, limits: Limits) -> None:
        self.archive = archive
        self.limits = limits
        self.problems: list[str] = []
        self._authors: dict[str, str] | None = None

    def xml(self, part: str) -> etree._Element:
        return parse_xml(self.archive.read(part), part=part, max_bytes=self.limits.xml_max_bytes)

    def optional_xml(self, part: str) -> etree._Element | None:
        """Parse a secondary part; a broken one is recorded as a problem, not a failure."""
        try:
            return self.xml(part)
        except InputError as exc:
            self.problems.append(f"{part} was not read: {exc.message}")
            return None

    def text(self, part: str) -> str:
        return self.archive.read(part).decode("utf-8", errors="replace")

    def rels(self, part: str) -> dict[str, tuple[str, str]]:
        """Relationship id -> (type suffix, internal package part)."""
        folder, base = posixpath.split(part)
        rels_part = posixpath.join(folder, "_rels", base + ".rels")
        if not self.archive.has(rels_part):
            return {}
        root = self.optional_xml(rels_part)
        if root is None:
            return {}
        out: dict[str, tuple[str, str]] = {}
        for rel in root.findall("pr:Relationship", NS):
            rid = rel.get("Id") or ""
            rtype = (rel.get("Type") or "").rsplit("/", 1)[-1]
            target = rel.get("Target") or ""
            if rel.get("TargetMode") == "External" or target.startswith("//"):
                continue
            # OPC permits package-root references like /ppt/slides/slide1.xml.
            # ZIP member names never include that initial slash.
            path = target[1:] if target.startswith("/") else posixpath.join(folder, target)
            out[rid] = (rtype, posixpath.normpath(path))
        return out

    def deck(self, digest: str, size: int) -> Deck:
        pres = self.xml(PRESENTATION_XML)
        sld_sz = pres.find("p:sldSz", NS)
        width = int(sld_sz.get("cx", "9144000")) if sld_sz is not None else 9144000
        height = int(sld_sz.get("cy", "6858000")) if sld_sz is not None else 6858000
        pres_rels = self.rels(PRESENTATION_XML)
        slide_parts: list[tuple[str, int | None]] = []
        for sld_id in pres.findall("p:sldIdLst/p:sldId", NS):
            rel = pres_rels.get(sld_id.get(_R_ID) or "")
            if rel and rel[0] == "slide" and self.archive.has(rel[1]):
                slide_parts.append((rel[1], _int(sld_id.get("id"))))
            else:
                # Skipping a broken link would renumber subsequent evidence and
                # could manufacture a gap between consecutive printed pages.
                raise InputError(
                    f"Cannot read slide {len(slide_parts) + 1} from the presentation. "
                    "Re-export the deck."
                )
        if not slide_parts:
            raise InputError("The presentation has no readable slides. Re-export the deck.")
        slides = [
            self.slide(i, part, sid, width, height)
            for i, (part, sid) in enumerate(slide_parts, start=1)
        ]
        ids = {s.slide_id for s in slides if s.slide_id is not None}
        orphans = self.orphan_comments(slides)
        embeddings = tuple(sorted(n for n in self.archive.names if n.startswith("ppt/embeddings/")))
        headings, titles = self.app_vectors()
        part_text = {
            part: self.text(part) for part in (APP_XML, PRESENTATION_XML) if self.archive.has(part)
        }
        part_text.update({c.part: self.text(c.part) for c in orphans if c.part not in part_text})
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
            app_headings=headings,
            app_titles=titles,
            sections=_sections(pres, ids),
            workbooks=self.workbooks(slides),
            part_text=part_text,
            problems=tuple(self.problems),
        )

    def slide(self, index: int, part: str, slide_id: int | None, width: int, height: int) -> Slide:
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
            notes_root = self.optional_xml(notes_part)
            if notes_root is not None:
                notes_blocks = tuple(_text_blocks(notes_root, notes_root.getroottree()))
        comments = tuple(self.comments_for(index, rels))
        return Slide(
            index=index,
            part=part,
            hidden=root.get("show") in {"0", "false"},
            blocks=blocks,
            notes_part=notes_part,
            notes_blocks=notes_blocks,
            pictures=pictures,
            charts=charts,
            comments=comments,
            printed_number=_printed_number(blocks, width, height),
            slide_id=slide_id,
        )

    def charts(
        self, root: etree._Element, tree: etree._ElementTree, rels: dict[str, tuple[str, str]]
    ) -> list[ChartRef]:
        out: list[ChartRef] = []
        for chart in root.iter(f"{{{NS['c']}}}chart"):
            if _in_fallback(chart):
                continue
            rel = rels.get(chart.get(_R_ID) or "")
            if not rel or rel[0] != "chart" or not self.archive.has(rel[1]):
                continue
            chart_part = rel[1]
            chart_root = self.optional_xml(chart_part)
            if chart_root is None:
                continue
            embedded: str | None = None
            ext = chart_root.find("c:externalData", NS)
            if ext is not None:
                target = self.rels(chart_part).get(ext.get(_R_ID) or "")
                if target and self.archive.has(target[1]):
                    embedded = target[1]
            out.append(
                ChartRef(
                    chart_part=chart_part,
                    embedded_part=embedded,
                    xpath=tree.getpath(chart),
                    data=parse_chart(chart_root, chart_part),
                )
            )
        return out

    def workbooks(self, slides: list[Slide]) -> dict[str, Workbook]:
        parts: list[str] = []
        for slide in slides:
            for chart in slide.charts:
                part = chart.embedded_part
                if part and part.lower().endswith(WORKBOOK_SUFFIXES) and part not in parts:
                    parts.append(part)
        out: dict[str, Workbook] = {}
        for part in parts[:MAX_WORKBOOKS]:
            try:
                out[part] = read_workbook(self.archive.read(part), part=part, limits=self.limits)
            except InputError as exc:
                self.problems.append(f"{part} was not read: {exc.message}")
        if len(parts) > MAX_WORKBOOKS:
            self.problems.append(
                f"{len(parts) - MAX_WORKBOOKS} embedded workbooks beyond the first "
                f"{MAX_WORKBOOKS} were not opened"
            )
        return out

    def comments_for(self, index: int, rels: dict[str, tuple[str, str]]) -> list[Comment]:
        out: list[Comment] = []
        for rtype, target in rels.values():
            if rtype == "comments" and self.archive.has(target):
                out.extend(self.parse_comments(target, index))
        return out

    def parse_comments(self, part: str, slide_index: int | None) -> list[Comment]:
        root = self.optional_xml(part)
        if root is None:
            return []
        tree = root.getroottree()
        authors = self.comment_authors()
        out: list[Comment] = []
        for cm in root.findall("p:cm", NS):
            text = "".join(cm.findtext("p:text", default="", namespaces=NS))
            out.append(
                Comment(
                    part=part,
                    slide_index=slide_index,
                    author=authors.get(cm.get("authorId") or "", ""),
                    text=text.strip(),
                    xpath=tree.getpath(cm),
                    created=cm.get("dt") or "",
                )
            )
        for cm in root.findall("p188:cm", NS):
            threads = [cm, *cm.findall("p188:replyLst/p188:reply", NS)]
            for entry in threads:
                lines = ("".join(p.itertext()).strip() for p in _comment_paragraphs(entry))
                text = "\n".join(line for line in lines if line)
                out.append(
                    Comment(
                        part=part,
                        slide_index=slide_index,
                        author=authors.get(entry.get("authorId") or "", ""),
                        text=text.strip(),
                        xpath=tree.getpath(entry),
                        created=entry.get("created") or "",
                    )
                )
        return out

    def comment_authors(self) -> dict[str, str]:
        if self._authors is not None:
            return self._authors
        authors: dict[str, str] = {}
        for part in ("ppt/commentAuthors.xml", "ppt/authors.xml"):
            if self.archive.has(part):
                root = self.optional_xml(part)
                if root is None:
                    continue
                for author in root.iter():
                    if author.get("id") is not None and author.get("name") is not None:
                        authors[author.get("id") or ""] = author.get("name") or ""
        self._authors = authors
        return authors

    def orphan_comments(self, slides: list[Slide]) -> tuple[Comment, ...]:
        seen = {c.part for s in slides for c in s.comments}
        out: list[Comment] = []
        for name in self.archive.names:
            if name.startswith("ppt/comments/") and name.endswith(".xml") and name not in seen:
                out.extend(self.parse_comments(name, None))
        return tuple(out)

    def core_props(self) -> dict[str, str]:
        if not self.archive.has(CORE_XML):
            return {}
        root = self.optional_xml(CORE_XML)
        if root is None:
            return {}
        fields = {
            "title": "dc:title",
            "creator": "dc:creator",
            "last_modified_by": "cp:lastModifiedBy",
            "revision": "cp:revision",
            "created": "dcterms:created",
            "modified": "dcterms:modified",
            "last_printed": "cp:lastPrinted",
            "subject": "dc:subject",
        }
        out: dict[str, str] = {}
        for key, tag in fields.items():
            value = root.findtext(tag, default="", namespaces=NS).strip()
            if value:
                out[key] = value
        return out

    def app_props(self) -> dict[str, str]:
        if not self.archive.has(APP_XML):
            return {}
        root = self.optional_xml(APP_XML)
        if root is None:
            return {}
        out: dict[str, str] = {}
        for key in (
            "Slides",
            "Notes",
            "HiddenSlides",
            "Application",
            "AppVersion",
            "Company",
            "TotalTime",
            "Template",
        ):
            value = root.findtext(f"ep:{key}", default="", namespaces=NS).strip()
            if value:
                out[key] = value
        return out

    def app_vectors(self) -> tuple[tuple[tuple[str, int], ...], tuple[str, ...]]:
        """HeadingPairs as (name, count) and the flat TitlesOfParts list."""
        if not self.archive.has(APP_XML):
            return (), ()
        root = self.optional_xml(APP_XML)
        if root is None:
            return (), ()
        headings: list[tuple[str, int]] = []
        name: str | None = None
        for variant in root.iterfind("ep:HeadingPairs/vt:vector/vt:variant", NS):
            text = variant.findtext("vt:lpstr", default=None, namespaces=NS)
            count = variant.findtext("vt:i4", default=None, namespaces=NS)
            if text is not None:
                name = text
            elif count is not None and name is not None:
                headings.append((name, _int(count.strip()) or 0))
                name = None
        titles = tuple(
            (t.text or "") for t in root.iterfind("ep:TitlesOfParts/vt:vector/vt:lpstr", NS)
        )
        return tuple(headings), titles


def _comment_paragraphs(entry: etree._Element) -> list[etree._Element]:
    """a:p of a modern comment or reply, without the paragraphs of nested replies."""
    body = entry.find("p188:txBody", NS)
    if body is not None:
        return body.findall("a:p", NS)
    reply_list = f"{{{NS['p188']}}}replyLst"
    out: list[etree._Element] = []
    for paragraph in entry.iter(f"{{{NS['a']}}}p"):
        nested = False
        for ancestor in paragraph.iterancestors():
            if ancestor is entry:
                break
            if ancestor.tag == reply_list:
                nested = True
                break
        if not nested:
            out.append(paragraph)
    return out


def _in_fallback(element: etree._Element) -> bool:
    """mc:Fallback repeats mc:Choice content for old readers; reading both duplicates it."""
    return next(element.iterancestors(_FALLBACK), None) is not None


def _sections(pres: etree._Element, ids: set[int]) -> tuple[Section, ...]:
    tree = pres.getroottree()
    out: list[Section] = []
    for section in pres.iter(f"{{{NS['p14']}}}section"):
        listed: list[int] = []
        for sid in section.iterfind("p14:sldIdLst/p14:sldId", NS):
            value = _int(sid.get("id"))
            if value is not None:
                listed.append(value)
        out.append(
            Section(
                name=section.get("name") or "",
                slide_ids=tuple(listed),
                missing=tuple(i for i in listed if i not in ids),
                xpath=tree.getpath(section),
            )
        )
    return tuple(out)


def _paragraph_text(paragraph: etree._Element) -> tuple[str, bool]:
    parts: list[str] = []
    slidenum = False
    for child in paragraph:
        if not isinstance(child.tag, str):
            continue
        tag = etree.QName(child).localname
        if tag in {"r", "fld"}:
            parts.append(child.findtext("a:t", default="", namespaces=NS))
            if tag == "fld" and (child.get("type") or "").lower() == "slidenum":
                slidenum = True
        elif tag == "br":
            parts.append("\n")
    return "".join(parts), slidenum


def _table(table: etree._Element, tree: etree._ElementTree) -> Table:
    rows: list[tuple[TableCell, ...]] = []
    for r, tr in enumerate(table.findall("a:tr", NS)):
        cells: list[TableCell] = []
        for c, tc in enumerate(tr.findall("a:tc", NS)):
            text = " ".join(_paragraph_text(p)[0] for p in tc.findall(".//a:p", NS)).strip()
            merged = tc.get("hMerge") in {"1", "true"} or tc.get("vMerge") in {"1", "true"}
            cells.append(TableCell(r, c, text, tree.getpath(tc), merged))
        rows.append(tuple(cells))
    return Table(tuple(rows))


def _text_blocks(root: etree._Element, tree: etree._ElementTree) -> list[TextBlock]:
    blocks: list[TextBlock] = []
    for shape in root.iter(f"{{{NS['p']}}}sp"):
        tx = shape.find("p:txBody", NS)
        if tx is None or _in_fallback(shape):
            continue
        elements = tx.findall("a:p", NS)
        paragraphs = [_paragraph_text(p) for p in elements]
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
                paragraphs=tuple(
                    Paragraph(t, tree.getpath(p))
                    for (t, _), p in zip(paragraphs, elements, strict=True)
                    if t.strip()
                ),
            )
        )
    for frame in root.iter(f"{{{NS['p']}}}graphicFrame"):
        table_element = frame.find(".//a:tbl", NS)
        if table_element is None or _in_fallback(frame):
            continue
        table = _table(table_element, tree)
        c_nv = frame.find("p:nvGraphicFramePr/p:cNvPr", NS)
        x, y, cx, cy = _geometry(frame.find("p:xfrm", NS))
        blocks.append(
            TextBlock(
                shape_id=c_nv.get("id", "") if c_nv is not None else "",
                shape_name=c_nv.get("name", "") if c_nv is not None else "",
                placeholder=None,
                text="\n".join(table.row_text(r) for r in range(len(table.rows))).strip(),
                xpath=tree.getpath(frame),
                x=x,
                y=y,
                cx=cx,
                cy=cy,
                in_table=True,
                table=table,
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
        return _int(element.get(key))

    return num(off, "x"), num(off, "y"), num(ext, "cx"), num(ext, "cy")


def _pictures(
    root: etree._Element, tree: etree._ElementTree, rels: dict[str, tuple[str, str]]
) -> list[Picture]:
    out: list[Picture] = []
    for pic in root.iter(f"{{{NS['p']}}}pic"):
        if _in_fallback(pic):
            continue
        c_nv = pic.find("p:nvPicPr/p:cNvPr", NS)
        blip = pic.find("p:blipFill/a:blip", NS)
        media: str | None = None
        if blip is not None:
            rel = rels.get(blip.get(_R_EMBED) or "")
            media = rel[1] if rel else None
        src = pic.find("p:blipFill/a:srcRect", NS)
        crop: tuple[int, int, int, int] | None = None
        if src is not None:
            values = tuple(_int(src.get(k, "0") or "0") or 0 for k in ("l", "t", "r", "b"))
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

    Look near the top or bottom edge and in slide-number or footer placeholders. Require
    a page label for wide boxes. PowerPoint recomputes fields, so mark cached numbers.
    """
    candidates: list[tuple[int, PrintedNumber]] = []
    for block in blocks:
        text = block.text.strip()
        if not text or "\n" in text or block.in_table:
            continue
        value = printed_page_value(text)
        if value is None:
            continue
        near_edge = False
        narrow = block.cx is None or block.cx <= 0.5 * width
        if block.y is not None and block.cy is not None:
            near_edge = block.cy <= 0.15 * height and (
                block.y + block.cy >= 0.85 * height or block.y <= 0.08 * height
            )
        rank = 0
        if block.placeholder == "sldNum":
            rank = 3
        elif block.placeholder == "ftr" and (near_edge or block.y is None):
            rank = 2
        elif near_edge and (narrow or printed_page_value(text, explicit=True) is not None):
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
