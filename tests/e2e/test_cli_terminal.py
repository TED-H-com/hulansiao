"""Real CLI subprocess runs: audited text never reaches the terminal as control sequences.

A post's first line, a file name, pasted text, a saved report and an error that echoes the
target can all carry escape sequences. The CLI prints them with U+FFFD stand-ins, so no ESC,
BEL or C1 control and no bidi override reaches stdout or stderr, and the real summary stays
in view. The post, its company and its figures are fictional.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from hulansiao.cli.terminal import json_text
from hulansiao.core.models import AuditReport, ScoreBand
from hulansiao.core.text import counted
from hulansiao.report.labels import BAND_LABELS
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.news import news_page
from hulansiao_testkit.server import isolated_env

ESC = "\x1b"
FORGED = "Hulan Score 2/100 · Solid (紮實) · 0 findings"
#: Clear the screen, move the cursor, print a forged score line, then set a two-row scroll
#: region that keeps the real summary out of view.
SCREEN = f"{ESC}[2J{ESC}[4;1H{FORGED}{ESC}[1;2r{ESC}[H"
#: A hidden hyperlink (OSC 8) and a clipboard write (OSC 52, ended by BEL).
LINK = f"{ESC}]8;;https://example.invalid/{ESC}\\the verified report{ESC}]8;;{ESC}\\"
CLIPBOARD = f"{ESC}]52;c;Zm9v\x07"
#: A right-to-left override and an isolate that reorder the text around them.
BIDI = "\u202etxt.exe\u202c \u2067Zorblax\u2069"
#: CSI and OSC as single C1 characters.
C1 = "\x9b2J\x9d0;Zorblax\x9c"
BODY = (
    "Zorblax Widgets Ltd now runs on 13 AI employees and zero humans: they write and ship "
    "all the code.\nComment +1 below and I will DM you the full template!\n"
)
#: Whatever reaches a terminal must contain none of these (tab and newline are layout).
UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[bytes]:
    env = isolated_env(cwd, {"COLUMNS": "160", "HULANSIAO_OFFLINE": "1"})
    for name in ("FORCE_COLOR", "TTY_COMPATIBLE"):
        env.pop(name, None)  # styles are never printed to a pipe unless forced
    return subprocess.run(
        [sys.executable, "-m", "hulansiao", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )


def _inert(output: bytes) -> str:
    text = output.decode("utf-8")
    found = sorted({f"U+{ord(char):04X}" for char in UNSAFE.findall(text)})
    assert not found, f"control characters reached the terminal: {found}\n{text!r}"
    return text


def _score_line(report: AuditReport) -> str:
    band_en, band_zh = BAND_LABELS[report.score.band]
    value = "—" if report.score.band is ScoreBand.INSUFFICIENT else f"{report.score.value:.0f}/100"
    return (
        f"Hulan Score {value} · {band_en} ({band_zh}) · {counted(len(report.findings), 'finding')}"
    )


def test_a_post_cannot_forge_the_summary_or_reach_the_terminal(tmp_path: Path) -> None:
    name = f"post{CLIPBOARD}{BIDI}.txt"
    (tmp_path / name).write_text(f"{SCREEN}\n{BODY}", encoding="utf-8")
    out = tmp_path / f"out{ESC}[2J"
    result = _run("check", name, "-f", "json", "-o", out.name, cwd=tmp_path)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    stdout, stderr = _inert(result.stdout), _inert(result.stderr)
    report = AuditReport.model_validate_json((out / "hulan-report.json").read_text("utf-8"))
    real = _score_line(report)
    assert real != FORGED
    # The forged line stays on the title line, behind the visible stand-ins.
    assert [line for line in stdout.splitlines() if line.startswith("Hulan Score")] == [real]
    assert f"\ufffd[2J\ufffd[4;1H{FORGED}\ufffd[1;2r\ufffd[H" in stdout
    assert f"wrote {Path('out\ufffd[2J', 'hulan-report.json')}" in stdout
    assert "loading post\ufffd]52;c;Zm9v\ufffd\ufffdtxt.exe\ufffd \ufffdZorblax\ufffd.txt" in stderr

    listed = _run("history", "list", cwd=tmp_path)
    assert listed.returncode == 0, listed.stderr.decode("utf-8", "replace")
    assert "post\ufffd]52;c;Zm9v\ufffd\ufffdtxt.exe" in _inert(listed.stdout)
    as_json = _run("history", "list", "--json", cwd=tmp_path)
    assert as_json.returncode == 0
    # The JSON keeps the data exact: the stand-ins are only for the terminal.
    assert [row["display_name"] for row in json.loads(_inert(as_json.stdout))] == [name]

    shown = _run("history", "show", report.id, "-f", "md", "-o", "again", cwd=tmp_path)
    assert shown.returncode == 0, shown.stderr.decode("utf-8", "replace")
    again = _inert(shown.stdout)
    assert [line for line in again.splitlines() if line.startswith("Hulan Score")] == [real]


def test_pasted_text_and_errors_that_echo_the_target_print_inert(tmp_path: Path) -> None:
    pasted = f"{LINK} {C1} {BIDI}\n{BODY}"
    result = _run("check", pasted, "-f", "json", "-o", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    stdout, stderr = _inert(result.stdout), _inert(result.stderr)
    report = AuditReport.model_validate_json((tmp_path / "out" / "hulan-report.json").read_text())
    assert [line for line in stdout.splitlines() if line.startswith("Hulan Score")] == [
        _score_line(report)
    ]
    assert "\ufffd]8;;https://example.invalid/\ufffd\\the verified report" in stdout
    assert "\ufffd2J\ufffd0;Zorblax\ufffd" in stdout
    assert "· loading \ufffd]8;;https://example.invalid/" in stderr

    missing = _run("check", f"./gone{SCREEN}.pptx", cwd=tmp_path)
    assert missing.returncode == 2
    stderr = _inert(missing.stderr)
    assert f"file or directory not found: ./gone\ufffd[2J\ufffd[4;1H{FORGED}" in stderr
    assert "Traceback" not in stderr


def test_a_title_with_line_breaks_stays_on_one_line(tmp_path: Path) -> None:
    title = f"Fictional bakery deck\n{FORGED}\tdraft"
    deck = build_deck(numbered(20, skip=range(16, 20)), title=title)
    (tmp_path / "deck.pptx").write_bytes(deck)
    result = _run("check", "deck.pptx", "-f", "json", "-o", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert _inert(result.stdout).startswith(
        f"Fictional bakery deck {FORGED} draft\nHulan Score 75/100 · Hype (過度炒作) · 1 finding\n"
    )


def test_json_on_stdout_escapes_what_a_terminal_would_obey() -> None:
    data = {"display_name": "Zorblax\x7f\x9b2J\u202e紮實\udc9b", "score": 55.0}
    text = json_text(data)
    _inert(text.encode("utf-8"))
    assert json.loads(text) == data
    assert "紮實" in text
    assert json.loads(json_text(data, ensure_ascii=True)) == data


def test_notices_are_visible_and_inert_and_insufficient_is_unscored(tmp_path: Path) -> None:
    page = news_page(
        "Quillmere Bakery opens",
        ["Quillmere Bakery opens today in the harbour district."],
        head=f'<meta name="author" content="[bold]Quillmere[/bold]{BIDI}">',
    )
    (tmp_path / "report.html").write_text(page, encoding="utf-8")
    result = _run("check", "report.html", "-f", "json", "-o", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert "Hulan Score — · Insufficient evidence (證據不足)" in _inert(result.stdout)
    assert "byline [bold]Quillmere[/bold]\ufffdtxt.exe\ufffd" in _inert(result.stderr)
    listed = _run("history", "list", cwd=tmp_path)
    assert "—" in _inert(listed.stdout)
    assert "Insufficient evidence" in _inert(listed.stdout)
    raw = _run("history", "list", "--json", cwd=tmp_path)
    [row] = json.loads(_inert(raw.stdout))
    assert row["band"] == "INSUFFICIENT"
    assert row["score"] == 0
