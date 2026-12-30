"""Repository hygiene: licence, tests, CI, lockfiles, README sections and visible history.

Small deterministic observations weighted as supporting detail or background trivia, so they
inform the score without outweighing the claim checks. Items that are present are recorded as
VERIFIED, which keeps them in the score's denominator.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.engines.base import make_finding
from hulansiao.engines.repo_forensics.layout import (
    ci_system,
    is_auxiliary,
    is_licence,
    is_test_path,
)
from hulansiao.engines.repo_forensics.markdown import parse_markdown
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.tree import RepoFile
from hulansiao.engines.repo_forensics.wording import agree, counted

MIN_HISTORY_COMMITS: Final = 10
MIN_HISTORY_DAYS: Final = 14
MAX_ANCHORS: Final = 5

_KNOWN_LICENCES: Final = (
    ("AGPL", "gnu affero general public license"),
    ("LGPL", "gnu lesser general public license"),
    ("GPL", "gnu general public license"),
    ("Apache-2.0", "apache license"),
    ("MPL-2.0", "mozilla public license"),
    ("MIT", "permission is hereby granted, free of charge"),
    ("BSD", "redistribution and use in source and binary forms"),
    ("ISC", "permission to use, copy, modify, and/or distribute this software"),
    ("Unlicense", "this is free and unencumbered software"),
)
_LICENCE_FIELD: Final = {
    "pyproject.toml": re.compile(r"^\s*license(?:-files)?\s*="),
    "package.json": re.compile(r'^\s*"license"\s*:\s*"[^"]+"'),
    "Cargo.toml": re.compile(r"^\s*license(?:-file)?\s*="),
    "setup.cfg": re.compile(r"^\s*license(?:_files?)?\s*="),
    "setup.py": re.compile(r"\blicense\s*=\s*['\"]"),
}
_TEST_DEFINITION = re.compile(
    r"^\s*(?:async\s+)?def\s+test|^\s*(?:it|test|describe)\s*\(|^\s*func\s+Test|@Test\b"
    r"|^\s*class\s+Test"
)
_INSTALL_HEADING = re.compile(
    r"install|setup|set up|getting started|get started|quick ?start|requirements|"
    r"prerequisites|安裝|安装|快速開始|快速开始|環境",
    re.IGNORECASE,
)
_USAGE_HEADING = re.compile(
    r"usage|example|how to use|quick ?start|getting started|tutorial|run|cli|api|"
    r"使用|用法|範例|示例|教學",
    re.IGNORECASE,
)
_INSTALL_COMMAND = re.compile(
    r"\b(?:pip3?|pipx|uv|poetry|conda|npm|yarn|pnpm|bun|cargo|go|gem|brew|composer|"
    r"docker)\s+(?:install|add|i|sync|get|pull|run)\b|\bgit\s+clone\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Ecosystem:
    name: str
    manifests: tuple[str, ...]
    locks: tuple[str, ...]


_ECOSYSTEMS: Final = (
    _Ecosystem(
        "Python",
        ("pyproject.toml", "setup.py", "setup.cfg", "Pipfile"),
        ("uv.lock", "poetry.lock", "Pipfile.lock", "pdm.lock", "pylock.toml", "requirements.lock"),
    ),
    _Ecosystem(
        "JavaScript",
        ("package.json",),
        (
            "package-lock.json",
            "npm-shrinkwrap.json",
            "yarn.lock",
            "pnpm-lock.yaml",
            "bun.lockb",
            "bun.lock",
            "deno.lock",
        ),
    ),
    _Ecosystem("Rust", ("Cargo.toml",), ("Cargo.lock",)),
    _Ecosystem("Go", ("go.mod",), ("go.sum",)),
    _Ecosystem("Ruby", ("Gemfile",), ("Gemfile.lock",)),
    _Ecosystem("PHP", ("composer.json",), ("composer.lock",)),
    _Ecosystem("Dart", ("pubspec.yaml",), ("pubspec.lock",)),
    _Ecosystem("Elixir", ("mix.exs",), ("mix.lock",)),
)
_DEPENDENCY_LINE: Final = re.compile(
    r"dependencies|install_requires|\[packages\]|^\s*require\b|^\s*gem\s|\bdeps\b|"
    r'"require"\s*:',
    re.IGNORECASE,
)
_PINNED_REQUIREMENT = re.compile(r"^[A-Za-z0-9._\-\[\],]+\s*===?\s*[^\s;]+|^--hash")


def hygiene_findings(snap: Snapshot) -> list[Finding]:
    checks: tuple[Callable[[Snapshot], list[Finding]], ...] = (
        _licence,
        _tests,
        _ci,
        _lockfiles,
        _readme,
        _history,
    )
    return [finding for check in checks for finding in check(snap)]


def _finding(
    *,
    check: str,
    title: str,
    claim: str,
    present: bool,
    impact: ImpactTier,
    explanation: str,
    evidence: Sequence[EvidenceAnchor],
    confidence: float = 0.9,
    trace: dict[str, JsonValue] | None = None,
) -> Finding:
    return make_finding(
        engine=EngineId.REPO,
        detector=f"repo.hygiene.{check}",
        title=title,
        claim_text=claim,
        impact=impact,
        verdict=Verdict.VERIFIED if present else Verdict.UNVERIFIED_BOAST,
        basis=Basis.DETERMINISTIC,
        confidence=confidence,
        explanation=explanation,
        evidence=evidence,
        tags=(FindingTag.HYGIENE,),
        trace=trace,
        key=check,
    )


# --------------------------------------------------------------------------- licence


def _licence(snap: Snapshot) -> list[Finding]:
    claim = "The repository states licence terms for reuse"
    files = [f for f in snap.tree.files if is_licence(f.path)]
    for file in files:
        if file.data is None or not file.text.strip():
            continue
        kind = licence_kind(file.text)
        first = next((n for n, line in enumerate(file.lines, 1) if line.strip()), 1)
        return [
            _finding(
                check="licence",
                title=f"Licence file present ({kind})" if kind else "Licence file present",
                claim=claim,
                present=True,
                impact=ImpactTier.BACKGROUND_TRIVIA,
                explanation=f"{file.path} states the licence terms.",
                evidence=[snap.anchor(file, first)],
                confidence=0.95,
            )
        ]
    for name, pattern in _LICENCE_FIELD.items():
        manifest = snap.tree.get(name)
        if manifest is None or manifest.data is None:
            continue
        for number, line in enumerate(manifest.lines, 1):
            if pattern.search(line):
                return [
                    _finding(
                        check="licence",
                        title="Licence declared in the package manifest",
                        claim=claim,
                        present=True,
                        impact=ImpactTier.BACKGROUND_TRIVIA,
                        explanation=f"{name} declares a licence; no separate licence file.",
                        evidence=[snap.anchor(manifest, number)],
                    )
                ]
    return [
        _finding(
            check="licence",
            title="No licence found",
            claim=claim,
            present=False,
            impact=ImpactTier.BACKGROUND_TRIVIA,
            explanation=(
                "No LICENSE, LICENCE, COPYING or UNLICENSE file at the repository root and no "
                f"licence field in its package manifests as of {snap.as_of}. Reuse rights are "
                "unclear; flagged for human review."
            ),
            evidence=[snap.listing_anchor()],
        )
    ]


def licence_kind(text: str) -> str:
    """A short licence family name recognised from the licence text, or ""."""
    head = " ".join(text[:6000].lower().split())
    return next((name for name, marker in _KNOWN_LICENCES if marker in head), "")


# --------------------------------------------------------------------------- tests and CI


def _tests(snap: Snapshot) -> list[Finding]:
    claim = "The code comes with automated tests"
    tests = [f for f in snap.tree.files if is_test_path(f.path) and not is_auxiliary(f.path)]
    if not tests:
        return [
            _finding(
                check="tests",
                title="No automated tests found",
                claim=claim,
                present=False,
                impact=ImpactTier.SUPPORTING_DETAIL,
                explanation=(
                    "No test files (tests/ or __tests__/ directories, test_*.py, *_test.py, "
                    f"*.test.js, *.spec.ts and similar) were found as of {snap.as_of}."
                ),
                evidence=[snap.listing_anchor()],
            )
        ]
    readable = [f for f in tests if f.data is not None]
    first = readable[0] if readable else tests[0]
    line = next((n for n, text in enumerate(first.lines, 1) if _TEST_DEFINITION.search(text)), 1)
    return [
        _finding(
            check="tests",
            title=f"Automated tests present ({counted(len(tests), 'file')})",
            claim=claim,
            present=True,
            impact=ImpactTier.SUPPORTING_DETAIL,
            explanation=(
                f"Found {counted(len(tests), 'test file')}, for example {first.path}. Whether "
                "the tests exercise the real code is checked separately."
            ),
            evidence=[snap.anchor(first, line)],
            trace={"test_files": [f.path for f in tests[:50]]},
        )
    ]


def _ci(snap: Snapshot) -> list[Finding]:
    claim = "Changes are checked by continuous integration"
    configs = [(f, system) for f in snap.tree.files if (system := ci_system(f.path))]
    if not configs:
        return [
            _finding(
                check="ci",
                title="No CI configuration found",
                claim=claim,
                present=False,
                impact=ImpactTier.BACKGROUND_TRIVIA,
                explanation=(
                    "No GitHub Actions workflow, .gitlab-ci.yml or other CI configuration was "
                    f"found as of {snap.as_of}."
                ),
                evidence=[snap.listing_anchor()],
            )
        ]
    systems = sorted({system for _, system in configs})
    file = configs[0][0]
    first = next((n for n, line in enumerate(file.lines, 1) if line.strip()), 1)
    return [
        _finding(
            check="ci",
            title=f"CI configuration present ({', '.join(systems)})",
            claim=claim,
            present=True,
            impact=ImpactTier.BACKGROUND_TRIVIA,
            explanation=(
                f"Found {counted(len(configs), 'CI configuration file')}. Whether the jobs can "
                "fail is checked separately."
            ),
            evidence=[snap.anchor(file, first)],
            trace={"ci_files": [f.path for f, _ in configs[:20]]},
        )
    ]


# --------------------------------------------------------------------------- lockfiles


def _lockfiles(snap: Snapshot) -> list[Finding]:
    claim = "Dependency versions are locked for reproducible installs"
    paths = {f.path for f in snap.tree.files}
    missing: list[tuple[RepoFile, int]] = []
    locked: list[str] = []
    seen: set[tuple[str, str]] = set()
    for file in snap.tree.files:
        ecosystem = _ecosystem_of(file.name)
        if ecosystem is None or is_auxiliary(file.path) or is_test_path(file.path):
            continue
        if (file.directory, ecosystem.name) in seen or not declares_dependencies(file):
            continue
        seen.add((file.directory, ecosystem.name))
        lock = _find_lock(file.directory, ecosystem, paths, snap)
        if lock:
            locked.append(lock)
            continue
        line = next((n for n, t in enumerate(file.lines, 1) if _DEPENDENCY_LINE.search(t)), 1)
        missing.append((file, line))
    if missing:
        shown = missing[:MAX_ANCHORS]
        names = ", ".join(f.path for f, _ in shown)
        if len(missing) > len(shown):
            names += f" and {len(missing) - len(shown)} more"
        count = len(missing)
        return [
            _finding(
                check="lockfile",
                title=f"No lockfile for {counted(count, 'dependency manifest')}",
                claim=claim,
                present=False,
                impact=ImpactTier.BACKGROUND_TRIVIA,
                explanation=(
                    f"{names} {agree(count, 'declares', 'declare')} dependencies, but no lockfile "
                    "(uv.lock, poetry.lock, package-lock.json, yarn.lock, Cargo.lock and similar) "
                    "or fully pinned requirements file was found next to "
                    f"{agree(count, 'it', 'them')} as of {snap.as_of}."
                ),
                evidence=[snap.anchor(f, line) for f, line in shown],
            )
        ]
    if not locked:
        return []
    lock_file = snap.tree.get(locked[0])
    evidence: list[EvidenceAnchor] = (
        [snap.anchor(lock_file, 1)] if lock_file is not None else [snap.listing_anchor()]
    )
    return [
        _finding(
            check="lockfile",
            title=f"Dependencies locked ({locked[0]})",
            claim=claim,
            present=True,
            impact=ImpactTier.BACKGROUND_TRIVIA,
            explanation=f"Every dependency manifest has a lockfile, for example {locked[0]}.",
            evidence=evidence,
        )
    ]


def _ecosystem_of(name: str) -> _Ecosystem | None:
    return next((e for e in _ECOSYSTEMS if name in e.manifests), None)


def _find_lock(directory: str, ecosystem: _Ecosystem, paths: set[str], snap: Snapshot) -> str:
    """The nearest lockfile in the manifest's directory or one of its parents."""
    parts = directory.split("/") if directory else []
    while True:
        prefix = "/".join(parts) + "/" if parts else ""
        for lock in ecosystem.locks:
            if prefix + lock in paths:
                return prefix + lock
        if ecosystem.name == "Python":
            pinned = _pinned_requirements(prefix, paths, snap)
            if pinned:
                return pinned
        if not parts:
            return ""
        parts.pop()


def _pinned_requirements(prefix: str, paths: set[str], snap: Snapshot) -> str:
    for path in sorted(paths):
        name = path[len(prefix) :]
        if not path.startswith(prefix) or "/" in name:
            continue
        if not (name.startswith("requirements") and name.endswith((".txt", ".lock"))):
            continue
        file = snap.tree.get(path)
        if file is None or file.data is None:
            continue
        entries = [
            line.split("#", 1)[0].strip()
            for line in file.lines
            if line.strip() and not line.lstrip().startswith(("#", "-r ", "-c ", "--index"))
        ]
        entries = [e for e in entries if e]
        if entries and all(_PINNED_REQUIREMENT.match(e) for e in entries):
            return path
    return ""


def declares_dependencies(manifest: RepoFile) -> bool:
    """True when the manifest lists third-party dependencies (unparseable counts as yes)."""
    if manifest.data is None:
        return True
    if manifest.name == "pyproject.toml":
        return _pyproject_has_dependencies(manifest.text)
    if manifest.name in ("package.json", "composer.json"):
        try:
            data = json.loads(manifest.text)
        except ValueError:
            return True
        if not isinstance(data, dict):
            return False
        keys: tuple[str, ...] = (
            "dependencies",
            "devDependencies",
            "peerDependencies",
            "optionalDependencies",
        )
        keys += ("require",) if manifest.name == "composer.json" else ()
        return any(isinstance(data.get(k), dict) and data[k] for k in keys)
    return any(_DEPENDENCY_LINE.search(line) for line in manifest.lines)


def _pyproject_has_dependencies(text: str) -> bool:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return True
    project = data.get("project", {})
    if isinstance(project, dict) and (
        project.get("dependencies") or project.get("optional-dependencies")
    ):
        return True
    if data.get("dependency-groups"):
        return True
    tool = data.get("tool", {})
    poetry = tool.get("poetry", {}) if isinstance(tool, dict) else {}
    deps = poetry.get("dependencies", {}) if isinstance(poetry, dict) else {}
    return isinstance(deps, dict) and any(k != "python" for k in deps)


# --------------------------------------------------------------------------- README


def _readme(snap: Snapshot) -> list[Finding]:
    readme = snap.readme
    if readme is None:
        return [
            _finding(
                check="readme",
                title="No README at the repository root",
                claim="The repository explains what it is and how to use it",
                present=False,
                impact=ImpactTier.SUPPORTING_DETAIL,
                explanation=f"No README file was found at the repository root as of {snap.as_of}.",
                evidence=[snap.listing_anchor()],
                confidence=0.95,
            )
        ]
    doc = parse_markdown(readme.lines, rst=readme.suffix == ".rst")
    install = next((h for h in doc.headings if _INSTALL_HEADING.search(h.text)), None)
    usage = next((h for h in doc.headings if _USAGE_HEADING.search(h.text)), None)
    install_line = install.line_start if install else 0
    if not install_line:
        fence = next((f for f in doc.fences if _INSTALL_COMMAND.search(f.body)), None)
        install_line = fence.line_start if fence else 0
    usage_line = usage.line_start if usage else 0
    if not usage_line:
        fence = next((f for f in doc.fences if not _only_install(f.body)), None)
        usage_line = fence.line_start if fence else 0
    claim = "The README explains how to install and use the project"
    if install_line and usage_line:
        return [
            _finding(
                check="readme",
                title="README covers installation and usage",
                claim=claim,
                present=True,
                impact=ImpactTier.BACKGROUND_TRIVIA,
                explanation=f"{readme.path} has installation and usage instructions.",
                evidence=[snap.anchor(readme, n) for n in sorted({install_line, usage_line})],
            )
        ]
    lacking = " or ".join(
        part for part, line in (("installation", install_line), ("usage", usage_line)) if not line
    )
    return [
        _finding(
            check="readme",
            title=f"README has no {lacking} section",
            claim=claim,
            present=False,
            impact=ImpactTier.BACKGROUND_TRIVIA,
            explanation=(
                f"{readme.path} has no heading or code example for {lacking} as of {snap.as_of}."
            ),
            evidence=[snap.anchor(readme, 1, 12)],
        )
    ]


def _only_install(body: str) -> bool:
    commands = [line for line in body.splitlines() if line.strip()]
    return bool(commands) and all(_INSTALL_COMMAND.search(line) for line in commands)


# --------------------------------------------------------------------------- history


def _history(snap: Snapshot) -> list[Finding]:
    git = snap.git
    anchor = snap.git_log_anchor()
    if not git.available or git.shallow or git.head is None or anchor is None:
        return []
    newest = git.commits[0].at
    oldest = git.first_commit_at or git.commits[-1].at
    days = max(0, (newest.date() - oldest.date()).days)
    first_day, last_day = oldest.date().isoformat(), newest.date().isoformat()
    commits = counted(git.commit_count, "commit")
    if git.commit_count == 1:
        span = commits
    elif first_day == last_day:
        span = f"{commits} on one day"
    else:
        span = f"{commits} over {counted(days, 'day')}"
    deep = git.commit_count >= MIN_HISTORY_COMMITS and days >= MIN_HISTORY_DAYS
    if first_day != last_day:
        dated = f" from {first_day} to {last_day}"
    else:
        dated = f", {agree(git.commit_count, 'dated', 'all dated')} {first_day}"
    explanation = f"git log shows {commits}{dated} (audit date {snap.as_of})."
    if not deep:
        explanation += (
            " A short history is common for code imported in one step; on its own it neither "
            "proves nor disproves claims about the project's maturity."
        )
    if newest.date() > snap.audit_date:
        explanation += (
            " The newest commit is dated after the audit date; commit dates are set by the "
            "committer and may be wrong."
        )
    return [
        _finding(
            check="history",
            title=(
                f"Development history visible ({span})"
                if deep
                else f"Short visible history ({span})"
            ),
            claim="The code has a visible development history",
            present=deep,
            impact=ImpactTier.BACKGROUND_TRIVIA,
            explanation=explanation,
            evidence=[anchor],
            trace={"commits": git.commit_count, "days": days, "tags": git.tag_count},
        )
    ]
