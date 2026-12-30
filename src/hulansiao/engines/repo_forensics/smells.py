"""Code-level evidence: stubs, hard-coded data, simulated work, UI handlers that do nothing
and tests that only exercise mocks or constants.

Every finding is about one function or one JSX attribute and anchors its exact lines. The
verdict is UNVERIFIED_BOAST at supporting weight: unfinished code is not a claim by itself.
Whether a headline README claim rests on such code is decided by the claim grounding stage.

Common intentional no-ops are exempt: abstract and protocol members, hooks that subclasses
override, methods satisfying a base class from outside the repository, null objects, dunder
methods, CLI group callbacks, single-dispatch bases, fallbacks defined in an except branch
such as after a failed import (whatever their body: the try branch holds the real definition),
default `onEvent` callbacks of a JavaScript options object, lifecycle methods, tests, examples,
fixtures and generated code.
Test files are read only by the test-suite checks, which report a mocked function, method
or module only when the repository itself defines it.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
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
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.repo_forensics.codeindex import CodeIndex, FileFacts
from hulansiao.engines.repo_forensics.layout import is_auxiliary, is_test_path, language_of
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.syntax import (
    STUB_KINDS,
    BodyKind,
    FunctionInfo,
    HandlerInfo,
    HandlerKind,
    Literal,
)
from hulansiao.engines.repo_forensics.testsuite import (
    LOCAL_SPECIFIERS,
    OwnerKind,
    SuiteProblem,
    SuiteProblemKind,
    module_name,
)

#: Findings per detector; the rest is summarised in a notice.
CAP_PER_DETECTOR: Final = 25
STUB_CONFIDENCE: Final = 0.95
DETERMINISTIC_CONFIDENCE: Final = 0.9
HEURISTIC_CONFIDENCE: Final = 0.7

_STUB_PHRASES: Final = {
    BodyKind.EMPTY: "has an empty body",
    BodyKind.PASS: "only contains pass",
    BodyKind.ELLIPSIS: "only contains an ellipsis",
    BodyKind.DOCSTRING_ONLY: "has a docstring but no code",
    BodyKind.RETURN_ONLY: "returns without doing anything",
    BodyKind.NOT_IMPLEMENTED: "raises a not-implemented error",
    BodyKind.TODO_ONLY: "is a TODO placeholder",
}
#: Bodies that are also written on purpose (no-op overrides, hooks); NOT_IMPLEMENTED and
#: TODO_ONLY say outright that the work is missing.
_TRIVIAL: Final = frozenset(
    {
        BodyKind.EMPTY,
        BodyKind.PASS,
        BodyKind.ELLIPSIS,
        BodyKind.DOCSTRING_ONLY,
        BodyKind.RETURN_ONLY,
    }
)
#: Declarations whose body is not the implementation: abstract members, overloads, CLI groups,
#: plugin hook specifications and the base of a single-dispatch generic function (it only
#: handles the types nobody registered an implementation for).
_EXEMPT_DECORATOR = re.compile(
    r"(?:^|\.)(?:abstractmethod|abstractproperty|abstractclassmethod|abstractstaticmethod|"
    r"overload|group|callback|hookspec|singledispatch|singledispatchmethod)$"
)
_NULL_OBJECT = re.compile(
    r"^(?:Null|Noop|NoOp|Dummy|Fake|Mock|Stub|Silent|Nil|Inert)(?:[A-Z_]|$)|"
    r"(?:Null|Noop|NoOp|Dummy|Fake|Mock|Stub)$"
)
_BASE_LIKE = re.compile(r"^(?:Base|Abstract)(?:[A-Z_]|$)|(?:Base|Mixin|Interface|Plugin|ABC)$")
_NOOP_NAME = re.compile(
    r"^_*(?:noop|no_op|nop|do_?nothing|identity|ignore|ignored|dummy|null|stub|pass)_*$",
    re.IGNORECASE,
)
_PYTHON_HOOK = re.compile(r"^on_[a-z0-9_]+$")
#: Event callbacks by JavaScript convention: an empty one in an options object is a default
#: that callers replace, as an empty `on_*` hook of a Python class is.
_SCRIPT_HOOK = re.compile(r"^on[A-Z]\w*$")
_SCRIPT_LIFECYCLE: Final = frozenset(
    {
        "constructor",
        "render",
        "componentDidMount",
        "componentDidUpdate",
        "componentWillUnmount",
        "componentDidCatch",
        "shouldComponentUpdate",
        "getSnapshotBeforeUpdate",
        "ngOnInit",
        "ngOnDestroy",
        "ngOnChanges",
        "ngAfterViewInit",
        "ngAfterContentInit",
        "ngDoCheck",
        "connectedCallback",
        "disconnectedCallback",
        "attributeChangedCallback",
        "adoptedCallback",
        "beforeCreate",
        "created",
        "beforeMount",
        "mounted",
        "beforeUpdate",
        "updated",
        "beforeUnmount",
        "unmounted",
        "beforeDestroy",
        "destroyed",
    }
)
#: Handlers whose only job is an action: an empty one means the control does nothing.
_ACTION_ATTRIBUTE = re.compile(
    r"^on(?:Click|DoubleClick|DblClick|Submit|Press|LongPress|Tap|Activate|Action|Confirm|"
    r"Save|Send|Run|Start|Deploy|Upload|Download|Export|Import|Apply|Generate|Execute)$"
)
#: Name words that promise work on data.
_WORK_WORDS: Final = frozenset(
    {
        "fetch", "query", "search", "scan", "analyze", "analyse", "analysis", "predict",
        "prediction", "predictions", "forecast", "infer", "inference", "classify", "detect",
        "recommend", "recommendations", "rank", "ranking", "score", "scores", "scoring",
        "evaluate", "evaluation", "compute", "calculate", "estimate", "measure", "benchmark",
        "train", "training", "crawl", "scrape", "lookup", "sync", "process", "execute",
        "generate", "optimize", "optimise", "summarize", "summarise", "translate",
        "transcribe", "extract", "retrieve", "discover", "monitor", "assess", "audit",
        "research", "plan", "orchestrate", "dispatch", "run",
    }
)  # fmt: skip
#: Name and path words that say a literal is meant to be a literal.
_HONEST_WORDS: Final = frozenset(
    {
        "sample", "samples", "example", "examples", "mock", "mocks", "mocked", "fake",
        "fakes", "dummy", "demo", "stub", "stubs", "fixture", "fixtures", "placeholder",
        "default", "defaults", "template", "templates", "schema", "schemas", "config",
        "configuration", "settings", "options", "metadata", "manifest", "version", "headers",
        "seed", "seeds", "static", "constant", "constants", "preset", "presets", "initial",
        "empty", "test", "tests", "simulate", "simulated", "simulation", "simulator",
        "hardcoded", "canned", "offline", "fallback", "health", "healthcheck", "ping",
        "describe", "help", "usage", "story", "stories",
    }
)  # fmt: skip
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")
_TAUTOLOGY: Final = SuiteProblemKind.TAUTOLOGY
_SCRIPT_SUFFIXES: Final = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")


@dataclass
class CodeFindings:
    findings: list[Finding] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    #: Function key -> the stub, hard-coded data or simulated-work finding about it, also for
    #: functions beyond the reporting cap; claim grounding reads it.
    hollow: dict[str, Finding] = field(default_factory=dict)


def code_findings(snap: Snapshot, index: CodeIndex) -> CodeFindings:
    out = CodeFindings()
    handlers = [h for h in index.handlers() if _audited(index.files[h.path])]
    handler_targets = {h.target.key for h in index.handlers() if h.target is not None}
    functions = [
        fn
        for fn in index.functions()
        if _audited(index.files[fn.path]) and fn.key not in handler_targets
    ]
    suite = [
        problem
        for facts in index.files.values()
        if not (facts.generated or is_auxiliary(facts.path))
        for problem in facts.suite
    ]
    stubs: list[Finding] = []
    fakes: list[Finding] = []
    simulated: list[Finding] = []
    for fn in functions:
        for found_in, finding in (
            (stubs, _stub(snap, index, fn)),
            (fakes, _fake_data(snap, fn)),
            (simulated, _simulated(snap, fn)),
        ):
            if finding is not None:
                found_in.append(finding)
                out.hollow.setdefault(fn.key, finding)
    detectors: tuple[tuple[str, Iterable[Finding | None]], ...] = (
        ("stub functions", stubs),
        ("hard-coded data returns", fakes),
        ("simulated work functions", simulated),
        ("no-op UI handlers", (_noop_handler(snap, h) for h in handlers)),
        (
            "tests that call mocks of the code they test",
            (_mocked_unit(snap, index, p) for p in suite if p.kind is not _TAUTOLOGY),
        ),
        (
            "tests whose assertions always hold",
            (_tautology(snap, p) for p in suite if p.kind is _TAUTOLOGY),
        ),
    )
    for label, produced in detectors:
        found = [f for f in produced if f is not None]
        out.findings.extend(found[:CAP_PER_DETECTOR])
        if len(found) > CAP_PER_DETECTOR:
            out.notices.append(
                f"{len(found)} {label} were found; the first {CAP_PER_DETECTOR} by path are "
                "reported."
            )
    return out


def _audited(facts: FileFacts) -> bool:
    """Product code only: tests, examples, fixtures and generated files may be fake."""
    return not (facts.generated or is_test_path(facts.path) or is_auxiliary(facts.path))


def words(name: str) -> set[str]:
    """Lower-case words of an identifier or path (snake_case, camelCase, kebab-case)."""
    return {w.lower() for w in _WORD.findall(name)}


# --------------------------------------------------------------------------- stubs


def _stub(snap: Snapshot, index: CodeIndex, fn: FunctionInfo) -> Finding | None:
    if fn.kind not in STUB_KINDS or _stub_exempt(index, fn):
        return None
    phrase = _STUB_PHRASES[fn.kind]
    where = f"{fn.path}:{fn.line_start}-{fn.line_end}"
    shown = fn.kind in (BodyKind.TODO_ONLY, BodyKind.NOT_IMPLEMENTED) and fn.marker
    marker = f" ({truncate(fn.marker, 120)})" if shown else ""
    return _finding(
        snap,
        fn.path,
        detector="repo.code.stub",
        title=f"{fn.qualname} {phrase}",
        claim=f"{fn.qualname} in {fn.path} is implemented",
        explanation=(
            f"As of {snap.as_of}, {fn.qualname} at {where} {phrase}{marker}; calling it "
            "performs no work. Flagged for human review: this may be unfinished work rather "
            "than a shipped feature."
        ),
        spans=[(fn.line_start, fn.line_end), (fn.marker_line, fn.marker_line)],
        confidence=STUB_CONFIDENCE,
        basis=Basis.DETERMINISTIC,
        tags=(FindingTag.STUB_CODE,),
        trace=_trace(fn),
        key=fn.key,
    )


def _stub_exempt(index: CodeIndex, fn: FunctionInfo) -> bool:
    name, trivial, script = fn.name, fn.kind in _TRIVIAL, fn.language != "python"
    if (name.startswith("__") and name.endswith("__")) or _NOOP_NAME.match(name):
        return True
    if any(_EXEMPT_DECORATOR.search(d) for d in fn.decorators):
        return True
    if fn.fallback:
        return True  # defined in an except branch: the try branch (an import) is the real one
    if trivial and (fn.intentional or name.startswith("_")):
        return True  # documented no-ops and private helpers
    if trivial and fn.params and all(p.lstrip("*").startswith("_") for p in fn.params):
        return True  # every parameter is marked unused on purpose
    if script and fn.kind is BodyKind.RETURN_ONLY and name[:1].isupper():
        return True  # a component that renders nothing
    cls = index.class_of(fn)
    if cls is None and fn.member and trivial and _SCRIPT_HOOK.match(name):
        return True  # a default callback in an options object: callers pass their own
    if cls is None:
        return script and fn.kind is BodyKind.EMPTY and not fn.exported
    if cls.abstract or _NULL_OBJECT.search(cls.name) or index.overridden(fn):
        return True
    if trivial and cls.name.startswith("_"):
        return True  # private helper classes (parser targets, adapters)
    if (trivial or fn.kind is BodyKind.NOT_IMPLEMENTED) and _BASE_LIKE.search(cls.name):
        return True
    if (trivial or fn.kind is BodyKind.NOT_IMPLEMENTED) and index.foreign_bases(cls):
        return True  # satisfies (or declines) an interface defined outside the repository
    if trivial and index.inherited(fn):
        return True  # deliberate no-op override of an in-repository base method
    if script:
        return name in _SCRIPT_LIFECYCLE
    return trivial and bool(_PYTHON_HOOK.match(name))


# --------------------------------------------------------------------------- hard-coded data


def _fake_data(snap: Snapshot, fn: FunctionInfo) -> Finding | None:
    literal = fn.literal
    if fn.kind is not BodyKind.LITERAL_RETURN or literal is None or not literal.record_like:
        return None
    name_words = words(fn.name)
    if name_words & _HONEST_WORDS or words(fn.path) & _HONEST_WORDS:
        return None
    if not name_words & _WORK_WORDS:
        return None
    inputs = _inputs(fn)
    what = "a hard-coded JSON document" if literal.from_json else "hard-coded records"
    if inputs:
        basis, confidence = Basis.DETERMINISTIC, DETERMINISTIC_CONFIDENCE
        why = (
            f"takes {inputs} but returns the literal written at "
            f"{_lines(literal)}{_fields(literal)} without using it, so every call yields the "
            "same data"
        )
    else:
        basis, confidence = Basis.PROBABILISTIC, HEURISTIC_CONFIDENCE
        why = (
            "has a name that promises computed or retrieved data, but it returns the literal "
            f"written at {_lines(literal)}{_fields(literal)}"
        )
    return _finding(
        snap,
        fn.path,
        detector="repo.code.fake_data",
        title=f"{fn.qualname} returns {what}",
        claim=f"{fn.qualname} returns data it computed or retrieved",
        explanation=(
            f"As of {snap.as_of}, {fn.qualname} ({fn.path}:{fn.line_start}) {why}. Flagged for "
            "human review: this may be sample data standing in for an implementation."
        ),
        spans=[(fn.line_start, fn.line_start), (literal.line_start, literal.line_end)],
        confidence=confidence,
        basis=basis,
        tags=(FindingTag.FAKE_DATA,),
        trace=_trace(fn),
        key=fn.key,
    )


def _inputs(fn: FunctionInfo) -> str:
    names = [p for p in fn.params if not p.startswith(("*", "_")) and p not in ("self", "cls")]
    return ", ".join(names[:4])


def _lines(literal: Literal) -> str:
    if literal.line_start == literal.line_end:
        return f"line {literal.line_start}"
    return f"lines {literal.line_start}-{literal.line_end}"


def _fields(literal: Literal) -> str:
    return f" (fields {', '.join(literal.keys[:6])})" if literal.keys else ""


# --------------------------------------------------------------------------- simulated work


def _simulated(snap: Snapshot, fn: FunctionInfo) -> Finding | None:
    if fn.kind is not BodyKind.SIMULATED:
        return None
    name_words = words(fn.name)
    if name_words & _HONEST_WORDS or words(fn.path) & _HONEST_WORDS:
        return None
    literal = fn.literal
    if literal is not None and literal.container:
        basis, confidence = Basis.DETERMINISTIC, DETERMINISTIC_CONFIDENCE
    elif name_words & _WORK_WORDS:
        basis, confidence = Basis.PROBABILISTIC, HEURISTIC_CONFIDENCE
    else:
        return None
    if literal is not None:
        title = f"{fn.qualname} waits, then returns a hard-coded result"
        tail = f", then returns the literal written at {_lines(literal)}{_fields(literal)}"
    else:
        title = f"{fn.qualname} only waits and prints progress"
        tail = " and otherwise only prints or updates progress"
    tags = [FindingTag.SIMULATED_WORK]
    if literal is not None and literal.record_like:
        tags.append(FindingTag.FAKE_DATA)
    spans = [(fn.line_start, fn.line_end), (fn.marker_line, fn.marker_line)]
    if literal is not None:
        spans.append((literal.line_start, literal.line_end))
    return _finding(
        snap,
        fn.path,
        detector="repo.code.simulated_work",
        title=title,
        claim=f"{fn.qualname} performs the work its name describes",
        explanation=(
            f"As of {snap.as_of}, {fn.qualname} ({fn.path}:{fn.line_start}-{fn.line_end}) "
            f"waits with `{truncate(fn.marker, 120)}` (line {fn.marker_line}){tail}; no other "
            "work runs. "
            "Flagged for human review: the delay may stand in for processing that does not "
            "exist yet."
        ),
        spans=spans,
        confidence=confidence,
        basis=basis,
        tags=tags,
        trace=_trace(fn),
        key=fn.key,
    )


# --------------------------------------------------------------------------- UI handlers


def _noop_handler(snap: Snapshot, handler: HandlerInfo) -> Finding | None:
    if handler.kind is HandlerKind.EMPTY and not _ACTION_ATTRIBUTE.match(handler.attribute):
        return None
    label = f' ("{handler.label}")' if handler.label else ""
    control = f'"{handler.label}" <{handler.element}>' if handler.label else f"<{handler.element}>"
    spans = [(handler.line_start, handler.line_end)]
    target = handler.target
    if target is not None:
        spans.append((target.line_start, target.line_end))
    return _finding(
        snap,
        handler.path,
        detector="repo.ui.noop_handler",
        title=f"{handler.attribute} handler of <{handler.element}> {handler.kind}{label}",
        claim=f"The {control} control does something when used",
        explanation=(
            f"As of {snap.as_of}, the {handler.attribute} attribute at {handler.path}:"
            f"{handler.line_start} is bound to {handler.detail}, which {handler.kind}. Flagged "
            "for human review: the control may be a placeholder for a feature that is not "
            "built yet."
        ),
        spans=spans,
        confidence=DETERMINISTIC_CONFIDENCE,
        basis=Basis.DETERMINISTIC,
        tags=(FindingTag.NOOP_HANDLER,),
        trace={
            "attribute": handler.attribute,
            "element": handler.element,
            "label": handler.label,
            "handler": handler.kind.name.lower(),
            "target": target.qualname if target is not None else None,
        },
        key=f"{handler.path}:{handler.line_start}:{handler.attribute}",
        quote=handler.quote,
    )


# --------------------------------------------------------------------------- test suites


def _mocked_unit(snap: Snapshot, index: CodeIndex, problem: SuiteProblem) -> Finding | None:
    mock, use = problem.mock, problem.use
    if mock is None:
        return None
    if problem.kind is SuiteProblemKind.MOCKED_MODULE:
        if not _module_in_repo(snap, problem.path, problem.module):
            return None
        mocked = problem.module
        title = f"{PurePosixPath(problem.path).name} mocks the module it tests ({mocked})"
        claim = f"The tests in {problem.path} exercise the real {mocked} module"
        what = (
            f"{problem.path} replaces {mocked}, the module its file name says it tests, with a "
            f"mock (line {mock.line_start}) and imports it at line {use.line_start}, so its "
            "tests run against the mock"
        )
    else:
        target = problem.target
        if target is None or not _defined(snap, index, problem):
            return None
        mocked = target.label
        title = f"{problem.test} calls a mock of {mocked}"
        claim = f"{problem.test} tests the real {mocked}"
        only = "; its assertions only check how the mock was called"
        what = (
            f"{problem.test} ({problem.path}:{problem.test_line}) replaces {mocked} with a "
            f"mock (line {mock.line_start}) and then calls it at line {use.line_start}, so it "
            "checks the mock's canned behaviour rather than the code"
            f"{only if problem.mock_checks_only else ''}"
        )
    return _finding(
        snap,
        problem.path,
        detector=f"repo.tests.{problem.kind.value.replace('-', '_')}",
        title=title,
        claim=claim,
        explanation=(
            f"As of {snap.as_of}, {what}. Flagged for human review: this call returns the "
            "mock's result whether or not the real code works."
        ),
        spans=[(mock.line_start, mock.line_end), (use.line_start, use.line_end)],
        confidence=DETERMINISTIC_CONFIDENCE,
        basis=Basis.DETERMINISTIC,
        tags=(FindingTag.MOCKED_UNIT_UNDER_TEST,),
        trace={"test": problem.test, "mocked": mocked, "mock": mock.quote, "use": use.quote},
        key=f"{problem.path}:{problem.test_line}:{problem.kind.value}",
    )


def _tautology(snap: Snapshot, problem: SuiteProblem) -> Finding | None:
    use = problem.use
    if problem.smoke:
        impact = ImpactTier.BACKGROUND_TRIVIA
        tail = "so the test fails only if the code it calls raises an error"
    else:
        impact = ImpactTier.SUPPORTING_DETAIL
        tail = "and the test calls no code, so it passes whatever the project does"
    return _finding(
        snap,
        problem.path,
        detector="repo.tests.constant_assertion",
        title=f"{problem.test} asserts only conditions that always hold",
        claim=f"{problem.test} checks what the code does",
        explanation=(
            f"As of {snap.as_of}, every assertion in {problem.test} ({problem.path}:"
            f"{problem.test_line}) holds whatever the code does, for example "
            f"`{truncate(use.quote, 120)}` at line {use.line_start}, {tail}. Flagged for human "
            "review: the test may be a placeholder."
        ),
        spans=[(problem.test_line, problem.test_line), (use.line_start, use.line_end)],
        confidence=DETERMINISTIC_CONFIDENCE,
        basis=Basis.DETERMINISTIC,
        tags=(FindingTag.MOCKED_UNIT_UNDER_TEST,),
        trace={"test": problem.test, "assertion": use.quote, "calls_code": problem.smoke},
        key=f"{problem.path}:{problem.test_line}:{problem.kind.value}",
        impact=impact,
    )


def _defined(snap: Snapshot, index: CodeIndex, problem: SuiteProblem) -> bool:
    """The replaced function, method or class is the repository's own code: its owner comes
    from the repository (an object must be imported from it) and the repository defines it."""
    target = problem.target
    if target is None:
        return False
    local = _local_origin(snap, index, problem.path, target.origin)
    if not local and (target.origin or target.kind is OwnerKind.OBJECT):
        return False  # a library, the standard library or an object of unknown origin
    module = target.kind is OwnerKind.MODULE
    for facts in index.files.values():
        if not _audited(facts) or (module and not _module_file(facts.path, target.owner)):
            continue
        for fn in facts.functions:
            if module:
                if fn.qualname == target.name:
                    return True
            elif fn.name == target.name and (
                target.kind is OwnerKind.OBJECT or fn.class_name == target.owner
            ):
                return True
        if module and any(cls.name == target.name for cls in facts.classes):
            return True
    return False


def _local_origin(snap: Snapshot, index: CodeIndex, test_path: str, origin: str) -> bool:
    """origin (a dotted path or a module specifier) points into the repository."""
    if not origin:
        return False
    if language_of(test_path) != "python":
        return origin.startswith(LOCAL_SPECIFIERS) and _module_in_repo(snap, test_path, origin)
    if origin.startswith("."):
        return True
    top = origin.split(".", 1)[0]
    return any(
        top in PurePosixPath(path).parts[:-1] or PurePosixPath(path).stem == top
        for path, facts in index.files.items()
        if _audited(facts)
    )


def _module_file(path: str, module: str) -> bool:
    """path can hold the module: pkg/engine.py or pkg/engine/__init__.py for pkg.engine."""
    last = module.rsplit(".", 1)[-1]
    file = PurePosixPath(path)
    return file.stem == last or (file.stem in ("__init__", "index") and file.parent.name == last)


def _module_in_repo(snap: Snapshot, test_path: str, spec: str) -> bool:
    """A module specifier used by a test resolves to a source file of the repository."""
    if spec.startswith("."):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(test_path), spec))
        stem = base.rsplit(".", 1)[0] if base.endswith(_SCRIPT_SUFFIXES) else base
        candidates = [
            base,
            *(stem + suffix for suffix in _SCRIPT_SUFFIXES),
            *(f"{base}/index{suffix}" for suffix in _SCRIPT_SUFFIXES),
        ]
        return any(snap.tree.get(path) is not None for path in candidates)
    name = module_name(spec)
    return any(
        language_of(f.path) is not None and not is_test_path(f.path) and _module_file(f.path, name)
        for f in snap.tree.files
    )


# --------------------------------------------------------------------------- shared


def _trace(fn: FunctionInfo) -> dict[str, JsonValue]:
    return {
        "symbol": fn.qualname,
        "kind": fn.kind.value,
        "language": fn.language,
        "lines": f"{fn.line_start}-{fn.line_end}",
    }


def _finding(
    snap: Snapshot,
    path: str,
    *,
    detector: str,
    title: str,
    claim: str,
    explanation: str,
    spans: Sequence[tuple[int, int]],
    confidence: float,
    basis: Basis,
    tags: Sequence[FindingTag],
    trace: dict[str, JsonValue],
    key: str,
    quote: str | None = None,
    impact: ImpactTier = ImpactTier.SUPPORTING_DETAIL,
) -> Finding | None:
    file = snap.tree.get(path)
    if file is None:
        return None
    anchors: list[FileLinesAnchor] = []
    for start, end in spans:
        if start < 1:
            continue
        anchor = snap.anchor(file, start, end, quote=quote if not anchors else None)
        if not any(_shows(outer, anchor) for outer in anchors):
            anchors.append(anchor)
    if not anchors:
        return None
    evidence: list[EvidenceAnchor] = list(anchors)
    return make_finding(
        engine=EngineId.REPO,
        detector=detector,
        title=title,
        claim_text=claim,
        impact=impact,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=basis,
        confidence=confidence,
        explanation=explanation,
        evidence=evidence,
        tags=tags,
        trace=trace,
        key=key,
    )


def _shows(outer: FileLinesAnchor, inner: FileLinesAnchor) -> bool:
    """outer already covers inner's lines and its (possibly shortened) quote shows them."""
    if not (outer.line_start <= inner.line_start and inner.line_end <= outer.line_end):
        return False
    return (inner.quote or "").strip() in (outer.quote or "")
