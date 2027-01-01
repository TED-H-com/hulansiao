"""Bounded DOCX and XLSX text for native and in-browser checks."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, replace

from lxml import etree

from hulansiao.core.errors import InputError, LimitExceededError, UnsupportedTargetError
from hulansiao.core.limits import DEFAULT_LIMITS, MB, Limits
from hulansiao.core.models import EvidenceAnchor, Finding, TableCellAnchor, TextSpanAnchor
from hulansiao.core.xmlsafe import parse_xml
from hulansiao.core.zipsafe import SafeZip
from hulansiao.engines.base import EngineResult
from hulansiao.engines.pptx_forensics.workbook import (
    MAX_CELLS,
    MAX_COLS,
    MAX_ROWS,
    MAX_SHEETS,
    read_workbook,
)

MAX_OFFICE_BYTES = 50 * MB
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


@dataclass(frozen=True, slots=True)
class _Passage:
    label: str
    text: str
    sheet: str | None = None


@dataclass(frozen=True)
class OfficeLocations:
    """Keep source metadata out of the claims, including user-controlled worksheet names."""

    name: str
    starts: tuple[int, ...]
    passages: tuple[_Passage, ...]
    scope: str
    needs_visual_review: bool

    def _locations(self, anchor: EvidenceAnchor) -> Iterator[EvidenceAnchor]:
        if not isinstance(anchor, TextSpanAnchor) or anchor.document != "post":
            return
        first = bisect_right(self.starts, anchor.start) - 1
        last = bisect_right(self.starts, anchor.end - 1) - 1
        # Even a quote spanning a large table only needs the first and last locations.
        for index in dict.fromkeys((first, last)):
            passage = self.passages[index]
            start = max(0, anchor.start - self.starts[index])
            end = min(len(passage.text), anchor.end - self.starts[index])
            if end <= start:
                continue
            if passage.sheet is not None and len(passage.text) <= 1024:
                yield TableCellAnchor(
                    part=self.name, sheet=passage.sheet, cell=passage.label, value=passage.text
                )
            else:
                label = passage.label
                if passage.sheet is not None:
                    label = f"{passage.sheet}!{label}"
                yield TextSpanAnchor(
                    document=label, start=start, end=end, quote=passage.text[start:end]
                )

    def _annotated(self, finding: Finding) -> Finding:
        additions = tuple(source for item in finding.evidence for source in self._locations(item))
        return finding.model_copy(update={"evidence": (*finding.evidence, *additions)})

    def annotate(self, result: EngineResult) -> EngineResult:
        """Keep original offsets and scope any second review to the extracted text."""
        material = result.material
        if material:
            material = replace(
                material,
                focus=(
                    f"{self.scope}. Check the supplied statements and numerical claims. "
                    "No original file, layout, charts or formula logic are available."
                ),
                documents=tuple(replace(doc, title=self.scope) for doc in material.documents),
            )
        skip_reason = result.review_skip_reason
        if self.needs_visual_review:
            skip_reason = "Office drawings or embedded objects require visual confirmation"
        return replace(
            result,
            title=f"{self.scope} · {result.title}",
            material=material,
            review_skip_reason=skip_reason,
            findings=tuple(map(self._annotated, result.findings)),
            verifications=tuple(map(self._annotated, result.verifications)),
        )


def _paragraphs(body: etree._Element, w: str) -> Iterator[_Passage]:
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
                    yield _Passage(f"DOCX P{number}", text)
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


def _docx(data: bytes, name: str, limits: Limits) -> tuple[Iterator[_Passage], bool]:
    with SafeZip(data, limits=limits, label=name) as archive:
        if archive.has("ppt/presentation.xml") or archive.has("xl/workbook.xml"):
            raise InputError("DOCX includes an unexpected second Office document root")
        root = parse_xml(archive.read(_DOCUMENT), part=_DOCUMENT, max_bytes=limits.xml_max_bytes)
    for namespace in _WORD_NAMESPACES:
        w = f"{{{namespace}}}"
        if root.tag == w + "document":
            body = root.find(w + "body")
            if body is not None:
                visual = next(body.iter(w + "drawing", w + "pict", w + "object"), None)
                return _paragraphs(body, w), visual is not None
    raise InputError("DOCX has no Word document body")


def _xlsx(data: bytes, name: str, limits: Limits) -> Iterator[_Passage]:
    # Use the same DTD screening and data-only workbook reader as embedded chart workbooks.
    workbook = read_workbook(data, part=name, limits=limits)
    for sheet in workbook.sheets:
        if sheet.state != "visible":
            continue
        if sheet.truncated:
            raise LimitExceededError("XLSX exceeds the worksheet or populated cell limits")
        if len(sheet.name) > 255:
            raise LimitExceededError("XLSX worksheet name is too long")
        for cell in sheet.cells.values():
            yield _Passage(cell.coordinate, cell.raw, sheet.name)


def extract_office_text(
    data: bytes, name: str, *, limits: Limits = DEFAULT_LIMITS
) -> tuple[str, tuple[str, ...], OfficeLocations]:
    """Return plain text, a mandatory scope notice and the index of source locations."""
    limits = replace(
        limits,
        max_input_bytes=min(limits.max_input_bytes, MAX_OFFICE_BYTES),
        zip_max_member_bytes=min(limits.zip_max_member_bytes, limits.xml_max_bytes, 16 * MB),
        zip_max_total_bytes=min(limits.zip_max_total_bytes, 64 * MB),
    )
    if name.lower().endswith(".docx"):
        lines, needs_visual_review = _docx(data, name, limits)
        scope, notice = "DOCX extracted body text only", _DOCX_SCOPE
    elif name.lower().endswith(".xlsx"):
        with SafeZip(data, limits=limits, label=name) as archive:
            if archive.has("ppt/presentation.xml") or archive.has(_DOCUMENT):
                raise InputError("XLSX includes an unexpected second Office document root")
            needs_visual_review = any(
                part.startswith(("xl/charts/", "xl/drawings/", "xl/embeddings/", "xl/media/"))
                for part in archive.names
            )
        lines = _xlsx(data, name, limits)
        scope, notice = "XLSX extracted cell values only", _XLSX_SCOPE
    else:
        raise UnsupportedTargetError("Office text extraction supports DOCX and XLSX only")

    parts: list[_Passage] = []
    starts: list[int] = []
    chars = size = 0
    for part in lines:
        if parts:
            chars += 2
            size += 2
        starts.append(chars)
        chars += len(part.text)
        size += len(part.text.encode("utf-8"))
        if chars > limits.text_max_chars or size > MB:
            raise LimitExceededError("Extracted Office text exceeds the text size limit")
        parts.append(part)
    if not parts:
        raise InputError("No readable body paragraphs or visible worksheet values were found")
    text = "\n\n".join(part.text for part in parts)
    review = (
        "Drawings or embedded objects require visual confirmation. AI review is unavailable."
        if needs_visual_review
        else f"Any AI review covers {scope}."
    )
    locations = OfficeLocations(name, tuple(starts), tuple(parts), scope, needs_visual_review)
    return text, (notice, review), locations
