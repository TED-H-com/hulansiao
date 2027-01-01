"""CI shell commands: what each program does and whether a test failure can fail the job."""

from __future__ import annotations

import pytest

from hulansiao.engines.repo_forensics.commands import Call, Role, is_test_name, resolve
from hulansiao.engines.repo_forensics.shell import (
    Part,
    analyze_line,
    analyze_script,
    script_lines,
)


def _roles(line: str) -> list[tuple[str, str]]:
    return [(part.role.value, part.tool) for part in analyze_line(line).parts]


def _tests(parts: tuple[Part, ...]) -> list[Part]:
    found = [part for part in parts if part.role is Role.TEST]
    assert found, parts
    return found


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("pytest -q", [("test", "pytest")]),
        ("uv run --frozen pytest -q", [("test", "pytest")]),
        ("python3.12 -m pytest tests/unit", [("test", "python -m pytest")]),
        ("poetry run pytest", [("test", "pytest")]),
        ("npx jest --ci", [("test", "jest")]),
        ("yarn test --watchAll=false", [("test", "yarn test")]),
        ("npm run test:e2e -- --headless", [("test", "npm run test:e2e")]),
        ("cargo test --all-features", [("test", "cargo test")]),
        ("go test ./...", [("test", "go test")]),
        ("mvn -B verify", [("test", "mvn verify")]),
        ("./gradlew build", [("test", "gradle build")]),
        ("tox -e py312", [("test", "tox")]),
        ("python manage.py test", [("test", "python manage.py test")]),
        ("./scripts/run_tests.sh", [("test", "./scripts/run_tests.sh")]),
        ("make test", [("test", "make test")]),
        ("timeout 10m xvfb-run -a npm test", [("test", "npm test")]),
        ("sudo -E env PATH=$PATH pytest", [("test", "pytest")]),
        ("docker compose run --rm app pytest", [("test", "pytest")]),
        ("find . -name '*_test.py' -exec pytest {} +", [("test", "pytest")]),
        ("coverage run -m pytest", [("test", "coverage run")]),
        ("cd web && npm ci && npm run test:unit", [
            ("setup", "cd"), ("setup", "npm ci"), ("test", "npm run test:unit"),
        ]),
    ],
)  # fmt: skip
def test_test_runners_are_recognised(line: str, expected: list[tuple[str, str]]) -> None:
    assert _roles(line) == expected


@pytest.mark.parametrize(
    ("line", "mode"),
    [
        ("py.test tests --collectonly", "pytest --collectonly"),
        ("uv run --frozen python3 -m pytest -q --co", "python -m pytest --co"),
        ('bash -ec "pytest --collect-only"', "pytest --collect-only"),
        ("coverage run -m pytest -q --co", "coverage run -m pytest --co"),
        ("python -m coverage run -m pytest --co", "coverage run -m pytest --co"),
        ("coverage run --source app -m pytest --setup-plan", "coverage run -m pytest --setup-plan"),
        ("python -m pytest --fixtures", "python -m pytest --fixtures"),
        ("go test ./... -list .", "go test -list"),
        ("go test -list=Test ./...", "go test -list"),
        ("go test -c", "go test -c"),
        ("dotnet test --list-tests", "dotnet test --list-tests"),
        ("npx jest --listTests", "jest --listTests"),
        ("npx jest --list-tests=true", "jest --list-tests=true"),
        ("pnpm exec vitest list", "vitest list"),
        ("npx playwright test --list", "playwright test --list"),
        ("cargo test --workspace --no-run", "cargo test --no-run"),
    ],
)
def test_non_executing_test_modes(line: str, mode: str) -> None:
    assert _roles(line) == [("test-prep", mode)]


@pytest.mark.parametrize(
    "line",
    [
        "pytest --cov=demo",
        "go test ./... -args -list",
        "coverage run tests.py -m pytest --collect-only",
        "dotnet test -- --list-tests",
        "pytest -- --collect-only",
        "jest --listTests=false",
        "jest --listTests false",
        "jest --listTests --no-listTests",
        "vitest run list",
        "cargo test -- --no-run",
        "npx playwright test --list-only.spec.ts",
        "python scripts/run_tests.py --co",
    ],
)
def test_arguments_that_do_not_select_a_discovery_mode(line: str) -> None:
    assert analyze_line(line).parts[0].role is Role.TEST


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("pip install -r requirements.txt", [("setup", "pip install")]),
        ("pytest --version", [("setup", "pytest")]),
        ("ruff check .", [("work", "ruff")]),
        ("mypy --strict src", [("work", "mypy")]),
        ("cargo build --release", [("work", "cargo build")]),
        ("./gradlew build -x test", [("work", "gradle build")]),
        ("mvn -B package -DskipTests", [("work", "mvn package")]),
        ("tox -e lint", [("work", "tox -e lint")]),
        ('echo "All tests passed"', [("print", "echo")]),
        ("echo ok > /dev/null", [("print", "echo")]),
        ("echo done > status.txt", [("setup", "echo")]),
        ('echo "::set-output name=version::1.2.0"', [("setup", "echo")]),
        ('echo "##vso[task.setvariable variable=tag]v1"', [("setup", "echo")]),
        ("set -euo pipefail", [("setup", "set")]),
        ("./scripts/deploy.sh", [("other", "./scripts/deploy.sh")]),
        ("npm run lint", [("other", "npm run lint")]),
        ("echo $(pytest)", [("other", "echo")]),
    ],
)
def test_other_commands_are_not_tests(line: str, expected: list[tuple[str, str]]) -> None:
    assert _roles(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "pytest || true",
        'npm test || echo "tests failed"',
        "go test ./... || exit 0",
        "make test || :",
        "! pytest",
        "python -m pytest -q 2>&1 || true",
        "pytest -q || { echo failed; exit 0; }",
        "pytest || cat log.txt",
        'bash -c "pytest || true"',
        'bash -c "pytest; echo done"',
        "pytest | tee out.txt",
    ],
)
def test_discarded_test_failures_are_swallowed(line: str) -> None:
    assert all(part.swallowed for part in _tests(analyze_line(line).parts))


@pytest.mark.parametrize(
    "line",
    [
        "pytest",
        "pytest || exit 1",
        "pytest -q || (echo failed; exit 1)",
        "pytest && echo ok",
        "pytest; true",
        'bash -ec "pytest; echo done"',
        "cd web && npm ci && npm test",
    ],
)
def test_failures_that_fail_the_job_are_strict(line: str) -> None:
    for part in _tests(analyze_line(line).parts):
        assert (part.swallowed, part.guarded) == ("", "")


def test_swallowing_names_the_list_that_discards_the_failure() -> None:
    (test, _) = analyze_line("python -m pytest -q 2>&1 || true").parts
    assert test.swallowed == (
        "is in `python -m pytest -q 2>&1 || true`, which succeeds even when it fails"
    )


def test_if_conditions_are_guarded_not_strict() -> None:
    line = analyze_line("if ! pytest; then exit 1; fi")
    (test,) = _tests(line.parts)
    assert test.guarded == "is an if or while condition"
    assert not test.swallowed


def test_set_plus_e_lets_the_script_continue() -> None:
    rows = analyze_script([("set +e\npytest\necho done\n", 10)])
    assert [(r.line_start, r.text) for r in rows] == [
        (10, "set +e"),
        (11, "pytest"),
        (12, "echo done"),
    ]
    (test,) = _tests(rows[1].shell.parts)
    assert "after `set +e`" in test.swallowed
    assert "`echo done`" in test.swallowed


def test_set_plus_e_with_an_exit_status_check_is_uncertain() -> None:
    rows = analyze_script([("set +e\npytest\nstatus=$?\nexit $status\n", 1)])
    (test,) = _tests(rows[1].shell.parts)
    assert not test.swallowed
    assert test.guarded


def test_failure_before_and_does_not_stop_a_set_e_script() -> None:
    rows = analyze_script([("pytest && echo ok\necho done\n", 1)])
    (test,) = _tests(rows[0].shell.parts)
    assert "set -e ignores a failure before && or ||" in test.swallowed
    last = analyze_script([("pip install .\npytest && echo ok\n", 1)])
    assert _tests(last[1].shell.parts)[0].swallowed == ""


def test_shells_that_check_only_the_last_command() -> None:
    rows = analyze_script(
        [("pytest\necho done\n", 1)], errexit=False, note="PowerShell checks the last command"
    )
    (test,) = _tests(rows[0].shell.parts)
    assert "PowerShell checks the last command" in test.swallowed


@pytest.mark.parametrize(
    ("script", "swallowed", "guarded"),
    [
        ("pytest\necho done\n", False, True),
        ("pytest || echo failed\n", False, True),
        ("pytest\nexit 0\n", True, False),
        ("pytest || exit 0\n", True, False),
        ("pip install .\npytest\n", False, False),
    ],
)
def test_powershell_and_cmd_keep_the_last_program_status(
    script: str, swallowed: bool, guarded: bool
) -> None:
    rows = analyze_script(
        [(script, 1)],
        errexit=False,
        note="PowerShell fails a step when the last program it ran failed",
        sticky=True,
    )
    (test,) = [p for row in rows for p in row.shell.parts if p.role is Role.TEST]
    assert (bool(test.swallowed), bool(test.guarded)) == (swallowed, guarded)


@pytest.mark.parametrize(
    ("pipefail", "swallowed", "guarded"),
    [(True, False, False), (False, True, False), (None, False, True)],
)
def test_pipes_follow_the_pipefail_setting(
    pipefail: bool | None, swallowed: bool, guarded: bool
) -> None:
    rows = analyze_script([("pytest | tee report.txt\necho done\n", 1)], pipefail=pipefail)
    (test,) = _tests(rows[0].shell.parts)
    assert (bool(test.swallowed), bool(test.guarded)) == (swallowed, guarded)


def test_set_o_pipefail_in_the_script_counts() -> None:
    rows = analyze_script([("set -eo pipefail\npytest | tee report.txt\necho done\n", 1)])
    (test,) = _tests(rows[1].shell.parts)
    assert (test.swallowed, test.guarded) == ("", "")


def test_unbalanced_quotes_make_the_line_incomplete() -> None:
    line = analyze_line("pytest -q 'unbalanced")
    assert not line.complete
    assert [part.role for part in line.parts] == [Role.OTHER]


def test_hostile_input_is_bounded() -> None:
    assert not analyze_line("echo " + "a " * 5000).complete
    nested = analyze_line("eval " * 60 + "pytest")
    assert nested.parts
    assert analyze_line("(" * 300 + "pytest" + ")" * 300).parts


def test_script_lines_join_continuations_and_skip_heredocs() -> None:
    script = (
        "# comment\n"
        "pip install -e . \\\n"
        "  --quiet\n"
        "cat <<EOF > config.ini\n"
        "pytest\n"
        "EOF\n"
        'echo "two\n'
        'lines"\n'
        "pytest -q\n"
    )
    assert list(script_lines(script, 5)) == [
        (6, 7, "pip install -e . --quiet"),
        (8, 8, "cat <<EOF > config.ini"),
        (11, 12, 'echo "two\nlines"'),
        (13, 13, "pytest -q"),
    ]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("run_tests.sh", True),
        ("runIntegrationTests", True),
        ("test:unit", True),
        ("scripts/e2e.sh", True),
        ("deploy.sh", False),
        ("contest.py", False),
    ],
)
def test_is_test_name(name: str, expected: bool) -> None:
    assert is_test_name(name) is expected


def test_resolve_strips_wrappers_and_runners() -> None:
    call = resolve(["sudo", "-E", "env", "CI=1", "uv", "run", "--frozen", "pytest", "-q"])
    assert call == Call(Role.TEST, "pytest", "pytest", ("-q",))
