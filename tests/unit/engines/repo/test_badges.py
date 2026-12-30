"""Static status badges: README badges whose value is fixed in the image URL."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from hulansiao.core.limits import Limits
from hulansiao.core.models import (
    Basis,
    FileLinesAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Severity,
    Verdict,
)
from hulansiao.engines.repo_forensics.badges import (
    CAP_BADGES,
    STATIC_BADGE_CONFIDENCE,
    badge_findings,
    static_badge,
)
from hulansiao.engines.repo_forensics.gitinfo import read_git_info
from hulansiao.engines.repo_forensics.markdown import Badge, parse_markdown
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.tree import walk_repo
from hulansiao_testkit.repos import write_files

SHIELDS = "https://img.shields.io"


@pytest.mark.parametrize(
    ("alt", "url", "shown"),
    [
        ("build", f"{SHIELDS}/badge/build-passing-brightgreen", "build: passing"),
        ("coverage", f"{SHIELDS}/badge/coverage-100%25-brightgreen.svg", "coverage: 100%"),
        ("tests", f"{SHIELDS}/badge/passing-green", "tests: passing"),
        ("", f"{SHIELDS}/badge/code_quality-A--plus-blue", "code quality: A-plus"),
        ("", f"{SHIELDS}/static/v1?label=CI&message=passing&color=green", "CI: passing"),
        ("build", "https://badgen.net/badge/build/passing/green", "build: passing"),
    ],
)
def test_static_status_badges(alt: str, url: str, shown: str) -> None:
    badge = static_badge(Badge(alt, url, 3))
    assert badge is not None
    assert badge.shown == shown
    assert badge.line == 3


@pytest.mark.parametrize(
    ("alt", "url"),
    [
        ("build", f"{SHIELDS}/github/actions/workflow/status/brambleford/ozzlewick/ci.yml"),
        ("coverage", "https://codecov.io/gh/brambleford/ozzlewick/branch/main/graph/badge.svg"),
        ("license", f"{SHIELDS}/badge/license-MIT-blue"),
        ("python", f"{SHIELDS}/badge/python-3.12-blue"),
        ("PRs", f"{SHIELDS}/badge/PRs-welcome-brightgreen"),
        ("build", f"{SHIELDS}/badge/build"),
        ("", f"{SHIELDS}/badge/Grok_Build-supported-blue"),
        ("build", f"{SHIELDS}/badge/build-v1.2-blue"),
    ],
)
def test_computed_and_non_status_badges_are_left_alone(alt: str, url: str) -> None:
    assert static_badge(Badge(alt, url, 1)) is None


def _findings(root: Path, readme: str) -> list[Finding]:
    write_files(root, {"README.md": readme})
    snap = Snapshot(walk_repo(root, Limits()), read_git_info(root), date(2026, 12, 30), "demo")
    file = snap.readme
    assert file is not None
    return badge_findings(snap, file, parse_markdown(file.lines).badges)


def test_static_badges_are_reported_on_their_line(tmp_path: Path) -> None:
    readme = (
        "# Ozzlewick\n\n"
        f"[![build]({SHIELDS}/badge/build-passing-brightgreen)](#)\n"
        f'<img src="{SHIELDS}/badge/coverage-100%25-brightgreen" alt="coverage">\n'
        f"[![license]({SHIELDS}/badge/license-MIT-blue)](#)\n"
        f"[![ci]({SHIELDS}/github/actions/workflow/status/brambleford/ozzlewick/ci.yml)](#)\n"
    )
    build, coverage = _findings(tmp_path, readme)
    assert build.title == 'README shows a fixed "build: passing" badge'
    assert build.claim.text == 'README badge: "build: passing"'
    assert (build.verdict, build.basis, build.confidence) == (
        Verdict.UNVERIFIED_BOAST,
        Basis.DETERMINISTIC,
        STATIC_BADGE_CONFIDENCE,
    )
    assert (build.claim.impact, build.severity) == (ImpactTier.SUPPORTING_DETAIL, Severity.LOW)
    assert (coverage.claim.impact, coverage.severity) == (
        ImpactTier.QUANTITATIVE_METRIC,
        Severity.MEDIUM,
    )
    assert build.tags == (FindingTag.SELF_INCRIMINATING_BADGE,)
    anchor = build.evidence[0]
    assert isinstance(anchor, FileLinesAnchor)
    assert (anchor.path, anchor.line_start, anchor.line_end) == ("README.md", 3, 3)
    assert anchor.quote is not None
    assert "build-passing" in anchor.quote
    assert build.explanation.startswith(
        'As of 2026-12-30, README.md:3 shows a "build: passing" badge. Badge services compute '
        "build badges from CI runs or reports; this image is static"
    )
    assert build.explanation.endswith("Flag for human review.")


def test_static_badge_findings_are_capped(tmp_path: Path) -> None:
    lines = "".join(f"[![coverage]({SHIELDS}/badge/coverage-9{n}%25-green)](#)\n" for n in range(7))
    assert len(_findings(tmp_path, f"# Ozzlewick\n\n{lines}")) == CAP_BADGES
