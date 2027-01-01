"""Real CLI subprocess runs on the saved 霧港晚報 article, offline."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from hulansiao.core.models import AuditReport, Basis, StageStatus
from hulansiao_testkit.news import FIXTURE, write_mbfc_csv


def _run(
    *args: str, cwd: Path, extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    # Settings of the developer's shell must not leak into the run.
    inherited = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("HULANSIAO_")
        and k not in {"COFACTS_APP_ID", "COFACTS_APP_SECRET", "GOOGLE_FACTCHECK_API_KEY"}
    }
    env = {
        **inherited,
        "NO_COLOR": "1",
        "COLUMNS": "120",
        "XDG_CONFIG_HOME": str(cwd / ".xdg-config"),
        "XDG_DATA_HOME": str(cwd / ".xdg-data"),
        "HULANSIAO_OFFLINE": "1",
        **(extra or {}),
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


def _report(cwd: Path) -> AuditReport:
    return AuditReport.model_validate_json((cwd / "out" / "hulan-report.json").read_text())


def test_saved_article_offline(tmp_path: Path) -> None:
    shutil.copyfile(FIXTURE, tmp_path / "article.html")
    result = _run("check", "article.html", "-o", "out", "-f", "json,md", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = _report(tmp_path)
    assert report.engine.value == "news_article_forensics"
    assert report.title == "霧港新能源訂單暴增3倍 明年登陸歐洲"
    by_detector = {f.detector: f for f in report.findings}
    assert set(by_detector) == {
        "news.headline_number",
        "news.headline_hedge",
        "news.internal_contradiction",
    }
    assert by_detector["news.headline_number"].basis is Basis.DETERMINISTIC
    assert by_detector["news.internal_contradiction"].basis is Basis.DETERMINISTIC
    assert by_detector["news.headline_hedge"].basis is Basis.PROBABILISTIC
    stages = {s.name: s.status for s in report.stages}
    assert stages["news.cofacts"] is StageStatus.SKIPPED
    assert "Cofacts lookup skipped: offline or no Cofacts URL configured." in report.notices
    markdown = (tmp_path / "out" / "hulan-report.md").read_text()
    assert "Headline figure larger than in the body" in markdown
    assert "Headline figure larger than in the body" in result.stdout


def test_mbfc_csv_from_the_environment(tmp_path: Path) -> None:
    shutil.copyfile(FIXTURE, tmp_path / "article.html")
    ratings = write_mbfc_csv(
        tmp_path / "ratings.csv",
        [("Wugang Evening", "wugang-evening.example", "Low", "", "", "", "", "")],
    )
    result = _run(
        "check",
        "article.html",
        "-q",
        "-o",
        "out",
        "-f",
        "json",
        cwd=tmp_path,
        extra={"HULANSIAO_MBFC_CSV": str(ratings)},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    report = _report(tmp_path)
    credibility = [f for f in report.findings if f.detector == "news.source_credibility"]
    assert [f.title for f in credibility] == ["Outlet rated low for factual reporting"]
