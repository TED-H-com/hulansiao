"""scripts/bench.py runs end to end and writes the perf.json the project site reads."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from hulansiao_testkit.server import isolated_env

ROOT = Path(__file__).resolve().parents[2]


def test_one_run_of_every_measurement_is_written_as_json(tmp_path: Path) -> None:
    out = tmp_path / "perf.json"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "bench.py"),
            "--runs",
            "1",
            "--warmup",
            "0",
            "--json",
            str(out),
        ],
        env=isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "| Measurement | Runs | Median | Range |" in result.stdout
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert set(payload) == {"measured_at", "environment", "rows"}
    labels = [row["label"]["en"] for row in payload["rows"]]
    assert labels[0] == "Audit fixture-deck.pptx in-process (warm)"
    assert any(label.startswith("CLI start-up") for label in labels)
    for row in payload["rows"]:
        assert row["runs"] == 1
        assert row["label"]["zh-TW"]
        assert 0 <= row["min_ms"] <= row["median_ms"] <= row["max_ms"]


def test_bad_run_counts_are_refused(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "bench.py"), "--runs", "0"],
        env=isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 2
    assert "--runs must be at least 1" in result.stderr
