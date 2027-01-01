"""`hulansiao doctor` checks: statuses, hints, and API keys reported without their values."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from hulansiao.core.errors import BusyError, ConfigError
from hulansiao.service import doctor
from hulansiao.service.audit import AuditService
from hulansiao.service.config import load_settings
from hulansiao.service.doctor import Check, run_checks
from hulansiao.store.audits import AuditStore
from hulansiao_testkit.decks import build_deck, numbered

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
    expected = "anthropic, model claude-opus-5-5: HULANSIAO_LLM=anthropic needs ANTHROPIC_API_KEY"
    assert check.detail == expected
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


def test_offline_mode_fails_a_provider_on_another_machine(tmp_path: Path) -> None:
    remote = {"HULANSIAO_OFFLINE": "1", "HULANSIAO_LLM": "openai", "OPENAI_API_KEY": SECRET}
    check = checks_for(tmp_path, **remote)["LLM second stage"]
    assert check.status == "fail"
    assert "would send it to api.openai.com" in check.detail
    assert check.hint is not None
    assert "HULANSIAO_LLM=ollama" in check.hint
    local = checks_for(tmp_path, HULANSIAO_OFFLINE="1", HULANSIAO_LLM="ollama")
    assert local["LLM second stage"].status == "ok"


def test_the_mock_upstream_needs_no_key(tmp_path: Path) -> None:
    mocked = {"HULANSIAO_MOCK_UPSTREAM": "http://127.0.0.1:8791", "HULANSIAO_LLM": "gemini"}
    check = checks_for(tmp_path, **mocked)["LLM second stage"]
    assert check.status == "ok"
    assert check.detail.startswith("gemini, model ")
    assert check.detail.endswith("http://127.0.0.1:8791/gemini (mock upstream, placeholder key)")


def test_lookups_name_cofacts_and_the_opt_in_site_searches(tmp_path: Path) -> None:
    plain = checks_for(tmp_path)["lookups"].detail
    assert "Cofacts off (no COFACTS_APP_SECRET or COFACTS_APP_ID)" in plain
    assert "site searches off (HULANSIAO_FACTCHECK_SITES)" in plain
    opted = checks_for(tmp_path, COFACTS_APP_ID="app-1", HULANSIAO_FACTCHECK_SITES="tfc,mygopen")
    assert opted["lookups"].detail.endswith("Cofacts, site searches: tfc, mygopen")


def test_offline_mock_and_mbfc_states(tmp_path: Path) -> None:
    assert checks_for(tmp_path, HULANSIAO_OFFLINE="1")["lookups"].detail.startswith("offline")
    mocked = checks_for(tmp_path, HULANSIAO_MOCK_UPSTREAM="http://127.0.0.1:8791")["lookups"]
    assert mocked.status == "warn"
    assert "http://127.0.0.1:8791" in mocked.detail
    assert "audited pages, repository clones and registry verify still use" in mocked.detail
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


def test_browser_profile_states(tmp_path: Path) -> None:
    assert checks_for(tmp_path)["browser profile"].detail.startswith("not set: links to posts")
    profile = tmp_path / "profile"
    missing = checks_for(tmp_path, HULANSIAO_BROWSER_PROFILE=str(profile))["browser profile"]
    assert missing.status == "fail"
    assert missing.detail == f"the browser profile {profile} is not a directory"
    assert missing.hint is not None
    assert "--browser-profile" in missing.hint
    offline = checks_for(tmp_path, HULANSIAO_BROWSER_PROFILE=str(profile), HULANSIAO_OFFLINE="1")[
        "browser profile"
    ]
    assert offline.status == "ok"
    assert offline.detail == f"{profile} (not used in offline mode)"
    profile.mkdir()
    ready = checks_for(tmp_path, HULANSIAO_BROWSER_PROFILE=str(profile))["browser profile"]
    assert ready.status == "ok"
    assert ready.detail == f"{profile} (links to posts are captured through it)"


def test_ffmpeg_is_looked_up_on_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    check = doctor._ffmpeg()
    assert check.status == "warn"
    assert "animated GIFs need no ffmpeg" in check.detail
    monkeypatch.setattr(shutil, "which", lambda name: f"/opt/bin/{name}")
    assert doctor._ffmpeg() == Check("ffmpeg", "ok", "/opt/bin/ffmpeg (frames of video files)")


def test_git_is_looked_up_on_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    check = doctor._git()
    assert check.status == "warn"
    assert "repository URLs cannot be cloned" in check.detail
    monkeypatch.setattr(shutil, "which", lambda name: f"/opt/bin/{name}")
    assert doctor._git() == Check(
        "git", "ok", "/opt/bin/git (clones of repository URLs and their history)"
    )


def test_audit_store_is_counted_without_being_created(tmp_path: Path) -> None:
    check = checks_for(tmp_path)["audit store"]
    assert check.status == "ok"
    assert (
        check.detail
        == f"{tmp_path / 'home' / 'hulansiao.sqlite3'} (created by the first saved audit)"
    )
    assert not (tmp_path / "home").exists()
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(build_deck(numbered(3)))
    with AuditStore(tmp_path / "home" / "hulansiao.sqlite3") as store:
        store.save_report(AuditService().audit(str(deck)))
    check = checks_for(tmp_path)["audit store"]
    assert check.status == "ok"
    assert check.detail.endswith(": 1 saved report; HTTP cache 0 entries, 0.0 MB of 256.0 MB")


def test_damaged_audit_store_fails_with_a_hint(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "hulansiao.sqlite3").write_bytes(b"fictional bytes that are not SQLite " * 8)
    check = checks_for(tmp_path)["audit store"]
    assert check.status == "fail"
    assert check.detail == (
        f"hulansiao.sqlite3 is damaged or is not a hulansiao database (SQLITE_NOTADB) (in {home})"
    )
    assert check.hint is not None
    assert "HULANSIAO_HOME" in check.hint


def test_locked_audit_store_only_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "hulansiao.sqlite3").touch()

    def locked(path: Path) -> AuditStore:
        raise BusyError("hulansiao.sqlite3 is locked by another hulansiao process", hint="Wait.")

    monkeypatch.setattr(doctor, "AuditStore", locked)
    check = checks_for(tmp_path)["audit store"]
    assert check.status == "warn"
    assert check.hint == "Wait."
