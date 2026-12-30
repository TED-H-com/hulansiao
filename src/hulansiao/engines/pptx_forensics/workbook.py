"""Embedded workbooks (ppt/embeddings/*.xlsx): cached cell values behind a deck's charts.

The workbook is untrusted input nested inside untrusted input, so it passes the same boundary
as the deck: SafeZip validates entry counts, sizes and compression ratios, every XML member is
refused if it declares a DTD or entities (core.xmlsafe.declares_dtd, in every encoding expat
reads; openpyxl cannot read the others), and only then does openpyxl read it, in read-only and
data-only mode (cached formula results, never recalculation), within row and column caps.
"""

from __future__ import annotations

import io
import warnings
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Final

from lxml import etree
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from hulansiao.core.errors import InputError, UnsafeInputError
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.xmlsafe import declares_dtd
from hulansiao.core.zipsafe import SafeZip
from hulansiao.engines.pptx_forensics.charts import readable_number

MAX_SHEETS: Final = 64
MAX_ROWS: Final = 5_000
MAX_COLS: Final = 200
MAX_CELLS: Final = 200_000
WORKBOOK_SUFFIXES: Final = (".xlsx", ".xlsm")

_XML_MEMBER: Final = (".xml", ".rels", ".vml")
# openpyxl raises a wide range of exception types on malformed packages.
_READ_ERRORS: Final = (
    InvalidFileException,
    zipfile.BadZipFile,
    KeyError,
    ValueError,
    TypeError,
    IndexError,
    AttributeError,
    OSError,
    SyntaxError,
    etree.LxmlError,
)


@dataclass(frozen=True)
class Cell:
    coordinate: str
    raw: str
    number: Decimal | None


@dataclass(frozen=True)
class Sheet:
    name: str
    state: str
    cells: Mapping[str, Cell]
    truncated: bool

    def cell(self, coordinate: str) -> Cell | None:
        return self.cells.get(coordinate.replace("$", "").upper())


@dataclass(frozen=True)
class Workbook:
    part: str
    sheets: tuple[Sheet, ...]

    def sheet(self, name: str) -> Sheet | None:
        """Excel sheet names are case-insensitive."""
        wanted = name.casefold()
        return next((s for s in self.sheets if s.name.casefold() == wanted), None)


def _cell(coordinate: str, value: object) -> Cell | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        return Cell(coordinate, str(value).upper(), None)
    if isinstance(value, int):
        number = Decimal(value)
        return Cell(coordinate, str(value), number if readable_number(number) else None)
    if isinstance(value, float):
        try:
            number = Decimal(repr(value))
        except InvalidOperation:
            return Cell(coordinate, repr(value), None)
        return Cell(coordinate, _plain(number), number if readable_number(number) else None)
    if isinstance(value, Decimal):
        return Cell(coordinate, _plain(value), value if readable_number(value) else None)
    if isinstance(value, datetime | date | time):
        return Cell(coordinate, value.isoformat(), None)
    return Cell(coordinate, str(value).strip(), None)


def _plain(number: Decimal) -> str:
    """980.0 -> '980', 12.50 -> '12.5' (how a spreadsheet shows a General cell)."""
    if not readable_number(number):
        return str(number)
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def read_workbook(data: bytes, *, part: str, limits: Limits = DEFAULT_LIMITS) -> Workbook:
    """Cached values of every worksheet, or InputError when the workbook cannot be read."""
    with SafeZip(data, limits=limits, label=part) as archive:
        for name in archive.names:
            if name.lower().endswith(_XML_MEMBER) and declares_dtd(archive.read(name)):
                raise UnsafeInputError(
                    f"{part} member {name} declares a DTD or entities, which OOXML never needs",
                    hint="The embedded workbook was not parsed.",
                )
    sheets: list[Sheet] = []
    total = 0
    try:
        with warnings.catch_warnings():
            # openpyxl warns about unsupported extensions; they do not affect cached values.
            warnings.simplefilter("ignore")
            book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
            try:
                for worksheet in book.worksheets[:MAX_SHEETS]:
                    cells: dict[str, Cell] = {}
                    truncated = False
                    for row in worksheet.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLS):
                        for item in row:
                            coordinate = getattr(item, "coordinate", None)
                            if not isinstance(coordinate, str):
                                continue
                            cell = _cell(coordinate, item.value)
                            if cell is None:
                                continue
                            if total >= MAX_CELLS:
                                truncated = True
                                break
                            cells[coordinate] = cell
                            total += 1
                        if truncated:
                            break
                    max_row = worksheet.max_row or 0
                    max_col = worksheet.max_column or 0
                    truncated = truncated or max_row > MAX_ROWS or max_col > MAX_COLS
                    sheets.append(
                        Sheet(
                            name=worksheet.title,
                            state=str(getattr(worksheet, "sheet_state", "visible")),
                            cells=cells,
                            truncated=truncated,
                        )
                    )
            finally:
                book.close()
    except _READ_ERRORS as exc:
        raise InputError(f"{part} cannot be read as a workbook: {exc}") from exc
    return Workbook(part=part, sheets=tuple(sheets))
