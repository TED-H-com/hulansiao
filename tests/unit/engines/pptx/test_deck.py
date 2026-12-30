"""Raw deck reader: order, hidden flags, notes, page numbers, tables, charts, crops, metadata."""

from __future__ import annotations

import io
import zipfile

import pytest
from lxml import etree

from hulansiao.core.errors import InputError
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao_testkit.decks import (
    AppStats,
    ChartSpec,
    PackageSpec,
    SlideSpec,
    build_deck,
    edit_package,
    numbered,
)

P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"


def _reorder_last_first(data: bytes) -> bytes:
    """Move the last p:sldId to the front, so physical order differs from part names."""
    source = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            payload = source.read(item.filename)
            if item.filename == "ppt/presentation.xml":
                root = etree.fromstring(payload)
                id_list = root.find(f"{{{P_NS}}}sldIdLst")
                assert id_list is not None
                last = id_list[-1]
                id_list.remove(last)
                id_list.insert(0, last)
                payload = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
            target.writestr(item, payload)
    return out.getvalue()


def test_reads_slides_in_presentation_order() -> None:
    data = build_deck([SlideSpec("Alpha"), SlideSpec("Beta"), SlideSpec("Gamma")])
    deck = read_deck(_reorder_last_first(data))
    assert [s.title for s in deck.slides] == ["Gamma", "Alpha", "Beta"]
    assert [s.index for s in deck.slides] == [1, 2, 3]
    assert deck.slides[0].part == "ppt/slides/slide3.xml"


def test_text_notes_hidden_and_metadata() -> None:
    data = build_deck(
        [
            SlideSpec("營收成長", body="月營收 96萬", notes="實際上負債 213萬", printed="7"),
            SlideSpec("Backup", body="raw numbers 12", hidden=True),
        ],
        title="Demo deck",
    )
    deck = read_deck(data, name="demo.pptx")
    first, second = deck.slides
    assert first.title == "營收成長"
    assert "月營收 96萬" in first.text
    assert "7" not in first.text.split("\n")
    assert first.notes_text == "實際上負債 213萬"
    assert first.notes_part is not None
    assert first.printed_number is not None
    assert first.printed_number.value == 7
    assert first.printed_number.source == "static_text"
    assert not first.hidden
    assert second.hidden
    assert deck.title == "Demo deck"
    assert deck.core["last_modified_by"] == "hulansiao tests"
    assert deck.sha256
    assert deck.size == len(data)
    assert deck.slide_width > 0
    assert deck.slide_height > 0


def test_slide_number_field_is_marked_as_field_cache() -> None:
    deck = read_deck(build_deck([SlideSpec("Intro", slidenum_field="1")]))
    printed = deck.slides[0].printed_number
    assert printed is not None
    assert printed.source == "field_cache"
    assert printed.block.is_slidenum_field


@pytest.mark.parametrize(
    ("raw", "value"),
    [("15", 15), ("p. 15", 15), ("Page 3", 3), ("第 12 頁", 12), ("- 4 -", 4), ("9 / 20", 9)],
)
def test_printed_number_formats(raw: str, value: int) -> None:
    deck = read_deck(build_deck([SlideSpec("Body", printed=raw)]))
    printed = deck.slides[0].printed_number
    assert printed is not None
    assert printed.value == value
    assert printed.raw == raw


def test_body_text_is_not_a_page_number() -> None:
    deck = read_deck(build_deck([SlideSpec("Metrics", body="42")]))
    assert deck.slides[0].printed_number is None


def test_tables_charts_crops_and_embeddings() -> None:
    deck = read_deck(
        build_deck(
            [
                SlideSpec(
                    "Numbers",
                    table=(("Store", "Revenue"), ("A", "120")),
                    chart=True,
                    cropped_picture=True,
                )
            ]
        )
    )
    slide = deck.slides[0]
    table_blocks = [b for b in slide.blocks if b.in_table]
    assert table_blocks
    assert table_blocks[0].text == "Store | Revenue\nA | 120"
    assert len(slide.charts) == 1
    chart = slide.charts[0]
    assert chart.embedded_part is not None
    assert chart.embedded_part.startswith("ppt/embeddings/")
    assert chart.embedded_part in deck.embeddings
    crops = [p for p in slide.pictures if p.crop is not None]
    assert crops
    assert crops[0].crop is not None
    assert crops[0].crop[0] == 25000
    assert crops[0].media_part is not None


def test_numbered_helper_builds_a_gap() -> None:
    deck = read_deck(build_deck(numbered(6, skip=range(3, 5))))
    values = [s.printed_number.value for s in deck.slides if s.printed_number]
    assert values == [1, 2, 5, 6, 7, 8]


def test_rejects_zip_without_presentation() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<w/>")
    with pytest.raises(InputError, match="not a PowerPoint deck"):
        read_deck(buffer.getvalue(), name="doc.docx")


def test_rejects_non_zip_bytes() -> None:
    with pytest.raises(InputError):
        read_deck(b"definitely not a zip file", name="junk.pptx")


P188 = "http://schemas.microsoft.com/office/powerpoint/2018/8/main"
MODERN = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p188:cmLst xmlns:p188="{P188}" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
<p188:cm id="{{A}}" authorId="{{X}}" created="2025-12-02T08:00:00.000">
<p188:txBody><a:bodyPr/><a:p><a:r><a:t>Q4 數字先別放</a:t></a:r></a:p></p188:txBody>
<p188:replyLst><p188:reply id="{{B}}" authorId="{{X}}" created="2025-12-02T09:00:00.000">
<p188:txBody><a:bodyPr/><a:p><a:r><a:t>好，已刪除</a:t></a:r></a:p></p188:txBody></p188:reply>
</p188:replyLst></p188:cm></p188:cmLst>""".encode()


def test_comments_sections_and_app_statistics() -> None:
    package = PackageSpec(
        app=AppStats(slides=4, titles=("Cover", "Plan", "Debt detail", "Contact"), hidden=1),
        sections=(("Main", (256, 257)), ("Appendix", (258, 999))),
        orphan_comments=("This page showed the loan schedule",),
        extra={"ppt/comments/modernComment_9.xml": MODERN},
    )
    data = build_deck(
        [
            SlideSpec("Cover", comments=("把負債那頁刪掉", "OK")),
            SlideSpec("Plan"),
            SlideSpec("Contact"),
        ],
        package=package,
    )
    deck = read_deck(data)
    first = deck.slides[0]
    assert [c.text for c in first.comments] == ["把負債那頁刪掉", "OK"]
    assert first.comments[0].author == "Fixture Reviewer"
    assert first.comments[0].slide_index == 1
    assert first.comments[0].part == "ppt/comments/comment1.xml"
    assert first.comments[0].xpath
    assert first.comments[0].created.startswith("2025-12-01")
    orphans = {c.part: c.text for c in deck.orphan_comments}
    assert orphans["ppt/comments/comment2.xml"] == "This page showed the loan schedule"
    modern = [c for c in deck.orphan_comments if c.part.endswith("modernComment_9.xml")]
    assert [c.text for c in modern] == ["Q4 數字先別放", "好，已刪除"]
    assert "ppt/comments/comment2.xml" in deck.part_text
    assert deck.app["Slides"] == "4"
    assert deck.app["HiddenSlides"] == "1"
    assert deck.app_headings == (("Theme", 1), ("Slide Titles", 4))
    assert deck.app_titles == ("Office Theme", "Cover", "Plan", "Debt detail", "Contact")
    assert "<Slides>4</Slides>" in deck.part_text["docProps/app.xml"]
    assert [s.slide_id for s in deck.slides] == [256, 257, 258]
    main, appendix = deck.sections
    assert (main.name, main.slide_ids, main.missing) == ("Main", (256, 257), ())
    assert (appendix.name, appendix.missing) == ("Appendix", (999,))
    assert 'id="999"' in deck.part_text["ppt/presentation.xml"]


def test_chart_cache_and_embedded_workbook_are_both_read() -> None:
    chart = ChartSpec("營收（萬元）", ("Q1", "Q2"), (760, 980), cached=((1, "1110"),))
    deck = read_deck(build_deck([SlideSpec("2025 各季營收", chart_spec=chart)]))
    ref = deck.slides[0].charts[0]
    assert ref.data is not None
    series = ref.data.series[0]
    assert series.name == "營收（萬元）"
    assert [p.raw for p in series.values] == ["760", "1110"]
    assert ref.embedded_part is not None
    sheet = deck.workbooks[ref.embedded_part].sheet("Sheet1")
    assert sheet is not None
    cells = series.value_cells()
    values = [sheet.cell(cells[i]) for i in (0, 1)]
    assert [c.raw if c else None for c in values] == ["760", "980"]


def test_unreadable_workbook_is_a_problem_not_a_failure() -> None:
    chart = ChartSpec("Revenue", ("Q1",), (1.0,))
    data = build_deck([SlideSpec("Chart", chart_spec=chart)])
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    name = next(n for n in names if n.endswith(".xlsx"))
    broken = edit_package(data, lambda parts: parts.update({name: b"not a zip"}))
    deck = read_deck(broken)
    assert deck.workbooks == {}
    assert any(name in problem for problem in deck.problems)


def test_picture_name_and_description_are_kept() -> None:
    deck = read_deck(
        build_deck([SlideSpec("Numbers", cropped_picture=True, picture_name="營收圖表截圖")])
    )
    picture = deck.slides[0].pictures[0]
    assert picture.shape_name == "營收圖表截圖"
    assert picture.descr == "營收圖表截圖"
    assert picture.crop == (25000, 0, 0, 0)
