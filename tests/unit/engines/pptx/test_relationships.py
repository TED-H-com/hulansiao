"""Resolve package-root references without dropping slides or following external targets."""

from __future__ import annotations

import posixpath
from pathlib import Path

import pytest
from lxml import etree

from hulansiao.core.errors import InputError
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao_testkit.decks import SlideSpec, build_deck, edit_package


def _root_targets(parts: dict[str, bytes]) -> None:
    """Switch the fixture's relative internal references to package-root URIs."""
    for path, xml in parts.items():
        if not path.startswith("ppt/") or not path.endswith(".rels"):
            continue
        folder = path.rpartition("/_rels/")[0]
        root = etree.fromstring(xml)
        for rel in root:
            target = posixpath.join("/", folder, rel.attrib["Target"])
            rel.set("Target", posixpath.normpath(target))
        parts[path] = etree.tostring(root)


def test_package_root_targets_preserve_slide_order_and_supporting_parts() -> None:
    data = build_deck(
        [
            SlideSpec("Opening", notes="Opening notes"),
            SlideSpec(
                "Results",
                notes="Results notes",
                chart=True,
                cropped_picture=True,
                comments=("Check totals",),
            ),
        ]
    )
    deck = read_deck(edit_package(data, _root_targets))
    assert not deck.problems
    first, second = deck.slides
    assert (first.title, second.title) == ("Opening", "Results")
    assert (first.notes_text, second.notes_text) == ("Opening notes", "Results notes")
    assert [c.text for c in second.comments] == ["Check totals"]
    assert second.pictures[0].media_part == "ppt/media/image1.png"
    (chart,) = second.charts
    assert chart.chart_part == "ppt/charts/chart1.xml"
    assert chart.data is not None
    assert chart.data.series[0].name == "Revenue"
    (embedded,) = deck.embeddings
    assert chart.embedded_part == embedded
    assert embedded in deck.workbooks


@pytest.mark.parametrize("mode", ["external", "authority"])
def test_non_package_references_do_not_resolve_to_local_parts(mode: str) -> None:
    def edit(parts: dict[str, bytes]) -> None:
        _root_targets(parts)
        for path in ("ppt/slides/_rels/slide1.xml.rels", "ppt/charts/_rels/chart1.xml.rels"):
            root = etree.fromstring(parts[path])
            for rel in root:
                if rel.attrib["Type"].endswith(("/notesSlide", "/image", "/package")):
                    if mode == "external":
                        rel.set("TargetMode", "External")
                        rel.set("Target", rel.attrib["Target"].removeprefix("/"))
                    else:
                        rel.set("Target", "/" + rel.attrib["Target"])
            parts[path] = etree.tostring(root)

    data = build_deck([SlideSpec("Summary", notes="Private", cropped_picture=True, chart=True)])
    deck = read_deck(edit_package(data, edit))
    (slide,) = deck.slides
    assert slide.notes_part is None
    assert not slide.notes_text
    assert slide.pictures[0].media_part is None
    assert slide.charts[0].embedded_part is None
    assert not deck.workbooks


@pytest.mark.parametrize("mode", ["missing", "external", "authority"])
def test_reject_an_unreadable_slide_even_when_another_is_readable(mode: str) -> None:
    def edit(parts: dict[str, bytes]) -> None:
        if mode == "missing":
            del parts["ppt/slides/slide2.xml"]
            return
        path = "ppt/_rels/presentation.xml.rels"
        root = etree.fromstring(parts[path])
        rel = next(r for r in root if r.attrib["Target"] == "slides/slide2.xml")
        if mode == "external":
            rel.set("TargetMode", "External")
            rel.set("Target", "ppt/slides/slide2.xml")
        else:
            rel.set("Target", "//ppt/slides/slide2.xml")
        parts[path] = etree.tostring(root)

    data = build_deck([SlideSpec("Overview"), SlideSpec("Results")])
    with pytest.raises(InputError, match="slide"):
        read_deck(edit_package(data, edit))


def test_cached_number_gap_is_a_notice_only(tmp_path: Path) -> None:
    data = build_deck(
        [SlideSpec("Summary", slidenum_field="2"), SlideSpec("Forecast", slidenum_field="6")]
    )
    result = PptxEngine().analyze_bytes(
        edit_package(data, _root_targets), "pitch.pptx", EngineContext(workdir=tmp_path)
    )
    assert any("Cached" in n and "slides 1–2 (2 → 6)" in n for n in result.notices)
    assert all(f.detector != "pptx.pagination" for f in result.findings)
