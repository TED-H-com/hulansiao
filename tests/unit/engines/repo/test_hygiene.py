"""Hygiene findings: each check reports presence as VERIFIED and absence as a small boast."""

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
    TextSpanAnchor,
    Verdict,
)
from hulansiao.engines.repo_forensics.gitinfo import read_git_info
from hulansiao.engines.repo_forensics.hygiene import (
    declares_dependencies,
    hygiene_findings,
    licence_kind,
)
from hulansiao.engines.repo_forensics.snapshot import LISTING_DOCUMENT, Snapshot
from hulansiao.engines.repo_forensics.tree import RepoFile, walk_repo
from hulansiao_testkit.repos import commit_all, git_available, make_repo, write_files

MIT = (
    "MIT License\n\nCopyright (c) 2026 Brambleford Dynamics Ltd.\n\n"
    "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
)
README_FULL = (
    "# Ledgerly\n\nLedger tools.\n\n## Installation\n\n```\npip install ledgerly\n```\n\n"
    "## Usage\n\nRun it.\n"
)


def _snapshot(root: Path) -> Snapshot:
    return Snapshot(walk_repo(root, Limits()), read_git_info(root), date(2026, 12, 30), "demo")


def _by_check(root: Path) -> dict[str, Finding]:
    findings = hygiene_findings(_snapshot(root))
    assert all(FindingTag.HYGIENE in f.tags and f.basis is Basis.DETERMINISTIC for f in findings)
    return {f.detector.removeprefix("repo.hygiene."): f for f in findings}


def _file_anchor(finding: Finding) -> FileLinesAnchor:
    anchor = finding.evidence[0]
    assert isinstance(anchor, FileLinesAnchor)
    return anchor


def test_bare_tree_reports_every_absence(tmp_path: Path) -> None:
    write_files(tmp_path, {"main.py": "print('hi')\n"})
    found = _by_check(tmp_path)
    assert set(found) == {"licence", "tests", "ci", "readme"}
    for finding in found.values():
        assert finding.verdict is Verdict.UNVERIFIED_BOAST
        anchor = finding.evidence[0]
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.document == LISTING_DOCUMENT
        assert anchor.quote == "main.py"
        assert "2026-12-30" in finding.explanation
    assert found["readme"].claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert found["tests"].claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert found["licence"].claim.impact is ImpactTier.BACKGROUND_TRIVIA


def test_well_kept_tree_is_verified(tmp_path: Path) -> None:
    write_files(
        tmp_path,
        {
            "LICENSE": MIT,
            "README.md": README_FULL,
            "pyproject.toml": '[project]\nname = "ledgerly"\ndependencies = ["pyyaml>=6"]\n',
            "uv.lock": "version = 1\n",
            "src/ledgerly/__init__.py": "",
            "tests/test_ledger.py": (
                "import ledgerly\n\n\ndef test_import():\n    assert ledgerly\n"
            ),
            ".github/workflows/ci.yml": "name: CI\non: [push]\n",
        },
    )
    found = _by_check(tmp_path)
    assert {k: f.verdict for k, f in found.items()} == dict.fromkeys(
        ("licence", "tests", "ci", "lockfile", "readme"), Verdict.VERIFIED
    )
    assert found["licence"].title == "Licence file present (MIT)"
    assert _file_anchor(found["licence"]).path == "LICENSE"
    assert _file_anchor(found["tests"]).path == "tests/test_ledger.py"
    assert _file_anchor(found["tests"]).line_start == 4
    assert found["ci"].title == "CI configuration present (GitHub Actions)"
    assert found["lockfile"].title == "Dependencies locked (uv.lock)"
    assert [a.line_start for a in found["readme"].evidence if isinstance(a, FileLinesAnchor)] == [
        5,
        11,
    ]


def test_licence_field_in_manifest(tmp_path: Path) -> None:
    write_files(tmp_path, {"package.json": '{\n  "name": "x",\n  "license": "Apache-2.0"\n}\n'})
    finding = _by_check(tmp_path)["licence"]
    assert finding.verdict is Verdict.VERIFIED
    assert _file_anchor(finding).line_start == 3


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (MIT, "MIT"),
        ("GNU AFFERO GENERAL PUBLIC LICENSE\nVersion 3", "AGPL"),
        ("GNU LESSER GENERAL PUBLIC LICENSE", "LGPL"),
        ("GNU GENERAL PUBLIC LICENSE\n Version 2", "GPL"),
        ("Apache License\nVersion 2.0, January 2004", "Apache-2.0"),
        ("Redistribution and use in source and binary forms, with or without", "BSD"),
        ("All rights reserved by Brambleford Dynamics Ltd.", ""),
    ],
)
def test_licence_kind(text: str, kind: str) -> None:
    assert licence_kind(text) == kind


def test_auxiliary_tests_do_not_count(tmp_path: Path) -> None:
    write_files(tmp_path, {"app.py": "x = 1\n", "examples/test_demo.py": "def test_x(): pass\n"})
    assert _by_check(tmp_path)["tests"].verdict is Verdict.UNVERIFIED_BOAST


def test_missing_lockfiles_anchor_the_dependency_lines(tmp_path: Path) -> None:
    write_files(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "a"\ndependencies = ["httpx"]\n',
            "setup.py": "from setuptools import setup\nsetup(install_requires=['httpx'])\n",
            "web/package.json": '{\n  "name": "web",\n  "dependencies": {"vite": "^6.0.0"}\n}\n',
            "docs/example/package.json": '{"dependencies": {"left-pad": "1"}}\n',
        },
    )
    finding = _by_check(tmp_path)["lockfile"]
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    anchors = [(a.path, a.line_start) for a in finding.evidence if isinstance(a, FileLinesAnchor)]
    assert anchors == [("pyproject.toml", 3), ("web/package.json", 3)]
    assert finding.title == "No lockfile for 2 dependency manifests"
    assert finding.explanation.startswith("pyproject.toml, web/package.json declare dependencies")


def test_lockfile_in_parent_and_pinned_requirements(tmp_path: Path) -> None:
    write_files(
        tmp_path,
        {
            "package-lock.json": "{}\n",
            "web/package.json": '{"dependencies": {"vite": "^6.0.0"}}\n',
            "setup.py": "setup(install_requires=['httpx'])\n",
            "requirements.txt": "# pinned\nhttpx==0.28.1\nanyio==4.8.0 ; python_version>'3'\n",
        },
    )
    finding = _by_check(tmp_path)["lockfile"]
    assert finding.verdict is Verdict.VERIFIED


def test_manifests_without_dependencies_need_no_lockfile(tmp_path: Path) -> None:
    write_files(tmp_path, {"pyproject.toml": '[project]\nname = "a"\n', "package.json": "{}\n"})
    assert "lockfile" not in _by_check(tmp_path)


def test_declares_dependencies_parses_manifests() -> None:
    def manifest(name: str, text: str) -> RepoFile:
        return RepoFile(name, len(text), data=text.encode())

    assert declares_dependencies(manifest("pyproject.toml", "[tool.poetry.dependencies]\nx = 1\n"))
    assert not declares_dependencies(
        manifest("pyproject.toml", '[tool.poetry.dependencies]\npython = "^3.12"\n')
    )
    assert declares_dependencies(manifest("pyproject.toml", "not [ toml"))
    assert declares_dependencies(manifest("package.json", "{broken"))
    assert not declares_dependencies(manifest("package.json", "[]"))
    assert declares_dependencies(manifest("go.mod", "module x\n\nrequire example.invalid/y v1\n"))
    assert declares_dependencies(RepoFile("Cargo.toml", 10))


def test_readme_without_usage(tmp_path: Path) -> None:
    write_files(tmp_path, {"README.md": "# Ledgerly\n\n```bash\npip install ledgerly\n```\n"})
    finding = _by_check(tmp_path)["readme"]
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.title == "README has no usage section"
    assert _file_anchor(finding).line_start == 1


@pytest.mark.skipif(not git_available(), reason="git is not installed")
def test_history_depth(tmp_path: Path) -> None:
    short = tmp_path / "short"
    make_repo(short, {"a.py": "x = 1\n"}, when="2026-03-02T09:00:00+00:00")
    write_files(short, {"b.py": "y = 2\n"})
    commit_all(short, "Second", when="2026-03-20T09:00:00+00:00")
    finding = _by_check(short)["history"]
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.title == "Short visible history (2 commits over 18 days)"
    anchor = finding.evidence[0]
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.quote.splitlines()[0].endswith("2026-03-20 Second")

    deep = tmp_path / "deep"
    make_repo(deep, {"f0.py": "0\n"}, when="2026-01-01T09:00:00+00:00")
    for day in range(1, 10):
        write_files(deep, {f"f{day}.py": f"{day}\n"})
        commit_all(deep, f"Step {day}", when=f"2026-01-{day * 3:02}T09:00:00+00:00")
    finding = _by_check(deep)["history"]
    assert finding.verdict is Verdict.VERIFIED
    assert finding.title == "Development history visible (10 commits over 26 days)"


@pytest.mark.skipif(not git_available(), reason="git is not installed")
def test_history_of_one_commit_or_one_day(tmp_path: Path) -> None:
    one = tmp_path / "one"
    make_repo(one, {"a.py": "x = 1\n"}, when="2026-03-02T09:00:00+00:00")
    finding = _by_check(one)["history"]
    assert finding.title == "Short visible history (1 commit)"
    assert finding.explanation.startswith(
        "git log shows 1 commit, dated 2026-03-02 (audit date 2026-12-30)."
    )

    day = tmp_path / "day"
    make_repo(day, {"a.py": "x = 1\n"}, when="2026-03-02T09:00:00+00:00")
    write_files(day, {"b.py": "y = 2\n"})
    commit_all(day, "Second", when="2026-03-02T17:00:00+00:00")
    finding = _by_check(day)["history"]
    assert finding.title == "Short visible history (2 commits on one day)"
    assert finding.explanation.startswith(
        "git log shows 2 commits, all dated 2026-03-02 (audit date 2026-12-30)."
    )


@pytest.mark.skipif(not git_available(), reason="git is not installed")
def test_anchors_carry_the_commit_only_for_unchanged_files(tmp_path: Path) -> None:
    head = make_repo(tmp_path, {"LICENSE": MIT, "tests/test_a.py": "def test_a():\n    pass\n"})
    found = _by_check(tmp_path)
    assert _file_anchor(found["licence"]).commit == head
    write_files(tmp_path, {"LICENSE": MIT + "\nedited\n"})
    assert _file_anchor(_by_check(tmp_path)["licence"]).commit is None
