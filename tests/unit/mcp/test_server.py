"""MCP tools through an in-process client: listing, summaries, files, progress, refusals."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from hulansiao.core.ports import FixedClock
from hulansiao.mcp.server import INSTRUCTIONS, create_server
from hulansiao.service.audit import AuditService
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.pdfs import citation_fixture_paper, image_only_pdf, pitch_deck_pdf

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
TOOLS = ["audit_target", "diff_pptx_forensics", "verify_citations", "trace_repo_claims"]
POST = "A fictional guru says one AI agent replaced forty engineers overnight."


@pytest.fixture
def server(tmp_path: Path) -> MCPServer:
    (tmp_path / "deck.pptx").write_bytes(
        build_deck(numbered(20, skip=range(16, 20)), title="Fixture bakery deck")
    )
    return create_server(AuditService(clock=FixedClock(AT)), base_dir=tmp_path)


def with_client(server: MCPServer, body: Callable[[Client], Awaitable[Any]]) -> Any:
    async def main() -> Any:
        async with Client(server) as client:
            return await body(client)

    return anyio.run(main)


def call(server: MCPServer, name: str, arguments: dict[str, Any]) -> CallToolResult:
    async def body(client: Client) -> CallToolResult:
        return await client.call_tool(name, arguments)

    result: CallToolResult = with_client(server, body)
    return result


def error_text(result: CallToolResult) -> str:
    assert result.is_error
    return " ".join(block.text for block in result.content if isinstance(block, TextContent))


def test_tools_are_listed_with_schemas_and_hints(server: MCPServer) -> None:
    async def body(client: Client) -> Any:
        return await client.list_tools()

    listed = with_client(server, body)
    tools = {tool.name: tool for tool in listed.tools}
    assert sorted(tools) == sorted(TOOLS)
    assert tools["audit_target"].input_schema["required"] == ["target"]
    assert "out_dir" in tools["audit_target"].input_schema["properties"]
    assert tools["audit_target"].input_schema["properties"]["pdf_mode"]["default"] == "auto"
    assert tools["diff_pptx_forensics"].input_schema["required"] == ["path"]
    for name in TOOLS[1:]:
        assert "pdf_mode" not in tools[name].input_schema["properties"]
        hints = tools[name].annotations
        assert hints is not None
        assert hints.read_only_hint is True
    assert tools["audit_target"].annotations is not None
    assert tools["audit_target"].annotations.read_only_hint is False
    assert "verbatim quote" in INSTRUCTIONS


def test_audit_target_returns_an_evidence_anchored_summary(server: MCPServer) -> None:
    result = call(server, "audit_target", {"target": "deck.pptx"})
    assert not result.is_error
    summary = result.structured_content
    assert summary is not None
    assert summary["score"] == 75.0
    assert summary["band"] == "HYPE"
    assert summary["band_label"] == "Hype / 過度炒作"
    assert summary["target"] == "deck.pptx"
    assert summary["omitted_findings"] == 0
    finding = summary["findings"][0]
    assert finding["detector"] == "pptx.pagination"
    assert finding["basis"] == "DETERMINISTIC"
    assert [e["quote"] for e in finding["evidence"]] == ["15", "20"]
    assert "slide" in finding["evidence"][0]["where"].lower()
    assert "files" not in summary


def test_audit_target_writes_report_files(server: MCPServer, tmp_path: Path) -> None:
    result = call(server, "audit_target", {"target": "deck.pptx", "out_dir": "out"})
    summary = result.structured_content
    assert summary is not None
    names = sorted(Path(path).name for path in summary["files"])
    assert names == ["hulan-card.png", "hulan-report.html", "hulan-report.json", "hulan-report.md"]
    assert all(Path(path).parent == tmp_path / "out" for path in summary["files"])
    assert (tmp_path / "out" / "hulan-card.png").read_bytes().startswith(b"\x89PNG")


def test_progress_notifications_count_up(server: MCPServer) -> None:
    seen: list[tuple[float, str | None]] = []

    async def progress(progress: float, total: float | None, message: str | None) -> None:
        seen.append((progress, message))

    async def body(client: Client) -> CallToolResult:
        return await client.call_tool(
            "diff_pptx_forensics", {"path": "deck.pptx"}, progress_callback=progress
        )

    result = with_client(server, body)
    assert not result.is_error
    assert seen, "no progress notifications arrived"
    values = [value for value, _ in seen]
    assert values == sorted(values)
    assert len(set(values)) == len(values)
    assert all(message for _, message in seen)


@pytest.mark.parametrize(
    ("tool", "argument", "target", "needs"),
    [
        ("diff_pptx_forensics", "path", POST, "needs a PowerPoint deck"),
        ("verify_citations", "target", "deck.pptx", "needs a paper"),
        ("trace_repo_claims", "target", "deck.pptx", "needs a code repository"),
    ],
)
def test_single_engine_tools_refuse_other_kinds(
    server: MCPServer, tool: str, argument: str, target: str, needs: str
) -> None:
    message = error_text(call(server, tool, {argument: target}))
    assert needs in message
    assert "Use audit_target" in message


def test_input_errors_come_back_as_tool_errors(server: MCPServer) -> None:
    message = error_text(call(server, "audit_target", {"target": "missing.pptx"}))
    assert "input_error: file or directory not found: missing.pptx" in message


def test_an_out_dir_that_cannot_be_written_is_a_tool_error(
    server: MCPServer, tmp_path: Path
) -> None:
    (tmp_path / "taken").write_text("a file, not a directory", encoding="utf-8")
    result = call(server, "audit_target", {"target": "deck.pptx", "out_dir": "taken"})
    message = error_text(result)
    assert f"input_error: cannot create the report directory {tmp_path / 'taken'}" in message
    assert "hint: Name a directory you can write to" in message
    assert (tmp_path / "taken").read_text(encoding="utf-8") == "a file, not a directory"


def test_pdf_tools_choose_the_right_checks_or_refuse(server: MCPServer, tmp_path: Path) -> None:
    (tmp_path / "slides.pdf").write_bytes(pitch_deck_pdf())
    (tmp_path / "article.pdf").write_bytes(citation_fixture_paper())
    for tool, arg in (("audit_target", "target"), ("diff_pptx_forensics", "path")):
        result = call(server, tool, {arg: "slides.pdf"})
        assert not result.is_error
        summary = result.structured_content
        assert summary is not None
        assert summary["engine"] == "pptx_forensics"
        assert any(f["detector"] == "pptx.pagination" for f in summary["findings"])
    result = call(server, "verify_citations", {"target": "article.pdf"})
    assert not result.is_error
    assert result.structured_content is not None
    assert result.structured_content["engine"] == "paper_forensics"
    for tool, arg, name in (
        ("verify_citations", "target", "slides.pdf"),
        ("diff_pptx_forensics", "path", "article.pdf"),
    ):
        message = error_text(call(server, tool, {arg: name}))
        assert "Use audit_target" in message


def test_pdf_mode_is_scoped_to_one_audit(server: MCPServer, tmp_path: Path) -> None:
    (tmp_path / "slides.pdf").write_bytes(pitch_deck_pdf())
    (tmp_path / "article.pdf").write_bytes(citation_fixture_paper())
    for args, engine in (
        ({"target": "slides.pdf", "pdf_mode": "paper"}, "paper_forensics"),
        ({"target": "article.pdf", "pdf_mode": "report"}, "pptx_forensics"),
        ({"target": "article.pdf"}, "paper_forensics"),
    ):
        result = call(server, "audit_target", args)
        assert result.structured_content is not None
        assert result.structured_content["engine"] == engine


def test_pdf_mode_rejects_invalid_choices(server: MCPServer) -> None:
    invalid = call(server, "audit_target", {"target": "deck.pptx", "pdf_mode": "invalid"})
    assert "pdf_mode" in error_text(invalid)
    non_pdf = call(server, "audit_target", {"target": "deck.pptx", "pdf_mode": "report"})
    assert "Choose a PDF" in error_text(non_pdf)


def test_pdf_scan_tells_the_deck_tool_to_request_ocr(server: MCPServer, tmp_path: Path) -> None:
    (tmp_path / "scan.pdf").write_bytes(image_only_pdf())
    message = error_text(call(server, "diff_pptx_forensics", {"path": "scan.pdf"}))
    assert "OCR" in message
