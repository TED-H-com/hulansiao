"""CI configuration read into jobs and the shell commands they run, with line numbers.

GitHub Actions workflows (with local composite actions), .gitlab-ci.yml (with local
includes, extends, default: and !reference) and Jenkinsfile sh/bat/powershell steps are read
in detail. Travis CI, CircleCI, Azure Pipelines, Bitbucket Pipelines, Drone, Woodpecker,
AppVeyor, Buildkite and Cloud Build files are read through their command keys (script, run,
commands, ...), one job per file.

YAML is composed, not constructed, with PyYAML's pure-Python safe loader: every scalar keeps
its position and aliases are never expanded. What cannot be read from the repository
(remote includes, reusable workflows of other repositories, orb steps, plugins, shared
libraries) is recorded as partial, so that detectors draw no conclusion from an incomplete
picture.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Final

import yaml

from hulansiao.engines.repo_forensics.commands import Role
from hulansiao.engines.repo_forensics.layout import ci_system
from hulansiao.engines.repo_forensics.shell import (
    Part,
    ScriptLine,
    ShellLine,
    analyze_line,
    analyze_script,
)
from hulansiao.engines.repo_forensics.tree import RepoFile, RepoTree

MAX_CI_BYTES: Final = 512 * 1024
_MAX_NODES: Final = 50_000
_MAX_DEPTH: Final = 10
_MAX_MERGE_DEPTH: Final = 8
_MAX_COMPOSITE_DEPTH: Final = 3
_MERGE_TAG: Final = "tag:yaml.org,2002:merge"
#: Line breaks YAML counts but RepoFile.lines does not; replaced so line numbers agree.
_LINE_BREAKS = re.compile(r"\r(?!\n)|[\x85  ]")
_EXPRESSION = re.compile(r"^\$\{\{\s*(.*?)\s*\}\}$", re.DOTALL)


class ActionKind(StrEnum):
    SETUP = "setup"  # checks out, installs, caches, uploads or publishes: runs no tests
    TEST = "test"  # a prebuilt step known to run a test suite
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Flag:
    """A setting that keeps a job or step from failing the build, and where it is written.

    reason reads after a command: "runs with `continue-on-error: true`".
    """

    reason: str
    path: str
    line: int


@dataclass(frozen=True)
class Command:
    """One logical command line of a job; uncertain says why its exit status is not known."""

    path: str
    line_start: int
    line_end: int
    text: str
    shell: ShellLine
    allowed: Flag | None = None
    disabled: Flag | None = None
    uncertain: str = ""


@dataclass(frozen=True)
class Action:
    """A prebuilt step (GitHub `uses:`, CircleCI orb step) whose code is not in the repository."""

    ref: str
    path: str
    line: int
    kind: ActionKind
    allowed: Flag | None = None
    disabled: Flag | None = None


@dataclass
class Job:
    path: str
    system: str
    name: str
    line: int
    commands: list[Command] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    #: Why part of the job could not be read; empty when all of it was.
    partial: str = ""
    #: Runs after other jobs, always, or only to pass outputs on, as summary, gate and
    #: matrix-building jobs do; its messages may report on other jobs.
    aggregate: bool = False
    disabled: Flag | None = None


@dataclass(frozen=True)
class CommentedTest:
    path: str
    line: int
    text: str


@dataclass
class CiConfig:
    files: list[RepoFile] = field(default_factory=list)
    jobs: list[Job] = field(default_factory=list)
    commented: list[CommentedTest] = field(default_factory=list)
    #: (path, reason) for configuration that was not read or not read completely.
    partial: list[tuple[str, str]] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Scope:
    """What a job, step or YAML section passes on to the commands inside it."""

    allowed: Flag | None = None
    disabled: Flag | None = None
    uncertain: str = ""

    def inner(
        self, allowed: Flag | None = None, disabled: Flag | None = None, uncertain: str = ""
    ) -> _Scope:
        return _Scope(
            self.allowed or allowed, self.disabled or disabled, self.uncertain or uncertain
        )


# --------------------------------------------------------------------------- shells


@dataclass(frozen=True)
class _Shell:
    errexit: bool = True
    #: None when the service's pipefail setting is not known.
    pipefail: bool | None = False
    note: str = ""
    #: Set when the script is not a shell script (shell: python); names the interpreter.
    opaque: str = ""
    #: The step fails on the last status a program set, as PowerShell and cmd steps do.
    sticky: bool = False
    #: The shell that runs the script instead when the job may also run on Windows.
    on_windows: _Shell | None = None


_BASH_E: Final = _Shell(True, False)
_PWSH: Final = _Shell(
    False, False, "PowerShell fails a step when the last program it ran failed", sticky=True
)
_CMD: Final = _Shell(
    False, False, "cmd fails a step when the last program it ran failed", sticky=True
)
_AZURE: Final = _Shell(False, False, "Azure Pipelines runs script steps without set -e")
#: How other services start a script: CircleCI uses bash -eo pipefail; the rest stop on a
#: failed command, with pipefail not documented. Azure Pipelines is decided per file.
_GENERIC_SHELLS: Final = {"CircleCI": _Shell(True, True)}


def _shell_named(name: str, *, explicit_bash: _Shell) -> _Shell:
    lowered = name.strip().lower()
    if lowered == "bash":
        return explicit_bash
    if lowered == "sh":
        return _BASH_E
    if lowered in ("pwsh", "powershell"):
        return _PWSH
    if lowered == "cmd":
        return _CMD
    words = lowered.split()
    if words and words[0].rsplit("/", 1)[-1] in ("bash", "sh"):
        flags = [w for w in words[1:] if re.fullmatch(r"-[a-z]+", w)]
        errexit = any("e" in w for w in flags) or "errexit" in words
        return _Shell(errexit, "pipefail" in words)
    return _Shell(opaque=words[0] if words else "an unknown shell")


# --------------------------------------------------------------------------- YAML helpers


@dataclass(frozen=True)
class _Chunk:
    """Script text from one YAML scalar; literal blocks keep a line per script line."""

    text: str
    first: int
    last: int
    literal: bool


_Entries = dict[str, tuple[yaml.Node, yaml.Node]]
_Defs = dict[str, tuple[RepoFile, yaml.Node, yaml.Node]]


class _BudgetError(Exception):
    """The configuration has more nodes than one read may visit."""


def _text(node: yaml.Node | None) -> str | None:
    return str(node.value) if isinstance(node, yaml.ScalarNode) else None


def _value(entries: _Entries, key: str) -> str | None:
    pair = entries.get(key)
    return _text(pair[1]) if pair is not None else None


def _line(node: yaml.Node) -> int:
    return int(node.start_mark.line) + 1


def _end_line(node: yaml.Node) -> int:
    mark = node.end_mark
    end = int(mark.line) + (0 if mark.column == 0 else 1)
    return max(_line(node), end)


def _boolean(node: yaml.Node | None) -> bool | None:
    """A literal true or false, also inside ${{ }}; None for anything else."""
    text = _text(node)
    if text is None:
        return None
    value = text.strip()
    match = _EXPRESSION.match(value)
    if match is not None:
        value = match.group(1).strip()
    lowered = value.lower()
    return True if lowered in ("true", "yes", "on") else False if lowered == "false" else None


def _chunk(node: yaml.Node) -> _Chunk | None:
    text = _text(node)
    if text is None or not text.strip():
        return None
    if isinstance(node, yaml.ScalarNode) and node.style == "|":
        first = _line(node) + 1
        return _Chunk(text, first, first + text.rstrip("\n").count("\n"), True)
    return _Chunk(text, _line(node), _end_line(node), False)


def _scalars(node: yaml.Node | None) -> list[str]:
    if isinstance(node, yaml.ScalarNode):
        return [str(node.value)]
    if isinstance(node, yaml.SequenceNode):
        return [str(item.value) for item in node.value if isinstance(item, yaml.ScalarNode)]
    return []


def _items(node: yaml.Node) -> list[yaml.Node]:
    """A scalar, or the scalars of a list (one level of nesting), in order."""
    if isinstance(node, yaml.ScalarNode):
        return [node]
    out: list[yaml.Node] = []
    if isinstance(node, yaml.SequenceNode):
        for item in node.value:
            if isinstance(item, yaml.ScalarNode):
                out.append(item)
            elif isinstance(item, yaml.SequenceNode):
                out.extend(i for i in item.value if isinstance(i, yaml.ScalarNode))
    return out


# --------------------------------------------------------------------------- actions

_SETUP_ACTIONS: Final = (
    "actions/checkout", "actions/setup-", "actions/cache", "actions/upload-",
    "actions/download-", "actions/configure-pages", "actions/deploy-pages", "actions/labeler",
    "actions/stale", "actions/dependency-review-action", "actions/attest",
    "astral-sh/setup-uv", "astral-sh/ruff-action", "pnpm/action-setup", "oven-sh/setup-bun",
    "denoland/setup-deno", "dtolnay/rust-toolchain", "actions-rs/toolchain",
    "swatinem/rust-cache", "ruby/setup-ruby", "shivammathur/setup-php",
    "gradle/actions/setup-gradle", "gradle/wrapper-validation-action",
    "conda-incubator/setup-miniconda", "mamba-org/setup-micromamba", "codecov/",
    "coverallsapp/", "docker/setup-", "docker/login-action", "docker/metadata-action",
    "github/codeql-action/", "peaceiris/actions-gh-pages", "softprops/action-gh-release",
    "pypa/gh-action-pypi-publish", "release-drafter/", "peter-evans/",
    "stefanzweifel/git-auto-commit-action", "ossf/scorecard-action", "aquasecurity/",
    "golangci/golangci-lint-action", "jamesives/github-pages-deploy-action",
    "extractions/setup-just", "arduino/setup-task", "taiki-e/install-action",
    "jdx/mise-action", "haskell-actions/setup", "erlef/setup-beam", "julia-actions/setup-julia",
    "r-lib/actions/setup-", "msys2/setup-msys2", "ilammy/msvc-dev-cmd",
    "microsoft/setup-msbuild", "nuget/setup-nuget", "bufbuild/buf-setup-action",
    "hashicorp/setup-", "azure/login", "aws-actions/configure-aws-credentials",
    "google-github-actions/auth", "google-github-actions/setup-gcloud",
    "tj-actions/changed-files", "dorny/paths-filter", "sigstore/cosign-installer",
    "anchore/sbom-action", "slackapi/", "re-actors/alls-green", "crate-ci/typos",
    "streetsidesoftware/cspell-action", "pre-commit-ci/lite-action", "dart-lang/setup-dart",
    "subosito/flutter-action", "mlugg/setup-zig", "awalsh128/cache-apt-pkgs-action",
    "browser-actions/setup-", "nanasess/setup-chromedriver",
)  # fmt: skip
_TEST_ACTIONS: Final = (
    "cypress-io/github-action", "julia-actions/julia-runtest", "r-lib/actions/check-r-package",
    "mattallty/jest-github-action", "artiomtr/jest-coverage-report-action",
)  # fmt: skip


def action_kind(ref: str) -> ActionKind:
    lowered = ref.lower()
    if lowered.startswith(_TEST_ACTIONS):
        return ActionKind.TEST
    if lowered.startswith(_SETUP_ACTIONS):
        return ActionKind.SETUP
    return ActionKind.UNKNOWN


# --------------------------------------------------------------------------- reader


def read_ci(tree: RepoTree) -> CiConfig:
    """Every CI configuration file of the repository, read into jobs."""
    reader = _Reader(tree)
    for file in tree.files:
        system = ci_system(file.path)
        if system is not None:
            reader.read(file, system)
    return reader.config


_GITLAB_RESERVED: Final = frozenset(
    {"stages", "variables", "include", "default", "workflow", "image", "services", "cache",
     "before_script", "after_script", "types", "spec"}
)  # fmt: skip
_COMMAND_KEYS: Final = frozenset(
    {"script", "scripts", "run", "command", "commands", "bash", "pwsh", "powershell", "ps",
     "sh", "cmd", "test_script", "build_script", "before_script", "install", "before_install",
     "before_build", "after_build", "before_test", "after_test", "deploy_script",
     "inlineScript"}
)  # fmt: skip
#: Keys whose commands run after the result is decided (Travis after_success and the like).
_LATE_KEYS: Final = frozenset(
    {"after_script", "after-script", "after_success", "after_failure", "on_success",
     "on_failure", "on_finish", "after_deploy"}
)  # fmt: skip
_SOFT_KEYS: Final = frozenset(
    {"continueOnError", "continue-on-error", "soft_fail", "allow_failure", "allowFailure"}
)
_OFF_KEYS: Final = frozenset({"enabled", "condition"})
_OPAQUE_KEYS: Final = frozenset({"task", "template", "extends", "plugins", "pipe", "import"})


class _Reader:
    def __init__(self, tree: RepoTree) -> None:
        self.tree = tree
        self.config = CiConfig()
        # Keyed by id(); the node is kept alive with its entries so the id is never reused.
        self._entries: dict[int, tuple[yaml.Node, _Entries]] = {}
        self._composites: dict[str, tuple[RepoFile, yaml.SequenceNode] | None] = {}
        self._nodes = 0

    # ------------------------------------------------------------------ files

    def read(self, file: RepoFile, system: str) -> None:
        self.config.files.append(file)
        if file.data is None:
            self.partial(file.path, "was not read (binary, too large or over the read budget)")
            return
        if len(file.data) > MAX_CI_BYTES:
            self.partial(file.path, f"is larger than {MAX_CI_BYTES // 1024} KiB and was not read")
            return
        if system == "Jenkins":
            self._jenkins(file)
            return
        self._commented_yaml(file)
        self._nodes = 0
        try:
            for root in self.compose(file) or []:
                if not isinstance(root, yaml.MappingNode):
                    continue
                if system == "GitHub Actions":
                    self._github(file, root)
                elif system == "GitLab CI":
                    self._gitlab(file, root)
                else:
                    self._generic(file, root, system)
        except _BudgetError:
            self.partial(file.path, "has more YAML nodes than one audit reads")

    def compose(self, file: RepoFile) -> list[yaml.Node] | None:
        text = _LINE_BREAKS.sub(" ", file.text)
        try:
            return list(yaml.compose_all(text, Loader=yaml.SafeLoader))
        except yaml.MarkedYAMLError as exc:
            mark = exc.problem_mark
            where = f"line {mark.line + 1}: " if mark is not None else ""
            self._unparsed(file, f"{where}{exc.problem or 'invalid YAML'}")
        except (yaml.YAMLError, RecursionError, ValueError) as exc:
            self._unparsed(file, type(exc).__name__)
        return None

    def _unparsed(self, file: RepoFile, problem: str) -> None:
        self.config.notices.append(
            f"CI configuration {file.path} could not be parsed ({problem}); its jobs were not "
            "checked."
        )
        self.partial(file.path, "could not be parsed")

    def partial(self, path: str, reason: str) -> None:
        if (path, reason) not in self.config.partial:
            self.config.partial.append((path, reason))

    def entries(self, node: yaml.Node | None, depth: int = 0) -> _Entries:
        """Keys of a mapping with YAML merge keys (<<) applied; explicit keys win."""
        if not isinstance(node, yaml.MappingNode):
            return {}
        cached = self._entries.get(id(node))
        if cached is not None:
            return cached[1]
        self._nodes += len(node.value) + 1
        if self._nodes > _MAX_NODES:
            raise _BudgetError
        out: _Entries = {}
        merges: list[yaml.Node] = []
        for key, value in node.value:
            if key.tag == _MERGE_TAG:
                merges.append(value)
            elif isinstance(key, yaml.ScalarNode):
                out[str(key.value)] = (key, value)
        if depth < _MAX_MERGE_DEPTH:
            for merge in merges:
                sources = merge.value if isinstance(merge, yaml.SequenceNode) else [merge]
                for source in sources:
                    for name, pair in self.entries(source, depth + 1).items():
                        out.setdefault(name, pair)
        self._entries[id(node)] = (node, out)
        return out

    def commands(
        self, file: RepoFile, chunks: Sequence[_Chunk], shell: _Shell, scope: _Scope
    ) -> list[Command]:
        if not chunks:
            return []
        allowed, disabled, uncertain = scope.allowed, scope.disabled, scope.uncertain
        if shell.opaque:
            text = "\n".join(c.text for c in chunks).strip()
            part = Part(Role.OTHER, shell.opaque, " ".join(text.split())[:160])
            line = ShellLine((part,), complete=False)
            why = uncertain or f"runs in {shell.opaque}, not in a shell"
            first, last = chunks[0].first, chunks[-1].last
            return [Command(file.path, first, last, text, line, allowed, disabled, why)]
        rows = _analyze(chunks, shell)
        if shell.on_windows is not None:
            rows = _merge(rows, _analyze(chunks, shell.on_windows))
        out: list[Command] = []
        for row in rows:
            start, end = row.line_start, row.line_end
            chunk = next((c for c in chunks if c.first <= start <= c.last), None)
            if chunk is not None and not chunk.literal:
                start, end = chunk.first, chunk.last
            out.append(
                Command(file.path, start, end, row.text, row.shell, allowed, disabled, uncertain)
            )
        return out

    # ------------------------------------------------------------------ GitHub Actions

    def _github(self, file: RepoFile, root: yaml.MappingNode) -> None:
        top = self.entries(root)
        disabled: Flag | None = None
        on = top.get("on")
        if on is not None:
            triggers = set(_scalars(on[1])) | set(self.entries(on[1]))
            if triggers == {"workflow_dispatch"}:
                disabled = Flag(
                    "runs only when started by hand (`on: workflow_dispatch`)",
                    file.path,
                    _line(on[0]),
                )
        workflow_shell = self._default_shell(top)
        jobs = top.get("jobs")
        for job_id, (key, node) in self.entries(jobs[1] if jobs else None).items():
            if isinstance(node, yaml.MappingNode):
                self._github_job(
                    file, job_id, key, node, disabled=disabled, workflow_shell=workflow_shell
                )

    def _default_shell(self, entries: _Entries) -> str | None:
        defaults = entries.get("defaults")
        run = self.entries(defaults[1] if defaults else None).get("run")
        return _value(self.entries(run[1] if run else None), "shell")

    def _github_job(
        self,
        file: RepoFile,
        job_id: str,
        key: yaml.Node,
        node: yaml.MappingNode,
        *,
        disabled: Flag | None,
        workflow_shell: str | None,
    ) -> None:
        job_map = self.entries(node)
        name = _value(job_map, "name") or job_id
        job = Job(file.path, "GitHub Actions", name, _line(key), disabled=disabled)
        self.config.jobs.append(job)
        job.disabled = job.disabled or self._if_false(file, job_map)
        allowed, uncertain = self._continue_on_error(file, job_map)
        needs = job_map.get("needs")
        always = "always()" in (_value(job_map, "if") or "")
        job.aggregate = (
            (needs is not None and bool(_scalars(needs[1]))) or always or "outputs" in job_map
        )
        uses = _value(job_map, "uses")
        if uses is not None:
            if not uses.startswith("./"):
                job.partial = f"calls the reusable workflow {uses}, which is not in this repository"
            return
        runs_on = " ".join(_scalars(job_map["runs-on"][1])).lower() if "runs-on" in job_map else ""
        runner = _BASH_E
        if "${{" in runs_on:
            if "windows" in _source(file, node).lower():
                runner = replace(_BASH_E, on_windows=_PWSH)  # a matrix that includes Windows
        elif "windows" in runs_on:
            runner = _PWSH
        steps = job_map.get("steps")
        if steps is None or not isinstance(steps[1], yaml.SequenceNode):
            return
        self._github_steps(
            file,
            job,
            steps[1],
            default_shell=self._default_shell(job_map) or workflow_shell,
            runner=runner,
            scope=_Scope(allowed, None, uncertain),
            depth=0,
        )

    def _github_steps(
        self,
        file: RepoFile,
        job: Job,
        steps: yaml.SequenceNode,
        *,
        default_shell: str | None,
        runner: _Shell,
        scope: _Scope,
        depth: int,
    ) -> None:
        for step in steps.value:
            step_map = self.entries(step)
            if not step_map:
                continue
            allowed, uncertain = self._continue_on_error(file, step_map)
            step_scope = scope.inner(allowed, self._if_false(file, step_map), uncertain)
            run = step_map.get("run")
            chunk = _chunk(run[1]) if run is not None else None
            if chunk is not None:
                shell_name = _value(step_map, "shell") or default_shell
                if shell_name is None:
                    shell = runner
                else:
                    shell = _shell_named(shell_name, explicit_bash=_Shell(True, True))
                job.commands.extend(self.commands(file, [chunk], shell, step_scope))
            uses = step_map.get("uses")
            ref = _text(uses[1]) if uses is not None else None
            if uses is None or ref is None:
                continue
            composite = self._composite(ref) if depth < _MAX_COMPOSITE_DEPTH else None
            if composite is not None:
                action_file, action_steps = composite
                self._github_steps(
                    action_file,
                    job,
                    action_steps,
                    default_shell=None,
                    runner=runner,
                    scope=step_scope,
                    depth=depth + 1,
                )
                continue
            kind = ActionKind.UNKNOWN if ref.startswith("./") else action_kind(ref)
            action = Action(ref, file.path, _line(uses[0]), kind)
            job.actions.append(
                replace(action, allowed=step_scope.allowed, disabled=step_scope.disabled)
            )

    def _composite(self, ref: str) -> tuple[RepoFile, yaml.SequenceNode] | None:
        """The steps of a local composite action (uses: ./path), if it is one."""
        if not ref.startswith("./"):
            return None
        if ref not in self._composites:
            self._composites[ref] = self._read_composite(ref[2:].strip("/"))
        return self._composites[ref]

    def _read_composite(self, base: str) -> tuple[RepoFile, yaml.SequenceNode] | None:
        for name in ("action.yml", "action.yaml"):
            file = self.tree.get(f"{base}/{name}" if base else name)
            if file is None or file.data is None or len(file.data) > MAX_CI_BYTES:
                continue
            documents = self.compose(file)
            if not documents:
                return None
            runs = self.entries(self.entries(documents[0]).get("runs", (None, None))[1])
            steps = runs.get("steps")
            if _value(runs, "using") == "composite" and steps is not None:
                return (file, steps[1]) if isinstance(steps[1], yaml.SequenceNode) else None
            return None
        return None

    def _if_false(self, file: RepoFile, entries: _Entries) -> Flag | None:
        condition = entries.get("if")
        if condition is not None and _boolean(condition[1]) is False:
            return Flag("never runs (`if: false`)", file.path, _line(condition[0]))
        return None

    def _continue_on_error(self, file: RepoFile, entries: _Entries) -> tuple[Flag | None, str]:
        setting = entries.get("continue-on-error")
        if setting is None:
            return None, ""
        value = _boolean(setting[1])
        if value:
            return Flag("runs with `continue-on-error: true`", file.path, _line(setting[0])), ""
        if value is None:
            shown = (_text(setting[1]) or "an expression").strip()
            return None, f"has continue-on-error set to `{shown}`"
        return None, ""

    # ------------------------------------------------------------------ GitLab CI

    def _gitlab(self, file: RepoFile, root: yaml.MappingNode) -> None:
        defs: _Defs = {}
        self._gitlab_include(file, root, defs, seen={file.path}, depth=0)
        for name, (key, value) in self.entries(root).items():
            defs[name] = (file, key, value)
        disabled = self._gitlab_workflow(defs)
        for name, (job_file, key, value) in defs.items():
            if name in _GITLAB_RESERVED or name.startswith("."):
                continue
            if isinstance(value, yaml.MappingNode):
                self._gitlab_job(job_file, name, key, defs, disabled=disabled)

    def _gitlab_include(
        self, file: RepoFile, root: yaml.Node, defs: _Defs, *, seen: set[str], depth: int
    ) -> None:
        include = self.entries(root).get("include")
        if include is None:
            return
        node = include[1]
        for item in node.value if isinstance(node, yaml.SequenceNode) else [node]:
            local = _text(item)
            if local is not None and "://" in local:
                self.partial(file.path, f"includes the remote file {local}, which was not read")
                continue
            if local is None:
                item_map = self.entries(item)
                if "local" not in item_map:
                    self.partial(file.path, _include_reason(item_map))
                    continue
                local = _value(item_map, "local") or ""
            path = local.strip().lstrip("/")
            if any(ch in path for ch in "*?[$"):
                self.partial(file.path, f"includes {local} by pattern, which was not read")
                continue
            included = self.tree.get(path)
            if included is None or included.data is None or path in seen or depth >= 3:
                self.partial(file.path, f"includes {local}, which was not found or not read")
                continue
            if len(included.data) > MAX_CI_BYTES:
                self.partial(file.path, f"includes {local}, which is too large to read")
                continue
            seen.add(path)
            self._commented_yaml(included)
            for document in self.compose(included) or []:
                self._gitlab_include(included, document, defs, seen=seen, depth=depth + 1)
                for name, (key, value) in self.entries(document).items():
                    defs[name] = (included, key, value)

    def _gitlab_workflow(self, defs: _Defs) -> Flag | None:
        if "workflow" not in defs:
            return None
        file, _, value = defs["workflow"]
        rules = self.entries(value).get("rules")
        if rules is None:
            return None
        whens = self._rule_whens(rules[1])
        if whens and all(when == "never" for when in whens):
            return Flag(
                "never runs (every `workflow: rules` entry has `when: never`)",
                file.path,
                _line(rules[0]),
            )
        return None

    def _rules(self, node: yaml.Node | None) -> list[_Entries]:
        if not isinstance(node, yaml.SequenceNode):
            return []
        return [self.entries(rule) for rule in node.value]

    def _rule_whens(self, node: yaml.Node | None) -> list[str]:
        return [_value(rule, "when") or "on_success" for rule in self._rules(node)]

    def _gitlab_effective(self, name: str, defs: _Defs, job: Job) -> _Defs:
        """The job's keys after `extends:` (parents first, the job's own keys last)."""
        chain: list[str] = []
        visiting: set[str] = set()

        def visit(current: str, depth: int) -> None:
            if current in chain:
                return
            if current in visiting or depth > _MAX_DEPTH:
                job.partial = job.partial or "has an `extends:` cycle or a chain too deep to follow"
                return
            if current not in defs:
                job.partial = job.partial or f"extends {current}, which was not found"
                return
            visiting.add(current)
            extends = self.entries(defs[current][2]).get("extends")
            for parent in _scalars(extends[1]) if extends else []:
                visit(parent, depth + 1)
            visiting.discard(current)
            chain.append(current)

        visit(name, 0)
        effective: _Defs = {}
        for current in chain:
            file = defs[current][0]
            for key, (key_node, value) in self.entries(defs[current][2]).items():
                effective[key] = (file, key_node, value)
        return effective

    def _gitlab_job(
        self, file: RepoFile, name: str, key: yaml.Node, defs: _Defs, *, disabled: Flag | None
    ) -> None:
        job = Job(file.path, "GitLab CI", name, _line(key), disabled=disabled)
        self.config.jobs.append(job)
        eff = self._gitlab_effective(name, defs, job)
        for opaque, why in (("trigger", "triggers another pipeline"), ("run", "uses GitLab steps")):
            if opaque in eff:
                job.partial = job.partial or why
        job.disabled = job.disabled or self._gitlab_when(eff)
        allowed, uncertain = self._gitlab_allow(eff)
        needs = eff["needs"][2] if "needs" in eff else None
        stage = _text(eff["stage"][2]) if "stage" in eff else None
        upstream = isinstance(needs, yaml.SequenceNode) and bool(needs.value)
        job.aggregate = upstream or stage == ".post"
        inherit = self.entries(eff["inherit"][2]) if "inherit" in eff else {}
        inherits = _boolean(inherit["default"][1]) is not False if "default" in inherit else True
        default = self.entries(defs["default"][2]) if "default" in defs else {}

        def section(key_name: str) -> tuple[RepoFile, yaml.Node, yaml.Node] | None:
            if key_name in eff:
                return eff[key_name]
            if inherits and key_name in default:
                key_node, value = default[key_name]
                return defs["default"][0], key_node, value
            return defs.get(key_name)

        shell = _Shell(True, True)
        main: list[tuple[RepoFile, _Chunk]] = []
        for key_name in ("before_script", "script"):
            found = section(key_name)
            if found is not None:
                main.extend(self._gitlab_items(found[0], found[2], defs, 0))
        scope = _Scope(allowed, None, uncertain)
        for chunk_file, chunks in _by_file(main):
            job.commands.extend(self.commands(chunk_file, chunks, shell, scope))
        after = section("after_script")
        if after is not None:
            flag = Flag(
                "runs in `after_script`, whose result does not affect the job",
                after[0].path,
                _line(after[1]),
            )
            for chunk_file, chunks in _by_file(self._gitlab_items(after[0], after[2], defs, 0)):
                job.commands.extend(self.commands(chunk_file, chunks, shell, _Scope(flag)))

    def _gitlab_items(
        self, file: RepoFile, node: yaml.Node, defs: _Defs, depth: int
    ) -> list[tuple[RepoFile, _Chunk]]:
        if depth > _MAX_DEPTH:
            return []
        if node.tag == "!reference" and isinstance(node, yaml.SequenceNode):
            target = self._reference(_scalars(node), defs)
            if target is None:
                self.partial(
                    file.path, f"has a !reference at line {_line(node)} that was not found"
                )
                return []
            return self._gitlab_items(target[0], target[1], defs, depth + 1)
        if isinstance(node, yaml.SequenceNode):
            return [
                found
                for item in node.value
                for found in self._gitlab_items(file, item, defs, depth + 1)
            ]
        chunk = _chunk(node)
        return [(file, chunk)] if chunk is not None else []

    def _reference(self, path: Sequence[str], defs: _Defs) -> tuple[RepoFile, yaml.Node] | None:
        if not path or path[0] not in defs:
            return None
        file, _, node = defs[path[0]]
        for part in path[1:]:
            found = self.entries(node).get(part)
            if found is None:
                return None
            node = found[1]
        return file, node

    def _gitlab_when(self, eff: _Defs) -> Flag | None:
        if "when" in eff:
            file, key, value = eff["when"]
            reasons = {
                "manual": "runs only when started by hand (`when: manual`)",
                "never": "never runs (`when: never`)",
                "on_failure": "runs only after another job fails (`when: on_failure`)",
            }
            reason = reasons.get(_text(value) or "")
            if reason is not None:
                return Flag(reason, file.path, _line(key))
        if "rules" in eff:
            file, key, value = eff["rules"]
            whens = self._rule_whens(value)
            if whens and all(when in ("never", "manual") for when in whens):
                return Flag(
                    "never runs automatically (every rule has `when: never` or `when: manual`)",
                    file.path,
                    _line(key),
                )
        return None

    def _gitlab_allow(self, eff: _Defs) -> tuple[Flag | None, str]:
        if "allow_failure" in eff:
            file, key, value = eff["allow_failure"]
            if isinstance(value, yaml.MappingNode):
                return None, "has allow_failure set for some exit codes"
            if _boolean(value):
                return Flag("runs with `allow_failure: true`", file.path, _line(key)), ""
        if "rules" in eff:
            file, key, value = eff["rules"]
            running = [rule for rule in self._rules(value) if _value(rule, "when") != "never"]
            if running and all(
                "allow_failure" in rule and _boolean(rule["allow_failure"][1]) for rule in running
            ):
                flag = Flag("runs with `allow_failure: true` in every rule", file.path, _line(key))
                return flag, ""
        return None, ""

    # ------------------------------------------------------------------ other YAML services

    def _generic(self, file: RepoFile, root: yaml.MappingNode, system: str) -> None:
        job = Job(file.path, system, file.path, 1)
        self.config.jobs.append(job)
        shell = _GENERIC_SHELLS.get(system, _Shell(True, None))
        if system == "Azure Pipelines":
            shell = self._azure_shell(root)
        if system == "Cloud Build":
            self._cloud_build(file, root, job)
        else:
            self._walk(file, root, job, shell=shell, scope=_Scope(), parent="", depth=0)
        top = self.entries(root)
        if system == "Travis CI" and not {"script", "jobs", "matrix"} & set(top):
            language = _value(top, "language") or "ruby"
            job.partial = f"uses the default Travis script for language {language}"
        if not job.commands and not job.actions and not job.partial:
            job.partial = "no commands were found"

    def _walk(
        self,
        file: RepoFile,
        node: yaml.Node,
        job: Job,
        *,
        shell: _Shell,
        scope: _Scope,
        parent: str,
        depth: int,
    ) -> None:
        self._nodes += 1
        if self._nodes > _MAX_NODES:
            raise _BudgetError
        if depth > 4 * _MAX_DEPTH:
            return
        if isinstance(node, yaml.SequenceNode):
            for item in node.value:
                step = _text(item)
                if parent == "steps" and step is not None:
                    if step == "checkout":
                        job.actions.append(Action(step, file.path, _line(item), ActionKind.SETUP))
                    elif "/" in step:
                        job.partial = job.partial or f"runs the orb step {step}"
                    continue
                self._walk(
                    file, item, job, shell=shell, scope=scope, parent=parent, depth=depth + 1
                )
            return
        entries = self.entries(node)
        if not entries:
            return
        if parent == "steps" and len(entries) == 1 and "/" in next(iter(entries)):
            job.partial = job.partial or f"runs the orb step {next(iter(entries))}"
            return
        scope = self._generic_scope(file, entries, scope)
        for key in sorted(_OPAQUE_KEYS & set(entries)):
            job.partial = job.partial or f"uses `{key}:`, which runs steps defined elsewhere"
        for key, (key_node, value) in entries.items():
            if key not in _COMMAND_KEYS and key not in _LATE_KEYS:
                self._walk(file, value, job, shell=shell, scope=scope, parent=key, depth=depth + 1)
                continue
            key_scope = scope
            if key in _LATE_KEYS:
                reason = f"runs in `{key}`, whose result does not fail the build"
                key_scope = scope.inner(Flag(reason, file.path, _line(key_node)))
            key_shell = shell
            if key in ("pwsh", "powershell", "ps"):
                key_shell = _PWSH
            elif key == "cmd":
                key_shell = _CMD
            elif key == "bash":
                key_shell = replace(shell, on_windows=None)  # bash on every agent
            for item in _items(value):
                chunk = _chunk(item)
                if chunk is not None:
                    job.commands.extend(self.commands(file, [chunk], key_shell, key_scope))
            for item in value.value if isinstance(value, yaml.SequenceNode) else [value]:
                if isinstance(item, yaml.MappingNode):
                    self._walk(
                        file,
                        item,
                        job,
                        shell=key_shell,
                        scope=key_scope,
                        parent=key,
                        depth=depth + 1,
                    )

    def _generic_scope(self, file: RepoFile, entries: _Entries, scope: _Scope) -> _Scope:
        allowed: Flag | None = None
        disabled: Flag | None = None
        for key in sorted(_SOFT_KEYS & set(entries)):
            key_node, value = entries[key]
            if _boolean(value) and allowed is None:
                allowed = Flag(f"runs with `{key}: true`", file.path, _line(key_node))
        failure = entries.get("failure")
        if failure is not None and _text(failure[1]) == "ignore" and allowed is None:
            allowed = Flag("runs with `failure: ignore`", file.path, _line(failure[0]))
        for key in sorted(_OFF_KEYS & set(entries)):
            key_node, value = entries[key]
            if _boolean(value) is False and disabled is None:
                disabled = Flag(f"never runs (`{key}: false`)", file.path, _line(key_node))
        uncertain = (
            "is in a build matrix with allow_failures" if "allow_failures" in entries else ""
        )
        return scope.inner(allowed, disabled, uncertain)

    def _azure_shell(self, root: yaml.Node) -> _Shell:
        """Azure runs script steps in bash without set -e on Linux and macOS agents (ubuntu-latest
        when no pool is given) and in cmd on Windows agents. A self-hosted pool or an image
        from a variable may be either."""
        images: list[str] = []
        named = False
        stack: list[yaml.Node] = [root]
        seen: set[int] = set()
        while stack:
            node = stack.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            if isinstance(node, yaml.SequenceNode):
                stack.extend(node.value)
                continue
            for key, (_, value) in self.entries(node).items():
                if key == "vmImage":
                    images.append((_text(value) or "$").lower())
                elif key == "pool":
                    named = named or _text(value) is not None or "name" in self.entries(value)
                stack.append(value)
        windows = sum("win" in image for image in images)
        unknown = named or any("$" in image for image in images)
        if windows and windows == len(images) and not unknown:
            return _CMD
        if windows or unknown:
            return replace(_AZURE, on_windows=_CMD)
        return _AZURE

    def _cloud_build(self, file: RepoFile, root: yaml.MappingNode, job: Job) -> None:
        steps = self.entries(root).get("steps")
        for step in steps[1].value if steps and isinstance(steps[1], yaml.SequenceNode) else []:
            step_map = self.entries(step)
            args_node = step_map["args"][1] if "args" in step_map else None
            args = _scalars(args_node)
            image = _value(step_map, "name") or ""
            program = _value(step_map, "entrypoint") or image.rsplit("/", 1)[-1].split(":", 1)[0]
            scope = _Scope()
            if "allowFailure" in step_map and _boolean(step_map["allowFailure"][1]):
                line = _line(step_map["allowFailure"][0])
                scope = _Scope(Flag("runs with `allowFailure: true`", file.path, line))
            if args_node is None or not program:
                continue
            if program in ("bash", "sh") and len(args) >= 2 and args[0] == "-c":
                chunk = _chunk(args_node.value[1])
                shell = _Shell(False, False, "bash -c runs without set -e")
                job.commands.extend(self.commands(file, [chunk] if chunk else [], shell, scope))
                continue
            text = shlex.join([program, *args])
            chunk = _Chunk(text, _line(args_node), _end_line(args_node), False)
            job.commands.extend(self.commands(file, [chunk], _Shell(), scope))

    # ------------------------------------------------------------------ Jenkins

    def _jenkins(self, file: RepoFile) -> None:
        source = _blank_comments(file.text)
        for pattern, why in _JENKINS_OPAQUE:
            if pattern.search(source) is not None:
                self.partial(file.path, why)
        uncertain = ""
        if _JENKINS_CATCH.search(source):
            uncertain = "is in a Jenkinsfile that handles step failures in Groovy"
        stages = [(m.start(), m.group(2)) for m in _JENKINS_STAGE.finditer(source)]
        jobs: dict[str, Job] = {}

        def job_at(offset: int) -> Job:
            name, line = "Jenkinsfile", 1
            for start, stage in stages:
                if start <= offset:
                    name, line = stage, source.count("\n", 0, start) + 1
            if name not in jobs:
                jobs[name] = Job(file.path, "Jenkins", name, line)
                self.config.jobs.append(jobs[name])
            return jobs[name]

        spans: list[tuple[int, int]] = []
        for step, start, end, body in _jenkins_steps(source):
            spans.append((start, end))
            first = source.count("\n", 0, start) + 1
            eol = source.find("\n", end)
            options = source[end : eol if eol >= 0 else len(source)]
            why = uncertain
            if "returnStatus" in options or "returnStdout" in options:
                why = why or "returns its exit status to the Groovy script (returnStatus)"
            shell = _JENKINS_SHELLS.get(step, _PWSH)
            chunk = _Chunk(body, first, first + body.count("\n"), True)
            job_at(start).commands.extend(
                self.commands(file, [chunk], shell, _Scope(uncertain=why))
            )
        for match in _JENKINS_ECHO.finditer(source):
            if any(start <= match.start() < end for start, end in spans):
                continue
            number = source.count("\n", 0, match.start()) + 1
            chunk = _Chunk(f"echo {shlex.quote(match.group(2))}", number, number, False)
            job_at(match.start()).commands.extend(self.commands(file, [chunk], _Shell(), _Scope()))
        for job in jobs.values():
            job.commands.sort(key=lambda c: c.line_start)
        if not jobs:
            self.partial(file.path, "has no sh, bat or powershell steps that could be read")
        for number, text in enumerate(file.lines, 1):
            commented = _JENKINS_COMMENTED.match(text)
            if commented is not None:
                self._commented(file.path, number, commented.group(2))

    # ------------------------------------------------------------------ commented-out tests

    def _commented_yaml(self, file: RepoFile) -> None:
        for number, line in enumerate(file.lines, 1):
            stripped = line.strip()
            if not stripped.startswith("#"):
                continue
            body = stripped.lstrip("#").strip()
            match = _COMMENTED_KEY.match(body) or _COMMENTED_ITEM.match(body)
            self._commented(file.path, number, match.group(1) if match else body)

    def _commented(self, path: str, number: int, text: str) -> None:
        text = text.strip().strip("'\"").strip()
        words = {w.lower().strip(".,:;!?") for w in text.split()}
        if not text or len(text) > 200 or not words.isdisjoint(_PROSE):
            return
        line = analyze_line(text)
        if line.complete and any(part.role is Role.TEST for part in line.parts):
            self.config.commented.append(CommentedTest(path, number, text))


_INCLUDE_KINDS: Final = (
    ("remote", "the remote file"),
    ("project", "configuration from the project"),
    ("template", "the GitLab template"),
    ("component", "the CI component"),
)


def _include_reason(item: _Entries) -> str:
    for key, what in _INCLUDE_KINDS:
        if key in item:
            shown = _value(item, key) or "an expression"
            return f"includes {what} {shown}, which was not read"
    return "has an include that was not read"


def _analyze(chunks: Sequence[_Chunk], shell: _Shell) -> list[ScriptLine]:
    return analyze_script(
        [(c.text, c.first) for c in chunks],
        errexit=shell.errexit,
        pipefail=shell.pipefail,
        note=shell.note,
        sticky=shell.sticky,
    )


def _merge(rows: list[ScriptLine], others: list[ScriptLine]) -> list[ScriptLine]:
    """Combine the analyses of one script on two operating systems: a failure is swallowed
    when it is on both, and fails the job when it does on either."""
    merged: list[ScriptLine] = []
    for row, other in zip(rows, others, strict=True):
        parts = tuple(
            _merge_part(part, alt)
            for part, alt in zip(row.shell.parts, other.shell.parts, strict=True)
        )
        line = ShellLine(parts, row.shell.complete and other.shell.complete)
        merged.append(replace(row, shell=line))
    return merged


def _merge_part(part: Part, alt: Part) -> Part:
    if part.swallowed and alt.swallowed:
        return part
    if not (part.swallowed or part.guarded) or not (alt.swallowed or alt.guarded):
        return replace(part, swallowed="", guarded="")
    return replace(part, swallowed="", guarded=part.guarded or alt.guarded)


def _source(file: RepoFile, node: yaml.Node) -> str:
    """The text of a node as written in the file."""
    return file.text[node.start_mark.index : node.end_mark.index]


def _by_file(chunks: Sequence[tuple[RepoFile, _Chunk]]) -> Iterator[tuple[RepoFile, list[_Chunk]]]:
    """Consecutive chunks grouped by the file they come from (included files differ)."""
    group: list[_Chunk] = []
    current: RepoFile | None = None
    for file, chunk in chunks:
        if current is not None and file is not current:
            yield current, group
            group = []
        current = file
        group.append(chunk)
    if current is not None and group:
        yield current, group


# --------------------------------------------------------------------------- Jenkins syntax

_JENKINS_STEP = re.compile(
    r"""(?<![\w.])(?P<step>sh|bat|powershell|pwsh)\s*\(?\s*(?:script\s*:\s*)?"""
    r"""(?P<quote>'''|\"\"\"|'|")"""
)
_JENKINS_SHELLS: Final = {"sh": _Shell(True, False), "bat": _CMD}
_JENKINS_STAGE = re.compile(r"""(?<![\w.])stage\s*\(\s*(['"])(.*?)\1\s*\)""")
_JENKINS_ECHO = re.compile(r"""(?<![\w.$])echo\s*\(?\s*(['"])(.*?)(?<!\\)\1""")
_JENKINS_CATCH = re.compile(r"(?<![\w.])(?:catchError|warnError|unstable)\s*\(|\btry\s*\{")
_JENKINS_OPAQUE: Final = (
    (re.compile(r"@Library\b"), "uses a shared library, which was not read"),
    (re.compile(r"(?<![\w.])load\s*\(?\s*['\"]"), "loads Groovy scripts, which were not read"),
    (re.compile(r"(?<![\w.])build\s*\(?\s*job\s*:"), "starts other Jenkins jobs"),
)
_JENKINS_COMMENTED = re.compile(r"""^\s*//\s*(?:sh|bat)\s*\(?\s*(['"])(.+?)\1""")


def _blank_comments(source: str) -> str:
    """Groovy comments replaced by spaces, newlines kept: /* */ and // at a line's start."""

    def blank(match: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", match.group(0))

    source = re.sub(r"/\*.*?\*/", blank, source, flags=re.DOTALL)
    return re.sub(r"(?m)^[ \t]*//.*$", blank, source)


def _jenkins_steps(source: str) -> Iterator[tuple[str, int, int, str]]:
    """(step, offset of the script text, offset after the closing quote, script text)."""
    position = 0
    while (match := _JENKINS_STEP.search(source, position)) is not None:
        quote = match.group("quote")
        start = match.end()
        if len(quote) == 3:
            end = source.find(quote, start)
        else:
            end = start
            while end < len(source) and source[end] not in (quote, "\n"):
                end += 2 if source[end] == "\\" else 1
            if end >= len(source) or source[end] != quote:
                end = -1
        if end < 0:
            position = start
            continue
        yield match.group("step"), start, end + len(quote), source[start:end]
        position = end + len(quote)


# --------------------------------------------------------------------------- commented tests

_COMMENTED_KEY = re.compile(
    r"^(?:-\s*)?(?:run|script|command|commands|cmd|sh|bash|test_script)\s*:\s*[|>]?\s*(\S.*)$"
)
_COMMENTED_ITEM = re.compile(r"^-\s+(\S.*)$")
_PROSE: Final = frozenset(
    {"is", "are", "was", "were", "the", "a", "an", "we", "should", "will", "because", "todo",
     "fixme", "until", "when", "this", "that", "it", "too", "of", "to"}
)  # fmt: skip
