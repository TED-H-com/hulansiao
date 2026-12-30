"""Measure hulansiao on fixed inputs: warm in-process audits, report rendering and the CLI.

    uv run python scripts/bench.py [TARGET ...] [--runs 10] [--warmup 2] [--json site/perf.json]

Without targets it audits the generated pitch-deck fixture. Every number is the median and
range of N timed runs after W untimed warm-up runs on this machine; nothing is estimated.
The LLM second stage is off and lookups are skipped (offline), unless --mock-upstream points
every external call at a running Local Mock Upstream. Real services are never contacted.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from hulansiao.core.models import AuditReport  # noqa: E402
from hulansiao.report.card import render_card  # noqa: E402
from hulansiao.report.html import render_html  # noqa: E402
from hulansiao.report.markdown import render_markdown  # noqa: E402
from hulansiao.service.compose import open_runtime  # noqa: E402
from hulansiao.service.config import load_settings  # noqa: E402
from hulansiao_testkit.decks import build_deck, numbered  # noqa: E402


@dataclass(frozen=True)
class Row:
    label_en: str
    label_zh: str
    samples_ms: list[float]

    def as_dict(self) -> dict[str, object]:
        return {
            "label": {"en": self.label_en, "zh-TW": self.label_zh},
            "runs": len(self.samples_ms),
            "median_ms": round(statistics.median(self.samples_ms), 2),
            "min_ms": round(min(self.samples_ms), 2),
            "max_ms": round(max(self.samples_ms), 2),
        }


def measure(action: Callable[[], object], *, runs: int, warmup: int) -> list[float]:
    """Wall time in milliseconds of `runs` calls after `warmup` untimed calls."""
    for _ in range(warmup):
        action()
    samples = []
    for _ in range(runs):
        start = time.perf_counter()
        action()
        samples.append((time.perf_counter() - start) * 1000)
    return samples


def bench_env(workdir: Path, mock_upstream: str | None) -> dict[str, str]:
    """This environment minus the user's own hulansiao settings, keys and history."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("HULANSIAO_") and not key.endswith("_API_KEY")
    }
    env.update(
        {
            "NO_COLOR": "1",
            "XDG_CONFIG_HOME": str(workdir / "config"),
            "XDG_DATA_HOME": str(workdir / "data"),
            "HULANSIAO_LLM": "none",
            "ORT_DISABLE_TELEMETRY": "1",
        }
    )
    if mock_upstream:
        env["HULANSIAO_MOCK_UPSTREAM"] = mock_upstream
    else:
        env["HULANSIAO_OFFLINE"] = "1"
    return env


def default_targets(workdir: Path) -> list[Path]:
    deck = workdir / "fixture-deck.pptx"
    deck.write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    return [deck]


def run_cli(env: Mapping[str, str], cwd: Path, *args: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "hulansiao", *args],
        cwd=cwd,
        env=dict(env),
        capture_output=True,
        check=True,
        timeout=600,
    )


def benchmark(
    targets: list[Path], *, runs: int, warmup: int, workdir: Path, mock_upstream: str | None
) -> list[Row]:
    env = bench_env(workdir, mock_upstream)
    rows: list[Row] = []
    reports: list[AuditReport] = []
    # The in-process runs keep no history, so the store never grows between timed runs.
    with open_runtime(load_settings(env), history=False) as runtime:
        for target in targets:

            def audit(target: Path = target) -> AuditReport:
                return runtime.service.audit(str(target))

            reports.append(audit())
            samples = measure(audit, runs=runs, warmup=warmup)
            label_en = f"Audit {target.name} in-process (warm)"
            rows.append(Row(label_en, f"程序內稽核 {target.name}（暖機後）", samples))

    first = reports[0]
    rows.append(
        Row(
            "Render the HTML and Markdown reports",
            "產生 HTML 與 Markdown 報告",
            measure(lambda: (render_html(first), render_markdown(first)), runs=runs, warmup=warmup),
        )
    )
    rows.append(
        Row(
            "Render the PNG share card (1200×630)",
            "產生 PNG 分享卡（1200×630）",
            measure(lambda: render_card(first), runs=runs, warmup=warmup),
        )
    )
    rows.append(
        Row(
            "CLI start-up: hulansiao --version (new process)",
            "CLI 啟動：hulansiao --version（新程序）",
            measure(partial(run_cli, env, workdir, "--version"), runs=runs, warmup=warmup),
        )
    )
    for target in targets:
        out = workdir / f"out-{target.stem}"
        rows.append(
            Row(
                f"CLI: hulansiao check {target.name} -f json (new process)",
                f"CLI：hulansiao check {target.name} -f json（新程序）",
                measure(
                    partial(
                        run_cli,
                        env,
                        workdir,
                        "check",
                        str(target),
                        "-q",
                        "-f",
                        "json",
                        "-o",
                        str(out),
                    ),
                    runs=runs,
                    warmup=warmup,
                ),
            )
        )
    return rows


def environment() -> str:
    return (
        f"{platform.system()} {platform.machine()}, Python {platform.python_version()}, "
        f"{os.cpu_count()} CPUs"
    )


def markdown_table(rows: list[Row]) -> str:
    lines = ["| Measurement | Runs | Median | Range |", "|---|---:|---:|---:|"]
    for row in rows:
        data = row.as_dict()
        lines.append(
            f"| {row.label_en} | {data['runs']} | {data['median_ms']:.1f} ms "
            f"| {data['min_ms']:.1f}–{data['max_ms']:.1f} ms |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("targets", nargs="*", type=Path, help="files or directories to audit")
    parser.add_argument("--runs", type=int, default=10, help="timed runs per measurement")
    parser.add_argument("--warmup", type=int, default=2, help="untimed runs before timing")
    parser.add_argument("--json", type=Path, help="also write the results to this JSON file")
    parser.add_argument("--mock-upstream", help="base URL of a running Local Mock Upstream")
    args = parser.parse_args()
    if args.runs < 1 or args.warmup < 0:
        parser.error("--runs must be at least 1 and --warmup at least 0")

    with tempfile.TemporaryDirectory(prefix="hulansiao-bench-") as tmp:
        workdir = Path(tmp)
        targets = [path.resolve() for path in args.targets] or default_targets(workdir)
        rows = benchmark(
            targets,
            runs=args.runs,
            warmup=args.warmup,
            workdir=workdir,
            mock_upstream=args.mock_upstream,
        )

    print(markdown_table(rows))
    timed = f"{args.runs} timed run{'s' * (args.runs != 1)}"
    warm = f"{args.warmup} warm-up run{'s' * (args.warmup != 1)}"
    print(f"\n{environment()}; {timed} after {warm}.")
    if args.json:
        payload = {
            "measured_at": datetime.now(UTC).date().isoformat(),
            "environment": environment(),
            "rows": [row.as_dict() for row in rows],
        }
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8")
        print(f"wrote {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
