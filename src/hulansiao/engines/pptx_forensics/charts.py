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
#: One token of a number format code: quoted text, an escaped character (\億, !.), a bracketed
#: tag ([Red], [$NT$-404], [>=1000]), a fill or spacing pair (*-, _)), or any other character.
_FORMAT_TOKEN = re.compile(
    r'"(?P<quoted>[^"]*)"?|[\\!](?P<escaped>.)|\[(?P<tag>[^\]]*)\]?|[_*].|(?P<char>.)', re.DOTALL
)
#: Commas after the last digit placeholder divide the printed figure by a thousand each.
_SCALING_COMMAS = re.compile(r"[0#?],+(?![0#?])")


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


def format_literal(code: str) -> str | None:
    """The text a number format code prints next to a positive figure: 0.0"億元" -> 億元.

    Only the first section (the one for positive figures) is read. Quoted text, escaped
    characters, a bare $ and the symbol of a [$NT$-404] currency tag are printed text. A code
    whose trailing commas divide the printed figure by a thousand (#,##0,,"M") prints a unit
    the cached figure is not in, so it gives None, as does a code that prints no text.
    """
    parts: list[str] = []
    skeleton: list[str] = []
    for token in _FORMAT_TOKEN.finditer(code):
        if token["quoted"] is not None:
            parts.append(token["quoted"])
        elif token["escaped"] is not None:
            parts.append(token["escaped"])
        elif token["tag"] is not None:
            if token["tag"].startswith("$"):
                parts.append(token["tag"][1:].split("-", 1)[0])
        elif token["char"] is not None:
            if token["char"] == ";":
                break
            if token["char"] == "$":
                parts.append("$")
            skeleton.append(token["char"])
    if _SCALING_COMMAS.search("".join(skeleton)):
        return None
    return " ".join(part.strip() for part in parts if part.strip()) or None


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
    #: Number format of the series' data labels (c:dLbls/c:numFmt, the series' own before its
    #: plot's) when it is set on the chart rather than linked to the source data.
    label_format: str = ""
    #: Title and own number format of the value axis the series is plotted against.
    axis_title: str = ""
    axis_format: str = ""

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
class AxisOutlier:
    """One cached point outside a stated value-axis bound. Both paths are in this chart."""

    point: ChartPoint
    minimum: bool
    bound: str
    xpath: str


@dataclass(frozen=True)
class ChartData:
    part: str
    title: str
    series: tuple[ChartSeries, ...]
    axis_outliers: tuple[AxisOutlier, ...] = ()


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


def _title_text(title: etree._Element | None) -> str:
    """The text of a chart or axis title: its rich-text runs, else its cached c:v values."""
    if title is None:
        return ""
    texts = ["".join(t.itertext()) for t in title.iter(f"{{{A_NS}}}t")]
    if not texts:
        texts = [(v.text or "") for v in title.iter(f"{{{C_NS}}}v")]
    return "".join(texts).strip()


def _title(root: etree._Element) -> str:
    return _title_text(root.find("c:chart/c:title", _NS))


def _own_format(holder: etree._Element | None) -> str:
    """The format code of a c:numFmt child set on the chart; one linked to the data is skipped,
    since the data's own format (c:formatCode of the cache) is the one shown."""
    if holder is None:
        return ""
    fmt = holder.find("c:numFmt", _NS)
    if fmt is None or fmt.get("sourceLinked", "0").strip().lower() in ("1", "true"):
        return ""
    return (fmt.get("formatCode") or "").strip()


def _value_axes(plot_area: etree._Element) -> dict[str, etree._Element]:
    """c:valAx elements by their c:axId."""
    axes: dict[str, etree._Element] = {}
    for axis in plot_area.iterchildren(f"{{{C_NS}}}valAx"):
        axis_id = axis.find("c:axId", _NS)
        key = axis_id.get("val", "").strip() if axis_id is not None else ""
        if key:
            axes.setdefault(key, axis)
    return axes


def _plot_axis(plot: etree._Element, axes: dict[str, etree._Element]) -> etree._Element | None:
    """The value axis a plot's figures are read against.

    A plot names its axes by c:axId. A scatter or bubble plot has two value axes, and its
    figures (c:yVal) are read on the vertical one (c:axPos l or r); when that is not one axis,
    no axis is taken.
    """
    found: dict[str, etree._Element] = {}
    for axis_id in plot.iterchildren(f"{{{C_NS}}}axId"):
        key = axis_id.get("val", "").strip()
        if key in axes:
            found[key] = axes[key]
    candidates = list(found.values())
    if len(candidates) > 1:
        candidates = [axis for axis in candidates if _vertical(axis)]
    return candidates[0] if len(candidates) == 1 else None


def _vertical(axis: etree._Element) -> bool:
    position = axis.find("c:axPos", _NS)
    return position is not None and position.get("val") in ("l", "r")


def _setting(node: etree._Element, name: str, default: str = "") -> str:
    """Read a single setting. Duplicates or a missing val attribute are ambiguous."""
    children = node.iterchildren(f"{{{C_NS}}}{name}")
    child = next(children, None)
    if child is None:
        return default
    return child.get("val", "").strip() if next(children, None) is None else ""


def _bar_scale(area: etree._Element) -> etree._Element | None:
    """Require a single 2D bar plot with one distinct, linked pair of axes."""
    expected = {f"{{{C_NS}}}{name}" for name in ("barChart", "catAx", "valAx")}
    for node in area:
        if isinstance(node.tag, str) and node.tag.endswith(("Chart", "Ax", "AlternateContent")):
            if node.tag not in expected:
                return None
            expected.remove(node.tag)
    plot = area.find("c:barChart", _NS)
    cat = area.find("c:catAx", _NS)
    axis = area.find("c:valAx", _NS)
    if plot is None or cat is None or axis is None:
        return None
    if _setting(plot, "grouping") not in ("clustered", "standard"):
        return None
    direction = _setting(plot, "barDir")
    if direction not in ("col", "bar"):
        return None
    horizontal, vertical = ("b", "t"), ("l", "r")
    cat_pos, val_pos = (horizontal, vertical) if direction == "col" else (vertical, horizontal)
    if _setting(cat, "axPos") not in cat_pos or _setting(axis, "axPos") not in val_pos:
        return None
    cat_id, axis_id = _setting(cat, "axId"), _setting(axis, "axId")
    ids = [n.get("val", "").strip() for n in plot.iterchildren(f"{{{C_NS}}}axId")]
    if cat_id == axis_id or len(ids) != 2 or set(ids) != {cat_id, axis_id}:
        return None
    if not all(re.fullmatch(r"-?[0-9]{1,10}", i) for i in ids) or int(cat_id) == int(axis_id):
        return None
    for node, other in ((cat, axis_id), (axis, cat_id)):
        if _setting(node, "crossAx") != other or _setting(node, "delete", "0") not in (
            "0",
            "false",
        ):
            return None
    scales = axis.findall("c:scaling", _NS)
    if len(scales) != 1 or scales[0].find("c:logBase", _NS) is not None:
        return None
    return (
        scales[0] if _setting(scales[0], "orientation", "minMax") in ("minMax", "maxMin") else None
    )


_XML_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _axis_outliers(
    area: etree._Element, series: list[ChartSeries], tree: etree._ElementTree
) -> tuple[AxisOutlier, ...]:
    """One example per explicit bound, independent of the axis baseline and workbook."""
    scale = _bar_scale(area)
    if scale is None:
        return ()
    bounds: dict[str, tuple[Decimal, str, str]] = {}
    for side in ("min", "max"):
        node = scale.find(f"c:{side}", _NS)
        if node is None:
            continue
        raw = _setting(scale, side)
        if len(raw) > 64 or not _XML_NUMBER.fullmatch(raw) or (value := _number(raw)) is None:
            return ()
        bounds[side] = value, raw, tree.getpath(node) + "/@val"
    if not bounds or (len(bounds) == 2 and bounds["min"][0] >= bounds["max"][0]):
        return ()
    out: dict[str, AxisOutlier] = {}
    for ser, data in zip(area.iterfind("c:barChart/c:ser", _NS), series, strict=True):
        if len(ser.findall("c:val/c:numRef/c:numCache", _NS)) != 1:
            continue
        if len(ser.findall("c:val", _NS)) != 1 or len(ser.findall("c:val/*", _NS)) != 1:
            continue
        if len({p.idx for p in data.values}) != len(data.values):
            continue
        for point in data.values:
            if point.value is None or len(point.raw) > 64 or not _XML_NUMBER.fullmatch(point.raw):
                continue
            for side, (limit, raw, xpath) in bounds.items():
                outside = point.value < limit if side == "min" else point.value > limit
                if outside and side not in out:
                    out[side] = AxisOutlier(point, side == "min", raw, xpath)
                    if len(out) == len(bounds):
                        return tuple(out.values())
                    break
    return tuple(out.values())


def parse_chart(root: etree._Element, part: str) -> ChartData:
    """Read every series of every plot in a chart part, with XPaths to the cached points."""
    tree = root.getroottree()
    series: list[ChartSeries] = []
    plot_area = root.find("c:chart/c:plotArea", _NS)
    if plot_area is not None:
        axes = _value_axes(plot_area)
        for plot in plot_area:
            if not isinstance(plot.tag, str):
                continue
            tag = etree.QName(plot).localname
            if tag not in PLOT_TAGS:
                continue
            axis = _plot_axis(plot, axes)
            axis_title = _title_text(axis.find("c:title", _NS)) if axis is not None else ""
            axis_format = _own_format(axis)
            plot_labels = _own_format(plot.find("c:dLbls", _NS))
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
                        label_format=_own_format(ser.find("c:dLbls", _NS)) or plot_labels,
                        axis_title=axis_title,
                        axis_format=axis_format,
                    )
                )
    outside = _axis_outliers(plot_area, series, tree) if plot_area is not None else ()
    return ChartData(part=part, title=_title(root), series=tuple(series), axis_outliers=outside)
