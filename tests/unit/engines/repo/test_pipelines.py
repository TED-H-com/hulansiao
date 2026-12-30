"""CI configuration readers: jobs, commands with file line numbers, flags and partial reads."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from hulansiao.core.limits import Limits
from hulansiao.engines.repo_forensics.commands import Role
from hulansiao.engines.repo_forensics.pipelines import (
    ActionKind,
    CiConfig,
    Command,
    Job,
    action_kind,
    read_ci,
)
from hulansiao.engines.repo_forensics.tree import walk_repo
from hulansiao_testkit.repos import write_files

WORKFLOW = ".github/workflows/ci.yml"


def _read(root: Path, files: dict[str, str]) -> CiConfig:
    write_files(root, files)
    return read_ci(walk_repo(root, Limits()))


def _job(config: CiConfig, name: str) -> Job:
    return next(job for job in config.jobs if job.name == name)


def _lines(job: Job) -> list[tuple[int, int, str]]:
    return [(c.line_start, c.line_end, c.text) for c in job.commands]


def _test_part(command: Command) -> tuple[str, str]:
    (part,) = [p for p in command.shell.parts if p.role is Role.TEST]
    return part.swallowed, part.guarded


def test_github_literal_blocks_keep_file_line_numbers(tmp_path: Path) -> None:
    workflow = (
        "name: CI\n"  # 1
        "on: [push]\n"  # 2
        "jobs:\n"  # 3
        "  test:\n"  # 4
        "    name: Unit tests\n"  # 5
        "    runs-on: ubuntu-latest\n"  # 6
        "    steps:\n"  # 7
        "      - uses: actions/checkout@v4\n"  # 8
        "      - run: |\n"  # 9
        "          pip install -e . \\\n"  # 10
        "            --quiet\n"  # 11
        "\n"  # 12
        "          # run the suite\n"  # 13
        "          pytest -q\n"  # 14
        "      - run: >\n"  # 15
        "          python -m pytest\n"  # 16
        "          tests/integration\n"  # 17
        '      - run: "echo done"\n'  # 18
    )
    job = _job(_read(tmp_path, {WORKFLOW: workflow}), "Unit tests")
    assert (job.path, job.line, job.system) == (WORKFLOW, 4, "GitHub Actions")
    assert _lines(job) == [
        (10, 11, "pip install -e . --quiet"),
        (14, 14, "pytest -q"),
        (15, 17, "python -m pytest tests/integration"),
        (18, 18, "echo done"),
    ]
    assert [a.ref for a in job.actions] == ["actions/checkout@v4"]
    assert job.actions[0].kind is ActionKind.SETUP


def test_github_flags_and_disabled_workflows(tmp_path: Path) -> None:
    workflow = (
        "on: workflow_dispatch\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    continue-on-error: ${{ matrix.experimental }}\n"
        "    steps:\n"
        "      - run: pytest\n"
        "        if: ${{ false }}\n"
        "      - run: pytest tests/slow\n"
        "        continue-on-error: true\n"
    )
    job = _job(_read(tmp_path, {WORKFLOW: workflow}), "test")
    assert job.disabled is not None
    assert job.disabled.reason == "runs only when started by hand (`on: workflow_dispatch`)"
    assert job.disabled.line == 1
    first, second = job.commands
    assert first.disabled is not None
    assert (first.disabled.reason, first.disabled.line) == ("never runs (`if: false`)", 8)
    assert first.uncertain == "has continue-on-error set to `${{ matrix.experimental }}`"
    assert second.allowed is not None
    assert second.allowed.line == 10


def test_github_shells(tmp_path: Path) -> None:
    workflow = (
        "on: push\n"
        "jobs:\n"
        "  linux:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: pytest | tee log.txt\n"
        "      - run: pytest | tee log.txt\n"
        "        shell: bash\n"
        "  windows:\n"
        "    runs-on: windows-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          pytest\n"
        "          echo done\n"
        "      - run: print('hi')\n"
        "        shell: python\n"
    )
    config = _read(tmp_path, {WORKFLOW: workflow})
    default, bash = _job(config, "linux").commands
    assert _test_part(default)[0].startswith("is in `pytest | tee log.txt`")
    assert _test_part(bash) == ("", "")
    pwsh, _, python = _job(config, "windows").commands
    sticky = (
        "is followed by other commands, and PowerShell fails a step when the last program it "
        "ran failed, so the result depends on them"
    )
    assert _test_part(pwsh) == ("", sticky)
    assert not python.shell.complete
    assert python.uncertain == "runs in python, not in a shell"


def test_github_matrix_with_windows_needs_both_shells_to_agree(tmp_path: Path) -> None:
    workflow = (
        "on: push\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    strategy:\n"
        "      matrix:\n"
        "        os: [ubuntu-latest, windows-latest]\n"
        "    steps:\n"
        "      - run: pytest | tee log.txt\n"
        "      - run: pytest tests/unit || exit 0\n"
        "      - run: pytest tests/e2e\n"
    )
    tee, exit_zero, plain = _job(_read(tmp_path, {WORKFLOW: workflow}), "test").commands
    swallowed, guarded = _test_part(tee)
    assert not swallowed
    assert guarded.startswith("is followed by other commands, and PowerShell")
    assert _test_part(exit_zero)[0] == (
        "is in `pytest tests/unit || exit 0`, which succeeds even when it fails"
    )
    assert _test_part(plain) == ("", "")


def test_github_matrix_without_windows_uses_bash(tmp_path: Path) -> None:
    workflow = (
        "on: push\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    strategy:\n"
        "      matrix:\n"
        "        os: [ubuntu-latest, macos-latest]\n"
        "    steps:\n"
        "      - run: pytest | tee log.txt\n"
    )
    (tee,) = _job(_read(tmp_path, {WORKFLOW: workflow}), "test").commands
    assert _test_part(tee)[0].startswith("is in `pytest | tee log.txt`")


@pytest.mark.parametrize(
    ("pool", "swallowed"),
    [
        ("", True),
        ("pool:\n  vmImage: ubuntu-latest\n", True),
        ("pool:\n  vmImage: windows-latest\n", False),
        ("pool: Default\n", False),
        ("pool:\n  vmImage: $(imageName)\n", False),
    ],
)
def test_azure_script_steps_depend_on_the_agent(tmp_path: Path, pool: str, swallowed: bool) -> None:
    azure = pool + "steps:\n  - script: |\n      pytest\n      echo done\n"
    job = _job(_read(tmp_path, {"azure-pipelines.yml": azure}), "azure-pipelines.yml")
    found, guarded = _test_part(job.commands[0])
    assert bool(found) is swallowed
    assert bool(guarded) is not swallowed


def test_azure_bash_steps_run_bash_on_every_agent(tmp_path: Path) -> None:
    azure = "pool: Default\nsteps:\n  - bash: |\n      pytest\n      echo done\n"
    job = _job(_read(tmp_path, {"azure-pipelines.yml": azure}), "azure-pipelines.yml")
    assert "Azure Pipelines runs script steps without set -e" in _test_part(job.commands[0])[0]


def test_github_reusable_workflows_and_composite_actions(tmp_path: Path) -> None:
    workflow = (
        "on: push\n"
        "jobs:\n"
        "  remote:\n"
        "    uses: example-org/shared/.github/workflows/test.yml@v1\n"
        "  local:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: ./.github/actions/suite\n"
        "        continue-on-error: true\n"
        "      - uses: cypress-io/github-action@v6\n"
        "      - uses: example-org/mystery-action@v2\n"
    )
    action = (
        "name: suite\nruns:\n  using: composite\n  steps:\n    - run: npm test\n      shell: bash\n"
    )
    config = _read(tmp_path, {WORKFLOW: workflow, ".github/actions/suite/action.yml": action})
    assert "reusable workflow example-org/shared" in _job(config, "remote").partial
    local = _job(config, "local")
    (command,) = local.commands
    assert (command.path, command.line_start, command.text) == (
        ".github/actions/suite/action.yml",
        5,
        "npm test",
    )
    assert command.allowed is not None
    assert command.allowed.path == WORKFLOW
    assert [a.kind for a in local.actions] == [ActionKind.TEST, ActionKind.UNKNOWN]


def test_action_kinds() -> None:
    assert action_kind("actions/setup-python@v5") is ActionKind.SETUP
    assert action_kind("Codecov/codecov-action@v4") is ActionKind.SETUP
    assert action_kind("cypress-io/github-action@v6") is ActionKind.TEST
    assert action_kind("docker://alpine:3") is ActionKind.UNKNOWN


def test_gitlab_extends_defaults_references_and_flags(tmp_path: Path) -> None:
    gitlab = (
        "include:\n"  # 1
        "  - local: ci/templates.yml\n"  # 2
        "  - remote: https://ci.example/shared.yml\n"  # 3
        "default:\n"  # 4
        "  before_script:\n"  # 5
        "    - pip install -e .\n"  # 6
        "unit:\n"  # 7
        "  extends: .python\n"  # 8
        "  script:\n"  # 9
        "    - !reference [.setup, script]\n"  # 10
        "    - pytest -q\n"  # 11
        "  allow_failure: true\n"  # 12
        "  after_script:\n"  # 13
        "    - pytest --lf\n"  # 14
        "manual-e2e:\n"  # 15
        "  script: npm run test:e2e\n"  # 16
        "  when: manual\n"  # 17
        "nightly:\n"  # 18
        "  script: [pytest -m slow]\n"  # 19
        "  rules:\n"  # 20
        "    - when: never\n"  # 21
    )
    templates = ".python:\n  image: python:3.12\n.setup:\n  script:\n    - export CI=1\n"
    config = _read(tmp_path, {".gitlab-ci.yml": gitlab, "ci/templates.yml": templates})
    remote = "includes the remote file https://ci.example/shared.yml, which was not read"
    assert (".gitlab-ci.yml", remote) in config.partial
    unit = _job(config, "unit")
    assert [(c.path, c.line_start, c.text) for c in unit.commands] == [
        (".gitlab-ci.yml", 6, "pip install -e ."),
        ("ci/templates.yml", 5, "export CI=1"),
        (".gitlab-ci.yml", 11, "pytest -q"),
        (".gitlab-ci.yml", 14, "pytest --lf"),
    ]
    assert unit.commands[2].allowed is not None
    assert unit.commands[2].allowed.reason == "runs with `allow_failure: true`"
    late = unit.commands[3].allowed
    assert late is not None
    assert late.reason == "runs in `after_script`, whose result does not affect the job"
    manual = _job(config, "manual-e2e")
    assert manual.disabled is not None
    assert manual.disabled.reason == "runs only when started by hand (`when: manual`)"
    nightly = _job(config, "nightly")
    assert nightly.disabled is not None
    assert nightly.disabled.line == 20


def test_gitlab_missing_parents_and_cycles_are_partial(tmp_path: Path) -> None:
    gitlab = (
        "a:\n  extends: .missing\n  script: pytest\n"
        ".x:\n  extends: .y\n.y:\n  extends: .x\n"
        "b:\n  extends: .x\n  script: pytest\n"
        "c:\n  extends: [.base, .more]\n  script: pytest\n"
        ".base:\n  extends: .root\n.more:\n  extends: .root\n.root:\n  image: python\n"
    )
    config = _read(tmp_path, {".gitlab-ci.yml": gitlab})
    assert _job(config, "a").partial == "extends .missing, which was not found"
    assert "cycle" in _job(config, "b").partial
    assert _job(config, "c").partial == ""


def test_other_services_through_command_keys(tmp_path: Path) -> None:
    travis = (
        "language: python\n"
        "install: pip install -e .\n"
        "script:\n"
        "  - pytest\n"
        "after_success:\n"
        "  - pytest --cov\n"
    )
    azure = "steps:\n  - script: |\n      pytest\n      echo done\n    displayName: Test\n"
    circle = (
        "version: 2.1\n"
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - checkout\n"
        "      - run:\n"
        "          name: Tests\n"
        "          command: pytest | tee log\n"
        "      - node/test\n"
    )
    buildkite = "steps:\n  - command: pytest\n    soft_fail: true\n"
    config = _read(
        tmp_path,
        {
            ".travis.yml": travis,
            "azure-pipelines.yml": azure,
            ".circleci/config.yml": circle,
            ".buildkite/pipeline.yml": buildkite,
        },
    )
    travis_job = _job(config, ".travis.yml")
    assert _lines(travis_job) == [
        (2, 2, "pip install -e ."),
        (4, 4, "pytest"),
        (6, 6, "pytest --cov"),
    ]
    assert travis_job.commands[2].allowed is not None
    assert "after_success" in travis_job.commands[2].allowed.reason
    azure_job = _job(config, "azure-pipelines.yml")
    assert "Azure Pipelines" in _test_part(azure_job.commands[0])[0]
    circle_job = _job(config, ".circleci/config.yml")
    assert circle_job.partial == "runs the orb step node/test"
    assert _test_part(circle_job.commands[0]) == ("", "")
    assert [a.ref for a in circle_job.actions] == ["checkout"]
    buildkite_job = _job(config, ".buildkite/pipeline.yml")
    assert buildkite_job.commands[0].allowed is not None


def test_cloud_build_args(tmp_path: Path) -> None:
    cloudbuild = (
        "steps:\n"
        "  - name: python:3.12\n"
        "    entrypoint: bash\n"
        "    args: ['-c', 'pytest; echo done']\n"
        "  - name: gcr.io/cloud-builders/docker\n"
        "    args: ['build', '-t', 'app', '.']\n"
    )
    job = _job(_read(tmp_path, {"cloudbuild.yaml": cloudbuild}), "cloudbuild.yaml")
    assert [c.text for c in job.commands] == ["pytest; echo done", "docker build -t app ."]
    assert _test_part(job.commands[0])[0]


def test_jenkins_steps_stages_and_flags(tmp_path: Path) -> None:
    jenkinsfile = (
        "@Library('shared') _\n"  # 1
        "pipeline {\n"  # 2
        "  stages {\n"  # 3
        "    stage('Test') {\n"  # 4
        "      steps {\n"  # 5
        "        sh '''\n"  # 6
        "          pip install -e .\n"  # 7
        "          pytest -q\n"  # 8
        "        '''\n"  # 9
        "        echo 'Tests passed'\n"  # 10
        "        // sh 'pytest tests/slow'\n"  # 11
        "        sh(script: 'pytest tests/e2e', returnStatus: true)\n"  # 12
        "      }\n"  # 13
        "    }\n"  # 14
        "  }\n"  # 15
        "}\n"  # 16
    )
    config = _read(tmp_path, {"Jenkinsfile": jenkinsfile})
    job = _job(config, "Test")
    assert (job.system, job.line) == ("Jenkins", 4)
    assert _lines(job) == [
        (7, 7, "pip install -e ."),
        (8, 8, "pytest -q"),
        (10, 10, "echo 'Tests passed'"),
        (12, 12, "pytest tests/e2e"),
    ]
    assert job.commands[3].uncertain.startswith("returns its exit status")
    assert ("Jenkinsfile", "uses a shared library, which was not read") in config.partial
    assert [(c.line, c.text) for c in config.commented] == [(11, "pytest tests/slow")]


def test_commented_out_yaml_tests(tmp_path: Path) -> None:
    workflow = (
        "on: push\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: pip install -e .\n"
        "      # - run: pytest -q\n"
        "      # pytest is too slow on the shared runners\n"
        "      # Run the linters next\n"
        "      - run: ruff check .\n"
    )
    config = _read(tmp_path, {WORKFLOW: workflow})
    assert [(c.path, c.line, c.text) for c in config.commented] == [(WORKFLOW, 7, "pytest -q")]


def test_merge_keys_apply(tmp_path: Path) -> None:
    gitlab = (
        ".defaults: &defaults\n"
        "  allow_failure: true\n"
        "  script: [pytest]\n"
        "unit:\n"
        "  <<: *defaults\n"
        "  script: [pytest -q]\n"
    )
    job = _job(_read(tmp_path, {".gitlab-ci.yml": gitlab}), "unit")
    assert [c.text for c in job.commands] == ["pytest -q"]
    assert job.commands[0].allowed is not None


def test_unparsable_yaml_becomes_a_notice(tmp_path: Path) -> None:
    config = _read(tmp_path, {WORKFLOW: "on: push\njobs:\n  test: [unclosed\n"})
    assert config.jobs == []
    assert (WORKFLOW, "could not be parsed") in config.partial
    (notice,) = config.notices
    assert notice.startswith(f"CI configuration {WORKFLOW} could not be parsed (line ")
    assert notice.endswith("its jobs were not checked.")


def test_alias_expansion_is_bounded(tmp_path: Path) -> None:
    lines = ["a0: &a0 [pytest, pytest, pytest, pytest, pytest, pytest, pytest, pytest]"]
    lines += [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 8)}]" for i in range(1, 9)]
    lines.append("script: *a8")
    started = time.perf_counter()
    config = _read(tmp_path, {".travis.yml": "\n".join(lines) + "\n"})
    assert time.perf_counter() - started < 10
    assert any("more YAML nodes" in reason for _, reason in config.partial)
