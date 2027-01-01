"""Review-only evidence for charted values outside an explicit axis bound."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from lxml import etree

from hulansiao.core.xmlsafe import parse_xml
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics.charts import C_NS, parse_chart
from hulansiao_testkit.decks import SlideSpec, build_deck, edit_package

PART = "ppt/charts/chart1.xml"
NS = {"c": C_NS}
DECK = build_deck([SlideSpec("Opening"), SlideSpec("Quarterly results", chart=True)])


def _set_bounds(xml: bytes, **bounds: str) -> etree._Element:
    root = parse_xml(xml, part=PART)
    scale = _find(root, "c:valAx/c:scaling")
    for side, raw in bounds.items():
        etree.SubElement(scale, f"{{{C_NS}}}{side}", val=raw)
    return root


def _find(root: etree._Element, path: str) -> etree._Element:
    node = root.find(f".//{path}", NS)
    assert node is not None
    return node


def _chart(**bounds: str) -> etree._Element:
    with ZipFile(BytesIO(DECK)) as z:
        return _set_bounds(z.read(PART), **bounds)


def test_cached_values_outside_both_bounds_have_openable_paths_and_no_score(tmp_path: Path) -> None:
    def edit(parts: dict[str, bytes]) -> None:
        parts[PART] = etree.tostring(_set_bounds(parts[PART], max="11", min="9.5"))

    data = edit_package(DECK, edit)
    ctx = EngineContext(workdir=tmp_path)
    result = PptxEngine().analyze_bytes(data, "results.pptx", ctx)
    assert result.findings == ()
    notices = [n for n in result.notices if "value-axis" in n]
    assert len(notices) == 2
    with ZipFile(BytesIO(data)) as z:
        root = parse_xml(z.read(PART), part=PART)
    chart = parse_chart(root, PART)
    assert len(chart.axis_outliers) == 2
    for notice, item in zip(notices, chart.axis_outliers, strict=True):
        assert f"Slide 2 ({PART})" in notice
        assert f"{item.point.raw} ({item.point.xpath})" in notice
        assert f"{item.bound} ({item.xpath})" in notice
        (value,) = root.xpath(item.point.xpath, namespaces=NS)
        assert value.text == item.point.raw
        assert root.xpath(item.xpath, namespaces=NS) == [item.bound]
    assert any("12.5" in n and "above the explicit value-axis maximum 11" in n for n in notices)
    assert any("9.0" in n and "below the explicit value-axis minimum 9.5" in n for n in notices)


def test_horizontal_bars_and_one_sided_limit_show_one_example() -> None:
    root = _chart(max="8")
    _find(root, "c:barDir").set("val", "bar")
    _find(root, "c:catAx/c:axPos").set("val", "l")
    _find(root, "c:valAx/c:axPos").set("val", "b")
    (example,) = parse_chart(root, PART).axis_outliers
    assert not example.minimum
    assert example.point.raw == "10.0"


@pytest.mark.parametrize(
    "bounds",
    [
        {},
        {"min": "1"},
        {"min": "9", "max": "12.5"},
        {"min": "13", "max": "13"},
        {"min": "11", "max": "10"},
        {"min": "NaN", "max": "11"},
        {"min": "10", "max": "1E+400"},
        {"max": "1_0"},
        {"min": "1" * 80},
    ],
)
def test_nonzero_baselines_equal_endpoints_and_invalid_scales_are_quiet(
    bounds: dict[str, str],
) -> None:
    assert not parse_chart(_chart(**bounds), PART).axis_outliers


@pytest.mark.parametrize(
    ("path", "val"),
    [
        ("c:barChart/c:grouping", "stacked"),
        ("c:barChart/c:grouping", "percentStacked"),
        ("c:barChart/c:grouping", "unknown"),
        ("c:barChart/c:axId", "555"),
        ("c:valAx/c:crossAx", "777"),
        ("c:valAx/c:delete", "1"),
        ("c:valAx/c:axPos", "t"),
    ],
)
def test_ambiguous_or_unsupported_axes_are_quiet(path: str, val: str) -> None:
    root = _chart(max="11")
    _find(root, path).set("val", val)
    assert not parse_chart(root, PART).axis_outliers


@pytest.mark.parametrize(
    ("parent", "name"),
    [
        ("c:plotArea", "lineChart"),
        ("c:plotArea", "barChart"),
        ("c:plotArea", "valAx"),
        ("c:plotArea", "dateAx"),
        ("c:valAx", "scaling"),
        ("c:valAx/c:scaling", "logBase"),
        ("c:valAx/c:scaling", "max"),
        ("c:barChart", "grouping"),
    ],
)
def test_combos_multiple_axes_and_ambiguous_settings_are_quiet(parent: str, name: str) -> None:
    root = _chart(max="11")
    etree.SubElement(_find(root, parent), f"{{{C_NS}}}{name}", val="10")
    assert not parse_chart(root, PART).axis_outliers


@pytest.mark.parametrize("bad", ["#N/A", "NaN", "1E+400", "1_3", "1" * 80])
def test_a_non_numeric_or_unusable_cache_entry_is_skipped(bad: str) -> None:
    root = _chart(max="11")
    _find(root, "c:numCache/c:pt[@idx='1']/c:v").text = bad
    assert not parse_chart(root, PART).axis_outliers


def test_only_visible_charts_are_reported_once_and_notices_are_bounded(tmp_path: Path) -> None:
    def edit(parts: dict[str, bytes]) -> None:
        for path, xml in parts.items():
            if path.startswith("ppt/charts/chart") and path.endswith(".xml"):
                parts[path] = etree.tostring(_set_bounds(xml, max="8"))
        path = "ppt/slides/_rels/slide3.xml.rels"
        parts[path] = parts[path].replace(b"chart3.xml", b"chart2.xml")

    deck = build_deck([SlideSpec(f"Results {i}", chart=True, hidden=i == 1) for i in range(1, 13)])
    data = edit_package(deck, edit)
    result = PptxEngine().analyze_bytes(data, "results.pptx", EngineContext(workdir=tmp_path))
    notices = [n for n in result.notices if "value-axis" in n]
    assert len(notices) == 8
    assert notices[0].startswith("Slide 2 (ppt/charts/chart2.xml)")
    assert notices[1].startswith("Slide 4 (ppt/charts/chart4.xml)")
    assert any("first 8 axis notices" in n for n in result.notices)
