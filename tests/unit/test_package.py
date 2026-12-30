"""Package metadata stays consistent with pyproject.toml."""

from __future__ import annotations

import tomllib
from pathlib import Path

import hulansiao

ROOT = Path(__file__).resolve().parents[2]


def test_version_matches_pyproject() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert hulansiao.__version__ == project["version"]


def test_package_ships_type_information() -> None:
    assert (Path(hulansiao.__file__).parent / "py.typed").is_file()


def test_sdist_patterns_are_anchored_at_the_project_root() -> None:
    # An unanchored "tests" also matches tests/ inside nested directories such as local git
    # worktrees, which then end up in the source distribution.
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    sdist = pyproject["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert sdist["include"]
    assert [pattern for pattern in sdist["include"] if not pattern.startswith("/")] == []
