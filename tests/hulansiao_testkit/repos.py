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
