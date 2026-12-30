"""Real CLI subprocess runs: the audit history and response cache commands, and check flags."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hulansiao.cli import app as cli
from hulansiao.core.models import AuditReport
from hulansiao.service.compose import Runtime, open_runtime
from hulansiao.service.config import Settings
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.server import isolated_env

JUNK = b"fictional bytes that are not an SQLite database " * 8


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "hulansiao", *args],
        cwd=cwd,
        env=isolated_env(cwd, {"COLUMNS": "160"}),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    return tmp_path


def store_of(workdir: Path) -> Path:
    return workdir / ".xdg-data" / "hulansiao" / "hulansiao.sqlite3"


def test_saved_reports_can_be_listed_shown_and_deleted(workdir: Path) -> None:
    assert _run("check", "deck.pptx", "-q", "-f", "json", "-o", "a", cwd=workdir).returncode == 0
    unsaved = _run("check", "deck.pptx", "-q", "-f", "json", "-o", "b", "--no-history", cwd=workdir)
    assert unsaved.returncode == 0, unsaved.stderr
    assert store_of(workdir).is_file()

    listed = json.loads(_run("history", "list", "--json", cwd=workdir).stdout)
    saved = AuditReport.model_validate_json(
        (workdir / "a" / "hulan-report.json").read_text("utf-8")
    )
    assert [entry["id"] for entry in listed] == [saved.id]
    assert listed[0]["display_name"] == "deck.pptx"
    assert listed[0]["band"] == "HYPE"
    table = _run("history", "list", cwd=workdir).stdout
    assert saved.id in table
    assert "deck.pptx" in table
    assert "Hype" in table

    shown = _run("history", "show", saved.id.lower(), "-f", "md,json", "-o", "again", cwd=workdir)
    assert shown.returncode == 0, shown.stderr
    assert "Hulan Score 75/100" in shown.stdout
    again = AuditReport.model_validate_json((workdir / "again" / "hulan-report.json").read_text())
    assert again == saved
    assert (workdir / "again" / "hulan-report.md").read_text("utf-8").startswith("# hulansiao")

    nothing = _run("history", "list", "--query", "no such target", cwd=workdir)
    assert nothing.stdout.strip() == "no saved reports match"
    assert saved.target.sha256 is not None
    prefix = saved.target.sha256[:12]
    by_hash = json.loads(_run("history", "list", "--json", "--query", prefix, cwd=workdir).stdout)
    assert [entry["id"] for entry in by_hash] == [saved.id]

    deleted = _run("history", "delete", saved.id, "01NOSUCHREPORT", cwd=workdir)
    assert deleted.returncode == 2
    assert f"deleted {saved.id}" in deleted.stdout
    assert "no saved report with id 01NOSUCHREPORT" in deleted.stderr
    assert _run("history", "list", cwd=workdir).stdout.strip() == "no saved reports yet"
    assert _run("cache", "purge", cwd=workdir).stdout.strip() == "removed 0 cached responses"


def test_report_files_that_cannot_be_written_point_at_the_saved_report(workdir: Path) -> None:
    taken = workdir / "report.json"
    taken.write_text("fictional notes\n", encoding="utf-8")
    result = _run("check", "deck.pptx", "-q", "-f", "json", "-o", "report.json", cwd=workdir)
    assert result.returncode == 2, result.stderr
    (saved,) = json.loads(_run("history", "list", "--json", cwd=workdir).stdout)
    assert result.stderr == (
        "error (input_error): cannot create the report directory report.json: file exists; "
        f"report {saved['id']} is saved in the history\n"
        "hint: -o/--out names a directory you can write to; it is created when it does not "
        f"exist. Write its files with `hulansiao history show {saved['id']} -o DIR`.\n"
    )

    shown = _run("history", "show", saved["id"], "-q", "-o", "report.json", cwd=workdir)
    assert shown.returncode == 2, shown.stderr
    assert shown.stderr.startswith(
        "error (input_error): cannot create the report directory report.json: file exists; "
    )
    assert "Traceback" not in shown.stderr
    again = _run("history", "show", saved["id"], "-q", "-f", "json", "-o", "again", cwd=workdir)
    assert again.returncode == 0, again.stderr
    assert (workdir / "again" / "hulan-report.json").is_file()
    assert taken.read_text(encoding="utf-8") == "fictional notes\n"


def test_reading_commands_create_no_store(workdir: Path) -> None:
    assert _run("history", "list", "--json", cwd=workdir).stdout.strip() == "[]"
    missing = _run("history", "show", "01ABC", cwd=workdir)
    assert missing.returncode == 2
    assert "no saved report with id 01ABC" in missing.stderr
    assert "hulansiao history list" in missing.stderr
    assert _run("cache", "purge", cwd=workdir).stdout.strip() == "removed 0 cached responses"
    assert not (workdir / ".xdg-data").exists()


def test_a_damaged_store_does_not_stop_an_audit(workdir: Path) -> None:
    store_of(workdir).parent.mkdir(parents=True)
    store_of(workdir).write_bytes(JUNK)
    result = _run("check", "deck.pptx", "-f", "json", "-o", "r", cwd=workdir)
    assert result.returncode == 0, result.stderr
    assert "note: the audit store is unavailable" in result.stderr
    assert "hint: Move hulansiao.sqlite3 out of the hulansiao data directory" in result.stderr
    assert (workdir / "r" / "hulan-report.json").is_file()
    listed = _run("history", "list", cwd=workdir)
    assert listed.returncode == 3
    assert "error (store_error): hulansiao.sqlite3 is damaged" in listed.stderr
    assert store_of(workdir).read_bytes() == JUNK


def test_check_flags_reach_the_runtime(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Settings, bool]] = []

    def spy(settings: Settings, *, history: bool = True) -> Runtime:
        seen.append((settings, history))
        return open_runtime(settings, history=history, cache=False)

    monkeypatch.setattr(cli, "open_runtime", spy)
    for name in list(os.environ):
        if name.startswith("HULANSIAO_") or name.endswith("_API_KEY"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(workdir / ".xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(workdir / ".xdg-data"))
    monkeypatch.chdir(workdir)
    runner = CliRunner()
    plain = runner.invoke(cli.app, ["check", "deck.pptx", "-q", "-f", "json", "-o", "x"])
    assert plain.exit_code == 0, plain.output
    flagged = runner.invoke(
        cli.app, ["check", "deck.pptx", "-q", "-f", "json", "-o", "y", "--offline", "--no-history"]
    )
    assert flagged.exit_code == 0, flagged.output
    assert [(settings.offline, history) for settings, history in seen] == [
        (False, True),
        (True, False),
    ]


def test_parallel_checks_share_one_new_store(workdir: Path) -> None:
    """Six processes create, migrate and write the same brand-new store at once."""
    env = isolated_env(workdir, {"COLUMNS": "160"})
    command = [sys.executable, "-m", "hulansiao", "check", "deck.pptx", "-q", "-f", "json"]
    processes = [
        subprocess.Popen(
            [*command, "-o", f"out-{n}"],
            cwd=workdir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for n in range(6)
    ]
    for process in processes:
        _, stderr = process.communicate(timeout=120)
        assert process.returncode == 0, stderr
        assert stderr == ""
    listed = json.loads(_run("history", "list", "--json", cwd=workdir).stdout)
    written = {
        AuditReport.model_validate_json((workdir / f"out-{n}" / "hulan-report.json").read_text()).id
        for n in range(6)
    }
    assert {entry["id"] for entry in listed} == written
    assert len(written) == 6
