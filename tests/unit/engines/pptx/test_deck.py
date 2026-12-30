"""Raw deck reader: order, hidden flags, notes, page numbers, tables, charts, crops, metadata."""

from __future__ import annotations

import io
import zipfile

import pytest
from lxml import etree

from hulansiao.core.errors import InputError
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao_testkit.decks import SlideSpec, build_deck, numbered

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
