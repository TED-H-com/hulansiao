"""What the programs of a CI command line do: run tests, print, set up, other work.

Wrappers that only change the environment (env, sudo, timeout, xvfb-run) and runners that
execute another command (uv run, poetry run, npx, bundle exec, conda run) are stripped
first. The remaining program and its arguments are matched against tables of test runners,
setup and print commands, and tools that lint, type-check, build or publish. Task runners
and package scripts (make test, npm run test:unit, pdm run tests) count as tests when the
target or script name says so. Anything else is OTHER: it may run anything, including tests.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class Role(StrEnum):
    """What a simple command does, as far as the outcome of a CI job is concerned."""

    TEST = "test"
    TEST_PREP = "test-prep"  # explicitly collect, list or compile without executing test cases
    PRINT = "print"
    SETUP = "setup"
    WORK = "work"
    SHELL = "shell"
    OTHER = "other"


# --------------------------------------------------------------------------- vocabulary


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_TEST_WORDS: Final = frozenset(
    {
        "test", "tests", "testing", "runtests", "unittest", "unittests", "spec", "specs",
        "e2e", "integration", "coverage", "cov", "pytest", "jest", "vitest", "mocha",
        "cypress", "playwright", "tox", "nox", "ctest", "phpunit", "rspec", "karma",
    }
)  # fmt: skip
#: Test programs, subject to the non-executing modes checked by _test_prep.
_TEST_PROGRAMS: Final = frozenset(
    {
        "pytest", "nosetests", "nose2", "tox", "nox", "jest", "vitest", "mocha", "ava",
        "jasmine", "tap", "rspec", "phpunit", "pest", "paratest", "ctest", "behave", "trial",
        "green", "stestr", "testr", "cucumber", "cucumber-js", "testcafe", "codeceptjs",
        "protractor", "robot", "pabot", "ward", "tavern-ci", "bats", "busted", "prove",
        "gotestsum", "ginkgo", "richgo", "kaocha", "web-test-runner", "wtr",
    }
)  # fmt: skip
_CAMEL = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
_PRINT_PROGRAMS: Final = frozenset(
    {
        "echo", "printf", "true", ":", "sleep", "date", "whoami", "pwd", "printenv", "uname",
        "hostname", "ls", "dir", "cat", "tree", "wait", "clear", "nproc", "df", "du", "free",
        "id", "uptime", "lscpu", "cowsay", "figlet", "lsb_release",
    }
)  # fmt: skip
_SETUP_PROGRAMS: Final = frozenset(
    {
        "cd", "pushd", "popd", "export", "set", "unset", "shopt", "alias", "ulimit", "umask",
        "trap", "local", "declare", "typeset", "readonly", "read", "hash", "type", "which",
        "where", "mkdir", "cp", "mv", "rm", "rmdir", "touch", "chmod", "chown", "ln", "tar",
        "unzip", "zip", "gzip", "gunzip", "7z", "sed", "awk", "grep", "egrep", "jq", "yq",
        "tee", "sort", "uniq", "head", "tail", "wc", "cut", "tr", "basename", "dirname",
        "realpath", "readlink", "sha256sum", "shasum", "md5sum", "base64", "curl", "wget",
        "git", "apt", "apt-get", "yum", "dnf", "apk", "brew", "choco", "snap", "pacman",
        "zypper", "port", "scoop", "winget", "add-apt-repository", "update-alternatives",
        "locale-gen", "ssh-keyscan", "ssh-agent", "ssh-add", "gpg", "corepack", "nvm", "fnm",
        "volta", "pyenv", "rustup", "sdk", "virtualenv", "pipx", "gem", "envsubst",
        "systemctl", "service", "setx", "install", "openssl", "keytool", "xz", "rsync",
        "scp", "ssh", "npm-cli-login", "ldconfig", "useradd", "groupadd", "usermod",
        "mount", "Xvfb", "xvfb", "dbus-launch", "sysctl", "fc-cache", "patch",
    }
)  # fmt: skip
#: Programs that lint, type-check, format, build, publish or deploy: none runs the tests.
_WORK_PROGRAMS: Final = frozenset(
    {
        "ruff", "flake8", "pylint", "pyflakes", "pycodestyle", "pydocstyle", "black",
        "isort", "autopep8", "yapf", "mypy", "dmypy", "pyright", "basedpyright", "pytype",
        "pyre", "bandit", "safety", "pip-audit", "vulture", "radon", "xenon", "codespell",
        "yamllint", "markdownlint", "markdownlint-cli2", "shellcheck", "shfmt", "hadolint",
        "actionlint", "golangci-lint", "staticcheck", "gofmt", "goimports", "rustfmt",
        "cppcheck", "clang-tidy", "clang-format", "checkov", "tflint", "semgrep", "trivy",
        "gitleaks", "trufflehog", "eslint", "prettier", "stylelint", "biome", "oxlint",
        "tsc", "vue-tsc", "svelte-check", "standard", "xo", "sphinx-build", "mkdocs",
        "jekyll", "hugo", "twine", "check-manifest", "pyroma", "doc8", "rstcheck",
        "interrogate", "commitlint", "lychee", "gh", "aws", "gcloud", "az", "kubectl",
        "helm", "terraform", "pulumi", "flyctl", "vercel", "netlify", "firebase", "heroku",
        "codecov", "coveralls", "sonar-scanner", "diff", "cmp", "editorconfig-checker",
        "typos", "taplo", "dprint", "zizmor", "deptry", "pyupgrade", "docformatter",
        "license-checker", "reuse", "cspell", "remark", "htmlhint", "jsonlint",
        "kubeconform", "kubeval", "conftest", "javac", "gcc", "g++", "clang", "rustc",
        "tsup", "esbuild", "rollup", "webpack", "vite", "parcel", "swc", "babel", "pyinstaller",
        "maturin", "cibuildwheel", "auditwheel", "delocate-wheel", "wheel", "flit", "nuitka",
        "pdoc", "typedoc", "jsdoc", "doxygen", "asciidoctor", "pandoc", "ktlint", "detekt",
        "swiftlint", "swiftformat", "rubocop", "phpstan", "psalm", "php-cs-fixer", "phpcs",
        "credo", "dialyzer", "elm-format", "ormolu", "hlint", "luacheck", "stylua",
        "scalafmt", "scalafix", "buf", "protoc", "sqlfluff", "ansible-lint", "kube-linter",
        "dockerfilelint", "lint-staged", "knip", "depcheck", "madge", "size-limit",
        "publint", "attw", "changeset", "semantic-release", "release-it", "standard-version",
    }
)  # fmt: skip
_SHELL_WORDS: Final = frozenset(
    {
        "if", "then", "else", "elif", "fi", "for", "in", "do", "done", "while", "until",
        "case", "esac", "function", "select", "[", "[[", "]", "]]", "test", "return",
        "break", "continue", "shift", "getopts", "let", "{", "}",
    }
)  # fmt: skip
#: Keywords that may precede the command of a line ("then pytest", "do npm test").
_LEADING_KEYWORDS: Final = frozenset(
    {"if", "then", "else", "elif", "do", "while", "until", "time", "{", "}", "!"}
)
_VERSION_ARGS: Final = frozenset({"--version", "version", "--help", "-h", "help", "-V"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
_DURATION = re.compile(r"^\d+(?:\.\d+)?[smhd]?$")
_PYTHON = re.compile(r"^(?:python|pypy)(?:\d+(?:\.\d+)*)?[dmu]?$|^py$")
_PIP = re.compile(r"^pip\d*(?:\.\d+)?$")
#: echo lines that CI services read as commands (outputs, variables, PATH), not as messages.
_WORKFLOW_COMMAND = re.compile(
    r"\s*(?:::(?:set-output|save-state|set-env|add-path|add-mask)\b|"
    r"##vso\[task\.(?:setvariable|prependpath|setsecret)\b|##teamcity\[setParameter\b)",
    re.IGNORECASE,
)
_SCRIPT_SUFFIX = re.compile(r"\.(?:sh|bash|zsh|py|rb|pl|js|mjs|cjs|ts|ps1|bat|cmd|php|r|jl)$")
_ALIASES: Final = {
    "gradlew": "gradle",
    "mvnw": "mvn",
    "gmake": "make",
    "py.test": "pytest",
    "bazelisk": "bazel",
    "buck2": "buck",
    "podman": "docker",
    "nerdctl": "docker",
    "inv": "invoke",
    "yarnpkg": "yarn",
    "pnpx": "npx",
    "bunx": "npx",
    "micromamba": "conda",
    "mamba": "conda",
    "powershell": "pwsh",
    "zsh": "bash",
    "sh": "bash",
    "dash": "bash",
    "ksh": "bash",
    "fish": "bash",
    "rscript": "rscript",
}

#: Commands that only put another command in a particular environment, with the options
#: that take a value.
_WRAPPERS: Final[dict[str, frozenset[str]]] = {
    "sudo": frozenset({"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U", "--user"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "time": frozenset({"-f", "--format", "-o", "--output"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "ionice": frozenset({"-c", "-n", "-p", "--class", "--classdata"}),
    "nohup": frozenset(),
    "exec": frozenset({"-a"}),
    "command": frozenset(),
    "builtin": frozenset(),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "timeout": frozenset({"-k", "-s", "--kill-after", "--signal"}),
    "xvfb-run": _words(
        "-s --server-args -n --server-num -e --error-file -f --auth-file -p --xauth-protocol -w "
        "--wait"
    ),
    "unbuffer": frozenset(),
    "chronic": frozenset(),
    "catchsegv": frozenset(),
    "dbus-run-session": frozenset(),
}
_UV_VALUE_FLAGS: Final = frozenset(
    {
        "--with", "--with-editable", "--with-requirements", "--extra", "--group",
        "--only-group", "--no-group", "--package", "-p", "--python", "--directory",
        "--project", "--env-file", "--index", "--default-index", "--index-url",
        "--extra-index-url", "--find-links", "-f", "--resolution", "--prerelease",
        "--exclude-newer", "--config-file", "--cache-dir", "--python-preference", "--color",
        "--index-strategy", "--keyring-provider", "--link-mode", "-P", "--upgrade-package",
        "--reinstall-package", "-C", "--config-setting", "--from",
    }
)  # fmt: skip


@dataclass(frozen=True)
class _Runner:
    """A command that runs the rest of its arguments as another command."""

    subcommands: frozenset[str]
    value_flags: frozenset[str]
    scripts: bool = False  # the next word may name a project script rather than a program


_RUNNERS: Final[dict[str, _Runner]] = {
    "uv": _Runner(frozenset({"run"}), _UV_VALUE_FLAGS),
    "uvx": _Runner(frozenset(), _UV_VALUE_FLAGS),
    "poetry": _Runner(frozenset({"run"}), frozenset({"-C", "--directory", "-P", "--project"})),
    "pipenv": _Runner(frozenset({"run"}), frozenset(), scripts=True),
    "pdm": _Runner(frozenset({"run"}), frozenset({"-p", "--project", "--venv"}), scripts=True),
    "hatch": _Runner(frozenset({"run"}), frozenset({"-e", "--env"}), scripts=True),
    "rye": _Runner(frozenset({"run"}), frozenset({"--pyproject"}), scripts=True),
    "conda": _Runner(frozenset({"run"}), frozenset({"-n", "--name", "-p", "--prefix", "--cwd"})),
    "npx": _Runner(frozenset(), frozenset({"-p", "--package", "-c", "--call"})),
    "pipx": _Runner(frozenset({"run"}), frozenset({"--spec", "--python", "--pip-args"})),
    "bundle": _Runner(frozenset({"exec"}), frozenset({"--gemfile"})),
    "doppler": _Runner(frozenset({"run"}), frozenset({"-p", "--project", "-c", "--config"})),
    "op": _Runner(frozenset({"run"}), frozenset({"--env-file"})),
    "npm": _Runner(frozenset({"exec", "x"}), frozenset({"-p", "--package", "-c", "--call"})),
    "pnpm": _Runner(frozenset({"exec", "dlx"}), frozenset({"-C", "--dir", "--filter", "-F"})),
    "yarn": _Runner(frozenset({"exec", "dlx"}), frozenset({"-p", "--package"})),
    "bun": _Runner(frozenset({"x"}), frozenset()),
}
_NPM_SETUP: Final = frozenset(
    {
        "ci", "install", "i", "add", "update", "up", "upgrade", "config", "set", "cache",
        "link", "prune", "dedupe", "rebuild", "version", "ls", "list", "outdated", "view",
        "whoami", "login", "pkg", "init", "remove", "rm", "uninstall", "fetch", "store",
        "setup", "env", "approve-builds", "import", "patch", "plugin", "policies",
    }
)  # fmt: skip
_NPM_WORK: Final = frozenset({"audit", "publish", "pack", "build", "lint", "pm"})
_NPM_VALUE_FLAGS: Final = frozenset(
    {"--prefix", "-C", "--dir", "-w", "--workspace", "--filter", "-F", "--cwd"}
)
_TASK_RUNNERS: Final = frozenset(
    {"make", "just", "task", "invoke", "mage", "rake", "earthly", "doit", "nx", "turbo",
     "lerna", "moon", "go-task", "cake", "fake", "psake", "grunt", "gulp"}
)  # fmt: skip
_TASK_VALUE_FLAGS: Final = frozenset(
    {"-f", "--file", "-C", "--directory", "--makefile", "-I", "--include-dir", "--justfile",
     "-d", "--working-directory", "--dir", "-o", "--old-file"}
)  # fmt: skip
#: Program -> (test, work, setup) subcommands, for tools with a fixed command set.
_SUBCOMMANDS: Final[dict[str, tuple[frozenset[str], frozenset[str], frozenset[str]]]] = {
    "go": (
        frozenset({"test"}),
        frozenset({"vet", "build", "fmt", "doc", "list", "version", "env", "tool"}),
        frozenset({"mod", "get", "install", "work", "clean", "download"}),
    ),
    "cargo": (
        frozenset({"test", "nextest", "tarpaulin", "llvm-cov", "miri", "insta", "careful"}),
        _words(
            "build check clippy fmt doc audit deny publish package udeps machete semver-checks "
            "outdated msrv sort about vet"
        ),
        _words("fetch install update generate-lockfile binstall vendor metadata tree login"),
    ),
    "dotnet": (
        frozenset({"test", "vstest"}),
        frozenset({"build", "format", "publish", "pack", "msbuild", "clean", "nuget"}),
        frozenset({"restore", "tool", "workload", "new", "dev-certs", "--info"}),
    ),
    "swift": (frozenset({"test"}), frozenset({"build", "package", "format"}), frozenset()),
    "flutter": (
        frozenset({"test"}),
        frozenset({"analyze", "build", "format", "gen-l10n"}),
        frozenset({"pub", "doctor", "config", "precache", "packages", "upgrade", "channel"}),
    ),
    "dart": (
        frozenset({"test"}),
        frozenset({"analyze", "format", "compile", "doc", "fix"}),
        frozenset({"pub"}),
    ),
    "deno": (
        frozenset({"test"}),
        frozenset({"lint", "fmt", "check", "compile", "doc", "publish", "info"}),
        frozenset({"install", "cache", "upgrade", "add"}),
    ),
    "bazel": (
        frozenset({"test", "coverage"}),
        frozenset({"build", "query", "cquery", "aquery", "info", "fetch", "clean", "mod"}),
        frozenset({"shutdown", "version"}),
    ),
    "pants": (
        frozenset({"test"}),
        frozenset({"lint", "fmt", "check", "package", "tailor", "update-build-files"}),
        frozenset({"export"}),
    ),
    "buck": (frozenset({"test"}), frozenset({"build", "query", "targets", "audit"}), frozenset()),
    "meson": (
        frozenset({"test"}),
        frozenset({"setup", "compile", "configure", "install", "dist", "introspect"}),
        frozenset(),
    ),
    "mix": (
        frozenset({"test", "coveralls", "coveralls.json", "coveralls.github"}),
        _words("compile format credo dialyzer docs hex.audit deps.audit sobelow xref"),
        frozenset({"deps.get", "deps.compile", "local.hex", "local.rebar"}),
    ),
    "lein": (
        frozenset({"test", "midje", "kaocha", "cloverage"}),
        frozenset({"check", "uberjar", "jar", "compile", "eastwood", "kibit", "cljfmt"}),
        frozenset({"deps"}),
    ),
    "cypress": (frozenset({"run"}), frozenset(), frozenset({"install", "verify", "cache"})),
    "playwright": (frozenset({"test"}), frozenset(), frozenset({"install", "install-deps"})),
    "karma": (frozenset({"start", "run"}), frozenset(), frozenset({"init"})),
    "wdio": (frozenset({"run"}), frozenset(), frozenset({"config"})),
    "pip": (
        frozenset(),
        frozenset(),
        _words(
            "install download freeze list show check uninstall config cache wheel index inspect "
            "debug hash completion"
        ),
    ),
    "poetry": (
        frozenset(),
        frozenset({"build", "publish"}),
        _words(
            "install lock add remove update config self env source show export check version sync "
            "new init cache debug"
        ),
    ),
    "pipenv": (
        frozenset(),
        frozenset({"check", "scan"}),
        _words(
            "install sync lock update uninstall clean graph requirements verify --venv --py --where"
        ),
    ),
    "rye": (
        frozenset({"test"}),
        frozenset({"build", "publish", "lint", "fmt"}),
        _words("sync lock add remove pin fetch toolchain tools self init show config install"),
    ),
    "rails": (
        frozenset({"test", "spec", "test:system"}),
        frozenset({"assets:precompile", "zeitwerk:check"}),
        frozenset({"db:create", "db:migrate", "db:setup", "db:schema:load", "db:prepare"}),
    ),
    "composer": (
        frozenset({"test"}),
        frozenset({"audit"}),
        _words(
            "install update require validate dump-autoload config global self-update show outdated "
            "remove create-project"
        ),
    ),
}


# --------------------------------------------------------------------------- classification


@dataclass(frozen=True)
class Call:
    """A classified command: its role, a short name for reports, the program and arguments."""

    role: Role
    tool: str
    program: str = ""
    args: tuple[str, ...] = ()


@dataclass(frozen=True)
class Nested:
    """A command that runs another command line (script) or command (words).

    errexit and pipefail are the options of a new shell that runs the script (bash -ec);
    None when the command runs in the current shell (eval) or runs a single command.
    """

    label: str
    script: str | None = None
    words: tuple[str, ...] = ()
    errexit: bool | None = None
    pipefail: bool | None = None


def _program(word: str) -> str:
    name = word.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat"):
        name = name.removesuffix(suffix)
    if _PYTHON.match(name):
        return "python"
    if _PIP.match(name):
        return "pip"
    return _ALIASES.get(name, name)


def is_test_name(name: str) -> bool:
    """True when a script, target or file name says it runs tests (run_tests.sh, test:unit)."""
    stem = _SCRIPT_SUFFIX.sub("", name.rsplit("/", 1)[-1])
    found = {w.lower() for w in _CAMEL.findall(stem)}
    found.update(re.split(r"[^a-z0-9]+", stem.lower()))
    return not found.isdisjoint(_TEST_WORDS)


def _skip_options(args: Sequence[str], value_flags: frozenset[str]) -> list[str]:
    rest = list(args)
    while rest and rest[0].startswith("-") and rest[0] != "-":
        flag = rest.pop(0)
        if flag == "--":
            break
        if flag in value_flags and rest:
            rest.pop(0)
    return rest


def _positional(args: Sequence[str], value_flags: frozenset[str] = frozenset()) -> int | None:
    """Index of the first argument that is not an option or an option's value."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            return i + 1 if i + 1 < len(args) else None
        if arg.startswith("-") and arg != "-":
            i += 2 if arg in value_flags else 1
            continue
        return i
    return None


def resolve(words: Sequence[str]) -> Call | Nested:
    """Strip wrappers (env, sudo, timeout, uv run, npx ...) and classify what remains."""
    rest = list(words)
    via = ""
    keyword = False
    for _ in range(10):
        while rest and _ASSIGNMENT.match(rest[0]):
            rest.pop(0)
        if rest and rest[0] in _LEADING_KEYWORDS:
            rest.pop(0)
            keyword = True
            continue
        if not rest:
            break
        program, tail = _program(rest[0]), rest[1:]
        if program in _WRAPPERS:
            if program == "command" and tail[:1] in (["-v"], ["-V"]):
                return Call(Role.SETUP, "command -v", program, tuple(tail))
            if program == "env" and all(a.startswith("-") or _ASSIGNMENT.match(a) for a in tail):
                return Call(Role.PRINT, "env", program, tuple(tail))
            rest = _skip_options(tail, _WRAPPERS[program])
            if program == "timeout" and rest and _DURATION.match(rest[0]):
                rest = rest[1:]
            continue
        if program == "uv" and tail[:2] == ["tool", "run"]:
            rest = _skip_options(tail[2:], _UV_VALUE_FLAGS)
            continue
        runner = _RUNNERS.get(program)
        sub = tail[0] if tail else ""
        if runner is not None and (not runner.subcommands or sub in runner.subcommands):
            rest = _skip_options(tail[1:] if runner.subcommands else tail, runner.value_flags)
            via = f"{program} run" if runner.scripts else via
            continue
        break
    if not rest:
        return Call(Role.SHELL if keyword else Role.SETUP, "")
    word, program, args = rest[0], _program(rest[0]), tuple(rest[1:])
    if via and is_test_name(word):
        return _test_prep(Call(Role.TEST, f"{via} {word}", program, args))
    call = _classify(word, program, args)
    return _test_prep(call) if isinstance(call, Call) and call.role is Role.TEST else call


def _test_prep(call: Call) -> Call:
    """Recognise runner-specific discovery and compile-only modes after stripping wrappers.

    Keep a short label with the decisive option even when the full command is truncated.
    A similarly named project script or an argument after `--` need not use these options.
    """
    tool, args = call.tool, call.args
    runner = call.program
    if "--" in args:
        args = args[: args.index("--")]
    if tool == "python -m pytest":
        runner = "pytest"
    elif tool in ("coverage run", "python -m coverage") and args[:1] == ("run",):
        # Only follow an explicit module invocation, never a script's own arguments.
        module = _positional(args[1:], frozenset({"--source", "--include", "--omit", "--rcfile"}))
        if module is not None and module > 0 and args[module : module + 2] == ("-m", "pytest"):
            runner, args = "pytest", args[module + 2 :]
            tool = "coverage run -m pytest"
    mode = ""
    if runner == "pytest":
        prep = (
            "--co",
            "--collect-only",
            "--collectonly",
            "--fixtures",
            "--fixtures-per-test",
            "--setup-plan",
            "--setup-only",
        )
        mode = next((a for a in args if a in prep), "")
    elif runner == "jest":
        for i, arg in enumerate(args):
            if arg in ("--listTests", "--list-tests"):
                mode = "" if args[i + 1 : i + 2] == ("false",) else arg
            elif arg in ("--listTests=true", "--list-tests=true"):
                mode = arg
            elif arg in (
                "--no-listTests",
                "--no-list-tests",
                "--listTests=false",
                "--list-tests=false",
            ):
                mode = ""
    elif runner == "vitest" and args[:1] == ("list",):
        mode = "list"
    elif tool == "playwright test" and "--list" in args:
        mode = "--list"
    elif tool == "cargo test" and "--no-run" in args:
        mode = "--no-run"
    elif tool == "dotnet test" and "--list-tests" in args:
        mode = "--list-tests"
    elif tool == "go test":
        if "-args" in args:
            args = args[: args.index("-args")]
        if "-c" in args:
            mode = "-c"
        elif any(a in ("-list", "--list") or a.startswith(("-list=", "--list=")) for a in args):
            mode = "-list"
    if mode:
        return Call(Role.TEST_PREP, f"{tool} {mode}", call.program, call.args)
    return call


def _classify(word: str, program: str, args: tuple[str, ...]) -> Call | Nested:
    quiet = program in _PRINT_PROGRAMS or program in _SHELL_WORDS
    if len(args) == 1 and args[0] in _VERSION_ARGS and not quiet:
        return Call(Role.SETUP, program, program, args)
    handler = _HANDLERS.get(program)
    if handler is not None:
        return handler(word, program, args)
    for table, role in (
        (_TEST_PROGRAMS, Role.TEST),
        (_PRINT_PROGRAMS, Role.PRINT),
        (_SETUP_PROGRAMS, Role.SETUP),
        (_WORK_PROGRAMS, Role.WORK),
        (_SHELL_WORDS, Role.SHELL),
    ):
        if program in table:
            return Call(role, program, program, args)
    if program in _SUBCOMMANDS:
        return _by_subcommand(program, args)
    if "/" in word or _SCRIPT_SUFFIX.search(word.lower()):
        return Call(Role.TEST if is_test_name(word) else Role.OTHER, word, program, args)
    return Call(Role.OTHER, program, program, args)


def _by_subcommand(program: str, args: tuple[str, ...]) -> Call:
    tests, work, setup = _SUBCOMMANDS[program]
    index = _positional(args)
    sub = args[index] if index is not None else ""
    if sub in tests:
        return Call(Role.TEST, f"{program} {sub}", program, args)
    if sub in work:
        return Call(Role.WORK, f"{program} {sub}", program, args)
    if sub in setup:
        return Call(Role.SETUP, f"{program} {sub}", program, args)
    return Call(Role.OTHER, f"{program} {sub}".strip(), program, args)


_Handler = Callable[[str, str, tuple[str, ...]], Call | Nested]


def _python(word: str, program: str, args: tuple[str, ...]) -> Call | Nested:
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "-m" and i + 1 < len(args):
            return _python_module(args[i + 1], args[i + 2 :])
        if arg.startswith("-m") and len(arg) > 2:
            return _python_module(arg[2:], args[i + 1 :])
        if arg == "-c":
            code = args[i + 1] if i + 1 < len(args) else ""
            role = Role.TEST if re.search(r"\b(?:pytest|unittest)\.main\b", code) else Role.OTHER
            return Call(role, "python -c", program, args)
        if arg in ("--version", "-V", "-VV"):
            return Call(Role.SETUP, "python --version", program, args)
        if arg in ("-W", "-X", "-Q"):
            i += 2
            continue
        if arg.startswith("-"):
            i += 1
            continue
        name, rest = arg.rsplit("/", 1)[-1], args[i + 1 :]
        if name == "manage.py" and rest[:1] == ("test",):
            return Call(Role.TEST, "python manage.py test", program, args)
        if name == "setup.py":
            if "test" in rest or "pytest" in rest:
                return Call(Role.TEST, "python setup.py test", program, args)
            if set(rest) & {"install", "develop", "egg_info"}:
                return Call(Role.SETUP, "python setup.py", program, args)
            return Call(Role.WORK, "python setup.py", program, args)
        role = Role.TEST if is_test_name(arg) else Role.OTHER
        return Call(role, f"python {arg}", program, args)
    return Call(Role.OTHER, "python", program, args)


_PY_TEST_MODULES: Final = frozenset(
    {"pytest", "unittest", "nose", "nose2", "tox", "nox", "doctest", "green", "trial",
     "twisted.trial", "xmlrunner", "behave", "ward", "testtools.run", "subunit.run", "stestr"}
)  # fmt: skip
_PY_WORK_MODULES: Final = frozenset(
    {"build", "mypy", "ruff", "flake8", "black", "isort", "pylint", "pyright", "bandit",
     "pip_audit", "compileall", "py_compile", "twine", "mkdocs", "sphinx", "pyflakes",
     "pycodestyle", "pydocstyle", "json.tool", "tabnanny", "check_manifest", "codespell",
     "vulture", "pyupgrade", "autoflake", "docformatter", "interrogate", "PyInstaller",
     "nuitka", "pdoc", "zipapp", "maturin", "cibuildwheel", "auditwheel", "wheel"}
)  # fmt: skip
_PY_SETUP_MODULES: Final = frozenset(
    {"pip", "venv", "ensurepip", "virtualenv", "pipx", "site", "sysconfig", "platform"}
)


def _python_module(module: str, rest: Sequence[str]) -> Call | Nested:
    tool = f"python -m {module}"
    if module == "coverage":
        role = Role.TEST if list(rest[:1]) == ["run"] else Role.WORK
        return Call(role, tool, "python", tuple(rest))
    if module == "django":
        role = Role.TEST if "test" in rest else Role.OTHER
        return Call(role, tool, "python", tuple(rest))
    if module in _PY_TEST_MODULES:
        return Call(Role.TEST, tool, "python", tuple(rest))
    if module in _PY_WORK_MODULES:
        return Call(Role.WORK, tool, "python", tuple(rest))
    if module in _PY_SETUP_MODULES:
        return Call(Role.SETUP, tool, "python", tuple(rest))
    if module in _HANDLERS or module in _SUBCOMMANDS or module in _TEST_PROGRAMS:
        return _classify(module, module, tuple(rest))
    if is_test_name(module.replace(".", "/")):
        return Call(Role.TEST, tool, "python", tuple(rest))
    return Call(Role.OTHER, tool, "python", tuple(rest))


def _coverage(word: str, program: str, args: tuple[str, ...]) -> Call:
    index = _positional(args)
    sub = args[index] if index is not None else ""
    role = Role.TEST if sub == "run" else Role.WORK
    return Call(role, f"coverage {sub}".strip(), program, args)


_UV_SETUP: Final = _words(
    "sync lock venv pip tool python add remove export self cache init version tree "
    "generate-shell-completion"
)
_PDM_SETUP: Final = _words(
    "install sync lock add remove update use venv config info list show export self cache "
    "init import outdated env version python shell new status dep clean"
)


def _uv(word: str, program: str, args: tuple[str, ...]) -> Call:
    index = _positional(args, _UV_VALUE_FLAGS)
    sub = args[index] if index is not None else ""
    if sub in ("build", "publish"):
        return Call(Role.WORK, f"uv {sub}", program, args)
    if sub in _UV_SETUP:
        return Call(Role.SETUP, f"uv {sub}", program, args)
    return Call(Role.OTHER, f"uv {sub}".strip(), program, args)


def _pdm_like(word: str, program: str, args: tuple[str, ...]) -> Call:
    """pdm and hatch: built-in commands, or the name of a project script."""
    index = _positional(args, frozenset({"-p", "--project", "-e", "--env"}))
    sub = args[index] if index is not None else ""
    if sub == "test" and program == "hatch":
        return Call(Role.TEST, "hatch test", program, args)
    if sub in ("build", "publish", "fmt", "lint"):
        return Call(Role.WORK, f"{program} {sub}", program, args)
    if sub in _PDM_SETUP:
        return Call(Role.SETUP, f"{program} {sub}", program, args)
    if sub and is_test_name(sub):
        return Call(Role.TEST, f"{program} {sub}", program, args)
    return Call(Role.OTHER, f"{program} {sub}".strip(), program, args)


def _npm_like(word: str, program: str, args: tuple[str, ...]) -> Call:
    index = _positional(args, _NPM_VALUE_FLAGS)
    if index is None:
        return Call(Role.SETUP, program, program, args)
    sub, rest = args[index], args[index + 1 :]
    if sub in ("test", "t", "tst", "install-test", "it", "install-ci-test", "cit"):
        return Call(Role.TEST, f"{program} test", program, args)
    if sub in ("run", "run-script", "rum", "urn"):
        found = _positional(rest)
        script = rest[found] if found is not None else ""
        role = Role.TEST if script and is_test_name(script) else Role.OTHER
        return Call(role, f"{program} run {script}".strip(), program, args)
    if program == "yarn" and sub == "workspace" and len(rest) > 1:
        return _npm_like(word, program, rest[1:])
    if program == "yarn" and sub == "workspaces":
        role = Role.TEST if any(is_test_name(a) for a in rest[1:]) else Role.OTHER
        return Call(role, "yarn workspaces", program, args)
    if program == "bun" and sub == "test":
        return Call(Role.TEST, "bun test", program, args)
    if sub in _NPM_SETUP:
        return Call(Role.SETUP, f"{program} {sub}", program, args)
    if sub in _NPM_WORK and program == "npm":
        return Call(Role.WORK, f"{program} {sub}", program, args)
    if sub in ("audit", "publish", "pack") and program != "npm":
        return Call(Role.WORK, f"{program} {sub}", program, args)
    if program != "npm" and is_test_name(sub):
        return Call(Role.TEST, f"{program} {sub}", program, args)
    return Call(Role.OTHER, f"{program} {sub}", program, args)


def _tasks(word: str, program: str, args: tuple[str, ...]) -> Call:
    targets: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith(("--target=", "--targets=", "-t=")):
            targets.extend(arg.split("=", 1)[1].split(","))
        elif arg in _TASK_VALUE_FLAGS:
            i += 1
        elif not arg.startswith("-") and "=" not in arg:
            targets.append(arg)
        i += 1
    for target in targets:
        name = target.lstrip("+:").rsplit(":", 1)[-1] if program != "rake" else target
        if is_test_name(target) or is_test_name(name) or (program == "make" and name == "check"):
            return Call(Role.TEST, f"{program} {target}", program, args)
    shown = f"{program} {targets[0]}" if targets else program
    return Call(Role.OTHER, shown, program, args)


_MAVEN_TEST_GOALS: Final = frozenset(
    {"test", "verify", "install", "package", "integration-test", "deploy"}
)


def _maven(word: str, program: str, args: tuple[str, ...]) -> Call:
    skip = any(
        a.startswith(("-DskipTests", "-Dmaven.test.skip")) and not a.endswith("=false")
        for a in args
    )
    goals = [a for a in args if not a.startswith("-")]
    for goal in goals:
        if not skip and (
            goal in _MAVEN_TEST_GOALS or goal.endswith((":test", ":integration-test"))
        ):
            return Call(Role.TEST, f"mvn {goal}", program, args)
    if any(g.startswith("exec:") or g.endswith(":run") for g in goals) or not goals:
        return Call(Role.OTHER, "mvn", program, args)
    return Call(Role.WORK, f"mvn {goals[0]}", program, args)


_GRADLE_VALUE_FLAGS: Final = frozenset(
    {"-x", "--exclude-task", "-p", "--project-dir", "-c", "--settings-file", "-b",
     "--build-file", "-g", "--gradle-user-home", "-I", "--init-script"}
)  # fmt: skip
_GRADLE_WORK: Final = frozenset(
    {"assemble", "compileJava", "compileKotlin", "compileTestJava", "lint", "spotlessCheck",
     "spotlessApply", "javadoc", "jar", "shadowJar", "bootJar", "clean", "dependencies",
     "publish", "detekt", "ktlintCheck", "assembleDebug", "assembleRelease", "bundleRelease"}
)  # fmt: skip


def _gradle(word: str, program: str, args: tuple[str, ...]) -> Call:
    excluded: set[str] = set()
    tasks: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-x", "--exclude-task") and i + 1 < len(args):
            excluded.add(args[i + 1].rsplit(":", 1)[-1].lower())
            i += 2
            continue
        if arg in _GRADLE_VALUE_FLAGS:
            i += 2
            continue
        if not arg.startswith("-"):
            tasks.append(arg.rsplit(":", 1)[-1])
        i += 1
    for task in tasks:
        lower = task.lower()
        if "test" in lower or lower in ("check", "connectedcheck"):
            if lower in excluded:
                continue
            return Call(Role.TEST, f"gradle {task}", program, args)
        if lower == "build" and "test" not in excluded:
            return Call(Role.TEST, "gradle build", program, args)
    if tasks and all(t in _GRADLE_WORK or t == "build" for t in tasks):
        return Call(Role.WORK, f"gradle {tasks[0]}", program, args)
    return Call(Role.OTHER, f"gradle {tasks[0]}" if tasks else "gradle", program, args)


def _sbt(word: str, program: str, args: tuple[str, ...]) -> Call:
    if any("test" in a.lower() for a in args):
        return Call(Role.TEST, "sbt test", program, args)
    work = {"compile", "clean", "scalafmtCheck", "scalafmtCheckAll", "package", "publish", "doc"}
    if args and all(a in work or a.startswith("-") for a in args):
        return Call(Role.WORK, "sbt", program, args)
    return Call(Role.OTHER, "sbt", program, args)


def _tox_like(word: str, program: str, args: tuple[str, ...]) -> Call:
    """tox -e lint or nox -s docs run a named environment that is not a test suite."""
    envs: list[str] = []
    for i, arg in enumerate(args):
        if arg in ("-e", "-s", "--session", "--sessions", "-k") and i + 1 < len(args):
            envs.extend(args[i + 1].split(","))
        elif arg.startswith(("-e", "--sessions=", "--session=")) and len(arg) > 2:
            envs.extend(arg.split("=", 1)[-1].removeprefix("-e").split(","))
    lint_like = re.compile(
        r"^(?:lint|docs?|format|fmt|type|typing|typecheck|mypy|style|flake8|ruff|black|isort|"
        r"pylint|pre-commit|build|pkg|package|release|publish|clean|spell|codespell)\b"
    )
    if envs and all(lint_like.match(e.strip().lower()) for e in envs if e.strip()):
        return Call(Role.WORK, f"{program} -e {envs[0]}", program, args)
    return Call(Role.TEST, program, program, args)


def _composer(word: str, program: str, args: tuple[str, ...]) -> Call:
    call = _by_subcommand(program, args)
    if call.role is not Role.OTHER:
        return call
    index = _positional(args)
    script = args[index] if index is not None else ""
    if script in ("run-script", "run") and index is not None and index + 1 < len(args):
        script = args[index + 1]
    role = Role.TEST if script and is_test_name(script) else Role.OTHER
    return Call(role, f"composer {script}".strip(), program, args)


def _bundle(word: str, program: str, args: tuple[str, ...]) -> Call:
    index = _positional(args)
    sub = args[index] if index is not None else "install"
    if sub in ("install", "config", "lock", "update", "check", "package", "cache", "add"):
        return Call(Role.SETUP, f"bundle {sub}", program, args)
    return Call(Role.OTHER, f"bundle {sub}", program, args)


def _php(word: str, program: str, args: tuple[str, ...]) -> Call:
    index = _positional(args)
    if index is None:
        role = Role.WORK if "-l" in args else Role.OTHER
        return Call(role, "php", program, args)
    script, rest = args[index], args[index + 1 :]
    if script.rsplit("/", 1)[-1] == "artisan" and rest[:1] == ("test",):
        return Call(Role.TEST, "php artisan test", program, args)
    role = Role.TEST if is_test_name(script) else Role.OTHER
    return Call(role, f"php {script}", program, args)


def _rscript(word: str, program: str, args: tuple[str, ...]) -> Call:
    code = " ".join(args)
    tests = re.search(r"devtools::test|testthat::|test_(?:check|dir|local|package)|rcmdcheck", code)
    if tests or any(is_test_name(a) for a in args if not a.startswith("-")):
        return Call(Role.TEST, "Rscript", program, args)
    return Call(Role.OTHER, "Rscript", program, args)


def _r(word: str, program: str, args: tuple[str, ...]) -> Call:
    if args[:2] == ("CMD", "check"):
        return Call(Role.TEST, "R CMD check", program, args)
    if args[:1] == ("CMD",):
        return Call(Role.WORK, "R CMD", program, args)
    return Call(Role.OTHER, "R", program, args)


def _julia(word: str, program: str, args: tuple[str, ...]) -> Call:
    if any("Pkg.test" in a or "runtests" in a for a in args):
        return Call(Role.TEST, "julia Pkg.test", program, args)
    return Call(Role.OTHER, "julia", program, args)


def _node(word: str, program: str, args: tuple[str, ...]) -> Call:
    if "--test" in args:
        return Call(Role.TEST, "node --test", program, args)
    if len(args) == 1 and args[0] in ("--version", "-v"):
        return Call(Role.SETUP, "node --version", program, args)
    index = _positional(args, frozenset({"-r", "--require", "--import", "--loader"}))
    script = args[index] if index is not None else ""
    role = Role.TEST if script and is_test_name(script) else Role.OTHER
    return Call(role, f"node {script}".strip(), program, args)


def _cmake(word: str, program: str, args: tuple[str, ...]) -> Call:
    for i, arg in enumerate(args):
        target = args[i + 1] if arg in ("--target", "-t") and i + 1 < len(args) else ""
        target = arg.split("=", 1)[1] if arg.startswith("--target=") else target
        if target in ("test", "check", "tests", "RUN_TESTS"):
            return Call(Role.TEST, f"cmake --target {target}", program, args)
    role = Role.SETUP if args[:1] == ("-E",) else Role.WORK
    return Call(role, "cmake", program, args)


def _ninja(word: str, program: str, args: tuple[str, ...]) -> Call:
    if any(a in ("test", "check", "tests") for a in args):
        return Call(Role.TEST, "ninja test", program, args)
    return Call(Role.WORK, "ninja", program, args)


def _coverage_wrapper(word: str, program: str, args: tuple[str, ...]) -> Call | Nested:
    """nyc and c8 run the command after their options and report on it."""
    rest = _skip_options(
        args,
        frozenset({"-r", "--reporter", "--report-dir", "--temp-dir", "-n", "--include", "-x",
                   "--exclude", "--extension", "-e", "--require", "-i", "--src", "-o"}),
    )  # fmt: skip
    if not rest:
        return Call(Role.OTHER, program, program, args)
    if rest[0] in ("report", "check-coverage", "merge", "instrument"):
        return Call(Role.WORK, f"{program} {rest[0]}", program, args)
    return Nested(program, words=tuple(rest))


def _exit(word: str, program: str, args: tuple[str, ...]) -> Call:
    role = Role.PRINT if args in ((), ("0",)) else Role.OTHER
    return Call(role, f"exit {' '.join(args)}".strip(), program, args)


def _false(word: str, program: str, args: tuple[str, ...]) -> Call:
    return Call(Role.OTHER, "false", program, args)


def _source(word: str, program: str, args: tuple[str, ...]) -> Call:
    """source and . load environment scripts (virtualenv activation, exported variables)."""
    return Call(Role.SETUP, f"source {args[0]}" if args else "source", program, args)


def _find(word: str, program: str, args: tuple[str, ...]) -> Call | Nested:
    for flag in ("-exec", "-execdir", "-ok", "-okdir"):
        if flag in args:
            start = args.index(flag) + 1
            end = next((j for j in range(start, len(args)) if args[j] in (";", "+")), len(args))
            return Nested("find -exec", words=tuple(a for a in args[start:end] if a != "{}"))
    return Call(Role.SETUP, "find", program, args)


def _xargs(word: str, program: str, args: tuple[str, ...]) -> Call | Nested:
    rest = _skip_options(
        args,
        frozenset({"-n", "-I", "-L", "-P", "-d", "-s", "-E", "-a", "--max-args", "--replace",
                   "--max-procs", "--delimiter", "--arg-file", "--max-lines"}),
    )  # fmt: skip
    if not rest:
        return Call(Role.PRINT, "xargs", program, args)
    return Nested("xargs", words=tuple(rest))


_SHORT_FLAGS = re.compile(r"^[-+][a-z]{1,6}$")


def _shell(word: str, program: str, args: tuple[str, ...]) -> Call | Nested:
    """bash -c 'CMD' runs CMD; bash script.sh runs a script; pwsh -Command and cmd /c too."""
    errexit = pipefail = False
    i = 0
    while i < len(args):
        arg = args[i]
        short = program == "bash" and bool(_SHORT_FLAGS.match(arg))
        if short and arg[0] == "-" and "e" in arg[1:]:
            errexit = True
        if arg.lower() in ("-c", "-command", "/c") or (short and "c" in arg[1:]):
            if i + 1 < len(args):
                script = args[i + 1]
                return Nested(f"{program} -c", script, errexit=errexit, pipefail=pipefail)
            return Call(Role.OTHER, program, program, args)
        if (short and arg[1:].endswith("o")) or arg in ("-O", "+O"):
            option = args[i + 1] if i + 1 < len(args) else ""
            errexit = errexit or (arg[0] == "-" and option == "errexit")
            pipefail = pipefail or (arg[0] == "-" and option == "pipefail")
            i += 2  # -o pipefail, -eo pipefail: the option name follows
            continue
        if arg.startswith(("-", "+")) or (program == "cmd" and arg.startswith("/")):
            i += 1
            continue
        role = Role.TEST if is_test_name(arg) else Role.OTHER
        return Call(role, f"{program} {arg}", program, args)
    return Call(Role.OTHER, program, program, args)


def _eval(word: str, program: str, args: tuple[str, ...]) -> Nested:
    return Nested("eval", script=" ".join(args))


def _nix_shell(word: str, program: str, args: tuple[str, ...]) -> Call | Nested:
    for i, arg in enumerate(args[:-1]):
        if arg in ("--run", "--command"):
            return Nested("nix-shell", script=args[i + 1])
    return Call(Role.SETUP, "nix-shell", program, args)


def _nix(word: str, program: str, args: tuple[str, ...]) -> Call | Nested:
    for i, arg in enumerate(args):
        if arg in ("-c", "--command") and i + 1 < len(args):
            return Nested("nix develop", words=args[i + 1 :])
    if args[:2] == ("flake", "check"):
        return Call(Role.OTHER, "nix flake check", program, args)
    return Call(Role.SETUP if args[:1] in (("develop",), ("profile",)) else Role.OTHER, "nix")


_DOCKER_VALUE_FLAGS: Final = frozenset(
    {"-e", "--env", "--env-file", "-v", "--volume", "-w", "--workdir", "-u", "--user",
     "--name", "--entrypoint", "-p", "--publish", "--network", "--net", "-l", "--label",
     "--mount", "--platform", "--cpus", "-m", "--memory", "--add-host", "--device", "--gpus",
     "--ipc", "--pid", "--shm-size", "--ulimit", "--cap-add", "--cap-drop", "--security-opt",
     "--tmpfs", "--hostname", "-h", "--link", "--log-driver", "--restart", "--runtime",
     "--pull", "--stop-signal", "--cidfile", "--dns", "--expose", "--label-file",
     "--cgroupns", "-f", "--file", "--project-name", "--profile", "--project-directory"}
)  # fmt: skip
_DOCKER_SETUP: Final = frozenset(
    {"push", "pull", "login", "logout", "tag", "images", "ps", "logs", "inspect", "info",
     "version", "network", "volume", "system", "buildx", "context", "save", "load", "rm",
     "rmi", "stop", "kill", "cp", "down", "image", "container", "manifest", "start"}
)  # fmt: skip


def _docker(word: str, program: str, args: tuple[str, ...]) -> Call | Nested:
    rest = list(args)
    if program == "docker" and rest[:1] == ["compose"]:
        rest = rest[1:]
    rest = _skip_options(rest, _DOCKER_VALUE_FLAGS)
    if not rest:
        return Call(Role.SETUP, program, program, args)
    sub, rest = rest[0], rest[1:]
    if sub in ("run", "exec"):
        entrypoint = ""
        for i, arg in enumerate(rest[:-1]):
            if arg == "--entrypoint":
                entrypoint = rest[i + 1]
        rest = _skip_options(rest, _DOCKER_VALUE_FLAGS)
        command = ([entrypoint] if entrypoint else []) + rest[1:]
        if not command:
            return Call(Role.OTHER, f"docker {sub}", program, args)
        return Nested(f"docker {sub}", words=tuple(command))
    if sub == "build":
        targets = [rest[i + 1] for i, a in enumerate(rest[:-1]) if a == "--target"]
        targets += [a.split("=", 1)[1] for a in rest if a.startswith("--target=")]
        if any(is_test_name(t) for t in targets):
            return Call(Role.TEST, "docker build --target test", program, args)
        return Call(Role.OTHER, "docker build", program, args)
    if sub in _DOCKER_SETUP:
        return Call(Role.SETUP, f"docker {sub}", program, args)
    return Call(Role.OTHER, f"docker {sub}", program, args)


def _git(word: str, program: str, args: tuple[str, ...]) -> Call:
    index = _positional(args, frozenset({"-C", "-c"}))
    sub = args[index] if index is not None else ""
    role = Role.WORK if sub in ("diff", "status") else Role.SETUP
    return Call(role, f"git {sub}".strip(), program, args)


def _conda(word: str, program: str, args: tuple[str, ...]) -> Call:
    return Call(Role.SETUP, program, program, args)


def _echo(word: str, program: str, args: tuple[str, ...]) -> Call:
    """echo and printf print, unless the text is a CI workflow command."""
    text = next((arg for arg in args if not arg.startswith("-")), "")
    role = Role.SETUP if _WORKFLOW_COMMAND.match(text) else Role.PRINT
    return Call(role, program, program, args)


def _pre_commit(word: str, program: str, args: tuple[str, ...]) -> Call:
    role = Role.SETUP if args[:1] in (("install",), ("install-hooks",)) else Role.OTHER
    return Call(role, "pre-commit", program, args)


_HANDLERS: Final[dict[str, _Handler]] = {
    "python": _python,
    "coverage": _coverage,
    "uv": _uv,
    "pdm": _pdm_like,
    "hatch": _pdm_like,
    "npm": _npm_like,
    "yarn": _npm_like,
    "pnpm": _npm_like,
    "bun": _npm_like,
    **dict.fromkeys(_TASK_RUNNERS, _tasks),
    "mvn": _maven,
    "gradle": _gradle,
    "sbt": _sbt,
    "tox": _tox_like,
    "nox": _tox_like,
    "composer": _composer,
    "bundle": _bundle,
    "php": _php,
    "rscript": _rscript,
    "r": _r,
    "julia": _julia,
    "node": _node,
    "cmake": _cmake,
    "ninja": _ninja,
    "nyc": _coverage_wrapper,
    "c8": _coverage_wrapper,
    "exit": _exit,
    "false": _false,
    "source": _source,
    ".": _source,
    "find": _find,
    "xargs": _xargs,
    "bash": _shell,
    "pwsh": _shell,
    "cmd": _shell,
    "eval": _eval,
    "nix-shell": _nix_shell,
    "nix": _nix,
    "docker": _docker,
    "docker-compose": _docker,
    "git": _git,
    "conda": _conda,
    "pre-commit": _pre_commit,
    "echo": _echo,
    "printf": _echo,
}
