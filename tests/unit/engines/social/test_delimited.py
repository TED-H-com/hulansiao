"""Quoted exports must keep metric anchors at their original text offsets."""

import csv
from io import StringIO

import pytest

from hulansiao.browser import audit_pptx
from hulansiao.core.models import AuditReport, TextSpanAnchor


def _report(text: str, name: str) -> AuditReport:
    return AuditReport.model_validate_json(audit_pptx(text.encode("utf-16"), name)["json"])


@pytest.mark.parametrize(("name", "delimiter"), [("data.CSV", ","), ("data.tsv", "\t")])
@pytest.mark.parametrize("multiline", [True, False])
def test_csv_record_boundaries_are_not_company_names(
    name: str, delimiter: str, multiline: bool
) -> None:
    stream = StringIO(newline="")
    writer = csv.writer(stream, delimiter=delimiter, quoting=csv.QUOTE_ALL)
    writer.writerow(['備註含有 "雙引號" 與換行\r\n樣本。'])
    claims = ["本季營收為 4,800 萬元。", "本季營收為 3,900 萬元。"]
    for line in ["\r\n".join(claims)] if multiline else claims:
        writer.writerow([line])
    raw = stream.getvalue()
    report = _report(raw, name)
    (conflict,) = report.findings
    assert conflict.detector == "social.internal_contradiction"
    assert len(conflict.evidence) == 2
    for anchor, original in zip(conflict.evidence, claims, strict=True):
        assert isinstance(anchor, TextSpanAnchor)
        assert raw[anchor.start : anchor.end] == anchor.quote == original


@pytest.mark.parametrize(
    "other",
    [
        "乙公司本季營收為 3,900 萬元。",
        "更正甲公司本季營收為 3,900 萬元。",
        "甲公司本季營收為 4,800 萬元。",
    ],
)
def test_csv_keeps_subjects_and_corrections(other: str) -> None:
    text = f'"甲公司本季營收為 4,800 萬元。"\r\n"{other}"\r\n'
    assert not _report(text, "report.csv").findings


def test_malformed_csv_stops_comparing_at_the_damaged_record() -> None:
    report = _report('"本季營收為 4,800 萬元。"\n"本季營收為 3,900 萬元。', "report.csv")
    assert not report.findings
    assert any("malformed or oversized delimited record" in line for line in report.notices)
