"""`hulansiao mcp` as a real stdio subprocess driven by the MCP client library."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import anyio
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.server import isolated_env


def test_stdio_server_lists_tools_and_audits_a_deck(tmp_path: Path) -> None:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "hulansiao", "mcp"],
        cwd=tmp_path,
        env=isolated_env(tmp_path),
    )

    async def main() -> tuple[list[str], Any]:
        async with Client(params, read_timeout_seconds=120) as client:
            listed = await client.list_tools()
            result = await client.call_tool("audit_target", {"target": "deck.pptx"})
            return [tool.name for tool in listed.tools], result

    names, result = anyio.run(main)
    assert sorted(names) == [
        "audit_target",
        "diff_pptx_forensics",
        "trace_repo_claims",
        "verify_citations",
    ]
    assert not result.is_error
    assert result.structured_content["score"] == 75.0
    assert result.structured_content["findings"][0]["detector"] == "pptx.pagination"
