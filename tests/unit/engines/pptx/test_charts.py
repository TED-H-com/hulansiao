"""Chart caches and worksheet references read from raw chart XML."""

from __future__ import annotations

from decimal import Decimal

import pytest

from hulansiao.core.xmlsafe import parse_xml
from hulansiao.engines.pptx_forensics.charts import (
    CellRange,
    column_index,
    column_letters,
    parse_chart,
    parse_ref,
    readable_number,
)

C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"

CHART = f"""<c:chartSpace xmlns:c="{C}" xmlns:a="{A}"><c:chart>
<c:title><c:tx><c:rich><a:p><a:r><a:t>2025 各季營收</a:t></a:r></a:p></c:rich></c:tx></c:title>
<c:plotArea><c:barChart><c:ser>
  <c:tx><c:strRef><c:f>Sheet1!$B$1</c:f><c:strCache><c:pt idx="0"><c:v>營收（萬元）</c:v></c:pt>
  </c:strCache></c:strRef></c:tx>
  <c:cat><c:strRef><c:f>Sheet1!$A$2:$A$4</c:f><c:strCache>
    <c:pt idx="0"><c:v>Q1</c:v></c:pt><c:pt idx="1"><c:v>Q2</c:v></c:pt>
    <c:pt idx="2"><c:v>Q3</c:v></c:pt></c:strCache></c:strRef></c:cat>
  <c:val><c:numRef><c:f>Sheet1!$B$2:$B$4</c:f><c:numCache><c:formatCode>General</c:formatCode>
    <c:pt idx="0"><c:v>760</c:v></c:pt><c:pt idx="1"><c:v>#N/A</c:v></c:pt>
    <c:pt idx="2"><c:v>1050.5</c:v></c:pt></c:numCache></c:numRef></c:val>
</c:ser></c:barChart>
<c:lineChart><c:ser><c:tx><c:v>Margin</c:v></c:tx>
  <c:val><c:numLit><c:formatCode>0%</c:formatCode><c:pt idx="0"><c:v>0.62</c:v></c:pt></c:numLit>
  </c:val></c:ser></c:lineChart>
</c:plotArea></c:chart></c:chartSpace>"""


def test_column_letters_round_trip() -> None:
    for index in (1, 26, 27, 52, 703, 16384):
        assert column_index(column_letters(index)) == index
    assert column_letters(28) == "AB"
    assert column_index("aa") == 27


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("Sheet1!$B$2:$B$5", CellRange("Sheet1", 2, 2, 2, 5)),
        ("='My Sheet'!A1", CellRange("My Sheet", 1, 1, 1, 1)),
        ("'O''Brien'!$C$3:$A$1", CellRange("O'Brien", 1, 1, 3, 3)),
    ],
)
def test_parse_ref_reads_single_areas(formula: str, expected: CellRange) -> None:
    assert parse_ref(formula) == expected


@pytest.mark.parametrize(
    "formula", ["", None, "(Sheet1!$A$1,Sheet1!$B$1)", "[1]Sheet1!$A$1", "RevenueRange", "S!A0"]
)
def test_parse_ref_refuses_unions_names_and_external_books(formula: str | None) -> None:
    assert parse_ref(formula) is None


def test_cells_run_down_a_column_and_across_a_row() -> None:
    assert CellRange("S", 2, 2, 2, 4).cells() == ["B2", "B3", "B4"]
    assert CellRange("S", 1, 1, 3, 1).cells() == ["A1", "B1", "C1"]
    assert CellRange("S", 1, 1, 1, 200_000).cells() == []


def test_parse_chart_reads_series_caches_and_references() -> None:
    data = parse_chart(parse_xml(CHART.encode(), part="chart1.xml"), "ppt/charts/chart1.xml")
    assert data.title == "2025 各季營收"
    bar, line = data.series
    assert bar.plot == "barChart"
    assert bar.name == "營收（萬元）"
    assert bar.name_ref == "Sheet1!$B$1"
    assert bar.category_ref == "Sheet1!$A$2:$A$4"
    assert [bar.category(i) for i in range(3)] == ["Q1", "Q2", "Q3"]
    assert bar.category(9) == ""
    assert [p.value for p in bar.values] == [Decimal(760), None, Decimal("1050.5")]
    assert bar.values[1].raw == "#N/A"
    assert bar.values[2].xpath.endswith("c:numCache/c:pt[3]/c:v")
    assert bar.value_cells() == {0: "B2", 1: "B3", 2: "B4"}
    assert line.name == "Margin"
    assert line.format_code == "0%"
    assert line.value_ref is None
    assert line.value_cells() == {}
    assert line.values[0].value == Decimal("0.62")


@pytest.mark.parametrize(
    ("text", "readable"),
    [
        ("0", True),
        ("0E+5000", True),
        ("-999999999999999999", True),
        ("0.00000000000000001", True),
        ("1E+18", False),
        ("-1E+400", False),
        ("0.000000000000000009", False),
        ("NaN", False),
        ("Infinity", False),
    ],
)
def test_readable_numbers_are_finite_and_of_deck_size(text: str, readable: bool) -> None:
    assert readable_number(Decimal(text)) is readable


def test_cache_values_out_of_range_stay_raw_text() -> None:
    xml = CHART.replace("<c:v>1050.5</c:v>", "<c:v>1E+400</c:v>")
    data = parse_chart(parse_xml(xml.encode(), part="chart1.xml"), "ppt/charts/chart1.xml")
    point = data.series[0].values[2]
    assert (point.raw, point.value) == ("1E+400", None)
