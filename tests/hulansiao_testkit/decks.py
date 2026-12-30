"""Build small .pptx decks in memory for tests (python-pptx + direct XML edits)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"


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


def _png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (40, 30), (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def build_deck(slides: Sequence[SlideSpec], *, title: str = "Fixture deck") -> bytes:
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
            field = etree.SubElement(paragraph, f"{{{A_NS}}}fld", id="{1}", type="slidenum")
            etree.SubElement(field, f"{{{A_NS}}}t").text = spec.slidenum_field
        if spec.table:
            rows, cols = len(spec.table), len(spec.table[0])
            frame = slide.shapes.add_table(
                rows, cols, Inches(0.5), Inches(2), Inches(6), Inches(0.4) * rows
            )
            for r, row in enumerate(spec.table):
                for c, value in enumerate(row):
                    frame.table.cell(r, c).text = value
        if spec.chart:
            data = CategoryChartData()  # type: ignore[no-untyped-call]
            data.categories = ["Q1", "Q2", "Q3"]
            data.add_series("Revenue", (10.0, 12.5, 9.0))  # type: ignore[no-untyped-call]
            slide.shapes.add_chart(
                XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(2), Inches(5), Inches(3), data
            )
        if spec.cropped_picture:
            picture = slide.shapes.add_picture(BytesIO(_png()), Inches(6), Inches(2), Inches(2))
            picture.crop_left = 0.25
        if spec.notes:
            notes_frame = slide.notes_slide.notes_text_frame
            assert notes_frame is not None
            notes_frame.text = spec.notes
        if spec.hidden:
            slide._element.set("show", "0")
    prs.core_properties.title = title
    prs.core_properties.last_modified_by = "hulansiao tests"
    prs.core_properties.author = "hulansiao tests"
    buffer = BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def numbered(count: int, *, skip: Sequence[int] = (), first_page: int = 1) -> list[SlideSpec]:
    """`count` slides with typed page numbers; page numbers in `skip` are left out."""
    specs: list[SlideSpec] = []
    page = first_page
    while len(specs) < count:
        if page not in skip:
            specs.append(SlideSpec(title=f"Topic {page}", body=f"Point {page}", printed=str(page)))
        page += 1
    return specs
