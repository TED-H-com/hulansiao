"""Module reachability from the project's entry points (DEAD_MODULE).

Entry points are what starts the code, as declared or by convention:

* console scripts and entry points in pyproject.toml, setup.cfg and setup.py;
* package.json main, module, browser, bin and exports (index.js when none is named), and the
  commands of its scripts; build output they name (dist/x.js) maps back to its sources;
* modules and files named in commands: Dockerfiles, Procfiles, compose files, Makefiles,
  shell scripts, CI configuration and notebooks, and the commands and imports in code blocks
  of the README and docs (a file tree in a code block runs nothing);
* `__main__.py`, files with an `if __name__ == "__main__":` block, conventional script names
  (main, app, server, index...), files frameworks load by name (Django settings, urls,
  models...) or by location (pages, app, routes and api directories of web frameworks, and
  the scripts in the pages/ directory of a Streamlit app);
* the top-level packages of a Python distribution, which its users import.

The static import graph is followed from them. Component files that are not parsed (.vue,
.svelte, .astro, .mdx) take part with the imports a pattern finds in them. Resolution
over-approximates: a module name that matches several files reaches all of them, a computed
import (`import_module(f"x.{n}")`, or `import_module("." + n, __name__)` relative to the
importer's package) reaches every module under its literal prefix (past COMPUTED_PREFIXES
prefixes, any module), a pkgutil scan of a package (its own `__path__` or directory, or
`pkg.__path__`) in a file that imports what it finds reaches every module of that package, and a
module named where it may be loaded by name (configuration, or a string in code that runs) is
not reported. A module still not reached whose name says it is an agent, orchestrator or engine,
and that defines something, is reported for human review. When code that runs discovers modules
or imports names computed entirely at run time, any module may be loaded, so none is passed on
as dead to the claims stage.
"""

from __future__ import annotations

import json
import posixpath
import re
import tomllib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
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
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.repo_forensics.codeindex import CodeIndex
from hulansiao.engines.repo_forensics.imports import ImportRef
from hulansiao.engines.repo_forensics.layout import (
    ci_system,
    is_auxiliary,
    is_readme,
    is_test_path,
)
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.tree import RepoFile, RepoTree

CAP_FINDINGS: Final = 10
#: Distinct literal prefixes of computed imports whose modules are followed one by one. Past
#: this many, code that runs may load any module (as with a name computed entirely at run
#: time), which bounds the work a hostile repository can ask for.
COMPUTED_PREFIXES: Final = 64
#: Name words of modules that claim a capability (agents, orchestration, an engine).
CAPABILITY_WORDS: Final = frozenset(
    {"agent", "agents", "multiagent", "orchestrator", "orchestrators", "orchestration",
     "engine", "engines", "swarm"}
)  # fmt: skip
_JS_EXTENSIONS: Final = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
#: Build output directories, whose scripts are compiled from sources elsewhere.
_BUILD_DIRS: Final = frozenset({"dist", "build", "lib", "out", "esm", "cjs", "es"})
_BUILT_EXTENSIONS: Final = (".js", ".mjs", ".cjs", ".jsx")
_COMPONENT_SUFFIXES: Final = (".vue", ".svelte", ".astro", ".mdx")
#: Files that declare a Python distribution and its scripts.
_DISTRIBUTION_FILES: Final = ("pyproject.toml", "setup.py", "setup.cfg")
_SCRIPT_IMPORT = re.compile(
    r"""(?:\bfrom|\bimport|\brequire\s*\(|\bimport\s*\()\s*['"]([^'"\n]+)['"]"""
)
#: Files that frameworks and tools load by name.
_LOADED_BY_NAME: Final = frozenset(
    {"__main__.py", "manage.py", "settings.py", "urls.py", "wsgi.py", "asgi.py", "admin.py",
     "apps.py", "models.py", "views.py", "signals.py", "tasks.py", "celery.py",
     "serializers.py", "forms.py", "conftest.py", "setup.py", "noxfile.py", "fabfile.py"}
)  # fmt: skip
#: Conventional names of scripts and app entry files at the top of a tree or of src/.
_SCRIPT_STEMS: Final = frozenset(
    {"main", "app", "application", "server", "run", "cli", "bot", "index", "start", "wsgi",
     "asgi", "manage", "streamlit_app", "gradio_app", "worker"}
)  # fmt: skip
_SCRIPT_DIRS: Final = frozenset({"scripts", "bin", "tools"})
#: Directories whose JavaScript files web frameworks load by location.
_ROUTE_DIRS: Final = frozenset({"pages", "app", "routes", "api"})
#: A command that starts a Streamlit app (`streamlit run`, or "streamlit", "run" in a list).
_STREAMLIT_RUN = re.compile(r"""\bstreamlit['",\s]+run\b""")
_COMMAND_NAMES: Final = frozenset(
    {"procfile", "makefile", "gnumakefile", "justfile", "tox.ini", "taskfile.yml",
     "taskfile.yaml", "fly.toml", "render.yaml", "app.yaml", "app.json", "netlify.toml",
     "vercel.json", "serverless.yml", "supervisord.conf", "nixpacks.toml", "railway.toml",
     "railway.json", "containerfile"}
)  # fmt: skip
_COMMAND_SUFFIXES: Final = (".sh", ".bash", ".mk", ".service", ".ps1", ".bat", ".ipynb")
_DOC_SUFFIXES: Final = (".md", ".markdown", ".rst", ".txt", ".adoc")
_MAIN_GUARD = re.compile(r"""^if\s+__name__\s*==\s*['"]__main__['"]\s*:""", re.MULTILINE)
#: Plugin discovery that loads modules without naming them.
_DISCOVERY = re.compile(
    r"pkgutil\.(?:iter_modules|walk_packages)|require\.context\s*\(|import\.meta\.glob"
)
#: A pkgutil scan for modules; the package scanned is the file's own (`__path__`, or a
#: directory built from `__file__`) or one named before `.__path__`.
_PKGUTIL_SCAN = re.compile(r"\b(?:iter_modules|walk_packages)\s*\(")
_OWN_PACKAGE = re.compile(r"(?<![\w.])__path__\b|\b__file__\b")
_NAMED_PACKAGE = re.compile(r"(?<![\w.])([A-Za-z_][\w.]{0,200}?)\.__path__\b")
#: Running a module that a scan found without importing it by name.
_EXEC_MODULE = re.compile(r"\.(?:exec_module|load_module)\s*\(")
_COMMAND_MODULE = re.compile(r"(?:^|[\s'\"])-m\s+([A-Za-z_][\w.]*)")
_COMMAND_PATH = re.compile(r"([\w./@~-]*[\w-]\.(?:py|js|mjs|cjs|ts|mts|cts|tsx|jsx))\b")
_COMMAND_TARGET = re.compile(r"\b([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*):[A-Za-z_]\w*")
_DOTTED = re.compile(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\b")
_DECLARED = re.compile(r"[\w.-]+\s*=\s*([A-Za-z_][\w.]*)\s*:\s*[A-Za-z_][\w.]*")
_HTML_SCRIPT = re.compile(r"""<script\b[^>]*\bsrc\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_FENCE = re.compile(r"^\s*(?:```|~~~)")
#: A command in documentation: a program that runs code, or a script run by its path.
_RUNNER = re.compile(
    r"(?<![\w./-])(?:python[\d.]*|node|deno|bun|npx|ts-node|tsx|uvicorn|gunicorn|hypercorn"
    r"|celery|streamlit|gradio|flask|fastapi|django-admin)(?![\w./-])|(?<![\w./-])\./[\w./-]+"
)
_PY_IMPORT = re.compile(r"^\s*(?:(?:>>>|\.\.\.)\s*)?(?:from\s+\.*[\w.]+\s+import\b|import\s+\w)")
_PY_FROM = re.compile(r"\bfrom\s+([A-Za-z_][\w.]*)\s+import\s+\(?\s*([\w\s,]+)")
_DOCKER_COPY = re.compile(r"^\s*(?:COPY|ADD)\s", re.IGNORECASE)
_WORDS = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
_IMPORT_LINE = re.compile(r"^\s*(?:import|from)\s|\bfrom\s+['\"]|\brequire\s*\(|\bimport\s*\(")
#: Quoted text on a line of code, where a module may be named to be loaded.
_QUOTED = re.compile(r"""'([^'\n]{3,300})'|"([^"\n]{3,300})"|`([^`\n]{3,300})`""")
_NAME_TOKEN = re.compile(r"[\w.@~/-]+")
#: Lines longer than this hold data, not configuration, and are not read for mentions.
_MENTION_LINE_MAX: Final = 1000
#: Most parts of a dotted or slash-separated name that a mention is matched on.
_MENTION_PARTS: Final = 8
#: How a library's top-level package is described as an entry point.
_LIBRARY_ENTRY = "which users of the distribution import"
_Add = Callable[[Iterable[str], str, int, str], None]


@dataclass(frozen=True)
class Entry:
    """A file that starts running code, and where that is declared."""

    path: str
    source: str
    line: int
    why: str

    def describe(self) -> str:
        return f"{self.why} ({self.source}:{self.line})"


@dataclass
class Reach:
    findings: list[Finding] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)
    reached: frozenset[str] = frozenset()
    #: Files of every module or package found dead, also beyond the reporting cap; none when
    #: code that runs discovers modules or imports names computed entirely at run time.
    dead: frozenset[str] = frozenset()


def is_capability_named(path: str) -> bool:
    """Whether a file or one of its directories is named for agents, orchestration or engines."""
    stem = path.rsplit(".", 1)[0] if "." in path.rsplit("/", 1)[-1] else path
    for part in stem.split("/"):
        words = [w.lower() for w in _WORDS.findall(part)]
        if not CAPABILITY_WORDS.isdisjoint(words) or "multiagent" in "".join(words):
            return True
    return False


def reach_findings(snap: Snapshot, index: CodeIndex) -> Reach:
    graph = _Graph(index, snap.tree)
    distribution = _is_distribution(snap.tree)
    entries = _entries(snap.tree, graph, distribution)
    candidates = sorted(
        path
        for path, facts in index.files.items()
        if not facts.generated
        and not is_test_path(path)
        and not is_auxiliary(path)
        and is_capability_named(path)
    )
    out = Reach(entries=entries)
    if not entries:
        if candidates:
            out.notices.append(
                f"No entry points (declared scripts, `__main__` blocks, commands) were found, so "
                f"whether {len(candidates)} agent, orchestrator or engine modules are used was "
                "not evaluated."
            )
        return out
    reached, computed, discovery = graph.reach({e.path for e in entries}, snap.tree)
    out.reached = frozenset(reached)
    unreached = [
        path
        for path in candidates
        if path not in reached and not any(_under(path, p) for p in computed if p)
    ]
    # A Python library is used by importing it: only declared scripts make it an application.
    python_app = any(
        e.path.endswith(".py")
        and _LIBRARY_ENTRY not in e.why
        and (not distribution or e.source.rsplit("/", 1)[-1] in _DISTRIBUTION_FILES)
        for e in entries
    )
    unchecked = [] if python_app else [p for p in unreached if p.endswith(".py")]
    if unchecked:
        out.notices.append(
            f"The repository is a Python library without entry points of its own, so "
            f"{len(unchecked)} agent, orchestrator or engine modules its users may import were "
            "not checked for use."
            if distribution
            else f"No Python entry points (console scripts, `__main__` blocks, commands) were "
            f"found, so {len(unchecked)} Python agent, orchestrator or engine modules were not "
            "checked for use."
        )
    groups = _groups([p for p in unreached if p not in unchecked], graph)
    needles = {key: _needles(key, members) for key, members in groups}
    mentions = _mentions(snap.tree, graph, reached, set[str]().union(*needles.values()))
    trace: dict[str, JsonValue] = {
        "entries": [e.describe() for e in entries[:10]],
        "entry_count": len(entries),
        "modules": len(index.files),
        "reached": len(reached),
        "candidates": len(candidates),
    }
    named: list[JsonValue] = []
    dead: list[tuple[str, list[str], list[RepoFile]]] = []
    for key, members in groups:
        member_set = set(members)
        outside = {p for n in needles[key] for p in mentions.get(n, ()) if p not in member_set}
        if outside:
            named.append(f"{key} is named in {min(outside)}")
            continue
        shown = _defining_files(snap, graph, members)
        if shown:
            dead.append((key, members, shown))
    trace["named_elsewhere"] = named[:10]
    if discovery is None and "" not in computed:
        # Otherwise code that runs may load any of them: the findings say so, and the claims
        # stage is not told that they are dead.
        out.dead = frozenset(path for _, members, _ in dead for path in members)
    for key, members, shown in dead[:CAP_FINDINGS]:
        out.findings.append(
            _dead(
                snap,
                graph,
                key=key,
                members=members,
                shown=shown,
                entries=entries,
                discovery=discovery,
                computed="" in computed,
                distribution=distribution and any(p.endswith(".py") for p in members),
                trace=trace,
            )
        )
    if len(dead) > CAP_FINDINGS:
        out.notices.append(
            f"{len(dead)} agent, orchestrator or engine modules or packages are not reached "
            f"from any entry point; the first {CAP_FINDINGS} are reported."
        )
    return out


# --------------------------------------------------------------------------- import graph


class _Graph:
    """Source files, their resolved imports, and indexes for resolving names to files."""

    def __init__(self, index: CodeIndex, tree: RepoTree) -> None:
        self.index = index
        self.components: dict[str, list[ImportRef]] = {}
        self.manifests: dict[str, dict[str, object]] = {}
        self.packages: dict[str, str] = {}
        for file in tree.readable():
            name = file.name.lower()
            if name == "package.json":
                data = _json(file.text)
                self.manifests[file.path] = data
                package = data.get("name")
                if isinstance(package, str) and file.directory:
                    self.packages[package] = file.directory + "/"
            elif name.endswith(_COMPONENT_SUFFIXES) and file.path not in index.files:
                self.components[file.path] = [
                    ImportRef(m.group(1), file.text.count("\n", 0, m.start()) + 1)
                    for m in _SCRIPT_IMPORT.finditer(file.text)
                ]
        self.paths: set[str] = set(index.files) | set(self.components)
        self.by_name: dict[str, set[str]] = {}
        #: Paths by each trailing run of their parts, with and without the extension.
        self._tails: dict[str, set[str]] = {}
        self._stem_tails: dict[str, set[str]] = {}
        self._stems: dict[str, set[str]] = {}
        #: Paths under each directory ("a/b/"), tests excluded.
        self.under: dict[str, list[str]] = {}
        self._edges: dict[str, set[str]] = {}
        self._importers: dict[str, set[str]] | None = None
        for path in sorted(self.paths):
            if self.language(path) == "python":
                for module in module_names(path):
                    self.by_name.setdefault(module, set()).add(path)
            parts = path.split("/")
            stems = [*parts[:-1], _strip_ext(parts[-1])]
            self._stems.setdefault("/".join(stems), set()).add(path)
            for i in range(len(parts)):
                self._tails.setdefault("/".join(parts[i:]), set()).add(path)
                self._stem_tails.setdefault("/".join(stems[i:]), set()).add(path)
            if not is_test_path(path):
                for k in range(1, len(parts)):
                    self.under.setdefault("/".join(parts[:k]) + "/", []).append(path)

    def imports(self, path: str) -> list[ImportRef]:
        facts = self.index.files.get(path)
        return facts.imports if facts is not None else self.components.get(path, [])

    def language(self, path: str) -> str:
        facts = self.index.files.get(path)
        return facts.language if facts is not None else "component"

    def edges(self, path: str) -> set[str]:
        """Files the static imports of path load."""
        found = self._edges.get(path)
        if found is None:
            found = set()
            for ref in self.imports(path):
                if not ref.computed:
                    found |= self.resolve(path, ref)
            self._edges[path] = found
        return found

    def importers(self, members: set[str]) -> set[str]:
        """Files outside members that import one of them."""
        if self._importers is None:
            self._importers = {}
            for path in self.paths:
                for target in self.edges(path):
                    self._importers.setdefault(target, set()).add(path)
        return {p for m in members for p in self._importers.get(m, ())} - members

    def resolve(self, importer: str, ref: ImportRef) -> set[str]:
        if self.language(importer) == "python":
            if ref.target.startswith("."):
                return self._relative(importer, ref)
            found = self.modules(ref.target)
            for name in ref.names:
                found |= self.by_name.get(f"{ref.target}.{name}", set())
            return found
        return self.script(importer, ref.target)

    def modules(self, name: str) -> set[str]:
        """Files a Python import of name runs: the module and the packages above it."""
        parts = name.split(".")
        found: set[str] = set()
        for k in range(1, len(parts) + 1):
            found |= self.by_name.get(".".join(parts[:k]), set())
        return found

    def _relative(self, importer: str, ref: ImportRef) -> set[str]:
        level = len(ref.target) - len(ref.target.lstrip("."))
        module = ref.target[level:]
        base = importer.split("/")[:-1]
        if level > 1:
            base = base[: max(0, len(base) - (level - 1))]
        parts = base + (module.split(".") if module else [])
        found = {"/".join([*parts[:k], "__init__.py"]) for k in range(len(base), len(parts) + 1)}
        found |= self._python_file(parts)
        for name in ref.names:
            found |= self._python_file([*parts, name])
        return found & self.paths

    def _python_file(self, parts: list[str]) -> set[str]:
        stem = "/".join(parts)
        return {f"{stem}.py", f"{stem}/__init__.py"} & self.paths

    def script(self, importer: str, spec: str) -> set[str]:
        spec = spec.split("?", 1)[0]
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
            return self.script_file(base)
        head = spec.split("/")
        for name in (spec, "/".join(head[:2]), head[0]):
            directory = self.packages.get(name)
            if directory is not None:
                return set(self.under.get(directory, ()))
        rest = spec.lstrip("@~#/")
        if spec.startswith(("@/", "~/", "#")) or "/" in rest:
            return self.ending_with(rest)
        return set()

    def script_file(self, base: str) -> set[str]:
        candidates = [base, *(base + ext for ext in _JS_EXTENSIONS)]
        candidates += [f"{base}/index{ext}" for ext in _JS_EXTENSIONS]
        stem, _, ext = base.rpartition(".")
        if ext in ("js", "mjs", "cjs", "jsx"):
            candidates += [stem + e for e in _JS_EXTENSIONS]  # ESM TypeScript imports x.js
        return {c for c in candidates if c in self.paths}

    def ending_with(self, rest: str) -> set[str]:
        """Files whose path (without extension) ends with rest, or rest/index."""
        rest = rest.strip("/")
        if not rest:
            return set()
        found = self._stem_tails.get(rest, set()) | self._stem_tails.get(f"{rest}/index", set())
        stem = _strip_ext(rest)
        if stem != rest:  # a specifier with an extension (x.js) may name x.ts
            found |= self._stem_tails.get(stem, set())
        return found

    def files_like(self, ref: str, directory: str) -> set[str]:
        """Code files a path in a command may mean: from the repository root or the command's
        directory, under a container directory such as /app (a trailing part of the path),
        deeper in the tree when that is unambiguous, or the sources of build output."""
        clean = ref.lstrip("./~")
        if not clean:
            return set()
        joined = posixpath.normpath(posixpath.join(directory, ref)) if directory else clean
        found = {tail for tail in _tails(clean) if tail in self.paths}
        if joined in self.paths:
            found.add(joined)
        deeper = self._tails.get(clean, set())
        if "/" in clean or len(deeper) == 1:  # a bare index.js could be any of many
            found |= deeper
        if not found:
            for source in {*_built_sources(clean), *_built_sources(joined)}:
                for tail in _tails(source):
                    found |= self._stems.get(tail, set())
        return found

    def computed_prefix(self, importer: str, ref: ImportRef) -> str:
        """The literal prefix of a computed import; a relative Python one (`"." + name` with
        package=__name__ or __package__) is resolved against the importer's package."""
        target = ref.target
        if not target.startswith(".") or self.language(importer) != "python":
            return target
        level = len(target) - len(target.lstrip("."))
        base = importer.split("/")[:-1]
        base = base[: max(0, len(base) - (level - 1))]
        return ".".join([*base, target[level:]]) if base else target[level:]

    def scanned(self, path: str, file: RepoFile) -> set[str]:
        """Directories ("a/b/", "" for the root) whose modules a pkgutil scan in a Python file
        finds and loads: the file's own package or one it names by `pkg.__path__`, when the
        file also imports modules by computed names or runs the modules it finds."""
        if file.data is None or b"pkgutil" not in file.data:
            return set()
        text = file.text
        loads = any(ref.computed for ref in self.imports(path))
        if not (loads or _EXEC_MODULE.search(text)) or _PKGUTIL_SCAN.search(text) is None:
            return set()
        found: set[str] = set()
        if _OWN_PACKAGE.search(text):
            directory = path.rpartition("/")[0]
            found.add(f"{directory}/" if directory else "")
        for match in _NAMED_PACKAGE.finditer(text):
            found.update(
                init.removesuffix("__init__.py")
                for init in self.by_name.get(match.group(1), ())
                if init.endswith("/__init__.py")
            )
        return found

    def python_under(self, directory: str) -> list[str]:
        """Python files under a directory ("a/b/", "" for the root), tests excluded."""
        paths = self.under.get(directory, []) if directory else sorted(self.paths)
        return [p for p in paths if p.endswith(".py") and not is_test_path(p)]

    def reach(
        self, entries: set[str], tree: RepoTree
    ) -> tuple[set[str], set[str], tuple[str, int] | None]:
        """Files reached from entries, the prefixes of computed imports in them, and the first
        plugin discovery call (path, line) found in reached code."""
        reached: set[str] = set()
        computed: set[str] = set()
        discovery: tuple[str, int] | None = None
        scanned: set[str] = set()
        followed = 0  # computed-import prefixes whose modules were followed
        stack = [p for p in entries if p in self.paths]
        while stack:
            path = stack.pop()
            if path in reached:
                continue
            reached.add(path)
            file = tree.get(path)
            if path.endswith(".py"):
                parts = path.split("/")[:-1]
                stack.extend(
                    init
                    for k in range(1, len(parts) + 1)
                    if (init := "/".join([*parts[:k], "__init__.py"])) in self.paths
                )
                found = self.scanned(path, file) if file is not None else set()
                for directory in found - scanned:
                    scanned.add(directory)
                    stack.extend(self.python_under(directory))
            prefixes = {
                self.computed_prefix(path, ref) for ref in self.imports(path) if ref.computed
            }
            for prefix in sorted(prefixes - computed):
                computed.add(prefix)
                if not prefix:
                    continue  # any module may be loaded: nothing to follow one by one
                followed += 1
                if followed > COMPUTED_PREFIXES:
                    computed.add("")  # too many to follow: treat them as names computed entirely
                    continue
                stack.extend(p for p in self.paths if p not in reached and _under(p, prefix))
            stack.extend(self.edges(path) - reached)
            if discovery is None and file is not None:
                match = _DISCOVERY.search(file.text)
                if match is not None:
                    discovery = (path, file.text.count("\n", 0, match.start()) + 1)
        return reached, computed, discovery


def module_names(path: str) -> list[str]:
    """Dotted names a Python file may be imported as, one per possible source root."""
    parts = path.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return [".".join(parts[i:]) for i in range(len(parts))]


def _tails(path: str) -> list[str]:
    """The path and its trailing runs of parts: a/b/c, b/c, c."""
    parts = path.split("/")
    return ["/".join(parts[i:]) for i in range(len(parts))]


def _strip_ext(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return path.rsplit(".", 1)[0] if "." in name else path


def _under(path: str, prefix: str) -> bool:
    """Whether a computed import with this literal prefix may load path."""
    if path.endswith(".py"):
        return any(name.startswith(prefix) for name in module_names(path))
    clean = prefix.lstrip("./@~")
    return bool(clean) and clean in path


def _built_sources(path: str) -> list[str]:
    """The sources a script in build output may be compiled from, without extension:
    dist/server.js -> src/server, server."""
    if not path.endswith(_BUILT_EXTENSIONS):
        return []
    parts = _strip_ext(path).split("/")
    sources: list[str] = []
    for i, part in enumerate(parts[:-1]):
        if part in _BUILD_DIRS:
            sources.append("/".join([*parts[:i], "src", *parts[i + 1 :]]))
            sources.append("/".join([*parts[:i], *parts[i + 1 :]]))
    return sources


def _json(text: str) -> dict[str, object]:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _toml(text: str) -> dict[str, object]:
    try:
        return tomllib.loads(text)
    except (ValueError, RecursionError):
        return {}


def _table(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


# --------------------------------------------------------------------------- entry points


def _is_distribution(tree: RepoTree) -> bool:
    """Whether the repository root is an installable Python distribution."""
    if tree.get("setup.py") is not None or tree.get("setup.cfg") is not None:
        return True
    pyproject = tree.get("pyproject.toml")
    if pyproject is None:
        return False
    data = _toml(pyproject.text)
    return "project" in data or "poetry" in _table(data.get("tool"))


def _entries(tree: RepoTree, graph: _Graph, distribution: bool) -> list[Entry]:
    found: dict[str, Entry] = {}

    def add(paths: Iterable[str], source: str, line: int, why: str) -> None:
        for path in sorted(paths):
            if not is_test_path(path):
                found.setdefault(path, Entry(path, source, line, why))

    # Declared scripts first, so a module they name is described by them.
    for file in tree.readable():
        if file.name in _DISTRIBUTION_FILES:
            for module, line, why in _declared(file):
                add(graph.modules(module), file.path, line, why)
    streamlit_run = False
    for file in tree.readable():
        if file.name.lower() == "package.json":
            _package_json(file, graph, add)
        if _is_command_file(file):
            streamlit_run = streamlit_run or _STREAMLIT_RUN.search(file.text) is not None
            for paths, line, why in _commands(file, graph):
                add(paths, file.path, line, why)
        elif file.path.endswith((".html", ".htm")):
            for match in _HTML_SCRIPT.finditer(file.text):
                line = file.text.count("\n", 0, match.start()) + 1
                base = posixpath.normpath(posixpath.join(file.directory, match.group(1)))
                add(graph.script_file(base.lstrip("/")), file.path, line, "<script> in HTML")
    pages = _streamlit_pages(graph, streamlit_run)
    for path in sorted(graph.paths):
        if is_test_path(path):
            continue
        code = tree.get(path)
        language = graph.language(path)
        why = _conventional(path, language, distribution, graph, pages)
        if why:
            add([path], path, 1, why)
        elif language == "python" and code is not None:
            guard = _MAIN_GUARD.search(code.text)
            if guard is not None:
                line = code.text.count("\n", 0, guard.start()) + 1
                add([path], path, line, '`if __name__ == "__main__":` block')
    return sorted(found.values(), key=lambda e: (e.source == e.path, e.path))


def _streamlit_pages(graph: _Graph, streamlit_run: bool) -> set[str]:
    """pages/ directories ("app/pages") whose scripts Streamlit runs by their location: those
    of a Streamlit app, where a script in the directory or beside it imports streamlit, or a
    README or command runs `streamlit run`."""
    pages: set[str] = set()
    users: set[str] = set()
    for path in graph.paths:
        if graph.language(path) != "python":
            continue
        directory = path.rpartition("/")[0]
        if directory.rpartition("/")[2] == "pages":
            pages.add(directory)
        if any(ref.target.split(".")[0] == "streamlit" for ref in graph.imports(path)):
            users.add(directory)
    return {d for d in pages if streamlit_run or d in users or d.rpartition("/")[0] in users}


def _conventional(
    path: str, language: str, distribution: bool, graph: _Graph, pages: set[str]
) -> str:
    parts = path.split("/")
    name, dirs = parts[-1], parts[:-1]
    stem = name.rsplit(".", 1)[0].lower()
    top = not dirs or dirs == ["src"]
    if language == "python":
        if name in _LOADED_BY_NAME:
            return f"{name}, which Python tools and frameworks run by name"
        if top and stem in _SCRIPT_STEMS:
            return "a top-level script"
        if name == "__init__.py" and distribution and _top_package(dirs, graph):
            return f"package {dirs[-1]}, {_LIBRARY_ENTRY}"
        if "/".join(dirs) in pages:
            return "a Streamlit page, which Streamlit runs by its location"
    else:
        if top and (stem in _SCRIPT_STEMS or ".config" in name or stem.endswith("config")):
            return "a top-level script or configuration"
        if any(d in _ROUTE_DIRS for d in dirs):
            return "a file a web framework loads by its location"
    if any(d in _SCRIPT_DIRS for d in dirs[:1]):
        return f"a script in {dirs[0]}/"
    return ""


def _top_package(dirs: list[str], graph: _Graph) -> bool:
    if not dirs or dirs[-1] in ("src", "tests", "test"):
        return False
    parent = "/".join(dirs[:-1])
    return f"{parent}/__init__.py".lstrip("/") not in graph.paths


def _declared(file: RepoFile) -> Iterator[tuple[str, int, str]]:
    """(module, line, why) for console scripts and entry points of a Python distribution."""
    text = file.text
    if file.name == "pyproject.toml":
        data = _toml(text)
        project = _table(data.get("project"))
        poetry = _table(_table(data.get("tool")).get("poetry"))
        values: list[tuple[str, str]] = []
        for table in ("scripts", "gui-scripts"):
            values += _targets(project.get(table), "console script")
        for group in _table(project.get("entry-points")).values():
            values += _targets(group, "entry point")
        values += _targets(poetry.get("scripts"), "console script")
        for group in _table(poetry.get("plugins")).values():
            values += _targets(group, "entry point")
        for target, why in values:
            module = target.split(":", 1)[0].strip()
            if module:
                yield module, _line_of(text, target), why
        return
    for match in _DECLARED.finditer(text):
        yield match.group(1), text.count("\n", 0, match.start()) + 1, "entry point"


def _targets(table: object, why: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for name, value in _table(table).items():
        target = value
        if isinstance(value, dict):
            target = value.get("callable") or value.get("reference") or ""
        if isinstance(target, str):
            out.append((target, f"{why} {name}"))
    return out


def _package_json(file: RepoFile, graph: _Graph, add: _Add) -> None:
    data = graph.manifests.get(file.path, {})
    directory = file.directory
    declared = False
    for key in ("main", "module", "browser", "bin", "exports"):
        for value in _strings(data.get(key)):
            declared = True
            base = posixpath.normpath(posixpath.join(directory, value)).lstrip("/")
            found = graph.script_file(base)
            for stem in [] if found else _built_sources(base):
                found |= graph.script_file(stem)
            add(found, file.path, _line_of(file.text, value), f"package.json {key}")
    if data and not declared:
        # Node loads index.js from a package that names no main file.
        default = posixpath.join(directory, "index")
        add(graph.script_file(default), file.path, 1, "package.json default main")
    for script, command in _table(data.get("scripts")).items():
        if isinstance(command, str):
            for match in _COMMAND_PATH.finditer(command):
                found = graph.files_like(match.group(1), directory)
                add(found, file.path, _line_of(file.text, command), f"npm script {script}")


def _strings(value: object, depth: int = 0) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict) and depth < 6:
        for item in value.values():
            yield from _strings(item, depth + 1)
    elif isinstance(value, list) and depth < 6:
        for item in value:
            yield from _strings(item, depth + 1)


def _line_of(text: str, needle: str) -> int:
    index = text.find(needle)
    return text.count("\n", 0, index) + 1 if index >= 0 else 1


def _is_command_file(file: RepoFile) -> bool:
    name = file.name.lower()
    if _is_dockerfile(name) or name in _COMMAND_NAMES:
        return True
    if name.endswith(_COMMAND_SUFFIXES) or ci_system(file.path) is not None:
        return True
    if name.startswith(("docker-compose", "compose")) and name.endswith((".yml", ".yaml")):
        return True
    return _is_doc(file)


def _is_dockerfile(name: str) -> bool:
    return name.startswith("dockerfile") or name.endswith(".dockerfile") or name == "containerfile"


def _is_doc(file: RepoFile) -> bool:
    name = file.name.lower()
    docs = file.path.startswith(("docs/", "doc/")) and name.endswith(_DOC_SUFFIXES)
    return docs or is_readme(file.path)


def _commands(file: RepoFile, graph: _Graph) -> Iterator[tuple[set[str], int, str]]:
    """Files that commands in a command file run, with the line and a reason. In the README
    and docs only commands and imports in code blocks count: a file tree runs nothing."""
    docs = _is_doc(file)
    docker = _is_dockerfile(file.name.lower())
    what = "a code example" if docs else f"a command in {file.name}"
    fenced = False
    for number, line in enumerate(file.lines, start=1):
        found: set[str] = set()
        if docs:
            if _FENCE.match(line):
                fenced = not fenced
                continue
            if not fenced and not line.startswith(("    ", "\t", "$ ", ">>> ")):
                continue
            for match in _SCRIPT_IMPORT.finditer(line):
                found |= graph.script(file.path, match.group(1))
            if not (found or _RUNNER.search(line) or _PY_IMPORT.match(line)):
                continue
        elif docker and _DOCKER_COPY.match(line):
            continue
        for match in _COMMAND_MODULE.finditer(line):
            found |= graph.modules(match.group(1))
        for match in _PY_FROM.finditer(line):
            for name in match.group(2).replace(",", " ").split():
                found |= graph.by_name.get(f"{match.group(1)}.{name}", set())
        for match in _COMMAND_TARGET.finditer(line):
            found |= graph.modules(match.group(1))
        for match in _DOTTED.finditer(line):
            parts = match.group(0).split(".")
            for k in range(len(parts), 1, -1):
                if ".".join(parts[:k]) in graph.by_name:
                    found |= graph.modules(".".join(parts[:k]))
                    break
        for match in _COMMAND_PATH.finditer(line):
            found |= graph.files_like(match.group(1), file.directory)
        if found:
            yield found, number, what


# --------------------------------------------------------------------------- findings


def _groups(unreached: list[str], graph: _Graph) -> list[tuple[str, list[str]]]:
    """Unreached files grouped by the highest capability-named directory that holds only
    unreached code; other files stand alone."""
    unreached_set = set(unreached)
    dead: dict[str, bool] = {}
    groups: dict[str, list[str]] = {}
    for path in unreached:
        key = path
        parts = path.split("/")
        for depth in range(1, len(parts)):
            if not is_capability_named(parts[depth - 1]):
                continue
            directory = "/".join(parts[:depth]) + "/"
            if directory not in dead:
                inside = graph.under.get(directory, [])
                dead[directory] = all(p in unreached_set for p in inside)
            if dead[directory]:
                key = directory
                break
        groups.setdefault(key, []).append(path)
    # A package marker alone says nothing; it is reported with its package or not at all.
    return sorted(
        (key, members)
        for key, members in groups.items()
        if key.endswith("/") or not key.endswith(("__init__.py", "/index.ts", "/index.js"))
    )


def _needles(key: str, members: list[str]) -> set[str]:
    """Names of two or more parts by which a group may be named: module paths without the
    extension, their trailing parts, and dotted Python module names."""
    names: set[str] = set()
    sources = [_strip_ext(p).split("/") for p in members]
    if key.endswith("/"):
        sources.append(key.rstrip("/").split("/"))
    for parts in sources:
        names.update("/".join(parts[i:]) for i in range(len(parts) - 1))
    for path in members:
        if path.endswith(".py"):
            names.update(name for name in module_names(path) if "." in name)
    return {n for n in names if n.count("/") + n.count(".") < _MENTION_PARTS}


def _mentions(
    tree: RepoTree, graph: _Graph, reached: set[str], needles: set[str]
) -> dict[str, set[str]]:
    """For each needle, the files that name it where it may be loaded by name: configuration
    and commands, or a string in code that runs. Imports (which the graph follows), tests,
    docs and code no entry point reaches do not count."""
    found: dict[str, set[str]] = {}
    if not needles:
        return found
    for file in tree.readable():
        code = file.path in graph.paths
        if is_test_path(file.path) or _is_doc(file) or file.name.lower().endswith(_DOC_SUFFIXES):
            continue
        if code and file.path not in reached:
            continue
        # Decoded here, not through file.text, so the text of every file is not kept.
        for line in (file.data or b"").decode("utf-8", errors="replace").split("\n"):
            if len(line) > _MENTION_LINE_MAX or ("." not in line and "/" not in line):
                continue
            if code and _IMPORT_LINE.search(line):
                continue
            texts = [g for m in _QUOTED.finditer(line) for g in m.groups() if g] if code else [line]
            for text in texts:
                for token in _NAME_TOKEN.findall(text):
                    for name in _name_spans(token):
                        if name in needles:
                            found.setdefault(name, set()).add(file.path)
    return found


def _name_spans(token: str) -> Iterator[str]:
    """Names of two or more parts inside a token: runs of a path (the last part without its
    extension) or of a dotted name."""
    if "/" in token:
        parts = [p for p in token.split("/") if p not in ("", ".", "..")]
        if parts:
            parts[-1] = _strip_ext(parts[-1])
        separator = "/"
    else:
        parts = [p for p in token.split(".") if p]
        separator = "."
    for i in range(len(parts) - 1):
        for j in range(i + 2, min(len(parts), i + _MENTION_PARTS) + 1):
            yield separator.join(parts[i:j])


def _defining_files(snap: Snapshot, graph: _Graph, members: list[str]) -> list[RepoFile]:
    """The non-empty member files, those that define something first; none when no file
    defines anything (only code that defines something can be dead)."""
    files = [f for path in members if (f := snap.tree.get(path)) is not None and f.text.strip()]
    files.sort(key=lambda f: _first_definition(graph.index, f.path) is None)
    if not files or _first_definition(graph.index, files[0].path) is None:
        return []
    return files


def _dead(
    snap: Snapshot,
    graph: _Graph,
    *,
    key: str,
    members: list[str],
    shown: list[RepoFile],
    entries: list[Entry],
    discovery: tuple[str, int] | None,
    computed: bool,
    distribution: bool,
    trace: dict[str, JsonValue],
) -> Finding:
    package = key.endswith("/")
    display = truncate(key, 80)
    what = f"Package {display}" if package else f"Module {display}"
    member_set = set(members)
    importers = graph.importers(member_set)
    tests = sorted(p for p in importers if is_test_path(p))
    others = sorted(p for p in importers if not is_test_path(p))
    if others:
        note = (
            "It is imported only by modules that no entry point reaches either: "
            f"{', '.join(others[:3])}{_more(len(others), 3)}."
        )
    elif tests:
        note = f"Only tests import it: {', '.join(tests[:3])}{_more(len(tests), 3)}."
    else:
        note = "No other file imports it."
    described = list(dict.fromkeys(e.describe() for e in entries))
    started_by = "; ".join(described[:3]) + _more(len(described), 3)
    size = f" ({len(members)} {'file' if len(members) == 1 else 'files'})" if package else ""
    explanation = (
        f"{what}{size} is not imported by any entry point, directly or through other "
        f"modules, as of {snap.as_of}. Entry points found: {started_by}. {note}"
    )
    if discovery is not None:
        explanation += (
            f" Code that entry points reach discovers modules at run time "
            f"({discovery[0]}:{discovery[1]}) and may load it."
        )
    if computed:
        explanation += (
            " Code that entry points reach imports modules by names computed at run time."
        )
    if distribution:
        explanation += (
            " The project is an installable Python package, so its users may import this code "
            "directly."
        )
    explanation += (
        " Imports were resolved statically, so a module loaded by a name built at run time "
        "would be missed. Flag for human review."
    )
    evidence: list[EvidenceAnchor] = []
    for file in shown[:2]:
        line = _first_definition(graph.index, file.path) or 1
        evidence.append(snap.anchor(file, line, line))
    declared = next((e for e in entries if e.source != e.path), entries[0])
    source = snap.tree.get(declared.source)
    if source is not None:
        evidence.append(snap.anchor(source, declared.line, declared.line))
    unsure = computed or distribution or discovery is not None
    return make_finding(
        engine=EngineId.REPO,
        detector="repo.reach.dead_module",
        title=f"{what} is not reached from any entry point",
        claim_text=f"{display} is part of the code the project runs",
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.PROBABILISTIC,
        confidence=0.55 if unsure else 0.75,
        explanation=explanation,
        evidence=evidence,
        tags=(FindingTag.DEAD_MODULE,),
        trace={**trace, "members": [*members[:20]], "importers": [*sorted(importers)[:10]]},
        key=key,
    )


def _first_definition(index: CodeIndex, path: str) -> int | None:
    facts = index.files.get(path)
    if facts is None:
        return None
    lines = [c.line_start for c in facts.classes] + [f.line_start for f in facts.functions]
    return min(lines) if lines else None


def _more(total: int, shown: int) -> str:
    return f" and {total - shown} more" if total > shown else ""
