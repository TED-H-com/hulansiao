"""skills/hulansiao/SKILL.md stays valid and matches the real CLI flags and MCP tools."""

from __future__ import annotations

import re
from pathlib import Path

import anyio
import typer
from mcp import Client
from typer.core import TyperGroup

from hulansiao.cli.app import app
from hulansiao.mcp.server import create_server
from hulansiao.service.audit import AuditService

SKILL = Path(__file__).resolve().parents[2] / "skills" / "hulansiao" / "SKILL.md"
UVX_FLAGS = {"--from"}


def frontmatter(text: str) -> dict[str, str]:
    match = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter"
    fields = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields


def test_frontmatter_follows_the_agent_skills_format() -> None:
    fields = frontmatter(SKILL.read_text("utf-8"))
    assert set(fields) == {"name", "description"}
    assert re.fullmatch(r"[a-z0-9-]{1,64}", fields["name"])
    assert fields["name"] == SKILL.parent.name
    assert 0 < len(fields["description"]) <= 1024


def options_of(command: object) -> set[str]:
    """Every option string of a command and, for a group, of all its subcommands."""
    known = {opt for param in getattr(command, "params", []) for opt in getattr(param, "opts", [])}
    for sub in getattr(command, "commands", {}).values():
        known |= options_of(sub)
    return known


def test_every_flag_in_the_skill_exists_on_the_cli() -> None:
    group = typer.main.get_command(app)
    assert isinstance(group, TyperGroup)
    known = options_of(group)
    assert {"--query", "--offline", "--no-history"} <= known
    mentioned = set(re.findall(r"(?<![\w-])(--?[a-z][a-z-]*)\b", SKILL.read_text("utf-8")))
    flags = {flag for flag in mentioned if flag.startswith("-")} - UVX_FLAGS
    assert flags, "expected the skill to document CLI flags"
    assert flags <= known, f"undocumented or removed flags: {sorted(flags - known)}"


def test_every_command_in_the_skill_exists() -> None:
    group = typer.main.get_command(app)
    assert isinstance(group, TyperGroup)
    text = SKILL.read_text("utf-8")
    named = re.findall(r"`hulansiao ((?:[a-z][a-z-]* ?)+)", text)
    assert "mock-upstream" in named, "expected hyphenated command names to be checked"
    for words in named:
        command: object = group
        for word in words.split():
            commands = getattr(command, "commands", None)
            if commands is None:
                break  # an argument or flag of a leaf command
            assert word in commands, f"SKILL.md names an unknown command: hulansiao {words}"
            command = commands[word]


def test_the_skill_names_every_mcp_tool() -> None:
    async def tool_names() -> list[str]:
        async with Client(create_server(AuditService())) as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    text = SKILL.read_text("utf-8")
    for name in anyio.run(tool_names):
        assert f"`{name}`" in text
