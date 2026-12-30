"""Chart caches (c:numCache / c:strCache) and the worksheet ranges a chart series references.

A chart part (ppt/charts/chartN.xml) keeps the numbers PowerPoint draws in a cache next to a
formula (c:f) that points into the embedded workbook. Both are read here, verbatim: values are
parsed with Decimal and a cache entry that is not a readable number ("#N/A", "1E+400") is kept
as raw text instead of failing the deck. Browser-safe: lxml and the standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Final

from lxml import etree

C_NS: Final = "http://schemas.openxmlformats.org/drawingml/2006/chart"
A_NS: Final = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS: Final = {"c": C_NS, "a": A_NS}

PLOT_TAGS: Final = frozenset(
    {
        "barChart",
        "bar3DChart",
        "lineChart",
        "line3DChart",
        "pieChart",
        "pie3DChart",
        "ofPieChart",
        "areaChart",
        "area3DChart",
        "doughnutChart",
        "radarChart",
        "scatterChart",
        "bubbleChart",
        "stockChart",
        "surfaceChart",
        "surface3DChart",
    }
)
#: Points read per series; a cache longer than this is truncated (decks never need more).
MAX_POINTS: Final = 5_000
#: Cells a single range may span before it is treated as unusable.
MAX_RANGE_CELLS: Final = 100_000
#: Figures of 10**18 or more, or below 10**-17, in magnitude are not read as numbers. No deck
#: states such an amount, and the bound keeps every later sum, ratio and formatted figure
#: exact and finite.
MAX_MAGNITUDE_DIGITS: Final = 18

_REF = re.compile(
    r"""^=?(?:'(?P<quoted>(?:[^']|'')+)'|(?P<plain>[^'!:()\[\],]+))!
        \$?(?P<c1>[A-Z]{1,3})\$?(?P<r1>[0-9]{1,7})
        (?::\$?(?P<c2>[A-Z]{1,3})\$?(?P<r2>[0-9]{1,7}))?$""",
    re.VERBOSE | re.IGNORECASE,
)


def column_index(letters: str) -> int:
    """'A' -> 1, 'Z' -> 26, 'AA' -> 27."""
    index = 0
    for char in letters.upper():
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index


def column_letters(index: int) -> str:
    """1 -> 'A', 27 -> 'AA'."""
    letters = ""
    while index > 0:
        index, remainder = divmod(index - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


@dataclass(frozen=True)
class CellRange:
    """A rectangular worksheet range such as Sheet1!$B$2:$B$5."""

    sheet: str
    first_col: int
    first_row: int
    last_col: int
    last_row: int

    @property
    def size(self) -> int:
        return (self.last_col - self.first_col + 1) * (self.last_row - self.first_row + 1)

    def cells(self) -> list[str]:
        """A1 coordinates in the order a chart series reads them (down a column, else across)."""
        if self.size > MAX_RANGE_CELLS:
            return []
        if self.first_col == self.last_col:
            return [
                f"{column_letters(self.first_col)}{row}"
                for row in range(self.first_row, self.last_row + 1)
            ]
        return [
            f"{column_letters(col)}{row}"
            for row in range(self.first_row, self.last_row + 1)
            for col in range(self.first_col, self.last_col + 1)
        ]


def parse_ref(formula: str | None) -> CellRange | None:
    """Parse a single-area reference; unions, names and external books return None."""
    if not formula:
        return None
    match = _REF.match(formula.strip())
    if match is None:
        return None
    sheet = match["quoted"].replace("''", "'") if match["quoted"] else match["plain"].strip()
    c1, r1 = column_index(match["c1"]), int(match["r1"])
    c2 = column_index(match["c2"]) if match["c2"] else c1
    r2 = int(match["r2"]) if match["r2"] else r1
    if r1 < 1 or r2 < 1:
        return None
    return CellRange(sheet, min(c1, c2), min(r1, r2), max(c1, c2), max(r1, r2))


@dataclass(frozen=True)
class ChartPoint:
    idx: int
    raw: str
    value: Decimal | None
    xpath: str


@dataclass(frozen=True)
class ChartSeries:
    plot: str
    name: str
    name_ref: str | None
    category_ref: str | None
    value_ref: str | None
    format_code: str
    categories: tuple[ChartPoint, ...]
    values: tuple[ChartPoint, ...]

    def category(self, idx: int) -> str:
        for point in self.categories:
            if point.idx == idx:
                return point.raw
        return ""

    def value_cells(self) -> dict[int, str]:
        """Point index -> worksheet cell the cached value was copied from."""
        rng = parse_ref(self.value_ref)
        if rng is None:
            return {}
        return dict(enumerate(rng.cells()))


@dataclass(frozen=True)
class ChartData:
    part: str
    title: str
    series: tuple[ChartSeries, ...]


def readable_number(value: Decimal) -> bool:
    """Zero (in any notation), or finite with a magnitude in [10**-17, 10**18)."""
    return value.is_finite() and (value.is_zero() or abs(value.adjusted()) < MAX_MAGNITUDE_DIGITS)


def _number(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.strip())
    except InvalidOperation:
        return None
    return value if readable_number(value) else None


def _points(cache: etree._Element | None, tree: etree._ElementTree) -> tuple[ChartPoint, ...]:
    if cache is None:
        return ()
    points: list[ChartPoint] = []
    for pt in cache.iterchildren(f"{{{C_NS}}}pt"):
        if len(points) >= MAX_POINTS:
            break
        try:
            idx = int(pt.get("idx", "-1"))
        except ValueError:
            continue
        v = pt.find("c:v", _NS)
        if idx < 0 or v is None:
            continue
        raw = (v.text or "").strip()
        points.append(ChartPoint(idx=idx, raw=raw, value=_number(raw), xpath=tree.getpath(v)))
    return tuple(points)


def _cache(ref_holder: etree._Element | None) -> tuple[str | None, etree._Element | None]:
    """(formula, cache element) of a c:tx, c:cat, c:val, c:xVal or c:yVal child."""
    if ref_holder is None:
        return None, None
    for kind in ("numRef", "strRef", "multiLvlStrRef"):
        ref = ref_holder.find(f"c:{kind}", _NS)
        if ref is None:
            continue
        formula = (ref.findtext("c:f", default="", namespaces=_NS) or "").strip() or None
        if kind == "multiLvlStrRef":
            # The innermost level holds the labels next to the values.
            cache = ref.find("c:multiLvlStrCache/c:lvl", _NS)
        else:
            cache = ref.find("c:numCache", _NS)
            if cache is None:
                cache = ref.find("c:strCache", _NS)
        return formula, cache
    for literal in ("numLit", "strLit"):
        lit = ref_holder.find(f"c:{literal}", _NS)
        if lit is not None:
            return None, lit
    return None, None


def _series_name(ser: etree._Element) -> tuple[str, str | None]:
    tx = ser.find("c:tx", _NS)
    if tx is None:
        return "", None
    value = tx.find("c:v", _NS)
    if value is not None:
        return (value.text or "").strip(), None
    formula, cache = _cache(tx)
    if cache is not None:
        texts = [(v.text or "").strip() for v in cache.iter(f"{{{C_NS}}}v")]
        return " ".join(t for t in texts if t), formula
    return "", formula


def _title(root: etree._Element) -> str:
    title = root.find("c:chart/c:title", _NS)
    if title is None:
        return ""
    texts = ["".join(t.itertext()) for t in title.iter(f"{{{A_NS}}}t")]
    if not texts:
        texts = [(v.text or "") for v in title.iter(f"{{{C_NS}}}v")]
    return "".join(texts).strip()


def parse_chart(root: etree._Element, part: str) -> ChartData:
    """Read every series of every plot in a chart part, with XPaths to the cached points."""
    tree = root.getroottree()
    series: list[ChartSeries] = []
    plot_area = root.find("c:chart/c:plotArea", _NS)
    if plot_area is not None:
        for plot in plot_area:
            if not isinstance(plot.tag, str):
                continue
            tag = etree.QName(plot).localname
            if tag not in PLOT_TAGS:
                continue
            for ser in plot.iterchildren(f"{{{C_NS}}}ser"):
                name, name_ref = _series_name(ser)
                cat_holder = ser.find("c:cat", _NS)
                if cat_holder is None:
                    cat_holder = ser.find("c:xVal", _NS)
                val_holder = ser.find("c:val", _NS)
                if val_holder is None:
                    val_holder = ser.find("c:yVal", _NS)
                cat_ref, cat_cache = _cache(cat_holder)
                val_ref, val_cache = _cache(val_holder)
                fmt = ""
                if val_cache is not None:
                    fmt = (val_cache.findtext("c:formatCode", default="", namespaces=_NS)).strip()
                series.append(
                    ChartSeries(
                        plot=tag,
                        name=name,
                        name_ref=name_ref,
                        category_ref=cat_ref,
                        value_ref=val_ref,
                        format_code=fmt,
                        categories=_points(cat_cache, tree),
                        values=_points(val_cache, tree),
                    )
                )
    return ChartData(part=part, title=_title(root), series=tuple(series))
