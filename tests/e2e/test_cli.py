"""Real CLI subprocess runs: `python -m hulansiao check` end to end."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hulansiao import __version__
from hulansiao.core.models import AuditReport
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.server import isolated_env


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    # Never pick up the developer's own settings, keys, ~/.config/hulansiao/.env or history.
    env = isolated_env(cwd, {"COLUMNS": "120"})
    return subprocess.run(
        [sys.executable, "-m", "hulansiao", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_check_writes_all_report_formats(tmp_path: Path) -> None:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    long_out = "reports-" * 16
    result = _run("check", "deck.pptx", "--out", long_out, "--format", "json,md,html", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    for name in ("hulan-report.json", "hulan-report.md", "hulan-report.html"):
        assert f"wrote {Path(long_out) / name}\n" in result.stdout
    (tmp_path / long_out).rename(tmp_path / "out")
    report = AuditReport.model_validate_json((tmp_path / "out" / "hulan-report.json").read_text())
    assert [f.detector for f in report.findings] == ["pptx.pagination"]
    assert report.target.display_name == "deck.pptx"
    assert (tmp_path / "out" / "hulan-report.md").read_text().startswith("# hulansiao report")
    assert "<!doctype html>" in (tmp_path / "out" / "hulan-report.html").read_text()
    assert "Hulan Score" in result.stdout
    assert "pages 16–19 missing" in result.stdout
    assert json.loads((tmp_path / "out" / "hulan-report.json").read_text())["schema_version"] == "1"


def test_quiet_json_only(tmp_path: Path) -> None:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(3)))
    result = _run("check", "deck.pptx", "-q", "-f", "json", "-o", "r", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert sorted(p.name for p in (tmp_path / "r").iterdir()) == ["hulan-report.json"]


def test_version(tmp_path: Path) -> None:
    result = _run("--version", cwd=tmp_path)
    assert result.returncode == 0
    assert result.stdout.strip() == f"hulansiao {__version__}"


def test_missing_file_exits_2_with_message(tmp_path: Path) -> None:
    result = _run("check", "./missing.pptx", cwd=tmp_path)
    assert result.returncode == 2
    assert "file or directory not found" in result.stderr


def test_malformed_urls_exit_2_with_a_hint_and_no_traceback(tmp_path: Path) -> None:
    """A URL typed with an input method in full-width mode, and an unclosed [IPv6] host."""
    typed = _run("check", "https://news.fictional.tw／story", "-q", cwd=tmp_path)
    assert typed.returncode == 2, typed.stderr
    assert (
        "error (input_error): URL has full-width punctuation (／) in its host: "
        "https://news.fictional.tw／story\n" in typed.stderr
    )
    assert "hint: Retype the address with half-width ':' and '/'" in typed.stderr
    broken = _run("check", "https://[2001:db8::1/fictional", "-q", cwd=tmp_path)
    assert broken.returncode == 2, broken.stderr
    assert (
        "error (input_error): URL has a malformed host: https://[2001:db8::1/fictional\n"
        in broken.stderr
    )
    assert "hint: Check the host part of the address; square brackets" in broken.stderr
    for result in (typed, broken):
        assert "Traceback" not in result.stderr
    assert not (tmp_path / "hulansiao-out").exists()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads files whatever their mode"
)
def test_unreadable_file_and_directory_exit_2_with_a_hint(tmp_path: Path) -> None:
    deck = tmp_path / "locked.pptx"
    deck.write_bytes(build_deck(numbered(3)))
    bundle = tmp_path / "lockeddir"
    bundle.mkdir()
    post = '{"post": "Fictional Pat Lin says Example Bakery tripled its revenue"}'
    (bundle / "post.json").write_text(post, encoding="utf-8")
    deck.chmod(0)
    bundle.chmod(0)
    try:
        results = {
            name: _run("check", name, "-q", cwd=tmp_path) for name in ("locked.pptx", "lockeddir")
        }
    finally:
        deck.chmod(0o600)
        bundle.chmod(0o700)
    for name, result in results.items():
        assert result.returncode == 2, result.stderr
        assert f"error (input_error): cannot read {name}: Permission denied\n" in result.stderr
        assert "hint: Check its permissions" in result.stderr
        assert "Traceback" not in result.stderr
    assert not (tmp_path / "hulansiao-out").exists()


def test_unknown_format_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(2)))
    result = _run("check", "deck.pptx", "--format", "pdf", cwd=tmp_path)
    assert result.returncode == 2
    assert "unknown format pdf" in result.stderr


def test_legacy_ppt_gets_a_hint(tmp_path: Path) -> None:
    (tmp_path / "old.ppt").write_bytes(b"\xd0\xcf\x11\xe0legacy")
    result = _run("check", "old.ppt", cwd=tmp_path)
    assert result.returncode == 2
    assert "legacy binary .ppt" in result.stderr
    assert "hint:" in result.stderr


def test_env_file_option_is_read_and_validated(tmp_path: Path) -> None:
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(build_deck(numbered(3)))
    bad = tmp_path / "bad.env"
    bad.write_text("HULANSIAO_LLM=nonsense\n", encoding="utf-8")
    result = _run("check", str(deck), "-q", "--env-file", str(bad), cwd=tmp_path)
    assert result.returncode == 3
    assert "HULANSIAO_LLM" in result.stderr
    nope = tmp_path / ("long-directory-name-" * 6) / "nope.env"
    missing = _run("check", str(deck), "-q", "--env-file", str(nope), cwd=tmp_path)
    assert missing.returncode == 3
    # Longer than COLUMNS, yet printed on one line so it can be copied or parsed.
    assert f"--env-file {nope} does not exist\n" in missing.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes to read-only directories")
def test_a_read_only_working_directory_ends_in_a_clean_error(tmp_path: Path) -> None:
    # As in `docker run -v "$PWD:/work"` when the container's user cannot write $PWD.
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "deck.pptx").write_bytes(build_deck(numbered(3)))
    locked.chmod(0o555)
    try:
        result = _run("check", "deck.pptx", "-f", "json", cwd=locked)
    finally:
        locked.chmod(0o755)
    assert result.returncode == 2, result.stderr
    assert "note: the audit store is unavailable" in result.stderr  # so nothing is saved
    assert result.stderr.endswith(
        "error (input_error): cannot create the report directory hulansiao-out: "
        "permission denied\n"
        "hint: -o/--out names a directory you can write to; it is created when it does not "
        "exist.\n"
    )
    assert "Traceback" not in result.stderr


def test_a_per_user_env_file_that_is_not_utf8_stops_every_command_cleanly(
    tmp_path: Path,
) -> None:
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(build_deck(numbered(3)))
    dotenv = tmp_path / ".xdg-config" / "hulansiao" / ".env"
    dotenv.parent.mkdir(parents=True)
    # What `"HULANSIAO_LLM=none" > .env` writes in Windows PowerShell 5.1: UTF-16 with a BOM.
    dotenv.write_bytes("HULANSIAO_LLM=none\r\n".encode("utf-16"))
    runs = (("check", str(deck), "-q"), ("history", "list"), ("serve", "--port", "1"), ("mcp",))
    for args in runs:
        result = _run(*args, cwd=tmp_path)
        assert result.returncode == 3, (args, result.stderr)
        assert f"error (config_error): {dotenv} is not UTF-8 text (line 1)\n" in result.stderr
        assert "hint: Save it as UTF-8" in result.stderr
        assert "Traceback" not in result.stderr
    assert not (tmp_path / "hulansiao-out").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches every directory")
def test_an_env_file_in_a_directory_you_cannot_search_is_a_config_error(tmp_path: Path) -> None:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(3)))
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "fictional.env").write_text("HULANSIAO_LLM=none\n", encoding="utf-8")
    locked.chmod(0)
    try:
        result = _run(
            "check", "deck.pptx", "-q", "--env-file", "locked/fictional.env", cwd=tmp_path
        )
    finally:
        locked.chmod(0o755)
    assert result.returncode == 3, result.stderr
    assert result.stderr == (
        "error (config_error): cannot read locked/fictional.env: permission denied\n"
        "hint: Make it readable for your user, or point --env-file at another file.\n"
    )
    assert not (tmp_path / "hulansiao-out").exists()


def test_dotenv_in_working_directory_is_ignored(tmp_path: Path) -> None:
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(build_deck(numbered(3)))
    (tmp_path / ".env").write_text("HULANSIAO_LLM=nonsense\n", encoding="utf-8")
    result = _run("check", str(deck), "-q", "-f", "json", "-o", str(tmp_path / "o"), cwd=tmp_path)
    assert result.returncode == 0, result.stderr


def test_check_writes_share_card_in_both_layouts(tmp_path: Path) -> None:
    from io import BytesIO

    from PIL import Image

    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    landscape = _run("check", "deck.pptx", "-q", "-o", "l", cwd=tmp_path)
    assert landscape.returncode == 0, landscape.stderr
    assert sorted(p.name for p in (tmp_path / "l").iterdir()) == [
        "hulan-card.png",
        "hulan-report.html",
        "hulan-report.json",
        "hulan-report.md",
    ]
    card = Image.open(BytesIO((tmp_path / "l" / "hulan-card.png").read_bytes()))
    assert card.size == (1200, 630)
    portrait = _run(
        "check", "deck.pptx", "-q", "-f", "png", "--card", "portrait", "-o", "p", cwd=tmp_path
    )
    assert portrait.returncode == 0, portrait.stderr
    with Image.open(tmp_path / "p" / "hulan-card.png") as portrait_card:
        assert portrait_card.size == (1080, 1350)
    bad = _run("check", "deck.pptx", "-q", "-f", "png", "--card", "square", cwd=tmp_path)
    assert bad.returncode == 2


def test_a_provider_without_its_key_stops_check_and_serve_with_a_hint(tmp_path: Path) -> None:
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(build_deck(numbered(3)))
    env_file = tmp_path / "llm.env"
    env_file.write_text("HULANSIAO_LLM=openrouter\n", encoding="utf-8")
    for args in (("check", str(deck), "-q"), ("serve", "--port", "1")):
        result = _run(*args, "--env-file", str(env_file), cwd=tmp_path)
        assert result.returncode == 3, result.stderr
        assert "error (config_error): HULANSIAO_LLM=openrouter needs OPENROUTER_API_KEY" in (
            result.stderr
        )
        assert "hint: Set OPENROUTER_API_KEY in the environment" in result.stderr
        assert "Traceback" not in result.stderr
    assert not (tmp_path / "hulan-report.json").exists()
    assert not (tmp_path / ".xdg-data").exists()


def test_the_llm_option_takes_the_providers_key_only_from_the_environment(tmp_path: Path) -> None:
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(build_deck(numbered(3)))
    for args in (("check", str(deck), "-q"), ("serve", "--port", "1"), ("mcp",)):
        result = _run(*args, "--llm", "anthropic", "--model", "claude-test", cwd=tmp_path)
        assert result.returncode == 3, result.stderr
        assert "error (config_error): --llm anthropic needs ANTHROPIC_API_KEY" in result.stderr
        assert (
            "hint: Set ANTHROPIC_API_KEY in the environment or the per-user .env file, "
            "or pass --llm none." in result.stderr
        )
        assert "Traceback" not in result.stderr
    bad = _run("check", str(deck), "-q", "--llm", "bard", cwd=tmp_path)
    assert bad.returncode == 3
    assert "--llm must be one of gemini, anthropic, openai, openrouter, ollama or none" in (
        bad.stderr
    )
    orphan = _run("check", str(deck), "-q", "--model", "claude-test", cwd=tmp_path)
    assert orphan.returncode == 3
    assert "--model claude-test needs an LLM provider" in orphan.stderr
    assert "hint: Choose one with --llm or HULANSIAO_LLM." in orphan.stderr
    assert not (tmp_path / "hulansiao-out").exists()


def test_a_missing_browser_profile_stops_check_and_serve_with_a_hint(tmp_path: Path) -> None:
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(build_deck(numbered(3)))
    missing = tmp_path / "no-such-profile"
    env_file = tmp_path / "browser.env"
    env_file.write_text(f"HULANSIAO_BROWSER_PROFILE={missing}\n", encoding="utf-8")
    runs = (
        ("check", str(deck), "-q", "--browser-profile", str(missing)),
        ("serve", "--port", "1", "--env-file", str(env_file)),
    )
    for args in runs:
        result = _run(*args, cwd=tmp_path)
        assert result.returncode == 3, result.stderr
        stderr = " ".join(result.stderr.split())
        assert f"error (config_error): the browser profile {missing} is not a directory" in stderr
        assert "hint: Pass the Chromium user-data directory you logged in with yourself" in stderr
        assert "Traceback" not in result.stderr
    assert not (tmp_path / "hulansiao-out").exists()
    assert not (tmp_path / ".xdg-data").exists()


def test_serve_refuses_a_non_loopback_address_without_opt_in(tmp_path: Path) -> None:
    result = _run("serve", "--host", "0.0.0.0", "--port", "1", cwd=tmp_path)
    assert result.returncode == 3
    assert "refusing to listen on 0.0.0.0" in result.stderr
    assert "--allow-remote" in result.stderr


def test_brackets_in_titles_paths_and_errors_print_verbatim(tmp_path: Path) -> None:
    deck = build_deck(numbered(20, skip=range(16, 20)), title="[draft] Q3 plan [bold]")
    (tmp_path / "deck[v2].pptx").write_bytes(deck)
    result = _run("check", "deck[v2].pptx", "-o", "out[red]", "-f", "json", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "[draft] Q3 plan [bold]" in result.stdout
    assert f"wrote {Path('out[red]') / 'hulan-report.json'}" in result.stdout
    assert "loading deck[v2].pptx" in result.stderr
    missing = _run("check", "gone[final].pptx", cwd=tmp_path)
    assert missing.returncode == 2
    assert "gone[final].pptx" in missing.stderr


def test_summary_lists_findings_with_their_evidence_locations(tmp_path: Path) -> None:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    result = _run("check", "deck.pptx", "-f", "json", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Hulan Score 75/100 · Hype (過度炒作) · 1 finding\n" in result.stdout
    row = next(line for line in result.stdout.splitlines() if "Printed page numbers" in line)
    assert "slide 15" in row
    assert "slide 16" in row


def test_timeout_option(tmp_path: Path) -> None:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    stopped = _run("check", "deck.pptx", "-q", "--timeout", "0.001", cwd=tmp_path)
    assert stopped.returncode == 5
    assert "error (timeout): the audit was stopped after 0.001 s" in stopped.stderr
    unlimited = _run("check", "deck.pptx", "-q", "--timeout", "0", "-f", "json", cwd=tmp_path)
    assert unlimited.returncode == 0, unlimited.stderr
    negative = _run("check", "deck.pptx", "--timeout", "-1", cwd=tmp_path)
    assert negative.returncode == 2


def test_non_utf8_output_streams_still_print_chinese_labels(tmp_path: Path) -> None:
    # A C locale without UTF-8 mode stands in for a Windows pipe in the ANSI code page.
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    env = isolated_env(
        tmp_path, {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "COLUMNS": "120"}
    )
    env.pop("PYTHONIOENCODING", None)
    result = subprocess.run(
        [sys.executable, "-m", "hulansiao", "check", "deck.pptx", "-f", "json"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert "過度炒作" in result.stdout.decode("utf-8")

    env["PYTHONIOENCODING"] = "latin-1"
    kept = subprocess.run(
        [sys.executable, "-m", "hulansiao", "check", "deck.pptx", "-f", "json"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert kept.returncode == 0, kept.stderr.decode("latin-1")
    assert "Hype (????)" in kept.stdout.decode("latin-1")


def test_require_review_refuses_offline_export(tmp_path: Path) -> None:
    result = _run(
        "check",
        "A fictional sample article for review.",
        "--offline",
        "--require-review",
        cwd=tmp_path,
    )
    assert result.returncode != 0
    assert "API key" in result.stderr
    assert not list(tmp_path.glob("hulan-report.*"))
