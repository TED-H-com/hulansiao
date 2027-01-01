"""Whether continuous integration runs the tests and whether it can fail (DUMMY_CI).

* repo.ci.ignored_tests: every test command CI runs has its failure discarded (`|| true`,
  continue-on-error, allow_failure, after_script) or never runs automatically.
* repo.ci.echo_only: a job that presents itself as a check, by name or message, only prints.
* repo.ci.no_tests: the repository has tests, yet no CI command appears to run test cases.
* repo.ci.tests (VERIFIED): a test command whose failure fails the build.

Conclusions that depend on everything CI runs (no test runs, all failures ignored) are made
deterministically only when every command and prebuilt step was identified; otherwise they
are probabilistic and name what was not identified.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    FileLinesAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.core.text import agree, counted, truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.repo_forensics.commands import Role
from hulansiao.engines.repo_forensics.layout import is_auxiliary, is_test_path
from hulansiao.engines.repo_forensics.pipelines import (
    ActionKind,
    CiConfig,
    Command,
    CommentedTest,
    Flag,
    Job,
    read_ci,
)
from hulansiao.engines.repo_forensics.shell import Part
from hulansiao.engines.repo_forensics.snapshot import Snapshot

CAP_ECHO_JOBS: Final = 25
_CLAIM_FAILS: Final = "Continuous integration fails when the tests fail"
_CLAIM_RUNS: Final = "Continuous integration runs the automated tests"
_CHECK_WORDS: Final = frozenset(
    {"test", "tests", "testing", "check", "checks", "ci", "verify", "validate", "validation",
     "lint", "build", "quality", "coverage", "qa", "security", "scan", "audit", "e2e",
     "integration", "unit", "smoke", "spec", "regression", "typecheck", "pytest", "jest"}
)  # fmt: skip
#: Messages that report a passed check on their own.
_PASSED = re.compile(r"\b(?:passed|passing|succeeded|successful(?:ly)?)\b|[✓✔✅]", re.IGNORECASE)
#: Words that report success when the message also names a check ("lint ok", "build done").
_SUCCESS = re.compile(
    r"\b(?:pass(?:es)?|success|succeeds|ok|okay|green|done|complete(?:d)?|finished|clean)\b",
    re.IGNORECASE,
)
_SHOWN: Final = 3


@dataclass
class CiFindings:
    findings: list[Finding] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Use:
    """One test command (or test action) and what happens to its failure."""

    job: Job
    path: str
    line_start: int
    line_end: int
    tool: str
    #: Why its failure cannot fail the build; empty when it can.
    ignored: str = ""
    #: Why it is not known whether its failure fails the build.
    uncertain: str = ""
    flag: Flag | None = None

    @property
    def strict(self) -> bool:
        return not self.ignored and not self.uncertain

    def describe(self) -> str:
        return f"`{self.tool}` ({self.path}:{self.line_start}) {self.ignored or self.uncertain}"


def ci_findings(snap: Snapshot) -> CiFindings:
    """DUMMY_CI findings and the VERIFIED test-run finding for the repository's CI files."""
    config = read_ci(snap.tree)
    out = CiFindings(notices=list(config.notices))
    out.notices.extend(_partial_notices(config))
    if not config.jobs:
        return out
    uses = _test_uses(config)
    unknown = _unknown_work(config)
    trace: dict[str, JsonValue] = {
        "ci_files": [f.path for f in config.files],
        "jobs": len(config.jobs),
        "commands": sum(len(job.commands) for job in config.jobs),
        "test_commands": len(uses),
        "unidentified": len(unknown),
    }
    echo: list[Finding] = []
    for job in config.jobs:
        finding = _echo_only(snap, job, config.commented, trace)
        if finding is not None:
            echo.append(finding)
    out.findings.extend(echo[:CAP_ECHO_JOBS])
    if len(echo) > CAP_ECHO_JOBS:
        out.notices.append(
            f"{len(echo)} CI jobs only print messages; the first {CAP_ECHO_JOBS} are reported."
        )
    if uses and all(use.ignored for use in uses):
        found = _ignored_tests(snap, uses, unknown, trace)
        if found is not None:
            out.findings.append(found)
    strict = [use for use in uses if use.strict]
    if strict:
        found = _tests_run(snap, strict, trace)
        if found is not None:
            out.findings.append(found)
    if not uses and not echo:
        found = _no_tests(snap, config, unknown, trace)
        if found is not None:
            out.findings.append(found)
    return out


# --------------------------------------------------------------------------- facts


def _test_uses(config: CiConfig) -> list[_Use]:
    uses: list[_Use] = []
    for job in config.jobs:
        for command in job.commands:
            uses.extend(
                _command_use(job, command, part)
                for part in command.shell.parts
                if part.role is Role.TEST
            )
        for action in job.actions:
            if action.kind is not ActionKind.TEST:
                continue
            flag = action.disabled or job.disabled or action.allowed
            uses.append(
                _Use(
                    job,
                    action.path,
                    action.line,
                    action.line,
                    action.ref,
                    ignored=flag.reason if flag is not None else "",
                    uncertain="" if flag is not None or not job.partial else job.partial,
                    flag=flag,
                )
            )
    return uses


def _command_use(job: Job, command: Command, part: Part) -> _Use:
    flag = command.disabled or job.disabled or command.allowed
    ignored = flag.reason if flag is not None else part.swallowed
    uncertain = ""
    if not ignored:
        uncertain = command.uncertain or part.guarded
        if not uncertain and not command.shell.complete:
            uncertain = "could not be parsed completely"
    return _Use(
        job,
        command.path,
        command.line_start,
        command.line_end,
        part.tool or truncate(part.text, 60),
        ignored=ignored,
        uncertain=uncertain,
        flag=flag,
    )


def _unknown_work(config: CiConfig) -> list[str]:
    """CI steps that may run tests but were not identified, described for explanations."""
    found: list[str] = []
    for job in config.jobs:
        if job.disabled is not None:
            continue
        for command in job.commands:
            if command.disabled is not None or command.allowed is not None:
                continue
            found.extend(
                f"`{truncate(part.tool or part.text, 60)}` ({command.path}:{command.line_start})"
                for part in command.shell.parts
                if part.role is Role.OTHER and not part.swallowed
            )
        found.extend(
            f"`{action.ref}` ({action.path}:{action.line})"
            for action in job.actions
            if action.kind is ActionKind.UNKNOWN and action.disabled is None
        )
    found.extend(f"{path} {reason}" for path, reason in config.partial)
    found.extend(f"{job.path} job {job.name} {job.partial}" for job in config.jobs if job.partial)
    return found


def _partial_notices(config: CiConfig) -> list[str]:
    shown = config.partial[:5]
    notes = [
        f"CI configuration {path} {reason}; CI findings cover only what was read."
        for path, reason in shown
    ]
    extra = len(config.partial) - len(shown)
    if extra > 0:
        notes.append(
            f"{counted(extra, 'more CI configuration part')} {agree(extra, 'was', 'were')} not "
            "read."
        )
    return notes


def _label(job: Job) -> str:
    if job.system == "Jenkins":
        return f"stage {truncate(job.name, 60)}"
    if job.name == job.path:
        return f"configuration {job.path}"
    return f"job {truncate(job.name, 60)}"


def _anchors(snap: Snapshot, spans: Iterable[tuple[str, int, int]]) -> list[EvidenceAnchor]:
    anchors: list[FileLinesAnchor] = []
    seen: set[tuple[str, int, int]] = set()
    for path, start, end in spans:
        file = snap.tree.get(path)
        if file is None or (path, start, end) in seen:
            continue
        seen.add((path, start, end))
        anchors.append(snap.anchor(file, start, end))
    return list(anchors)


def _more(total: int, shown: int) -> str:
    return f" and {total - shown} more" if total > shown else ""


# --------------------------------------------------------------------------- findings


def _ignored_tests(
    snap: Snapshot, uses: Sequence[_Use], unknown: Sequence[str], trace: dict[str, JsonValue]
) -> Finding | None:
    shown = uses[:_SHOWN]
    never = all(use.flag is not None and use.flag is use.job.disabled for use in uses) or all(
        use.flag is not None and "never runs" in use.flag.reason for use in uses
    )
    title = "CI test jobs never run automatically" if never else "CI ignores test failures"
    details = "; ".join(use.describe() for use in shown) + _more(len(uses), len(shown))
    explanation = (
        f"Every test command found in CI runs in a way that cannot fail the build, as of "
        f"{snap.as_of}: {details}."
    )
    if unknown:
        examples = ", ".join(unknown[:2]) + _more(len(unknown), 2)
        explanation += (
            f" Other CI steps were not identified ({examples}) and may run tests whose failure "
            "does fail the build."
        )
    explanation += " Flag for human review."
    spans = [(u.path, u.line_start, u.line_end) for u in shown]
    flags = {(u.flag.path, u.flag.line) for u in uses if u.flag is not None}
    spans.extend((path, line, line) for path, line in sorted(flags)[:2])
    evidence = _anchors(snap, spans)
    if not evidence:
        return None
    return make_finding(
        engine=EngineId.REPO,
        detector="repo.ci.ignored_tests",
        title=title,
        claim_text=_CLAIM_FAILS,
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.PROBABILISTIC if unknown else Basis.DETERMINISTIC,
        confidence=0.6 if unknown else 0.95,
        explanation=explanation,
        evidence=evidence,
        tags=(FindingTag.DUMMY_CI,),
        trace={**trace, "ignored": [use.describe() for use in uses[:10]]},
        key="ignored_tests",
    )


def _tests_run(
    snap: Snapshot, strict: Sequence[_Use], trace: dict[str, JsonValue]
) -> Finding | None:
    tools = sorted({use.tool for use in strict})
    first = strict[0]
    evidence = _anchors(snap, [(first.path, first.line_start, first.line_end)])
    if not evidence:
        return None
    shown = ", ".join(tools[:_SHOWN]) + _more(len(tools), _SHOWN)
    return make_finding(
        engine=EngineId.REPO,
        detector="repo.ci.tests",
        title=f"CI runs the tests ({truncate(shown, 80)})",
        claim_text=_CLAIM_FAILS,
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.VERIFIED,
        basis=Basis.DETERMINISTIC,
        confidence=0.9,
        explanation=(
            f"`{first.tool}` runs in CI {_label(first.job)} ({first.path}:{first.line_start}) as "
            f"of {snap.as_of}, and a failure of it fails the build. "
            f"{counted(len(strict), 'test command')} in CI can fail the build."
        ),
        evidence=evidence,
        tags=(FindingTag.HYGIENE,),
        trace=trace,
        key="tests",
    )


def _check_named(name: str) -> bool:
    words = {w.lower() for w in re.split(r"[^A-Za-z0-9]+", name) if w}
    return not words.isdisjoint(_CHECK_WORDS)


def _claims_check(messages: str) -> bool:
    """Whether printed messages report a passed check ("All tests passed", "lint ok")."""
    if _PASSED.search(messages):
        return True
    return _SUCCESS.search(messages) is not None and _check_named(messages)


def _echo_only(
    snap: Snapshot, job: Job, commented: Sequence[CommentedTest], trace: dict[str, JsonValue]
) -> Finding | None:
    if job.disabled is not None or job.aggregate or job.partial or not job.commands:
        return None
    if any(action.kind is not ActionKind.SETUP for action in job.actions):
        return None
    if not all(command.shell.complete for command in job.commands):
        return None
    parts = [(command, part) for command in job.commands for part in command.shell.parts]
    if any(part.role not in (Role.PRINT, Role.SETUP, Role.SHELL) for _, part in parts):
        return None
    prints = [(c, p) for c, p in parts if p.role is Role.PRINT and p.tool in ("echo", "printf")]
    if not prints:
        return None
    messages = " ".join(part.text for _, part in prints)
    if not (_check_named(job.name) or _claims_check(messages)):
        return None
    setup = any(part.role is Role.SETUP for _, part in parts)
    label = _label(job)
    does = "sets up and prints messages" if setup else "prints messages"
    example = truncate(prints[0][1].text, 80)
    spans = [(job.path, job.line, job.line)]
    spans.extend((c.path, c.line_start, c.line_end) for c, _ in prints[:4])
    disabled_tests = [c for c in commented if c.path == job.path][:2]
    spans.extend((c.path, c.line, c.line) for c in disabled_tests)
    evidence = _anchors(snap, spans)
    if not evidence:
        return None
    return make_finding(
        engine=EngineId.REPO,
        detector="repo.ci.echo_only",
        title=f"CI {label} only {does}",
        claim_text=f"CI {label} checks the code",
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.DETERMINISTIC,
        confidence=0.9,
        explanation=(
            f"CI {label} ({job.path}:{job.line}) runs {counted(len(job.commands), 'command')} as "
            f"of {snap.as_of}, and {_echo_summary(len(job.commands), setup)} messages such as "
            f"`{example}`. It succeeds whatever the code does.{_commented_note(disabled_tests)}"
            " Flag for human review."
        ),
        evidence=evidence,
        tags=(FindingTag.DUMMY_CI,),
        trace={**trace, "job": job.name, "messages": truncate(messages, 300)},
        key=f"{job.path}:{job.line}",
    )


def _echo_summary(commands: int, setup: bool) -> str:
    """What the commands of an echo-only job do, in the number that matches their count."""
    if commands == 1:
        verbs = "sets up the environment and prints" if setup else "prints"
        return f"it does not test, build or check the code: it {verbs}"
    verbs = "set up the environment and print" if setup else "print"
    return f"none of them tests, builds or checks the code: they {verbs}"


def _commented_note(commented: Sequence[CommentedTest]) -> str:
    if not commented:
        return ""
    places = ", ".join(f"{c.path}:{c.line} `{truncate(c.text, 60)}`" for c in commented[:2])
    return f" Test commands are commented out: {places}."


def _no_tests(
    snap: Snapshot, config: CiConfig, unknown: Sequence[str], trace: dict[str, JsonValue]
) -> Finding | None:
    tests = [f for f in snap.tree.files if is_test_path(f.path) and not is_auxiliary(f.path)]
    commands = [(job, command) for job in config.jobs for command in job.commands]
    if not tests or not commands or unknown:
        return None
    if not all(command.shell.complete for _, command in commands):
        return None
    # A command allowed to fail can still run tests. _unknown_work deliberately ignores
    # such steps when looking for commands that could fail the build.
    prep: list[tuple[Command, Part]] = []
    for _, command in commands:
        for part in command.shell.parts:
            if part.role is Role.OTHER:
                return None
            if part.role is Role.TEST_PREP and len(prep) < _SHOWN:
                prep.append((command, part))
    files = ", ".join(sorted({f.path for f in config.files}))
    examples = ", ".join(f.path for f in tests[:2]) + _more(len(tests), 2)
    explanation = (
        f"The repository has {counted(len(tests), 'test file')} ({examples}). "
        f"As of {snap.as_of}, no command that executes test cases was identified in {files}."
    )
    if prep:
        modes = ", ".join(f"`{part.tool}` at {cmd.path}:{cmd.line_start}" for cmd, part in prep)
        explanation += f" CI selects modes that only prepare, list or compile tests ({modes})."
    explanation += _commented_note(config.commented)
    explanation += (
        " Classification uses program names, script names and arguments. Review scripts that "
        "may run tests under another name."
    )
    spans = [(cmd.path, cmd.line_start, cmd.line_end) for cmd, _ in prep]
    if not prep:
        seen_jobs: set[int] = set()
        for job, command in commands:
            if id(job) not in seen_jobs and len(seen_jobs) < _SHOWN:
                seen_jobs.add(id(job))
                spans.append((command.path, command.line_start, command.line_end))
    spans.extend((c.path, c.line, c.line) for c in config.commented[:2])
    first_test = tests[0]
    spans.append((first_test.path, 1, 3))
    evidence = _anchors(snap, spans)
    if not evidence:
        return None
    return make_finding(
        engine=EngineId.REPO,
        detector="repo.ci.no_tests",
        title="No test execution identified in CI" if prep else "CI does not run the tests",
        claim_text=_CLAIM_RUNS,
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.PROBABILISTIC,
        confidence=0.7,
        explanation=explanation,
        evidence=evidence,
        tags=(FindingTag.DUMMY_CI,),
        trace={**trace, "test_files": len(tests), "commented": len(config.commented)},
        key="no_tests",
    )
