"""DUMMY_CI findings: CI that cannot fail, prints instead of checking, or skips the tests."""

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
    Severity,
    Verdict,
)
from hulansiao.engines.repo_forensics.ci import CAP_ECHO_JOBS, CiFindings, ci_findings
from hulansiao.engines.repo_forensics.gitinfo import read_git_info
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.tree import walk_repo
from hulansiao_testkit.repos import git_available, make_repo, write_files

WORKFLOW = ".github/workflows/ci.yml"
TEST_FILE = {"tests/test_ledger.py": "def test_total():\n    assert 2 + 2 == 4\n"}


def _run(root: Path, files: dict[str, str] | None = None) -> CiFindings:
    if files is not None:
        write_files(root, files)
    snap = Snapshot(walk_repo(root, Limits()), read_git_info(root), date(2026, 12, 30), "demo")
    return ci_findings(snap)


def _by_detector(result: CiFindings) -> dict[str, Finding]:
    return {f.detector.removeprefix("repo.ci."): f for f in result.findings}


def _spans(finding: Finding) -> list[tuple[str, int, int]]:
    spans = []
    for anchor in finding.evidence:
        assert isinstance(anchor, FileLinesAnchor)
        spans.append((anchor.path, anchor.line_start, anchor.line_end))
    return spans


def _workflow(*steps: str, extra: str = "") -> str:
    lines = ["on: [push]", "jobs:", "  test:", "    runs-on: ubuntu-latest", "    steps:"]
    lines += [f"      {step}" for step in steps]
    return "\n".join(lines) + "\n" + extra


def test_swallowed_test_commands_are_reported_deterministically(tmp_path: Path) -> None:
    workflow = _workflow(
        "- uses: actions/checkout@v4",  # 6
        "- run: pip install -e .",  # 7
        "- run: pytest -q || true",  # 8
        "- run: python -m pytest tests/integration",  # 9
        "  continue-on-error: true",  # 10
    )
    found = _by_detector(_run(tmp_path, {WORKFLOW: workflow, **TEST_FILE}))
    assert set(found) == {"ignored_tests"}
    finding = found["ignored_tests"]
    assert finding.title == "CI ignores test failures"
    assert finding.claim.text == "Continuous integration fails when the tests fail"
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.UNVERIFIED_BOAST,
        Basis.DETERMINISTIC,
        0.95,
    )
    assert FindingTag.DUMMY_CI in finding.tags
    assert _spans(finding) == [(WORKFLOW, 8, 8), (WORKFLOW, 9, 9), (WORKFLOW, 10, 10)]
    assert "`pytest` (.github/workflows/ci.yml:8) is in `pytest -q || true`" in finding.explanation
    assert "runs with `continue-on-error: true`" in finding.explanation
    assert "as of 2026-12-30" in finding.explanation
    assert finding.explanation.endswith("Flag for human review.")


def test_unidentified_steps_make_the_finding_probabilistic(tmp_path: Path) -> None:
    workflow = _workflow("- run: pytest || true", "- run: ./scripts/verify-all.sh")
    finding = _by_detector(_run(tmp_path, {WORKFLOW: workflow}))["ignored_tests"]
    assert (finding.basis, finding.confidence) == (Basis.PROBABILISTIC, 0.6)
    assert "`./scripts/verify-all.sh` (.github/workflows/ci.yml:7)" in finding.explanation
    assert finding.severity is not Severity.CRITICAL


def test_jobs_that_never_run_automatically(tmp_path: Path) -> None:
    gitlab = "unit:\n  script:\n    - pytest\n  when: manual\n"
    finding = _by_detector(_run(tmp_path, {".gitlab-ci.yml": gitlab}))["ignored_tests"]
    assert finding.title == "CI test jobs never run automatically"
    assert _spans(finding) == [(".gitlab-ci.yml", 3, 3), (".gitlab-ci.yml", 4, 4)]


def test_a_test_that_can_fail_is_verified(tmp_path: Path) -> None:
    workflow = _workflow("- run: pytest -q || true", "- run: uv run --frozen pytest -q")
    result = _run(tmp_path, {WORKFLOW: workflow})
    found = _by_detector(result)
    assert set(found) == {"tests"}
    finding = found["tests"]
    assert finding.title == "CI runs the tests (pytest)"
    assert (finding.verdict, finding.severity) == (Verdict.VERIFIED, Severity.INFO)
    assert FindingTag.HYGIENE in finding.tags
    assert _spans(finding) == [(WORKFLOW, 7, 7)]
    assert "job test" in finding.explanation


def test_echo_only_job_is_reported(tmp_path: Path) -> None:
    workflow = (
        "on: push\n"  # 1
        "jobs:\n"  # 2
        "  quality:\n"  # 3
        "    runs-on: ubuntu-latest\n"  # 4
        "    steps:\n"  # 5
        "      - uses: actions/checkout@v4\n"  # 6
        '      - run: echo "Running quality checks..."\n'  # 7
        "      # - run: pytest -q\n"  # 8
        "      - run: |\n"  # 9
        "          cd src\n"  # 10
        '          echo "All checks passed"\n'  # 11
    )
    found = _by_detector(_run(tmp_path, {WORKFLOW: workflow, **TEST_FILE}))
    assert set(found) == {"echo_only"}
    finding = found["echo_only"]
    assert finding.title == "CI job quality only sets up and prints messages"
    assert finding.claim.text == "CI job quality checks the code"
    assert (finding.basis, finding.confidence) == (Basis.DETERMINISTIC, 0.9)
    assert FindingTag.DUMMY_CI in finding.tags
    assert _spans(finding) == [
        (WORKFLOW, 3, 3),
        (WORKFLOW, 7, 7),
        (WORKFLOW, 11, 11),
        (WORKFLOW, 8, 8),
    ]
    assert (
        "runs 3 commands as of 2026-12-30, and none of them tests, builds or checks the code: "
        "they set up the environment and print messages such as `Running quality checks...`."
    ) in finding.explanation
    assert "It succeeds whatever the code does." in finding.explanation
    assert "Test commands are commented out: .github/workflows/ci.yml:8 `pytest -q`" in (
        finding.explanation
    )


def test_jenkins_stage_that_only_echoes(tmp_path: Path) -> None:
    jenkinsfile = (
        "pipeline {\n"
        "  stages {\n"
        "    stage('Test') {\n"
        "      steps {\n"
        "        echo 'Tests passed'\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    finding = _by_detector(_run(tmp_path, {"Jenkinsfile": jenkinsfile}))["echo_only"]
    assert finding.title == "CI stage Test only prints messages"
    assert _spans(finding) == [("Jenkinsfile", 3, 3), ("Jenkinsfile", 5, 5)]
    assert (
        "runs 1 command as of 2026-12-30, and it does not test, build or check the code: it "
        "prints messages such as"
    ) in finding.explanation


def test_starter_workflow_left_as_generated_only_prints(tmp_path: Path) -> None:
    workflow = (
        "name: CI\n"  # 1
        "on: [push]\n"  # 2
        "jobs:\n"  # 3
        "  build:\n"  # 4
        "    runs-on: ubuntu-latest\n"  # 5
        "    steps:\n"  # 6
        "      - uses: actions/checkout@v4\n"  # 7
        "      - name: Run a one-line script\n"  # 8
        "        run: echo Hello, world!\n"  # 9
        "      - name: Run a multi-line script\n"  # 10
        "        run: |\n"  # 11
        "          echo Add other actions to build,\n"  # 12
        "          echo test, and deploy your project.\n"  # 13
    )
    finding = _by_detector(_run(tmp_path, {WORKFLOW: workflow}))["echo_only"]
    assert finding.title == "CI job build only prints messages"
    assert _spans(finding) == [
        (WORKFLOW, 4, 4),
        (WORKFLOW, 9, 9),
        (WORKFLOW, 12, 12),
        (WORKFLOW, 13, 13),
    ]


def test_a_message_that_reports_a_check_counts(tmp_path: Path) -> None:
    workflow = _workflow('- run: echo "Build done"').replace("  test:", "  notify:")
    finding = _by_detector(_run(tmp_path, {WORKFLOW: workflow}))["echo_only"]
    assert finding.title == "CI job notify only prints messages"


@pytest.mark.parametrize(
    ("name", "settings", "steps"),
    [
        # neither the job name nor the message claims a check
        ("publish", "", ['- run: echo "Deploying docs"']),
        ("notify", "", ["- run: echo done"]),
        # a job that runs after other jobs reports on them
        ("lint", "needs: unit", ['- run: echo "Lint passed"']),
        ("lint", "needs: [unit, e2e]", ['- run: echo "Lint passed"']),
        ("ci-status", "if: ${{ always() }}", ['- run: echo "CI passed"']),
        # a job that only passes outputs on to other jobs
        ("build-matrix", "outputs: {list: '[1]'}", ['- run: echo "list=[1, 2]"']),
        # workflow commands set outputs; they are not messages
        ("build", "", ['- run: echo "::set-output name=version::1.2.0"']),
        # the job does real work besides printing
        ("lint", "", ['- run: echo "Lint passed"', "- run: ruff check ."]),
        # a prebuilt action that is not plain setup
        ("lint", "", ['- run: echo "Lint passed"', "- uses: example-org/lint-action@v1"]),
    ],
)
def test_jobs_that_are_not_echo_only(
    tmp_path: Path, name: str, settings: str, steps: list[str]
) -> None:
    workflow = f"on: push\njobs:\n  {name}:\n    runs-on: ubuntu-latest\n"
    if settings:
        workflow += f"    {settings}\n"
    workflow += "    steps:\n" + "".join(f"      {step}\n" for step in steps)
    assert "echo_only" not in _by_detector(_run(tmp_path, {WORKFLOW: workflow}))


def test_echo_only_findings_are_capped(tmp_path: Path) -> None:
    jobs = "".join(
        f"  check-{i}:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
        for i in range(CAP_ECHO_JOBS + 2)
    )
    result = _run(tmp_path, {WORKFLOW: f"on: push\njobs:\n{jobs}"})
    assert len(result.findings) == CAP_ECHO_JOBS
    assert f"{CAP_ECHO_JOBS + 2} CI jobs only print messages" in result.notices[-1]


def test_ci_without_a_test_command(tmp_path: Path) -> None:
    workflow = _workflow(
        "- run: pip install -e .",  # 6
        "- run: ruff check .",  # 7
        "# - run: pytest -q",  # 8
    )
    found = _by_detector(_run(tmp_path, {WORKFLOW: workflow, **TEST_FILE}))
    assert set(found) == {"no_tests"}
    finding = found["no_tests"]
    assert finding.title == "CI does not run the tests"
    assert finding.claim.text == "Continuous integration runs the automated tests"
    assert (finding.basis, finding.confidence) == (Basis.PROBABILISTIC, 0.7)
    assert _spans(finding) == [(WORKFLOW, 6, 6), (WORKFLOW, 8, 8), ("tests/test_ledger.py", 1, 2)]
    assert "1 test file (tests/test_ledger.py)" in finding.explanation
    assert "Test commands are commented out" in finding.explanation


def test_ci_that_prepares_tests_points_to_the_modes_and_test_file(tmp_path: Path) -> None:
    workflow = _workflow(
        "- run: pip install -e .",
        "- run: uv run python -m pytest --collect-only",
        "- run: cargo test --no-run",
    )
    found = _by_detector(_run(tmp_path, {WORKFLOW: workflow, **TEST_FILE}))
    assert set(found) == {"no_tests"}
    finding = found["no_tests"]
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert "prepare, list or compile" in finding.explanation
    assert "python -m pytest --collect-only" in finding.explanation
    assert "cargo test --no-run" in finding.explanation
    assert _spans(finding) == [(WORKFLOW, 7, 7), (WORKFLOW, 8, 8), ("tests/test_ledger.py", 1, 2)]
    anchor = finding.evidence[0]
    assert isinstance(anchor, FileLinesAnchor)
    assert anchor.quote == "- run: uv run python -m pytest --collect-only"


@pytest.mark.parametrize(
    ("command", "detector"),
    [("pytest tests/", "tests"), ("pytest || true", "ignored_tests")],
)
def test_discovery_neither_proves_execution_nor_masks_failures(
    tmp_path: Path, command: str, detector: str
) -> None:
    workflow = _workflow("- run: pytest --co", f"- run: {command}")
    found = _by_detector(_run(tmp_path, {WORKFLOW: workflow, **TEST_FILE}))
    assert set(found) == {detector}
    assert _spans(found[detector]) == [(WORKFLOW, 7, 7)]


def test_discovery_with_unknown_commands_abstains(tmp_path: Path) -> None:
    workflow = _workflow("- run: pytest --co", "- run: ./scripts/verify-all.sh || true")
    assert _run(tmp_path, {WORKFLOW: workflow, **TEST_FILE}).findings == []


@pytest.mark.parametrize(
    "files",
    [
        # no tests in the repository
        {WORKFLOW: _workflow("- run: ruff check .")},
        # a step that was not identified could run the tests
        {WORKFLOW: _workflow("- run: ./scripts/verify-all.sh"), **TEST_FILE},
        # a prebuilt action that was not identified
        {WORKFLOW: _workflow("- uses: example-org/verify@v1"), **TEST_FILE},
    ],
)
def test_no_tests_needs_tests_and_fully_identified_commands(
    tmp_path: Path, files: dict[str, str]
) -> None:
    assert "no_tests" not in _by_detector(_run(tmp_path, files))


def test_repositories_without_ci_have_no_ci_findings(tmp_path: Path) -> None:
    result = _run(tmp_path, TEST_FILE)
    assert result.findings == []
    assert result.notices == []


def test_partial_reads_become_notices(tmp_path: Path) -> None:
    gitlab = (
        "include:\n  - project: example-group/ci\n    file: test.yml\nunit:\n  script: pytest\n"
    )
    result = _run(tmp_path, {".gitlab-ci.yml": gitlab})
    assert result.notices == [
        (
            "CI configuration .gitlab-ci.yml includes configuration from the project "
            "example-group/ci, which was not read; CI findings cover only what was read."
        )
    ]


@pytest.mark.skipif(not git_available(), reason="git is not installed")
def test_anchors_carry_the_commit_when_the_file_is_unchanged(tmp_path: Path) -> None:
    head = make_repo(tmp_path, {WORKFLOW: _workflow("- run: pytest || true")})
    finding = _by_detector(_run(tmp_path))["ignored_tests"]
    anchor = finding.evidence[0]
    assert isinstance(anchor, FileLinesAnchor)
    assert (anchor.commit, anchor.quote) == (head, "- run: pytest || true")
