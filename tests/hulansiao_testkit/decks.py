"""Build small .pptx decks in memory for tests (python-pptx + direct XML edits).

python-pptx writes slides, notes, tables and charts. Parts it has no API for (legacy comments,
orphaned comment files, sections, the statistics in docProps/app.xml) are added by editing the
saved package, and `normalize_package` rewrites a package byte-for-byte reproducibly (fixed zip
timestamps, stored members, fixed dates inside embedded workbooks).
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
P14_NS = "http://schemas.microsoft.com/office/powerpoint/2010/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
OFFICE_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
COMMENTS_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.comments+xml"
AUTHORS_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.commentAuthors+xml"
SECTIONS_URI = "{521415D9-36F7-43E2-AB2F-B90AF26B5E84}"
#: The earliest timestamp a zip entry can carry; used for every member of normalized packages.
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class ChartSpec:
    """A one-series column chart. `cached` overrides points in the chart cache only."""

    series: str
    categories: tuple[str, ...]
    values: tuple[float, ...]
    cached: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True)
class SlideSpec:
    title: str
    body: str = ""
    printed: str | None = None
    notes: str = ""
    hidden: bool = False
    slidenum_field: str | None = None
    table: tuple[tuple[str, ...], ...] = ()
    chart: bool = False
    cropped_picture: bool = False
    chart_spec: ChartSpec | None = None
    picture_name: str | None = None
    comments: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppStats:
    """What docProps/app.xml records: slide count, hidden count and slide titles."""

    slides: int
    titles: tuple[str, ...]
    hidden: int = 0
    notes: int = 0
    application: str = "Microsoft Office PowerPoint"
    version: str = "16.0000"


@dataclass(frozen=True)
class CoreProps:
    title: str
    author: str
    created: datetime
    modified: datetime
    revision: int = 1
    subject: str = ""
    description: str = ""


@dataclass(frozen=True)
class PackageSpec:
    """Package parts python-pptx does not write."""

    app: AppStats | None = None
    sections: tuple[tuple[str, tuple[int, ...]], ...] = ()
    orphan_comments: tuple[str, ...] = ()
    core: CoreProps | None = None
    extra: Mapping[str, bytes] = field(default_factory=dict)


def _png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (40, 30), (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def build_deck(
    slides: Sequence[SlideSpec],
    *,
    title: str = "Fixture deck",
    package: PackageSpec | None = None,
) -> bytes:
    prs = Presentation()
    layout = prs.slide_layouts[1]
    width, height = prs.slide_width, prs.slide_height
    assert width is not None
    assert height is not None
    for spec in slides:
        slide = prs.slides.add_slide(layout)
        title_shape = slide.shapes.title
        assert title_shape is not None
        title_shape.text = spec.title
        if spec.body:
            slide.placeholders[1].text = spec.body
        if spec.printed is not None:
            box = slide.shapes.add_textbox(
                width - Inches(1.2), height - Inches(0.6), Inches(1), Inches(0.4)
            )
            box.text_frame.text = spec.printed
        if spec.slidenum_field is not None:
            box = slide.shapes.add_textbox(
                Inches(0.2), height - Inches(0.6), Inches(1), Inches(0.4)
            )
            paragraph = box.text_frame.paragraphs[0]._p
            field_element = etree.SubElement(paragraph, f"{{{A_NS}}}fld", id="{1}", type="slidenum")
            etree.SubElement(field_element, f"{{{A_NS}}}t").text = spec.slidenum_field
        if spec.table:
            rows, cols = len(spec.table), len(spec.table[0])
            frame = slide.shapes.add_table(
                rows, cols, Inches(0.5), Inches(2.8), Inches(9), Inches(0.4) * rows
            )
            for r, row in enumerate(spec.table):
                for c, value in enumerate(row):
                    frame.table.cell(r, c).text = value
        if spec.chart:
            _add_chart(slide, ChartSpec("Revenue", ("Q1", "Q2", "Q3"), (10.0, 12.5, 9.0)))
        if spec.chart_spec is not None:
            _add_chart(slide, spec.chart_spec)
        if spec.cropped_picture:
            picture = slide.shapes.add_picture(BytesIO(_png()), Inches(6), Inches(2), Inches(2))
            picture.crop_left = 0.25
            if spec.picture_name is not None:
                c_nv = picture._element.find(f"{{{P_NS}}}nvPicPr/{{{P_NS}}}cNvPr")
                assert c_nv is not None
                c_nv.set("name", spec.picture_name)
                c_nv.set("descr", spec.picture_name)
        if spec.notes:
            notes_frame = slide.notes_slide.notes_text_frame
            assert notes_frame is not None
            notes_frame.text = spec.notes
        if spec.hidden:
            slide._element.set("show", "0")
    core = package.core if package is not None else None
    if core is None:
        prs.core_properties.title = title
        prs.core_properties.last_modified_by = "hulansiao tests"
        prs.core_properties.author = "hulansiao tests"
    else:
        properties = prs.core_properties
        properties.title = core.title
        properties.author = core.author
        properties.last_modified_by = core.author
        properties.created = core.created
        properties.modified = core.modified
        properties.revision = core.revision
        properties.subject = core.subject
        properties.comments = core.description
    buffer = BytesIO()
    prs.save(buffer)
    data = buffer.getvalue()
    commented = [(i, s.comments) for i, s in enumerate(slides, start=1) if s.comments]
    if package is None and not commented:
        return data
    return edit_package(data, lambda parts: _package_parts(parts, package, commented))


def _add_chart(slide: object, spec: ChartSpec) -> None:
    data = CategoryChartData()  # type: ignore[no-untyped-call]
    data.categories = list(spec.categories)
    data.add_series(spec.series, spec.values)  # type: ignore[no-untyped-call]
    shapes = slide.shapes  # type: ignore[attr-defined]
    frame = shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(2.8), Inches(7.5), Inches(3.8), data
    )
    space = frame.chart._chartSpace
    for idx, text in spec.cached:
        points = space.findall(
            f".//{{{C_NS}}}ser/{{{C_NS}}}val//{{{C_NS}}}pt[@idx='{idx}']/{{{C_NS}}}v"
        )
        assert points, f"no cached point {idx} in the chart"
        for point in points:
            point.text = text


# --------------------------------------------------------------------------- package edits


def edit_package(data: bytes, edit: Callable[[dict[str, bytes]], None]) -> bytes:
    """Let `edit` replace, add or delete (pop) parts; member order is kept, new parts last."""
    with zipfile.ZipFile(BytesIO(data)) as source:
        names = source.namelist()
        parts = {name: source.read(name) for name in names}
    edit(parts)
    order = [n for n in names if n in parts] + [n for n in parts if n not in names]
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name in order:
            target.writestr(name, parts[name])
    return out.getvalue()


def _xml(payload: bytes) -> etree._Element:
    return etree.fromstring(payload, parser=etree.XMLParser(resolve_entities=False))


def _bytes(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _add_override(parts: dict[str, bytes], part: str, content_type: str) -> None:
    root = _xml(parts["[Content_Types].xml"])
    etree.SubElement(root, f"{{{CT_NS}}}Override", PartName=f"/{part}", ContentType=content_type)
    parts["[Content_Types].xml"] = _bytes(root)


def _add_rel(parts: dict[str, bytes], source: str, rel_type: str, target: str) -> None:
    folder, _, base = source.rpartition("/")
    rels_part = f"{folder}/_rels/{base}.rels"
    root = _xml(parts[rels_part])
    taken = {rel.get("Id") for rel in root}
    number = 1
    while f"rIdX{number}" in taken:
        number += 1
    etree.SubElement(
        root,
        f"{{{REL_NS}}}Relationship",
        Id=f"rIdX{number}",
        Type=f"{OFFICE_RELS}/{rel_type}",
        Target=target,
    )
    parts[rels_part] = _bytes(root)


def _comment_list(texts: Sequence[str]) -> bytes:
    entries = "".join(
        f'<p:cm authorId="0" dt="2025-12-01T10:{n:02d}:00.000" idx="{n}">'
        f'<p:pos x="10" y="{10 * n}"/><p:text>{escape(text)}</p:text></p:cm>'
        for n, text in enumerate(texts, start=1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<p:cmLst xmlns:p="{P_NS}">{entries}</p:cmLst>'
    ).encode()


def _package_parts(
    parts: dict[str, bytes],
    package: PackageSpec | None,
    commented: Sequence[tuple[int, tuple[str, ...]]],
) -> None:
    orphans = package.orphan_comments if package is not None else ()
    if commented or orphans:
        parts["ppt/commentAuthors.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<p:cmAuthorLst xmlns:p="{P_NS}"><p:cmAuthor id="0" name="Fixture Reviewer" '
            'initials="FR" lastIdx="9" clrIdx="0"/></p:cmAuthorLst>'
        ).encode()
        _add_override(parts, "ppt/commentAuthors.xml", AUTHORS_TYPE)
        _add_rel(parts, "ppt/presentation.xml", "commentAuthors", "commentAuthors.xml")
    number = 0
    for index, texts in commented:
        number += 1
        part = f"ppt/comments/comment{number}.xml"
        parts[part] = _comment_list(texts)
        _add_override(parts, part, COMMENTS_TYPE)
        _add_rel(
            parts, f"ppt/slides/slide{index}.xml", "comments", f"../comments/comment{number}.xml"
        )
    if orphans:
        part = f"ppt/comments/comment{number + 1}.xml"
        parts[part] = _comment_list(orphans)
        _add_override(parts, part, COMMENTS_TYPE)
    if package is None:
        return
    if package.app is not None:
        parts["docProps/app.xml"] = app_xml(package.app)
    if package.sections:
        parts["ppt/presentation.xml"] = _with_sections(
            parts["ppt/presentation.xml"], package.sections
        )
    parts.update(package.extra)


def app_xml(stats: AppStats) -> bytes:
    titles = "".join(f"<vt:lpstr>{escape(t)}</vt:lpstr>" for t in stats.titles)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/'
        'extended-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/'
        '2006/docPropsVTypes">'
        f"<TotalTime>1</TotalTime><Application>{escape(stats.application)}</Application>"
        f"<PresentationFormat>On-screen Show (4:3)</PresentationFormat>"
        f"<Slides>{stats.slides}</Slides><Notes>{stats.notes}</Notes>"
        f"<HiddenSlides>{stats.hidden}</HiddenSlides><MMClips>0</MMClips>"
        "<ScaleCrop>false</ScaleCrop>"
        '<HeadingPairs><vt:vector size="4" baseType="variant">'
        "<vt:variant><vt:lpstr>Theme</vt:lpstr></vt:variant><vt:variant><vt:i4>1</vt:i4>"
        "</vt:variant><vt:variant><vt:lpstr>Slide Titles</vt:lpstr></vt:variant>"
        f"<vt:variant><vt:i4>{len(stats.titles)}</vt:i4></vt:variant></vt:vector>"
        f'</HeadingPairs><TitlesOfParts><vt:vector size="{len(stats.titles) + 1}" '
        f'baseType="lpstr"><vt:lpstr>Office Theme</vt:lpstr>{titles}</vt:vector>'
        "</TitlesOfParts><LinksUpToDate>false</LinksUpToDate><SharedDoc>false</SharedDoc>"
        f"<HyperlinksChanged>false</HyperlinksChanged><AppVersion>{stats.version}</AppVersion>"
        "</Properties>"
    ).encode()


def _with_sections(payload: bytes, sections: Sequence[tuple[str, tuple[int, ...]]]) -> bytes:
    root = _xml(payload)
    ext_list = root.find(f"{{{P_NS}}}extLst")
    if ext_list is None:
        ext_list = etree.SubElement(root, f"{{{P_NS}}}extLst")
    ext = etree.SubElement(ext_list, f"{{{P_NS}}}ext", uri=SECTIONS_URI)
    section_list = etree.SubElement(ext, f"{{{P14_NS}}}sectionLst", nsmap={"p14": P14_NS})
    for number, (name, ids) in enumerate(sections, start=1):
        section = etree.SubElement(
            section_list,
            f"{{{P14_NS}}}section",
            name=name,
            id=f"{{00000000-0000-0000-0000-{number:012d}}}",
        )
        id_list = etree.SubElement(section, f"{{{P14_NS}}}sldIdLst")
        for sid in ids:
            etree.SubElement(id_list, f"{{{P14_NS}}}sldId", id=str(sid))
    return _bytes(root)


# --------------------------------------------------------------------------- reproducibility

_W3CDTF = re.compile(rb"(<dcterms:(?:created|modified)\b[^>]*>)[^<]*(</dcterms:)")


def normalize_package(data: bytes, *, workbook_stamp: str, core_stamp: str | None = None) -> bytes:
    """Re-zip `data` reproducibly: stored members, fixed timestamps and attributes.

    Embedded workbooks are normalized the same way with their core dates set to
    `workbook_stamp`; the package's own core dates are only rewritten when `core_stamp` is set.
    """
    with zipfile.ZipFile(BytesIO(data)) as source:
        members = [(info.filename, source.read(info.filename)) for info in source.infolist()]
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as target:
        for name, original in members:
            payload = original
            if name.endswith(".xlsx"):
                payload = normalize_package(
                    original, workbook_stamp=workbook_stamp, core_stamp=workbook_stamp
                )
            elif name == "docProps/core.xml" and core_stamp is not None:
                payload = _W3CDTF.sub(rb"\g<1>" + core_stamp.encode() + rb"\g<2>", original)
            info = zipfile.ZipInfo(name, date_time=ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            target.writestr(info, payload)
    return out.getvalue()


def numbered(count: int, *, skip: Sequence[int] = (), first_page: int = 1) -> list[SlideSpec]:
    """`count` slides with typed page numbers; page numbers in `skip` are left out."""
    specs: list[SlideSpec] = []
    page = first_page
    while len(specs) < count:
        if page not in skip:
            specs.append(SlideSpec(title=f"Topic {page}", body=f"Point {page}", printed=str(page)))
        page += 1
    return specs


def claims_deck(title: str = "Lumen Pastry Robotics seed deck") -> bytes:
    """A short fictional seed deck with figures an LLM review picks up, and printed page numbers
    that jump from 2 to 5, so the deterministic engine has a finding as well."""
    slides = (
        SlideSpec(
            "Lumen Pastry Robotics", body="Robotic lamination for small bakeries", printed="1"
        ),
        SlideSpec(
            "Traction",
            body="Monthly orders grew 400% in 2026\nWe are the fastest-growing bakery robot maker",
            printed="2",
        ),
        SlideSpec("Team", body="Founded in 2025 by two pastry engineers", printed="5"),
    )
    return build_deck(slides, title=title)
