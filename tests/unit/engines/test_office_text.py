"""Office extraction preserves verifiable locations and refuses unsafe or unreadable input."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from lxml import etree
from openpyxl import Workbook

from hulansiao.browser import audit_pptx
from hulansiao.core.errors import (
    InputError,
    LimitExceededError,
    UnsafeInputError,
    UnsupportedTargetError,
)
from hulansiao.core.limits import MB, Limits
from hulansiao.core.models import AuditReport, TableCellAnchor, TextSpanAnchor
from hulansiao.core.router import route
from hulansiao.core.xmlsafe import parse_xml
from hulansiao.engines.base import EngineContext
from hulansiao.engines.office_text import extract_office_text
from hulansiao.engines.social_guru import SocialGuruEngine

_WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_STRICT = "http://purl.oclc.org/ooxml/wordprocessingml/main"


def _archive(**parts: bytes) -> bytes:
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for path, data in parts.items():
            archive.writestr(path, data)
    return stream.getvalue()


def _document(body: str, namespace: str = _WORD) -> bytes:
    xml = f'<w:document xmlns:w="{namespace}"><w:body>{body}</w:body></w:document>'
    return _archive(**{"word/document.xml": xml.encode(), "word/header1.xml": b"header"})


@pytest.mark.parametrize("namespace", [_WORD, _STRICT])
def test_word_paragraph_labels_and_table_order(namespace: str) -> None:
    data = _document(
        "<w:p/>"
        "<w:p><w:r><w:t>營收</w:t></w:r><w:r><w:t>4,800 萬</w:t><w:br/>"
        "<w:t>12 of 50 participants (60%).</w:t></w:r></w:p>"
        "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>營收</w:t><w:tab/><w:t>3,900 萬</w:t>"
        "</w:r></w:p></w:tc></w:tr></w:tbl>",
        namespace,
    )
    text, notices, locations = extract_office_text(data, "試算.DOCX")
    assert text == "營收4,800 萬\n12 of 50 participants (60%).\n\n營收\t3,900 萬"
    assert [p.label for p in locations.passages] == ["DOCX P2", "DOCX P3"]
    assert "partial review" in notices[0]
    assert "Headers" in notices[0]


def test_word_skips_fields_deleted_hidden_and_embedded_text() -> None:
    data = _document(
        "<w:p><w:del><w:r><w:t>deleted</w:t></w:r></w:del>"
        "<w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden</w:t></w:r>"
        "<w:r><w:instrText>INCLUDETEXT https://example.invalid/</w:instrText></w:r>"
        "<w:r><w:drawing><w:p><w:r><w:t>text box</w:t></w:r></w:p></w:drawing></w:r>"
        '<w:hyperlink><w:r><w:rPr><w:vanish w:val="0"/></w:rPr>'
        "<w:t>link label</w:t></w:r></w:hyperlink></w:p>"
    )
    assert extract_office_text(data, "word.docx")[0] == "link label"


def test_word_rejects_entity_declarations() -> None:
    xml = '<!DOCTYPE doc [<!ENTITY phrase "demo">]><doc>&phrase;</doc>'
    data = _archive(**{"word/document.xml": xml.encode("utf-16")})
    with pytest.raises(UnsafeInputError, match="DTD"):
        extract_office_text(data, "report.docx")


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("sample.docx", _document("<w:p/>")),
        ("sample.docx", _document("<w:p><w:r><w:t>wrong namespace</w:t></w:r></w:p>", "other")),
        ("sample.docx", b"not a zip"),
        ("sample.xlsx", _document("<w:p/>")),
    ],
)
def test_rejects_empty_and_mismatched_files(name: str, data: bytes) -> None:
    with pytest.raises(InputError):
        extract_office_text(data, name)


def test_rejects_legacy_formats() -> None:
    with pytest.raises(UnsupportedTargetError):
        extract_office_text(b"", "report.xls")


@pytest.mark.parametrize("suffix", ["docx", "xlsx"])
def test_browser_rejects_packages_with_conflicting_office_roots(suffix: str) -> None:
    data = _archive(**{"word/document.xml": b"word", "xl/workbook.xml": b"sheet"})
    out = audit_pptx(data, f"mixed.{suffix}")
    assert out["code"] == "input_error"
    assert "second Office document root" in out["message"]


@pytest.mark.parametrize(
    "limits",
    [
        Limits(max_input_bytes=10),
        Limits(zip_max_entries=1),
        Limits(zip_max_total_bytes=10),
        Limits(xml_max_bytes=10),
        Limits(text_max_chars=5),
    ],
)
def test_respects_stricter_caller_limits(limits: Limits) -> None:
    data = _document("<w:p><w:r><w:t>營收 4,800 萬</w:t></w:r></w:p>")
    with pytest.raises(LimitExceededError):
        extract_office_text(data, "word.docx", limits=limits)


def test_measures_output_in_utf8_bytes() -> None:
    data = _document(f"<w:p><w:r><w:t>{'中' * (MB // 3 + 1)}</w:t></w:r></w:p>")
    with pytest.raises(LimitExceededError, match="text size"):
        extract_office_text(data, "long.docx")


def _workbook(*, last_cell: str = "B4") -> bytes:
    stream = BytesIO()
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "測試資料"
    sheet["A1"] = "12 of 50 participants (60%)."
    sheet["A2"] = "=SUM(2,3)"
    sheet[last_cell] = 48.0
    hidden = book.create_sheet("Hidden")
    hidden.sheet_state = "veryHidden"
    hidden["B3"] = "ignore"
    book.save(stream)
    return stream.getvalue()


def test_excel_uses_visible_sheet_and_never_evaluates_formulas() -> None:
    text, notices, locations = extract_office_text(_workbook(), "data.XLSX")
    assert text == "12 of 50 participants (60%).\n\n48"
    assert [p.label for p in locations.passages] == ["A1", "B4"]
    assert "partial review" in notices[0]
    assert "Cached formula results" in notices[0]


@pytest.mark.parametrize(
    ("name", "scope"),
    [
        ("body.docx", "DOCX extracted body text only"),
        ("cells.xlsx", "XLSX extracted cell values only"),
    ],
)
def test_native_review_scopes_the_material_and_respects_user_limits(
    name: str, scope: str, tmp_path: Path
) -> None:
    path = tmp_path / name
    data = (
        _document("<w:p><w:r><w:t>section</w:t></w:r></w:p>")
        if name.endswith(".docx")
        else _workbook()
    )
    path.write_bytes(data)
    target = route(str(path))
    engine = SocialGuruEngine()
    result = engine.analyze(target, EngineContext(workdir=tmp_path))
    assert result.title.startswith(scope)
    assert result.material is not None
    assert result.material.focus.startswith(scope)
    (doc,) = result.material.documents
    assert doc.title == scope
    assert "SUM(" not in doc.text
    assert "ignore" not in doc.text
    assert any(scope in notice for notice in result.notices)
    assert not result.review_skip_reason
    for limit in (Limits(max_input_bytes=len(data) - 1), Limits(text_max_chars=3)):
        with pytest.raises(LimitExceededError):
            engine.analyze(target, EngineContext(workdir=tmp_path, limits=limit))


def test_excel_retains_the_stored_value_even_when_it_disagrees_with_the_formula() -> None:
    with ZipFile(BytesIO(_workbook())) as source:
        parts = {name: source.read(name) for name in source.namelist()}
    sheet = "xl/worksheets/sheet1.xml"
    root = parse_xml(parts[sheet])
    value = root.find(".//{*}c[@r='A2']/{*}v")
    assert value is not None
    value.text = "37"
    parts[sheet] = etree.tostring(root)
    text, _, locations = extract_office_text(_archive(**parts), "cached.xlsx")
    assert locations.passages[1].label == "A2"
    assert locations.passages[1].text == "37"
    assert "SUM(" not in text


def test_excel_rejects_truncated_sheets() -> None:
    with pytest.raises(LimitExceededError, match="worksheet"):
        extract_office_text(_workbook(last_cell="B5001"), "data.xlsx")


def test_excel_rejects_entities_before_reading_workbook() -> None:
    data = _archive(**{"xl/workbook.xml": b"<!DOCTYPE doc><doc/>"})
    with pytest.raises(UnsafeInputError, match="DTD"):
        extract_office_text(data, "data.xlsx")


@pytest.mark.parametrize("suffix", ["docx", "xlsx"])
def test_location_labels_preserve_claim_matching_and_contradiction_detection(suffix: str) -> None:
    claims = (
        "2024 年星雲公司營收 4,800 萬。",
        "2024 年星雲公司營收 3,900 萬。",
        "12 of 50 participants (60%).",
        "3 of 10 participants (30%).",
    )
    if suffix == "docx":
        data = _document("".join(f"<w:p><w:r><w:t>{s}</w:t></w:r></w:p>" for s in claims))
    else:
        stream = BytesIO()
        book = Workbook()
        sheet = book.active
        assert sheet is not None
        sheet.title = "測試資料"
        for claim in claims:
            sheet.append([claim])
        book.save(stream)
        data = stream.getvalue()

    result = audit_pptx(data, f"example.{suffix}")
    report = AuditReport.model_validate_json(result["json"])
    findings = {f.detector: f for f in report.findings}
    conflict = findings["social.internal_contradiction"]
    fraction = findings["social.proportion"]
    assert any(conflict.id in entry.finding_ids for entry in report.inventory.entries)
    assert len(report.verifications) == 1
    checks = (conflict, fraction, report.verifications[0])
    evidence = [item for check in checks for item in check.evidence]
    original = [a for a in evidence if isinstance(a, TextSpanAnchor) and a.document == "post"]
    assert len(original) == 4
    text = "\n\n".join(claims)
    assert all(text[item.start : item.end] == item.quote for item in original)
    if suffix == "docx":
        labels = {a.document for a in evidence if isinstance(a, TextSpanAnchor)}
        assert labels == {"post", "DOCX P1", "DOCX P2", "DOCX P3", "DOCX P4"}
    else:
        cells = [a for a in evidence if isinstance(a, TableCellAnchor)]
        assert {a.cell for a in cells if a.sheet == "測試資料"} == {"A1", "A2", "A3", "A4"}
