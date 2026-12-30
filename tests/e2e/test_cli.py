"""Real CLI subprocess runs: `python -m hulansiao check` end to end."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from hulansiao import __version__
from hulansiao.core.models import AuditReport
from hulansiao_testkit.decks import build_deck, numbered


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


def test_serve_refuses_a_non_loopback_address_without_opt_in(tmp_path: Path) -> None:
    result = _run("serve", "--host", "0.0.0.0", "--port", "1", cwd=tmp_path)
    assert result.returncode == 3
    assert "refusing to listen on 0.0.0.0" in result.stderr
    assert "--allow-remote" in result.stderr
