"""`python -m hulansiao check` on the committed pitch-deck fixture, as a real subprocess."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from hulansiao.core.models import AuditReport, ReportLabel, VetoFloorRule
from hulansiao_testkit.pitch_deck import FIXTURE

PLANTED = {
    "pptx.pagination",
    "pptx.slide_notes",
    "pptx.windows",
    "pptx.same_store",
    "pptx.benchmark",
    "pptx.status",
    "pptx.embedded_workbook",
}


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "NO_COLOR": "1",
        "COLUMNS": "120",
        # No per-user .env, no audit history, no LLM and no network: the deterministic
        # detectors alone must carry the verdict.
        "XDG_CONFIG_HOME": str(cwd / ".xdg-config"),
        "XDG_DATA_HOME": str(cwd / ".xdg-data"),
        "HULANSIAO_LLM": "none",
        "HULANSIAO_OFFLINE": "1",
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


def test_check_finds_every_planted_pattern(tmp_path: Path) -> None:
    deck = tmp_path / FIXTURE.name
    shutil.copyfile(FIXTURE, deck)
    result = _run("check", deck.name, "-f", "json,md,html", "-o", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    out = tmp_path / "out"
    report = AuditReport.model_validate_json((out / "hulan-report.json").read_text())
    detectors = Counter(f.detector for f in report.findings)
    assert set(detectors) == PLANTED
    assert detectors["pptx.slide_notes"] == 2
    assert ReportLabel.FINANCIAL_DECK in report.labels
    assert VetoFloorRule.FINANCIAL_OMISSION_FLOOR in {f.rule for f in report.score.floors}
    assert report.score.value >= 65
    assert report.target.display_name == FIXTURE.name

    titles = {f.title for f in report.findings}
    assert "Printed page numbers jump 15 → 20: pages 16–19 missing" in titles
    assert "Slide 5 and its notes disagree on revenue: 3,800萬 vs 2,950萬" in titles

    markdown = (out / "hulan-report.md").read_text()
    assert markdown.startswith("# hulansiao report")
    assert "3.2x the cited benchmark" in markdown
    html = (out / "hulan-report.html").read_text()
    assert "<!doctype html>" in html
    assert "河灣店" in html
    # The summary table wraps long titles, so look for the start of one.
    assert "Printed page numbers jump 15 → 20" in result.stdout


@pytest.mark.skipif(sys.platform != "linux", reason="needs a file system that takes any name bytes")
def test_check_a_deck_whose_file_name_is_not_utf8(tmp_path: Path) -> None:
    name = os.fsdecode(b"deck\x9b.pptx")
    shutil.copyfile(FIXTURE, tmp_path / name)
    result = _run("check", name, "-f", "json", "-o", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = AuditReport.model_validate_json(
        (tmp_path / "out" / "hulan-report.json").read_text(encoding="utf-8")
    )
    assert report.target.display_name == "deck\ufffd.pptx"
    assert {f.detector for f in report.findings} == PLANTED
