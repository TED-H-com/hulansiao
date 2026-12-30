"""Real CLI subprocess runs on a repository directory: fixture 3 through `python -m hulansiao`."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hulansiao.core.models import AuditReport, ReportLabel, Verdict
from hulansiao_testkit.repos import git_available, ozzlewick_repo

pytestmark = pytest.mark.skipif(not git_available(), reason="git is not installed")

TITLE = "Ozzlewick: Enterprise Multi-Agent Engine"


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "NO_COLOR": "1",
        "COLUMNS": "120",
        # Never pick up the developer's own ~/.config/hulansiao/.env or audit history.
        "XDG_CONFIG_HOME": str(cwd / ".xdg-config"),
        "XDG_DATA_HOME": str(cwd / ".xdg-data"),
    }
    return subprocess.run(
        [sys.executable, "-m", "hulansiao", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _report(out: Path) -> AuditReport:
    return AuditReport.model_validate_json((out / "hulan-report.json").read_text(encoding="utf-8"))


def test_check_labels_a_vaporware_repository(tmp_path: Path) -> None:
    ozzlewick_repo(tmp_path / "ozzlewick")
    result = _run("check", "ozzlewick", "--format", "json,md", "--out", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = _report(tmp_path / "out")
    assert report.title == TITLE
    assert report.target.display_name == "ozzlewick"
    assert report.labels == (ReportLabel.VAPORWARE,)
    fabricated = [f for f in report.findings if f.verdict is Verdict.FABRICATED_OR_ANACHRONISM]
    assert [f.title for f in fabricated] == [
        "README credits Orchestrator.dispatch(), which is not implemented"
    ]
    assert report.score.value == 70.0
    markdown = (tmp_path / "out" / "hulan-report.md").read_text(encoding="utf-8")
    assert "| Labels | VAPORWARE |" in markdown
    assert "README credits Orchestrator.dispatch(), which is not implemented" in markdown
    assert "Hulan Score" in result.stdout
    assert TITLE in result.stdout


def test_check_finds_nothing_unbacked_in_the_honest_twin(tmp_path: Path) -> None:
    ozzlewick_repo(tmp_path / "ozzlewick", honest=True)
    result = _run("check", "./ozzlewick", "-q", "-f", "json,md", "-o", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    report = _report(tmp_path / "out")
    assert report.labels == ()
    assert {f.verdict for f in report.findings} == {Verdict.VERIFIED}
    assert report.score.value == 0.0
    assert "| Labels |" not in (tmp_path / "out" / "hulan-report.md").read_text(encoding="utf-8")
