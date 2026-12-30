"""`hulansiao doctor` as a subprocess: table and JSON output, exit codes, keys never shown."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from hulansiao_testkit.server import isolated_env

SECRET = "fixture-doctor-key-0123456789"


def doctor(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "hulansiao", "doctor", *args],
        cwd=tmp_path,
        env=isolated_env(tmp_path, {"COLUMNS": "160"}),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_json_report_on_a_clean_install(tmp_path: Path) -> None:
    result = doctor(tmp_path, "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["ok"] is True
    names = [check["name"] for check in data["checks"]]
    assert names[:4] == ["hulansiao", "python", "settings", "data home"]
    assert {"share card font", "ocr extra", "browser extra"} <= set(names)
    assert all(check["status"] in {"ok", "warn"} for check in data["checks"])


def test_missing_key_fails_with_a_hint(tmp_path: Path) -> None:
    env_file = tmp_path / "hulansiao.env"
    env_file.write_text("HULANSIAO_LLM=anthropic\n", encoding="utf-8")
    result = doctor(tmp_path, "--env-file", str(env_file))
    assert result.returncode == 1
    assert "HULANSIAO_LLM=anthropic needs ANTHROPIC_API_KEY" in result.stdout
    assert "LLM second stage: Set ANTHROPIC_API_KEY" in result.stdout


def test_key_from_env_file_is_never_printed(tmp_path: Path) -> None:
    env_file = tmp_path / "hulansiao.env"
    env_file.write_text(f"HULANSIAO_LLM=gemini\nGEMINI_API_KEY={SECRET}\n", encoding="utf-8")
    for args in (("--env-file", str(env_file)), ("--json", "--env-file", str(env_file))):
        result = doctor(tmp_path, *args)
        assert result.returncode == 0, result.stdout
        assert "API key set" in result.stdout
        assert SECRET not in result.stdout + result.stderr


def test_broken_settings_fail_but_still_report(tmp_path: Path) -> None:
    env_file = tmp_path / "hulansiao.env"
    env_file.write_text("HULANSIAO_LLM=nonsense\n", encoding="utf-8")
    result = doctor(tmp_path, "--json", "--env-file", str(env_file))
    assert result.returncode == 1
    checks = {check["name"]: check for check in json.loads(result.stdout)["checks"]}
    assert checks["settings"]["status"] == "fail"
    assert "HULANSIAO_LLM" in checks["settings"]["detail"]
    assert "share card font" in checks
