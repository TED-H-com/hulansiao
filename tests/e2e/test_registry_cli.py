"""`hulansiao registry`: the bundled AI tool registry through the real CLI.

`list` and `show` run as subprocesses. `verify` runs in-process (typer's CliRunner) so that the
fetcher open_runtime builds can be pointed at stand-ins for the vendor pages.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from rich.console import Console
from typer.testing import CliRunner, Result

from hulansiao.cli import app as cli
from hulansiao.core.limits import DEFAULT_LIMITS
from hulansiao.engines.social_guru.registry import load_registry
from hulansiao.engines.social_guru.registry_facts import sourced_facts
from hulansiao_testkit.server import isolated_env
from hulansiao_testkit.vendor_site import VendorSite, facts_of


def _run(*args: str, cwd: Path, timeout_s: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "hulansiao", "registry", *args],
        cwd=cwd,
        env=isolated_env(cwd, {"COLUMNS": "200"}),
        capture_output=True,
        text=True,
        timeout=timeout_s,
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


# ------------------------------------------------------------------------------- verify


@pytest.fixture
def cli_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No settings from the developer's environment, and a wide table."""
    for name in list(os.environ):
        if name.startswith("HULANSIAO_") or name.endswith("_API_KEY"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".xdg-data"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "out_console", Console(width=200, highlight=False, soft_wrap=True))
    return tmp_path


def verify(*args: str, env: dict[str, str] | None = None) -> Result:
    return CliRunner().invoke(cli.app, ["registry", "verify", *args], env=env)


@pytest.mark.usefixtures("cli_home")
def test_verify_prints_every_fact_and_exits_1_when_a_page_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    facts = facts_of("jules")
    gone = facts[-1].fact.source_url
    site = VendorSite.of("jules")
    del site.pages[gone]
    site.serve(monkeypatch)
    result = verify("jules")
    assert result.exit_code == 1, result.output
    urls = list(dict.fromkeys(ref.fact.source_url for ref in facts))
    lost = [ref for ref in facts if ref.fact.source_url == gone]
    for ref in facts:
        outcome = "unreachable" if ref in lost else "confirmed"
        assert any(
            line.startswith(f"│ jules │ {ref.field} ") and f"│ {outcome} " in line
            for line in result.stdout.splitlines()
        ), ref.field
    assert "HTTP 404 Not Found" in result.stdout
    paths = ", ".join(f"jules.{ref.field}" for ref in lost)
    assert f"Source pages to compare by hand:\n  {gone}  ({paths})\n" in result.stdout
    assert result.stdout.endswith(
        f"\n{len(facts)} facts on {len(urls)} pages: {len(facts) - len(lost)} confirmed, "
        f"0 quote_not_found, {len(lost)} unreachable · registry as of 2026-12-30\n"
    )
    assert f"· page 1 of {len(urls)}: {urls[0]}" in result.stderr
    assert site.requested == urls


@dataclass
class LabelledSite(VendorSite):
    """The vendor pages, some of them served under a Content-Type of their own."""

    content_types: dict[str, str] = field(default_factory=dict)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        response = super().__call__(request)
        label = self.content_types.get(self.requested[-1])
        if label is None:
            return response
        return httpx.Response(
            response.status_code, headers={"content-type": label}, content=response.content
        )


@pytest.mark.usefixtures("cli_home")
@pytest.mark.parametrize(
    ("content_type", "inserted"),
    [
        ("text/html; charset=base64", ""),
        ("text/html", '<meta charset="hex">'),
        ("text/html; charset=idna", ""),
        ("text/html; charset=utf-8", "<p>Fictional banner \uffff</p>"),
        ("text/html; charset=utf-8", "<p>Fictional banner &#x1B;</p>"),
    ],
    ids=["charset-base64", "meta-charset-hex", "charset-idna", "U+FFFF", "reference-to-ESC"],
)
def test_verify_leaves_a_page_it_cannot_read_to_a_reader_and_checks_every_other(
    monkeypatch: pytest.MonkeyPatch, content_type: str, inserted: str
) -> None:
    """One odd or hostile page leaves its quotes to a reader with a plain reason; the table
    and the JSON still list every fact, and every other page is still checked."""
    facts = facts_of("jules")
    hostile = facts[-1].fact.source_url
    site = LabelledSite(VendorSite.of("jules").pages)
    site.pages[hostile] = site.pages[hostile].replace("<main>", f"<main>{inserted}")
    site.content_types[hostile] = content_type
    site.serve(monkeypatch)
    table, as_json = verify("jules", "-q"), verify("jules", "-q", "--json")
    for result in (table, as_json):
        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit), repr(result.exception)
    unread = [ref for ref in facts if ref.fact.source_url == hostile]
    unreadable = "the page could not be read as text; compare it by hand"
    for ref in facts:
        outcome, detail = (
            ("quote_not_found", unreadable)
            if ref in unread
            else ("confirmed", "quote found in the page text")
        )
        assert any(
            line.startswith(f"│ jules │ {ref.field} ")
            and f"│ {outcome} " in line
            and f"│ {detail} " in line
            for line in table.stdout.splitlines()
        ), ref.field
    paths = ", ".join(f"jules.{ref.field}" for ref in unread)
    assert f"Source pages to compare by hand:\n  {hostile}  ({paths})\n" in table.stdout
    data = json.loads(as_json.stdout)
    assert data["totals"] == {
        "confirmed": len(facts) - len(unread),
        "quote_not_found": len(unread),
        "unreachable": 0,
    }
    assert [(check["field"], check["outcome"], check["detail"]) for check in data["checks"]] == [
        (ref.field, "quote_not_found", unreadable)
        if ref in unread
        else (ref.field, "confirmed", "quote found in the page text")
        for ref in facts
    ]


@pytest.mark.usefixtures("cli_home")
def test_verify_checks_every_tool_by_default_and_exits_0_when_all_quotes_are_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = [entry.id for entry in load_registry().entries]
    site = VendorSite.of(*ids)
    site.serve(monkeypatch)
    result = verify("--json", "-q")
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    data = json.loads(result.stdout)
    facts = facts_of(*ids)
    assert (data["ok"], data["facts"], data["pages"]) == (True, len(facts), len(site.pages))
    assert data["totals"] == {"confirmed": len(facts), "quote_not_found": 0, "unreachable": 0}
    assert [(check["id"], check["field"]) for check in data["checks"]] == [
        (ref.entry.id, ref.field) for ref in facts
    ]
    assert sorted(site.requested) == sorted(site.pages)


@pytest.mark.usefixtures("cli_home")
def test_verify_needs_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    site = VendorSite.of("jules")
    site.serve(monkeypatch)
    for result in (verify("--offline"), verify("jules", env={"HULANSIAO_OFFLINE": "1"})):
        assert result.exit_code == 3, result.output
        assert result.stdout == ""
        assert (
            "error (config_error): registry verify fetches the vendors' pages, but offline mode "
            "makes no network lookups" in result.stderr
        )
        assert "`hulansiao registry show ID` prints the quotes" in result.stderr
    assert site.requested == []


@pytest.mark.usefixtures("cli_home")
def test_verify_names_the_closest_ids_for_an_unknown_one(monkeypatch: pytest.MonkeyPatch) -> None:
    site = VendorSite.of("jules")
    site.serve(monkeypatch)
    result = verify("jules", "notebooklm")
    assert result.exit_code == 2, result.output
    assert "no entry with id notebooklm" in result.stderr
    assert "hint: Closest ids: gemini_notebook" in result.stderr
    assert site.requested == []


@pytest.mark.usefixtures("cli_home")
def test_verify_takes_its_time_limit_from_the_option_or_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built = VendorSite.of("jules").serve(monkeypatch)
    assert verify("jules", "-q", "--timeout", "7").exit_code == 0
    assert verify("jules", "-q", "--timeout", "0").exit_code == 0
    assert verify("jules", "-q", env={"HULANSIAO_AUDIT_TIMEOUT": "12"}).exit_code == 0
    limits = [options["limits"] for options in built]
    assert [(item.http_timeout_s, item.http_connect_timeout_s) for item in limits] == [
        (7.0, 7.0),
        (DEFAULT_LIMITS.http_timeout_s, DEFAULT_LIMITS.http_connect_timeout_s),
        (12.0, 10.0),
    ]
    assert verify("jules", "--timeout", "-1").exit_code == 2


@pytest.mark.live
@pytest.mark.slow
@pytest.mark.timeout(900)
def test_the_bundled_registry_still_quotes_its_live_sources(tmp_path: Path) -> None:
    """The vendors' pages as they are today (`pytest -m live`); a failure names each fact to
    compare by hand with its source page."""
    result = _run("verify", "--json", "-q", "--timeout", "600", cwd=tmp_path, timeout_s=700)
    data = json.loads(result.stdout)
    unconfirmed = [
        f"{check['id']}.{check['field']} ({check['source_url']}): {check['detail']}"
        for check in data["checks"]
        if check["outcome"] != "confirmed"
    ]
    assert unconfirmed == []
    ids = [entry.id for entry in load_registry().entries]
    assert (result.returncode, data["facts"]) == (0, len(facts_of(*ids)))
