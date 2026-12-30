"""Real CLI subprocess runs on social posts: the guru fixture bundle and pasted text.

Neither run needs the optional OCR extra: the bundle carries OCR sidecars.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hulansiao.core.models import AuditReport, EngineId

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "guru_25d_office"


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


def _report(directory: Path) -> AuditReport:
    return AuditReport.model_validate_json(
        (directory / "hulan-report.json").read_text(encoding="utf-8")
    )


def test_check_guru_bundle(tmp_path: Path) -> None:
    result = _run("check", str(FIXTURE), "--out", "out", "--format", "json,md,html", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = _report(tmp_path / "out")
    assert report.engine is EngineId.SOCIAL
    detectors = {finding.detector for finding in report.findings}
    assert {
        "social.retired_tool",
        "social.demo_badge",
        "social.persona_mismatch",
        "social.box_stuffing",
    } <= detectors
    assert report.score.value >= 75
    assert report.target.display_name == "guru_25d_office"
    html = (tmp_path / "out" / "hulan-report.html").read_text(encoding="utf-8")
    assert "data:image/png;base64," in html
    assert "Jules named as working after it became read-only" in html
    markdown = (tmp_path / "out" / "hulan-report.md").read_text(encoding="utf-8")
    assert "Jules named as working after it became read-only" in markdown
    assert "Hulan Score" in result.stdout


def test_check_pasted_post(tmp_path: Path) -> None:
    text = "我們是 13 個 AI 員工、零真人的公司，Jules 每天自動寫程式"
    result = _run("check", text, "-q", "-f", "json", "-o", "r", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = _report(tmp_path / "r")
    assert sorted(finding.detector for finding in report.findings) == [
        "social.retired_tool",
        "social.zero_artifact",
    ]


@pytest.mark.skipif(
    importlib.util.find_spec("rapidocr") is not None, reason="the ocr extra is installed"
)
def test_lone_image_without_ocr_gets_a_hint(tmp_path: Path) -> None:
    (tmp_path / "office.png").write_bytes((FIXTURE / "office.png").read_bytes())
    result = _run("check", "office.png", "-q", cwd=tmp_path)
    assert result.returncode == 6
    assert "needs OCR" in result.stderr
    assert "office.png.ocr.json" in result.stderr
