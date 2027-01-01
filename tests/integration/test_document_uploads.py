"""Uploaded and local Office/delimited documents through the real service and AI adapters."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference

from hulansiao.core.errors import LLMError
from hulansiao.core.ids import sha256_hex
from hulansiao.core.models import (
    AuditReport,
    EngineId,
    ReviewStatus,
    StageStatus,
    TableCellAnchor,
    TextSpanAnchor,
)
from hulansiao.engines.adversarial import CHALLENGE_STAGE, STAGE
from hulansiao.mock_upstream.server import create_app as mock_upstream
from hulansiao.net.http import HttpFetcher
from hulansiao.service.compose import open_runtime
from hulansiao.service.config import Settings, load_settings
from hulansiao.web.app import WebConfig, create_app
from hulansiao_testkit.upstream import asgi_handler

_CLAIMS = (
    "2024 年星雲公司營收 4800 萬。",
    "2024 年星雲公司營收 3900 萬。",
    "12 of 50 participants (60%).",
)
_URL = "https://source.example.invalid/never-fetch"
_SECRET = "fictional-office-adapter-test"
_WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_SCOPE = {"docx": "DOCX extracted body text only", "xlsx": "XLSX extracted cell values only"}


def _docx(*, active: bool, visual: bool) -> bytes:
    stream = BytesIO()
    body = "".join(f"<w:p><w:r><w:t>{claim}</w:t></w:r></w:p>" for claim in _CLAIMS)
    if visual:
        body += "<w:p><w:r><w:drawing/></w:r></w:p>"
    with ZipFile(stream, "w") as package:
        if active:
            body += (
                f'<w:p><w:r><w:instrText>INCLUDETEXT "{_URL}"</w:instrText></w:r>'
                "<w:del><w:r><w:t>omitted-sentinel</w:t></w:r></w:del></w:p>"
            )
            package.writestr(
                "word/_rels/document.xml.rels",
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" TargetMode="External" Target="{_URL}"/>'
                "</Relationships>",
            )
        package.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{_WORD}"><w:body>{body}</w:body></w:document>',
        )
    return stream.getvalue()


def _xlsx(*, active: bool, visual: bool) -> bytes:
    book = Workbook()
    sheet = book.worksheets[0]
    sheet.title = "營運統計"
    for statement in _CLAIMS:
        sheet.append([statement])
    if visual:
        sheet["B1"] = 4800
        sheet["B2"] = 3900
        chart = BarChart()
        chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=2))
        sheet.add_chart(chart, "C4")
    if active:
        sheet["A4"] = f'=WEBSERVICE("{_URL}")'
        sheet["A5"] = "Reference"
        sheet["A5"].hyperlink = _URL
        hidden = book.create_sheet("Archived")
        hidden.sheet_state = "hidden"
        hidden["C1"] = "omitted-sentinel"
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def _sample(suffix: str, *, active: bool = False, visual: bool = False) -> bytes:
    if suffix == "docx":
        return _docx(active=active, visual=visual)
    if suffix == "xlsx":
        return _xlsx(active=active, visual=visual)
    delimiter = "," if suffix == "csv" else "\t"
    return "\r\n".join(f"資料{delimiter}{claim}" for claim in _CLAIMS).encode("utf-8-sig")


def _client(settings: Settings) -> TestClient:
    return TestClient(create_app(WebConfig(settings=settings)), base_url="http://127.0.0.1:8790")


def _submit(web: TestClient, filename: str, data: bytes) -> dict[str, str]:
    response = web.post(
        "/api/audits",
        files={"file": (filename, data, "application/octet-stream")},
        headers={"X-Hulansiao": "1"},
    )
    assert response.status_code == 202, response.text
    links: dict[str, str] = response.json()["links"]
    return links


def _upload(settings: Settings, filename: str, data: bytes) -> AuditReport:
    with _client(settings) as web:
        links = _submit(web, filename, data)
        events = web.get(links["events"])
        assert "event: done" in events.text, events.text
        report = AuditReport.model_validate_json(web.get(links["json"]).content)
        stored = web.get(f"/api/history/{report.id}/report.json")
        assert AuditReport.model_validate_json(stored.content) == report
        return report


def _local(settings: Settings, filename: str, data: bytes) -> AuditReport:
    path = settings.home / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    with open_runtime(settings) as runtime:
        report = runtime.service.audit(str(path))
        assert runtime.store is not None
        assert runtime.store.get_report(report.id) == report
        return report


def _check_findings(report: AuditReport, suffix: str) -> None:
    assert report.engine is EngineId.SOCIAL
    findings = {finding.detector: finding for finding in report.findings}
    conflict = findings["social.internal_contradiction"]
    assert "social.proportion" in findings
    assert any(conflict.id in item.finding_ids for item in report.inventory.entries)
    quotes = [
        a.quote for a in conflict.evidence if isinstance(a, TextSpanAnchor) and a.document == "post"
    ]
    assert all(any(claim in quote for quote in quotes) for claim in _CLAIMS[:2])
    if suffix == "docx":
        labels = {a.document for a in conflict.evidence if isinstance(a, TextSpanAnchor)}
        assert {"DOCX P1", "DOCX P2"} <= labels
    if suffix == "xlsx":
        cells = {(a.sheet, a.cell) for a in conflict.evidence if isinstance(a, TableCellAnchor)}
        assert cells == {("營運統計", "A1"), ("營運統計", "A2")}
    if suffix in _SCOPE:
        assert _SCOPE[suffix] in report.title
        assert any(suffix.upper() in note and "partial" in note for note in report.notices)


@pytest.fixture
def keyed(tmp_path: Path) -> Settings:
    # Exercise the strict keyed policy using a simulated HTTP provider. There is no live key.
    return load_settings(
        env={
            "HULANSIAO_HOME": str(tmp_path),
            "HULANSIAO_LLM": "openai",
            "HULANSIAO_OPENAI_BASE_URL": "https://llm.example.org",
            "OPENAI_API_KEY": _SECRET,
            "HULANSIAO_REQUIRE_REVIEW": "1",
        }
    )


@pytest.mark.parametrize("suffix", ["docx", "xlsx", "csv", "tsv"])
@pytest.mark.parametrize("entrypoint", ["service", "web"])
def test_document_text_reaches_both_keyed_passes(
    keyed: Settings, suffix: str, entrypoint: str
) -> None:
    data = _sample(suffix)
    answer = {"message": {"content": '{"issues":[]}'}, "finish_reason": "stop"}
    with respx.mock() as router, patch.object(HttpFetcher, "_fetch") as fetch:
        llm = router.route(host="llm.example.org").mock(
            return_value=httpx.Response(200, json={"choices": [answer]})
        )
        audit = _local if entrypoint == "service" else _upload
        report = audit(keyed, f"report.{suffix}", data)
        fetch.assert_not_called()
        assert len(router.calls) == len(llm.calls) == 2
        for call in llm.calls:
            assert call.request.headers["authorization"] == f"Bearer {_SECRET}"
            prompt = json.dumps(json.loads(call.request.content), ensure_ascii=False)
            assert all(claim in prompt for claim in _CLAIMS)
            if suffix in _SCOPE:
                assert _SCOPE[suffix] in prompt
        assert b"Independently challenge" not in llm.calls[0].request.content
        assert b"Independently challenge" in llm.calls[1].request.content
    assert report.review_status is ReviewStatus.DOUBLE_REVIEWED
    assert report.target.sha256 == sha256_hex(data)
    assert report.target.size_bytes == len(data)
    assert _SECRET not in report.model_dump_json()
    _check_findings(report, suffix)


def _mock_upload(tmp_path: Path, filename: str, data: bytes) -> tuple[AuditReport, list[str]]:
    settings = load_settings(
        env={
            "HULANSIAO_HOME": str(tmp_path),
            "HULANSIAO_LLM": "openai",
            "HULANSIAO_MOCK_UPSTREAM": "http://mock.test",
        }
    )
    with respx.mock() as router, patch.object(HttpFetcher, "_fetch") as fetch:
        llm = router.post("http://mock.test/openai/v1/chat/completions").mock(
            side_effect=asgi_handler(mock_upstream())
        )
        report = _upload(settings, filename, data)
        fetch.assert_not_called()
        assert len(router.calls) == len(llm.calls) == 2
        prompts = [
            "\n".join(item["content"] for item in json.loads(call.request.content)["messages"])
            for call in llm.calls
        ]
    assert report.review_status is ReviewStatus.PRELIMINARY
    passes = [r for r in report.stages if r.name in (STAGE, CHALLENGE_STAGE)]
    assert len(passes) == 2
    assert all(r.status is StageStatus.RAN and not r.keyed_review for r in passes)
    return report, prompts


@pytest.mark.parametrize("suffix", ["docx", "xlsx"])
def test_external_office_parts_never_become_prompts_or_requests(
    tmp_path: Path, suffix: str
) -> None:
    report, prompts = _mock_upload(tmp_path, f"source.{suffix}", _sample(suffix, active=True))
    assert all(_SCOPE[suffix] in prompt for prompt in prompts)
    for omitted in (_URL, "omitted-sentinel", "WEBSERVICE", "INCLUDETEXT"):
        assert omitted not in report.model_dump_json()
        assert all(omitted not in prompt for prompt in prompts)
    _check_findings(report, suffix)


@pytest.mark.parametrize(
    ("filename", "value"),
    [("source.csv", _URL), ("source.tsv", f'=HYPERLINK("{_URL}","Reference")')],
)
def test_single_cell_upload_remains_literal_text(tmp_path: Path, filename: str, value: str) -> None:
    report, prompts = _mock_upload(tmp_path, filename, value.encode())
    assert report.engine is EngineId.SOCIAL
    assert all(value in prompt for prompt in prompts)


@pytest.mark.parametrize("suffix", ["docx", "xlsx"])
@pytest.mark.parametrize("entrypoint", ["service", "web"])
def test_unreviewed_visuals_block_strict_review_and_history(
    keyed: Settings, suffix: str, entrypoint: str
) -> None:
    data = _sample(suffix, visual=True)
    filename = f"visual.{suffix}"
    with respx.mock() as router:
        if entrypoint == "service":
            path = keyed.home / filename
            path.write_bytes(data)
            with open_runtime(keyed) as runtime:
                with pytest.raises(LLMError, match="Double review incomplete"):
                    runtime.service.audit(str(path))
                assert runtime.store is not None
                assert not runtime.store.list_reports()
        else:
            with _client(keyed) as web:
                links = _submit(web, filename, data)
                events = web.get(links["events"])
                assert "event: error" in events.text
                assert "Double review incomplete" in events.text
                assert not web.get("/api/history").json()["reports"]
        assert not router.calls
