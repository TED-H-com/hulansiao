"""`hulansiao registry`: the bundled AI tool registry through the real CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from hulansiao.engines.social_guru.registry import load_registry
from hulansiao.engines.social_guru.registry_facts import sourced_facts
from hulansiao_testkit.server import isolated_env


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "hulansiao", "registry", *args],
        cwd=cwd,
        env=isolated_env(cwd, {"COLUMNS": "200"}),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_list_gives_every_tool_its_status_on_the_day(tmp_path: Path) -> None:
    registry = load_registry()
    result = _run("list", "--date", "2026-12-30", "--json", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["registry_as_of"] == registry.as_of.isoformat()
    assert data["count"] == len(registry.entries)
    assert [tool["id"] for tool in data["tools"]] == [entry.id for entry in registry.entries]
    jules = data["tools"][0]
    assert jules["status_text"] == (
        "read-only from 2026-11-12; next: discontinued from 2026-12-31 (announced 2026-10-29)"
    )
    assert jules["status"]["field"] == "status_timeline[2]"
    assert jules["sunset_or_readonly_date"]["date"] == "2026-11-12"
    assert jules["has_public_autonomous_api"]["support"] == "partial"


def test_the_table_marks_days_after_the_registry_date(tmp_path: Path) -> None:
    result = _run("list", "--date", "2027-01-15", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Status on 2027-01-15" in result.stdout
    assert f"{len(load_registry().entries)} tools · registry as of 2026-12-30" in result.stdout
    assert "note: the registry was last checked on 2026-12-30" in result.stdout
    bad = _run("list", "--date", "2026-13-01", cwd=tmp_path)
    assert bad.returncode == 2
    assert "--date" in bad.stderr


def test_list_defaults_to_today(tmp_path: Path) -> None:
    before = datetime.now(UTC).date().isoformat()
    result = _run("list", "--json", cwd=tmp_path)
    after = datetime.now(UTC).date().isoformat()
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["date"] in {before, after}
    assert data["audit_date"] == data["date"]


def test_show_prints_every_quoted_fact_with_its_source_and_dates(tmp_path: Path) -> None:
    facts = sourced_facts(load_registry().get("jules"))
    result = _run("show", "jules", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    for ref in facts:
        assert f"{ref.field}  {ref.summary}\n" in result.stdout
        assert f"quote: “{ref.fact.quote}”" in result.stdout
        assert f"source: {ref.fact.source_url}" in result.stdout
    assert "published 2026-10-29, quote checked 2026-12-30" in result.stdout
    assert result.stdout.endswith(f"{len(facts)} quoted facts · registry as of 2026-12-30\n")
    data = json.loads(_run("show", " JULES ", "--json", cwd=tmp_path).stdout)
    assert (data["id"], data["registry_as_of"]) == ("jules", "2026-12-30")
    assert [fact["field"] for fact in data["facts"]] == [ref.field for ref in facts]
    assert all(
        {"summary", "quote", "source_url", "published", "as_of"} <= set(f) for f in data["facts"]
    )


def test_show_names_the_closest_ids_for_an_unknown_one(tmp_path: Path) -> None:
    result = _run("show", "notebooklm", cwd=tmp_path)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "error (not_found): the AI tool registry has no entry with id notebooklm" in (
        result.stderr
    )
    assert "hint: Closest ids: gemini_notebook" in result.stderr
    assert "Traceback" not in result.stderr
