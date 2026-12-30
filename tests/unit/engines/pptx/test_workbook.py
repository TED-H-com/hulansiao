"""Embedded workbooks: cached cell values behind the boundary checks."""

from __future__ import annotations

import io
import zipfile
from decimal import Decimal

import pytest
from openpyxl import Workbook as OpenpyxlWorkbook

from hulansiao.core.errors import InputError, UnsafeInputError
from hulansiao.engines.pptx_forensics import workbook
from hulansiao.engines.pptx_forensics.workbook import read_workbook


def _xlsx(rows: list[list[object]], *, title: str = "Sheet1", hidden: str | None = None) -> bytes:
    book = OpenpyxlWorkbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = title
    for row in rows:
        sheet.append(row)
    if hidden is not None:
        extra = book.create_sheet(hidden)
        extra.sheet_state = "hidden"
        extra["A1"] = 42
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_reads_numbers_text_and_sheet_state() -> None:
    data = _xlsx(
        [["季度", "營收（萬元）"], ["Q1", 760], ["Q2", 880.0], ["Q3", 12.5], ["note", True]],
        hidden="Backup",
    )
    book = read_workbook(data, part="ppt/embeddings/Microsoft_Excel_Sheet1.xlsx")
    sheet = book.sheet("sheet1")
    assert sheet is not None
    first = sheet.cell("$B$2")
    assert first is not None
    assert (first.raw, first.number) == ("760", Decimal(760))
    second = sheet.cell("b3")
    assert second is not None
    assert (second.raw, second.number) == ("880", Decimal(880))
    third = sheet.cell("B4")
    assert third is not None
    assert third.number == Decimal("12.5")
    label = sheet.cell("A1")
    assert label is not None
    assert (label.raw, label.number) == ("季度", None)
    flag = sheet.cell("B5")
    assert flag is not None
    assert flag.raw == "TRUE"
    assert sheet.cell("Z99") is None
    backup = book.sheet("Backup")
    assert backup is not None
    assert backup.state == "hidden"
    assert book.sheet("missing") is None


def test_numbers_out_of_deck_range_are_kept_as_text_only() -> None:
    book = read_workbook(_xlsx([["big", 1e300], ["tiny", 1e-300]]), part="x.xlsx")
    sheet = book.sheet("Sheet1")
    assert sheet is not None
    big, tiny = sheet.cell("B1"), sheet.cell("B2")
    assert big is not None
    assert tiny is not None
    assert (big.raw, big.number) == ("1E+300", None)
    assert (tiny.raw, tiny.number) == ("1E-300", None)


def test_row_cap_marks_the_sheet_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workbook, "MAX_ROWS", 2)
    book = read_workbook(_xlsx([[1], [2], [3], [4]]), part="ppt/embeddings/a.xlsx")
    sheet = book.sheets[0]
    assert sheet.truncated
    assert set(sheet.cells) == {"A1", "A2"}


def test_rejects_members_with_a_dtd() -> None:
    source = zipfile.ZipFile(io.BytesIO(_xlsx([[1]])))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            payload = source.read(item.filename)
            if item.filename == "xl/workbook.xml":
                payload = payload.replace(
                    b"<workbook", b'<!DOCTYPE x [<!ENTITY e "boom">]><workbook', 1
                )
            target.writestr(item, payload)
    with pytest.raises(UnsafeInputError, match="DTD"):
        read_workbook(out.getvalue(), part="ppt/embeddings/evil.xlsx")


def test_rejects_a_utf16_sheet_with_entities() -> None:
    # The byte check alone missed this: UTF-16 does not spell <!ENTITY in ASCII, and openpyxl's
    # parser then expanded the entities into a 300,000-character cell.
    entities = ['<!ENTITY l0 "lollollollollollollollollollol">'] + [
        f'<!ENTITY l{i} "{f"&l{i - 1};" * 10}">' for i in range(1, 5)
    ]
    source = zipfile.ZipFile(io.BytesIO(_xlsx([["seed"]])))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            payload = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                text = payload.decode("utf-8")
                assert ">seed<" in text
                text = text.replace(
                    "<worksheet", f"<!DOCTYPE worksheet [{''.join(entities)}]><worksheet", 1
                )
                text = text.replace(">seed<", ">&l4;<", 1)
                payload = ('<?xml version="1.0" encoding="UTF-16"?>' + text).encode("utf-16")
            target.writestr(item, payload)
    with pytest.raises(UnsafeInputError, match="DTD"):
        read_workbook(out.getvalue(), part="ppt/embeddings/evil.xlsx")


def test_rejects_bytes_that_are_not_a_workbook() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("hello.txt", "not a workbook")
    with pytest.raises(InputError, match="cannot be read as a workbook"):
        read_workbook(buffer.getvalue(), part="ppt/embeddings/odd.xlsx")
