"""`hulansiao doctor` checks: statuses, hints, and API keys reported without their values."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hulansiao.core.errors import ConfigError
from hulansiao.service import doctor
from hulansiao.service.config import load_settings
from hulansiao.service.doctor import Check, run_checks

SECRET = "fixture-key-value-0123456789"


def checks_for(tmp_path: Path, **env: str) -> dict[str, Check]:
    settings = load_settings({"HULANSIAO_HOME": str(tmp_path / "home"), **env})
    found = run_checks(settings, env_file=tmp_path / "missing.env", env=env)
    return {check.name: check for check in found}


def test_defaults_pass_without_any_configuration(tmp_path: Path) -> None:
    checks = checks_for(tmp_path)
    assert checks["hulansiao"].status == "ok"
    assert checks["python"].status == "ok"
    assert checks["settings"].detail.startswith("loaded from environment only")
    assert checks["data home"].detail == f"{tmp_path / 'home'} (created on first use)"
    assert checks["LLM second stage"].detail.startswith("off")
    assert checks["lookups"].detail.startswith("online")
    assert checks["source ratings"].status == "ok"
    assert not (tmp_path / "home").exists()


def test_selected_provider_without_key_fails_with_the_variable_name(tmp_path: Path) -> None:
    check = checks_for(tmp_path, HULANSIAO_LLM="anthropic")["LLM second stage"]
    assert check.status == "fail"
    assert "ANTHROPIC_API_KEY is not set" in check.detail
    assert check.hint is not None
    assert "HULANSIAO_LLM=none" in check.hint


def test_key_is_reported_as_set_and_never_shown(tmp_path: Path) -> None:
    checks = checks_for(tmp_path, HULANSIAO_LLM="openai", OPENAI_API_KEY=SECRET)
    check = checks["LLM second stage"]
    assert check.status == "ok"
    assert check.detail.endswith("(API key set)")
    assert all(SECRET not in str(c.as_dict()) for c in checks.values())


def test_ollama_needs_no_key(tmp_path: Path) -> None:
    check = checks_for(tmp_path, HULANSIAO_LLM="ollama")["LLM second stage"]
    assert check.status == "ok"
    assert check.detail.endswith("(no key needed)")


def test_offline_mock_and_mbfc_states(tmp_path: Path) -> None:
    assert checks_for(tmp_path, HULANSIAO_OFFLINE="1")["lookups"].detail.startswith("offline")
    mocked = checks_for(tmp_path, HULANSIAO_MOCK_UPSTREAM="http://127.0.0.1:8791")["lookups"]
    assert mocked.status == "warn"
    assert "http://127.0.0.1:8791" in mocked.detail
    missing = checks_for(tmp_path, HULANSIAO_MBFC_CSV=str(tmp_path / "ratings.csv"))
    assert missing["source ratings"].status == "fail"
    (tmp_path / "ratings.csv").write_text("source,bias\n", encoding="utf-8")
    present = checks_for(tmp_path, HULANSIAO_MBFC_CSV=str(tmp_path / "ratings.csv"))
    assert present["source ratings"].status == "ok"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write to read-only directories")
def test_unwritable_data_home_fails(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        settings = load_settings({"HULANSIAO_HOME": str(locked / "hulansiao")})
        (check,) = [
            c for c in run_checks(settings, env_file=tmp_path / "x") if c.name == "data home"
        ]
    finally:
        locked.chmod(0o700)
    assert check.status == "fail"
    assert check.hint == "Point HULANSIAO_HOME at a writable directory."


def test_settings_error_is_reported_and_skips_dependent_checks(tmp_path: Path) -> None:
    error = ConfigError("HULANSIAO_LLM must be one of gemini, ... or none", hint="Fix it.")
    checks = {c.name: c for c in run_checks(None, env_file=tmp_path / "x", settings_error=error)}
    assert checks["settings"].status == "fail"
    assert checks["settings"].hint == "Fix it."
    assert "data home" not in checks
    assert "share card font" in checks


def test_missing_font_warns_with_a_hint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(doctor, "find_font", lambda env: None)
    check = checks_for(tmp_path)["share card font"]
    assert check.status == "warn"
    assert check.hint is not None
    assert "HULANSIAO_FONT" in check.hint


def test_missing_extra_names_the_install_command() -> None:
    check = doctor._extra("ocr", ("hulansiao_no_such_module",), "text in screenshots")
    assert check.status == "warn"
    assert check.hint == "Install with the extra: uv tool install 'hulansiao[ocr]'."


def test_browser_extra_looks_for_chromium(tmp_path: Path) -> None:
    env = {"PLAYWRIGHT_BROWSERS_PATH": str(tmp_path)}
    assert doctor._browser(env).status == "warn"
    (tmp_path / "chromium-1260").mkdir()
    check = doctor._browser(env)
    assert check.status == "ok"
    assert str(tmp_path) in check.detail
