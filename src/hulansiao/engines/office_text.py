"""Bounded, labelled plain text from DOCX and XLSX for preliminary browser checks."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

from lxml import etree

from hulansiao.core.errors import InputError, LimitExceededError, UnsupportedTargetError
from hulansiao.core.limits import DEFAULT_LIMITS, MB, Limits
from hulansiao.core.xmlsafe import parse_xml
from hulansiao.core.zipsafe import SafeZip
from hulansiao.engines.pptx_forensics.workbook import (
    MAX_CELLS,
    MAX_COLS,
    MAX_ROWS,
    MAX_SHEETS,
    read_workbook,
)

_DOCUMENT = "word/document.xml"
_WORD_NAMESPACES = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
)
_DOCX_SCOPE = (
    "DOCX partial review of main-body paragraphs, including tables. P numbers count body "
    "paragraphs in document order, including blanks. Headers, footers, notes, drawings, "
    "deleted text, field instructions and embedded files are excluded. Displayed field values "
    "may be stale. No layout or style checks."
)
_XLSX_SCOPE = (
    f"XLSX partial review of cell values on visible sheets among the first {MAX_SHEETS} "
    f"worksheets, up to {MAX_ROWS} rows and {MAX_COLS} columns each and {MAX_CELLS} populated "
    "cells overall. Hidden rows or columns may be included. Cached formula results may be stale "
    "or absent. No formula evaluation, formatting, charts, macros or external links are checked."
)


def _paragraphs(body: etree._Element, w: str) -> Iterator[str]:
    skip = {w + tag for tag in ("del", "moveFrom", "drawing", "pict", "object", "txbxContent")}
    skip.add("{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback")
    breaks = {w + "tab": "\t", w + "br": "\n", w + "cr": "\n"}
    number = 0
    pieces: list[str] | None = None
    walk = etree.iterwalk(body, events=("start", "end"))
    for event, node in walk:
        tag = node.tag
        if event == "end":
            if tag == w + "p" and pieces is not None:
                text = "".join(pieces).strip()
                if text:
                    yield f"[DOCX P{number}] {text}"
                pieces = None
        elif tag in skip:
            walk.skip_subtree()
        elif tag == w + "p":
            if pieces is not None:
                raise InputError("DOCX contains nested body paragraphs")
            number += 1
            pieces = []
        elif pieces is not None:
            if tag == w + "r":
                hidden = node.find(f"{w}rPr/{w}vanish")
                if hidden is not None and hidden.get(w + "val") not in {"0", "false", "off"}:
                    walk.skip_subtree()
            elif tag == w + "t":
                pieces.append(node.text or "")
            elif tag in breaks:
                pieces.append(breaks[tag])


def _docx(data: bytes, name: str, limits: Limits) -> Iterator[str]:
    with SafeZip(data, limits=limits, label=name) as archive:
        root = parse_xml(archive.read(_DOCUMENT), part=_DOCUMENT, max_bytes=limits.xml_max_bytes)
    for namespace in _WORD_NAMESPACES:
        w = f"{{{namespace}}}"
        if root.tag == w + "document":
            body = root.find(w + "body")
            if body is not None:
                yield from _paragraphs(body, w)
                return
    raise InputError("DOCX has no Word document body")


def _xlsx(data: bytes, name: str, limits: Limits) -> Iterator[str]:
    # Use the same DTD screening and data-only workbook reader as embedded chart workbooks.
    workbook = read_workbook(data, part=name, limits=limits)
    for sheet in workbook.sheets:
        if sheet.state != "visible":
            continue
        if sheet.truncated:
            raise LimitExceededError("XLSX exceeds the worksheet or populated cell limits")
        label = " ".join(sheet.name.splitlines())
        for cell in sheet.cells.values():
            yield f"[{label}!{cell.coordinate}] {cell.raw}"


def extract_office_text(
    data: bytes, name: str, *, limits: Limits = DEFAULT_LIMITS
) -> tuple[str, tuple[str, ...]]:
    """Return labelled text plus a mandatory scope notice, or fail without a partial result."""
    limits = replace(
        limits,
        max_input_bytes=min(limits.max_input_bytes, 50 * MB),
        zip_max_member_bytes=min(limits.zip_max_member_bytes, limits.xml_max_bytes, 16 * MB),
        zip_max_total_bytes=min(limits.zip_max_total_bytes, 64 * MB),
    )
    if name.lower().endswith(".docx"):
        lines, scope = _docx(data, name, limits), _DOCX_SCOPE
    elif name.lower().endswith(".xlsx"):
        lines, scope = _xlsx(data, name, limits), _XLSX_SCOPE
    else:
        raise UnsupportedTargetError("Office text extraction supports DOCX and XLSX only")

    parts: list[str] = []
    chars = size = 0
    for line in lines:
        chars += len(line) + bool(parts)
        size += len(line.encode("utf-8")) + bool(parts)
        if chars > limits.text_max_chars or size > MB:
            raise LimitExceededError("Extracted Office text exceeds the text size limit")
        parts.append(line)
    if not parts:
        raise InputError("No readable body paragraphs or visible worksheet values were found")
    return "\n".join(parts), (scope,)
