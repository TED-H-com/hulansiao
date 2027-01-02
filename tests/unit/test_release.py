"""Keep the installed version and all user-facing install commands on the same release."""

from __future__ import annotations

import os
import re
import tomllib
from importlib.metadata import version
from pathlib import Path

import pytest

from hulansiao import __version__

ROOT = Path(__file__).resolve().parents[2]
TAG = f"v{__version__}"
REPO = "https://github.com/TED-H-com/hulansiao"


def test_package_versions_and_release_tag_agree() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    packages = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))["package"]
    locked = [p["version"] for p in packages if p["name"] == project["name"]]
    assert locked == [__version__]
    assert version(project["name"]) == project["version"] == __version__
    if os.getenv("GITHUB_REF_TYPE") == "tag":
        assert os.environ["GITHUB_REF_NAME"] == TAG


def test_changelog_starts_with_current_release() -> None:
    log = (ROOT / "CHANGELOG.md").read_text("utf-8")
    sections = re.findall(r"^## \[([\d.]+)\] - \d{4}-\d{2}-\d{2}$", log, re.MULTILINE)
    assert sections[0] == __version__
    assert f"[Unreleased]: {REPO}/compare/{TAG}...HEAD" in log


@pytest.mark.parametrize(
    "filename",
    ["README.md", "README.zh-TW.md", "skills/hulansiao/SKILL.md", "site/index.html"],
)
def test_install_examples_use_the_release(filename: str) -> None:
    text = (ROOT / filename).read_text("utf-8")
    source = f"git+{REPO}"
    refs = re.findall(re.escape(source) + r'([^\s"<`)]*)', text)
    assert set(refs) == {f"@{TAG}"}
    if filename != "skills/hulansiao/SKILL.md":
        assert f"{REPO}/releases/tag/{TAG}" in text
        assert f"uv tool install {source}@{TAG}" in text
    if filename == "site/index.html":
        assert f"{REPO}.git#{TAG}" in text
        assert f"raw.githubusercontent.com/TED-H-com/hulansiao/{TAG}/scripts/install.sh" in text
