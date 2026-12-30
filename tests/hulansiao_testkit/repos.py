"""Build real git repositories for tests with a fixed, fictional identity and fixed dates.

Commits are reproducible: the same files, messages and dates always give the same hashes,
because git runs with no system or global config, a fixed author and committer, no signing,
and the sha1 object format.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path
from typing import Final

AUTHOR_NAME: Final = "Mira Fenwick"
AUTHOR_EMAIL: Final = "mira.fenwick@brambleford.example"


def git_env(when: str = "2026-03-02T09:00:00+00:00") -> dict[str, str]:
    """Environment for deterministic git commands (fictional identity, fixed clock)."""
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": os.devnull,
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": AUTHOR_NAME,
        "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL,
        "GIT_COMMITTER_NAME": AUTHOR_NAME,
        "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL,
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
    }


def git(cwd: Path, *args: str, when: str = "2026-03-02T09:00:00+00:00") -> str:
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
        cwd=cwd,
        env=git_env(when),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def git_available() -> bool:
    return shutil.which("git") is not None


def write_files(root: Path, files: Mapping[str, str | bytes]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8", newline="\n")


def init_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "--quiet", "--initial-branch=main", "--object-format=sha1")


def commit_all(root: Path, message: str, *, when: str) -> str:
    """Stage everything and commit it at the given ISO date; returns the commit hash."""
    git(root, "add", "--all")
    git(root, "commit", "--quiet", "--no-verify", "-m", message, when=when)
    return git(root, "rev-parse", "HEAD")


def make_repo(
    root: Path,
    files: Mapping[str, str | bytes],
    *,
    message: str = "Initial commit",
    when: str = "2026-03-02T09:00:00+00:00",
) -> str:
    """Create a one-commit repository at root; returns the commit hash."""
    init_repo(root)
    write_files(root, files)
    return commit_all(root, message, when=when)


def bare_clone(source: Path, dest: Path) -> Path:
    """A bare copy of source that serves partial clones (uploadpack.allowFilter)."""
    git(source.parent, "clone", "--quiet", "--bare", str(source), str(dest))
    git(dest, "config", "uploadpack.allowFilter", "true")
    return dest


# --------------------------------------------------------------------------- fixture 3

#: Fixture 3, the fictional Ozzlewick repository by the fictional Brambleford Dynamics Ltd.
VAPORWARE_TEMPLATE: Final = (
    Path(__file__).resolve().parent.parent / "fixtures" / "vaporware_repo" / "template"
)
_STATIC_BADGES: Final = (
    "[![build](https://img.shields.io/badge/build-passing-brightgreen)](#)\n"
    "[![coverage](https://img.shields.io/badge/coverage-100%25-brightgreen)](#)\n"
)
_LIVE_BADGES: Final = (
    "[![CI](https://github.com/brambleford/ozzlewick/actions/workflows/ci.yml/badge.svg)]"
    "(https://github.com/brambleford/ozzlewick/actions)\n"
    "[![coverage](https://codecov.io/gh/brambleford/ozzlewick/branch/main/graph/badge.svg)]"
    "(https://codecov.io/gh/brambleford/ozzlewick)\n"
)
#: (ISO date, message, paths added) per commit.
type History = tuple[tuple[str, str, tuple[str, ...]], ...]
#: The template's commits: three over four days.
_VAPORWARE_HISTORY: Final[History] = (
    (
        "2026-03-02T09:00:00+00:00",
        "Initial commit",
        ("README.md", "pyproject.toml", "ozzlewick/__init__.py"),
    ),
    ("2026-03-04T16:20:00+00:00", "Add the multi-agent engine", ("ozzlewick",)),
    ("2026-03-06T11:45:00+00:00", "Add CI and tests", (".github", "tests")),
)
_HONEST_HISTORY: Final[History] = (
    (
        "2026-01-05T09:00:00+00:00",
        "Initial commit",
        ("README.md", "pyproject.toml", "LICENSE", "uv.lock", "ozzlewick/__init__.py"),
    ),
    (
        "2026-01-12T09:00:00+00:00",
        "Add the orchestrator, agents and market analysis",
        ("ozzlewick",),
    ),
    ("2026-01-19T09:00:00+00:00", "Add tests and CI", (".github", "tests")),
)
#: Weekly releases after the honest history, each recorded in CHANGELOG.md.
_HONEST_RELEASES: Final = 10
_MIT: Final = """\
MIT License

Copyright (c) 2026 Brambleford Dynamics Ltd.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
#: The honest Ozzlewick: the same README sentences, backed by working, tested code.
HONEST_OZZLEWICK: Final[Mapping[str, str]] = {
    "LICENSE": _MIT,
    "uv.lock": (
        'version = 1\nrequires-python = ">=3.11"\n\n[[package]]\nname = "ozzlewick"\n'
        'version = "0.4.0"\nsource = { editable = "." }\n'
    ),
    "ozzlewick/agents/orchestrator.py": '''\
"""Routes tasks to the best agent."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Agent:
    name: str
    skills: frozenset[str]

    def score(self, task: str) -> int:
        return sum(1 for word in task.split() if word in self.skills)

    def run(self, task: str) -> str:
        return f"{self.name} handled {task}"


class Orchestrator:
    def __init__(self, agents: Sequence[Agent]) -> None:
        self.agents = list(agents)

    def dispatch(self, task: str) -> str:
        best = max(self.agents, key=lambda agent: agent.score(task))
        return best.run(task)

    def plan(self, goal: str) -> list[str]:
        return [step.strip() for step in goal.split(";") if step.strip()]
''',
    "ozzlewick/engine.py": '''\
"""Runs tasks through the orchestrator."""

from ozzlewick.agents.orchestrator import Agent, Orchestrator

AGENTS = (
    Agent("rebalancer", frozenset({"rebalance", "portfolio"})),
    Agent("analyst", frozenset({"analyze", "market"})),
)


class Engine:
    def __init__(self) -> None:
        self.orchestrator = Orchestrator(AGENTS)

    def run_task(self, task: str) -> str:
        return self.orchestrator.dispatch(task)
''',
    "ozzlewick/market.py": '''\
"""Market analysis: a moving-average signal and the mean daily price move."""

from statistics import fmean


def analyze_market(ticker: str, prices: list[float]) -> dict[str, object]:
    recent, overall = fmean(prices[-3:]), fmean(prices)
    return {"ticker": ticker, "signal": "buy" if recent > overall else "sell", "mean": overall}


def predict_price_move(prices: list[float]) -> float:
    if len(prices) < 2:
        return 0.0
    return fmean(later - earlier for earlier, later in zip(prices, prices[1:]))
''',
    "ozzlewick/cli.py": '''\
"""Command line entry point for Ozzlewick."""

import sys

from ozzlewick.engine import Engine
from ozzlewick.market import analyze_market, predict_price_move


def main() -> None:
    ticker = sys.argv[1] if len(sys.argv) > 1 else "BRMB"
    prices = [float(price) for price in sys.argv[2:]] or [1.0]
    print(analyze_market(ticker, prices), predict_price_move(prices))
    print(Engine().run_task(f"rebalance {ticker}"))


if __name__ == "__main__":
    main()
''',
    "tests/test_engine.py": """\
from ozzlewick.agents.orchestrator import Agent, Orchestrator
from ozzlewick.engine import Engine
from ozzlewick.market import analyze_market, predict_price_move


def test_dispatch_picks_the_most_skilled_agent():
    agents = [Agent("a", frozenset({"rebalance"})), Agent("b", frozenset({"market"}))]
    assert Orchestrator(agents).dispatch("market close") == "b handled market close"


def test_engine_runs_tasks():
    assert Engine().run_task("rebalance BRMB") == "rebalancer handled rebalance BRMB"


def test_market_signal_and_prediction():
    assert analyze_market("BRMB", [1.0, 2.0, 3.0, 4.0])["signal"] == "buy"
    assert predict_price_move([1.0, 2.0, 4.0]) == 1.5
""",
    ".github/workflows/ci.yml": """\
name: CI

on: [push, pull_request]

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - run: uv sync --frozen
      - run: uv run --frozen pytest -q
""",
}


def ozzlewick_repo(dest: Path, *, honest: bool = False) -> Path:
    """Fixture 3 as a git repository at dest; returns dest.

    The README promises an enterprise multi-agent engine. Behind it: an agents package that
    no entry point reaches, whose orchestrator methods are stubs; market analysis that returns
    hard-coded records; an engine that sleeps and returns a fixed result; a test that patches
    the method it tests and one that asserts True; CI that only echoes or ignores test failures;
    static build and coverage badges; no licence, no lockfile, three commits over four days.

    honest=True builds the same project done properly: the same README sentences backed by
    working, tested, reachable code, live badges, a licence, a lockfile, CI that fails when the
    tests fail and thirteen commits over twelve weeks.
    """
    shutil.copytree(VAPORWARE_TEMPLATE, dest, ignore=shutil.ignore_patterns("__pycache__"))
    history: History = _VAPORWARE_HISTORY
    if honest:
        readme = (dest / "README.md").read_text(encoding="utf-8")
        if _STATIC_BADGES not in readme:
            raise RuntimeError("fixture 3 README no longer has the static badges to replace")
        live = readme.replace(_STATIC_BADGES, _LIVE_BADGES)
        write_files(dest, {**HONEST_OZZLEWICK, "README.md": live})
        history = _HONEST_HISTORY
    init_repo(dest)
    for when, message, paths in history:
        git(dest, "add", "--", *paths)
        git(dest, "commit", "--quiet", "--no-verify", "-m", message, when=when)
    if honest:
        for release in range(1, _HONEST_RELEASES + 1):
            day = date(2026, 1, 19) + timedelta(weeks=release)
            write_files(dest, {"CHANGELOG.md": _changelog(release)})
            commit_all(dest, f"Release 0.{release}.0", when=f"{day.isoformat()}T09:00:00+00:00")
    leftover = git(dest, "status", "--porcelain")
    if leftover:
        raise RuntimeError(f"fixture 3 files outside its history: {leftover}")
    return dest


def _changelog(latest: int) -> str:
    entries = [f"## 0.{n}.0\n\n- Maintenance release {n}.\n" for n in range(latest, 0, -1)]
    return "# Changelog\n\n" + "\n".join(entries)
