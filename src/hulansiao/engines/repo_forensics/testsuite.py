"""Test-suite facts: tests that call a mock of the code they test, and constant assertions.

A test that patches `Engine.run_task` and then calls `Engine().run_task()` checks the mock's
canned answer, not the code; a suite of such tests, or of `assert True`, makes "tested" a claim
without evidence. Only replacements count: spies that keep the real behaviour (`wraps=`, a bare
`jest.spyOn`, a factory built on `jest.requireActual`) are left alone. A patch is matched to a
call through its owner: the class (any instance built in the test), the module (by name or
import alias) or the very object expression. Only each test's own body is read; fixtures,
setUp methods and helpers are not followed, and skipped tests are ignored.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Final

from tree_sitter import Node

from hulansiao.core.text import truncate
from hulansiao.engines.repo_forensics.syntax import Source, descendants, unwrap

_QUOTE_LIMIT: Final = 200
#: Matchers that only check how a mock was called.
_MOCK_CHECK = re.compile(
    r"\.(?:assert_(?:called|awaited|has_calls|any_call|not_called|has_awaits|any_await|"
    r"not_awaited)\w*|called|call_count|call_args(?:_list)?|await_count|awaited|mock_calls)\b|"
    r"\.(?:toHaveBeenCalled\w*|toBeCalled\w*|toHaveBeenLastCalledWith|toHaveBeenNthCalledWith|"
    r"lastCalledWith|nthCalledWith|toHaveReturned\w*)\b"
)

_PY_PATCH = re.compile(r"(?:^|\.)patch(?:\.object)?$")
_PY_MONKEYPATCH = re.compile(r"(?:^|\.)monkeypatch\.setattr$")
_PY_MOCK_FACTORY = re.compile(
    r"(?:^|\.)(?:Mock|MagicMock|AsyncMock|NonCallableMock|NonCallableMagicMock|"
    r"create_autospec)$"
)
_PY_SETUP = re.compile(r"^(?:mocker|monkeypatch)\.")
_PY_RAISES = re.compile(r"(?:^|\.)(?:raises|warns|deprecated_call|assertRaises\w*|assertWarns\w*)$")
_PY_ASSERT_CALL = re.compile(r"(?:^|\.)(?:assert[A-Z_]\w*|fail(?:If|Unless)\w*)$")
_PY_SKIP = re.compile(r"(?:^@|\.)(?:skip|skipIf|skipUnless|xfail|expectedFailure)\b")
_PY_EQUALITY_ASSERTS: Final = frozenset(
    {
        "assertEqual", "assertEquals", "assertIs", "assertAlmostEqual", "assertCountEqual",
        "assertListEqual", "assertDictEqual", "assertTupleEqual", "assertSetEqual",
        "assertSequenceEqual", "assertMultiLineEqual",
    }
)  # fmt: skip
_PY_TRUTH_ASSERTS: Final = frozenset({"assertTrue", "assert_", "failUnless"})
_PY_NESTED: Final = frozenset({"function_definition", "class_definition"})
_PY_SELF: Final = frozenset({"self", "cls"})

_JS_TEST = re.compile(r"^(?:it|test|specify)(?:\.(?:only|concurrent))?$")
_JS_SUITE = re.compile(r"^(?:describe|context|suite)(?:\.(?:only|concurrent|sequential))?$")
_JS_MODULE_MOCK = re.compile(r"^(?:jest|vi)\.(?:mock|doMock)$")
_JS_UNMOCK = re.compile(r"^(?:jest|vi)\.(?:unmock|doUnmock|dontMock)$")
_JS_ACTUAL = re.compile(r"\b(?:requireActual|importActual)\b")
_JS_SPY = re.compile(r"^(?:jest|vi)\.spyOn$")
_JS_MOCK_FN = re.compile(r"^(?:jest|vi)\.fn\b")
_JS_BEHAVIOUR = re.compile(
    r"^mock(?:ReturnValue|ResolvedValue|RejectedValue|Implementation)(?:Once)?$"
)
_JS_HELPER = re.compile(r"^(?:jest|vi)\.|\.mock[A-Z]\w*$")
_JS_ASSERT = re.compile(r"^assert(?:\.\w+)?$")
_JS_ASSERT_TRUE: Final = frozenset({"assert", "assert.ok", "assert.isOk", "assert.isTrue"})
_JS_ASSERT_EQUAL = re.compile(r"^assert\.(?:equal|strictEqual|deepEqual|deepStrictEqual)$")
_JS_EQUALITY: Final = frozenset({"toBe", "toEqual", "toStrictEqual", "equal", "equals", "eql"})
_JS_TRUTHY: Final = frozenset({"toBeTruthy", "toBeDefined", "ok", "true"})
_JS_LITERALS: Final = frozenset({"true", "false", "null", "undefined", "number", "string"})
_JS_FUNCTIONS: Final = frozenset(
    {"arrow_function", "function_expression", "function", "generator_function"}
)
#: Module specifiers that point into the repository (relative or path aliases).
LOCAL_SPECIFIERS: Final = (".", "@/", "~/", "#/")
_NAME = re.compile(r"[A-Za-z_$][\w$]*")


class OwnerKind(StrEnum):
    CLASS = "class"  # the class and every instance share the patched attribute
    MODULE = "module"  # a module attribute, reached as module.name
    OBJECT = "object"  # one object, reached through the same expression


@dataclass(frozen=True)
class MockTarget:
    """What a patch replaces: the attribute `name` of `owner`."""

    kind: OwnerKind
    owner: str  # class name, dotted module path, or the object's source text
    name: str
    #: Where the owner comes from: the dotted path (Python) or module specifier
    #: (JavaScript) its name was imported from; "" when the test does not import it.
    origin: str = ""

    @property
    def label(self) -> str:
        return f"{self.owner}.{self.name}"


class SuiteProblemKind(StrEnum):
    MOCKED_UNIT = "mocked-unit"  # a test calls a function it replaced with a mock
    MOCKED_MODULE = "mocked-module"  # a test file mocks the module its name says it tests
    TAUTOLOGY = "tautology"  # every assertion of a test holds whatever the code does


@dataclass(frozen=True)
class Span:
    line_start: int
    line_end: int
    quote: str


@dataclass(frozen=True)
class SuiteProblem:
    path: str
    kind: SuiteProblemKind
    test: str  # the test's name; "" for a file-level problem
    test_line: int  # where the test (or, file-level, the mock) starts
    use: Span  # the call of the mock, the import of the mocked module, or the assertion
    mock: Span | None = None  # where the mock is installed
    target: MockTarget | None = None  # MOCKED_UNIT
    module: str = ""  # MOCKED_MODULE: the module specifier
    mock_checks_only: bool = False  # every assertion only checks how the mock was called
    smoke: bool = False  # TAUTOLOGY: the test calls code, so it still fails if that raises


@dataclass(frozen=True)
class _Mock:
    target: MockTarget
    node: Node  # where it is installed
    start: int  # byte range in which the replacement is active
    end: int

    def active_at(self, node: Node) -> bool:
        inside = self.node.start_byte <= node.start_byte < self.node.end_byte
        return self.start <= node.start_byte < self.end and not inside


@dataclass
class _Test:
    """What one test body does."""

    name: str
    node: Node
    mocks: list[_Mock] = field(default_factory=list)
    aliases: dict[str, _Mock] = field(default_factory=dict)  # names bound to a mock
    instances: dict[str, str] = field(default_factory=dict)  # variable -> class constructed
    fakes: set[str] = field(default_factory=set)  # functions defined in the test body
    calls: list[Node] = field(default_factory=list)
    checks: list[tuple[Node, bool, bool]] = field(default_factory=list)  # constant, mock-only
    raises: bool = False
    runs_code: bool = False


def _span(src: Source, node: Node) -> Span:
    quote = truncate(src.text(node), _QUOTE_LIMIT)
    return Span(src.first_line(node), src.last_line(node), quote)


def _string(src: Source, node: Node | None) -> str | None:
    """The value of a plain string literal (no interpolation), else None."""
    if node is None or node.type != "string":
        return None
    parts = [c for c in node.named_children if c.type not in ("string_start", "string_end")]
    if any(c.type not in ("string_content", "string_fragment") for c in parts):
        return None
    return "".join(src.text(c) for c in parts)


def _args(call: Node) -> list[Node]:
    args = call.child_by_field_name("arguments")
    if args is None:
        return []
    return [a for a in args.named_children if a.type != "comment"]


def _simple(text: str) -> str:
    return text.rsplit(".", 1)[-1]


def _root_name(src: Source, node: Node) -> str:
    """The leftmost name of an attribute chain: mock_run.return_value.json -> mock_run."""
    current = node
    while current.type in ("attribute", "member_expression", "call", "call_expression"):
        inner = current.child_by_field_name(
            "function" if current.type in ("call", "call_expression") else "object"
        )
        if inner is None:
            break
        current = inner
    return src.text(current)


def _judge(
    src: Source, test: _Test, imports: dict[str, str], *, python: bool
) -> list[SuiteProblem]:
    line = src.first_line(test.node)
    mock_checks_only = bool(test.checks) and all(mock for _, _, mock in test.checks)
    for call in test.calls:
        mock = _called_mock(src, test, imports, call, python=python)
        if mock is not None:
            return [
                SuiteProblem(
                    path=src.path,
                    kind=SuiteProblemKind.MOCKED_UNIT,
                    test=test.name,
                    test_line=line,
                    use=_span(src, call),
                    mock=_span(src, mock.node),
                    target=_with_origin(mock.target, imports),
                    mock_checks_only=mock_checks_only,
                )
            ]
    constant = [node for node, is_constant, _ in test.checks if is_constant]
    if constant and len(constant) == len(test.checks) and not test.raises:
        return [
            SuiteProblem(
                path=src.path,
                kind=SuiteProblemKind.TAUTOLOGY,
                test=test.name,
                test_line=line,
                use=_span(src, constant[0]),
                smoke=test.runs_code,
            )
        ]
    return []


def _with_origin(target: MockTarget, imports: dict[str, str]) -> MockTarget:
    if target.origin:
        return target
    root = _NAME.match(target.owner)
    return replace(target, origin=imports.get(root.group(0), "") if root else "")


def _called_mock(
    src: Source, test: _Test, imports: dict[str, str], call: Node, *, python: bool
) -> _Mock | None:
    """The mock this call reaches: a name bound to a mock, or a patched attribute."""
    callee = call.child_by_field_name("function")
    if callee is None:
        return None
    if callee.type == "identifier":
        mock = test.aliases.get(src.text(callee))
        return mock if mock is not None and mock.active_at(call) else None
    if callee.type != ("attribute" if python else "member_expression"):
        return None
    receiver = callee.child_by_field_name("object")
    name = src.text(callee.child_by_field_name("attribute" if python else "property"))
    if receiver is None or _root_name(src, receiver) in test.aliases:
        return None  # a method of the mock object itself (return_value, reset_mock...)
    for mock in test.mocks:
        if mock.target.name != name or not mock.active_at(call):
            continue
        if _owner_matches(src, test, imports, mock.target, receiver):
            return mock
    return None


def _owner_matches(
    src: Source, test: _Test, imports: dict[str, str], target: MockTarget, receiver: Node
) -> bool:
    text = src.text(receiver)
    if text == target.owner:
        return True
    if target.kind is OwnerKind.OBJECT:
        return False
    if target.kind is OwnerKind.MODULE:
        return text == _simple(target.owner) or imports.get(text) == target.owner
    node = unwrap(receiver)
    if node.type in ("call", "call_expression", "new_expression"):
        kind = "constructor" if node.type == "new_expression" else "function"
        ctor = node.child_by_field_name(kind)
        return ctor is not None and _simple(src.text(ctor)) == target.owner
    return _simple(text) == target.owner or test.instances.get(text) == target.owner


# --------------------------------------------------------------------------- Python


def analyze_python_tests(src: Source) -> list[SuiteProblem]:
    """Problems in the test functions of one Python test module."""
    imports = _python_imports(src)
    problems: list[SuiteProblem] = []
    for function, decorators, name in _python_tests(src):
        test = _python_test(src, function, decorators, name)
        if test is not None:
            problems.extend(_judge(src, test, imports, python=True))
    return problems


def _python_imports(src: Source) -> dict[str, str]:
    """Module-level import bindings: bound name -> dotted path."""
    bindings: dict[str, str] = {}
    for node in src.tree.root_node.named_children:
        module = ""
        if node.type == "import_from_statement":
            module = src.text(node.child_by_field_name("module_name"))
        elif node.type != "import_statement":
            continue
        for item in node.children_by_field_name("name"):
            if item.type == "aliased_import":
                name = src.text(item.child_by_field_name("name"))
                bound = src.text(item.child_by_field_name("alias"))
            else:
                name = bound = src.text(item)
            bindings[bound] = f"{module}.{name}" if module else name
    return bindings


def _python_tests(src: Source) -> Iterator[tuple[Node, list[Node], str]]:
    """test* functions at module level and in Test* or TestCase classes, minus skipped ones."""
    stack: list[tuple[Node, str]] = [(src.tree.root_node, "")]
    while stack:
        container, prefix = stack.pop()
        for child in container.named_children:
            decorators: list[Node] = []
            node: Node | None = child
            if child.type == "decorated_definition":
                decorators = [d for d in child.named_children if d.type == "decorator"]
                node = child.child_by_field_name("definition")
            if node is None or any(_PY_SKIP.search(src.text(d)) for d in decorators):
                continue
            name = src.text(node.child_by_field_name("name"))
            if node.type == "class_definition" and (
                name.startswith("Test")
                or "TestCase" in src.text(node.child_by_field_name("superclasses"))
            ):
                body = node.child_by_field_name("body")
                if body is not None:
                    stack.append((body, f"{prefix}{name}."))
            elif (
                node.type == "function_definition"
                and name.startswith("test")
                and not node.has_error
            ):
                yield node, decorators, prefix + name


def _python_test(src: Source, function: Node, decorators: list[Node], name: str) -> _Test | None:
    body = function.child_by_field_name("body")
    if body is None:
        return None
    test = _Test(name, function)
    injected: list[_Mock] = []
    for decorator in decorators:
        call = decorator.named_children[0] if decorator.named_children else None
        found = _py_patch(src, call) if call is not None and call.type == "call" else None
        if found is not None:
            mock = _Mock(found[0], decorator, function.start_byte, function.end_byte)
            test.mocks.append(mock)
            if found[1]:
                injected.append(mock)
    # Decorators apply bottom-up, so the lowest patch is the first argument after self.
    for mock, param in zip(reversed(injected), _py_params(src, function), strict=False):
        if param:
            test.aliases[param] = mock
    for node in descendants(body, prune=lambda n: n.type in _PY_NESTED):
        if node.type == "call":
            _py_call(src, test, node, body)
        elif node.type == "assignment":
            _py_assignment(src, test, node, body)
        elif node.type == "assert_statement" and node.named_children:
            condition = node.named_children[0]
            mock_check = bool(_MOCK_CHECK.search(src.text(condition)))
            test.checks.append((node, _py_constant(src, condition), mock_check))
        elif node.type in ("import_statement", "import_from_statement"):
            test.runs_code = True
        elif node.type == "function_definition":
            test.fakes.add(src.text(node.child_by_field_name("name")))
    return test


def _py_params(src: Source, function: Node) -> list[str]:
    """Positional parameter names after self/cls ("" for splats and other shapes)."""
    params = function.child_by_field_name("parameters")
    names: list[str] = []
    for param in params.named_children if params is not None else ():
        if param.type == "identifier":
            names.append(src.text(param))
        elif param.type == "typed_parameter" and param.named_children:
            names.append(src.text(param.named_children[0]))
        elif param.type in ("default_parameter", "typed_default_parameter"):
            names.append(src.text(param.child_by_field_name("name")))
        else:
            names.append("")
    return names[1:] if names and names[0] in _PY_SELF else names


def _py_patch(src: Source, call: Node) -> tuple[MockTarget, bool] | None:
    """(what a patch call replaces, whether it passes the mock as an argument), or None."""
    callee = src.text(call.child_by_field_name("function"))
    named = _args(call)
    keywords = {
        src.text(a.child_by_field_name("name")) for a in named if a.type == "keyword_argument"
    }
    values = [
        a for a in named if a.type not in ("keyword_argument", "list_splat", "dictionary_splat")
    ]
    if "wraps" in keywords:
        return None  # a spy that keeps the real behaviour
    target: MockTarget | None = None
    injects = False
    if _PY_PATCH.search(callee):
        if callee.endswith(".object"):
            target = _py_object_target(src, values)
            injects = len(values) < 3 and "new" not in keywords
        else:
            target = _py_path_target(_string(src, values[0]) if values else None)
            injects = len(values) < 2 and "new" not in keywords
    elif _PY_MONKEYPATCH.search(callee):
        if len(values) == 2:
            target = _py_path_target(_string(src, values[0]))
        else:
            target = _py_object_target(src, values)
    elif callee == "setattr" and len(values) == 3 and _py_fake(src, values[2], set()):
        target = _py_object_target(src, values)
    return (target, injects) if target is not None else None


def _py_object_target(src: Source, values: list[Node]) -> MockTarget | None:
    """patch.object(owner, "name", ...), monkeypatch.setattr(owner, "name", value)."""
    name = _string(src, values[1]) if len(values) >= 2 else None
    return _py_owner_target(src, values[0], name) if name else None


def _py_owner_target(src: Source, owner: Node | None, name: str) -> MockTarget | None:
    if owner is None or not name:
        return None
    text = src.text(owner)
    if owner.type in ("identifier", "attribute") and _simple(text)[:1].isupper():
        return MockTarget(OwnerKind.CLASS, _simple(text), name)
    return MockTarget(OwnerKind.OBJECT, text, name)


def _py_path_target(path: str | None) -> MockTarget | None:
    """patch("pkg.engine.Engine.run_task") -> class Engine; patch("pkg.engine.run") -> module."""
    parts = [p for p in (path or "").split(".") if p]
    if len(parts) < 2:
        return None
    owner = ".".join(parts[:-1])
    if parts[-2][:1].isupper():
        return MockTarget(OwnerKind.CLASS, parts[-2], parts[-1], origin=owner)
    return MockTarget(OwnerKind.MODULE, owner, parts[-1], origin=owner)


def _py_fake(src: Source, node: Node, fakes: set[str]) -> bool:
    """A replacement value: a Mock, a lambda or a function defined in the test."""
    value = unwrap(node)
    if value.type == "lambda" or (value.type == "identifier" and src.text(value) in fakes):
        return True
    if value.type != "call":
        return False
    return bool(_PY_MOCK_FACTORY.search(src.text(value.child_by_field_name("function"))))


def _py_call(src: Source, test: _Test, node: Node, body: Node) -> None:
    callee = node.child_by_field_name("function")
    text = src.text(callee)
    found = _py_patch(src, node)
    if found is not None:
        mock = _Mock(found[0], node, *_py_scope(node, body))
        test.mocks.append(mock)
        alias = _py_binding(src, node)
        if alias:
            test.aliases[alias] = mock
        return
    if _PY_RAISES.search(text):
        test.raises = True
        return
    if _PY_ASSERT_CALL.search(text):
        mock_check = bool(_MOCK_CHECK.search(src.text(node)))
        test.checks.append((node, _py_constant_call(src, text, node), mock_check))
        return
    test.calls.append(node)
    setup = _PY_SETUP.match(text) or _PY_MOCK_FACTORY.search(text)
    if not setup and (callee is None or _root_name(src, callee) not in test.aliases):
        test.runs_code = True


def _py_scope(call: Node, body: Node) -> tuple[int, int]:
    """Where a patch made inside the test is active: its with-block, else the rest."""
    node = call
    while node.parent is not None and node.parent.type in (
        "as_pattern",
        "with_item",
        "with_clause",
    ):
        node = node.parent
    owner = node.parent
    if node.type == "with_clause" and owner is not None and owner.type == "with_statement":
        block = owner.child_by_field_name("body")
        if block is not None:
            return block.start_byte, block.end_byte
    return call.end_byte, body.end_byte


def _py_binding(src: Source, call: Node) -> str:
    """The name a patch is bound to: `with patch(...) as m`, `m = mocker.patch(...)`."""
    node = call
    parent = node.parent
    if (
        parent is not None
        and parent.type == "attribute"
        and src.text(parent.child_by_field_name("attribute")) == "start"
        and parent.parent is not None
        and parent.parent.type == "call"
    ):
        node = parent.parent  # patch(...).start()
        parent = node.parent
    if parent is None:
        return ""
    if parent.type == "as_pattern":
        alias = parent.child_by_field_name("alias")
        return src.text(alias).strip() if alias is not None else ""
    if parent.type == "assignment":
        left, right = parent.child_by_field_name("left"), parent.child_by_field_name("right")
        if left is not None and left.type == "identifier" and right is not None:
            return src.text(left) if right.start_byte == node.start_byte else ""
    return ""


def _py_assignment(src: Source, test: _Test, node: Node, body: Node) -> None:
    left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
    if left is None or right is None:
        return
    value = unwrap(right)
    if left.type == "attribute" and _py_fake(src, value, test.fakes):
        name = src.text(left.child_by_field_name("attribute"))
        target = _py_owner_target(src, left.child_by_field_name("object"), name)
        if target is not None:
            test.mocks.append(_Mock(target, node, node.end_byte, body.end_byte))
    elif value.type == "call" and left.type in ("identifier", "attribute"):
        ctor = _simple(src.text(value.child_by_field_name("function")))
        if ctor[:1].isupper():
            test.instances[src.text(left)] = ctor


def _py_truthy(src: Source, node: Node) -> bool:
    """A literal that is always true: True, non-zero numbers, non-empty strings and tuples."""
    value = unwrap(node)
    if value.type == "true":
        return True
    if value.type in ("integer", "float"):
        digits = src.text(value).lower().replace("_", "")
        return any(ch in "123456789" for ch in digits.split("e", 1)[0])
    if value.type == "string":
        return bool(_string(src, value))
    if value.type == "tuple":
        return value.named_child_count > 0  # assert (cond, "message") always passes
    if value.type == "not_operator":
        argument = value.child_by_field_name("argument")
        return argument is not None and unwrap(argument).type in ("false", "none")
    return False


def _py_same(src: Source, left: Node, right: Node, op: str) -> bool:
    """Identical spelling alone does not imply stable values or reflexive equality.

    Calls, properties and subscripts may return a new value on each access. Even a single
    variable can hold NaN or implement its own comparison operators.
    """
    left, right = unwrap(left), unwrap(right)
    if left.type != right.type or src.text(left) != src.text(right):
        return False
    if op == "is":
        return left.type in ("identifier", "true", "false", "none")
    if left.type == "none":
        return op == "=="
    if left.type == "string":
        return _string(src, left) is not None
    if left.type in ("integer", "float"):
        return not src.text(left).lower().endswith("j")
    return left.type in ("true", "false")


def _py_constant(src: Source, node: Node) -> bool:
    """An assertion condition that holds whatever the code does."""
    value = unwrap(node)
    if _py_truthy(src, value):
        return True
    if value.type == "comparison_operator" and value.named_child_count == 2:
        operators = [src.text(op) for op in value.children_by_field_name("operators")]
        left, right = value.named_children
        return operators in (["=="], ["is"], [">="], ["<="]) and _py_same(
            src, left, right, operators[0]
        )
    return False


def _py_constant_call(src: Source, callee: str, call: Node) -> bool:
    method = _simple(callee)
    values = [a for a in _args(call) if a.type != "keyword_argument"]
    if method in _PY_TRUTH_ASSERTS:
        return bool(values) and _py_truthy(src, values[0])
    if method in _PY_EQUALITY_ASSERTS and len(values) >= 2:
        return _py_same(src, values[0], values[1], "is" if method == "assertIs" else "==")
    return False


# --------------------------------------------------------------------------- JavaScript


def analyze_script_tests(src: Source) -> list[SuiteProblem]:
    """Problems in one JavaScript or TypeScript test file (Jest, Vitest, Mocha shapes)."""
    imports, bindings = _script_imports(src)
    problems = _mocked_modules(src, imports)
    for name, callback in _script_tests(src):
        test = _script_test(src, name, callback)
        if test is not None:
            problems.extend(_judge(src, test, bindings, python=False))
    return problems


def unit_name(path: str) -> str:
    """The module a test file is named after: engine.test.ts or __tests__/engine.ts -> engine."""
    parts = PurePosixPath(path).name.split(".")
    if len(parts) >= 3 and parts[-2].lower() in ("test", "spec"):
        return parts[0]
    if "__tests__" in path.split("/")[:-1] and len(parts) >= 2:
        return parts[0]
    return ""


def module_name(spec: str) -> str:
    """The module a specifier names: ../src/engine.js -> engine, ./agents/index -> agents."""
    path = PurePosixPath(spec)
    name = path.name.split(".", 1)[0]
    return path.parent.name if name == "index" else name


def _script_imports(src: Source) -> tuple[dict[str, Node], dict[str, str]]:
    """Module specifiers the file imports (with the importing node), and the names it binds
    to them: `import { api } from "./api"`, `import * as api`, `const api = require(...)`."""
    found: dict[str, Node] = {}
    bindings: dict[str, str] = {}
    for node in descendants(src.tree.root_node):
        if node.type == "import_statement":
            spec = _string(src, node.child_by_field_name("source"))
            names = _imported_names(src, node)
        elif node.type == "call_expression" and src.text(node.child_by_field_name("function")) in (
            "require",
            "import",
        ):
            args = _args(node)
            spec = _string(src, args[0]) if args else None
            names = _required_names(src, node)
        else:
            continue
        if spec:
            found.setdefault(spec, node)
            bindings.update(dict.fromkeys(names, spec))
    return found, bindings


def _imported_names(src: Source, statement: Node) -> list[str]:
    clause = next((c for c in statement.named_children if c.type == "import_clause"), None)
    names: list[str] = []
    for child in clause.named_children if clause is not None else ():
        if child.type == "identifier":
            names.append(src.text(child))
        elif child.type == "namespace_import":
            names.extend(src.text(c) for c in child.named_children if c.type == "identifier")
        elif child.type == "named_imports":
            for spec in child.named_children:
                alias = spec.child_by_field_name("alias")
                bound = alias if alias is not None else spec.child_by_field_name("name")
                if spec.type == "import_specifier" and bound is not None:
                    names.append(src.text(bound))
    return names


def _required_names(src: Source, call: Node) -> list[str]:
    """const api = require("./api"), const { api } = require("./api")."""
    parent = call.parent
    while parent is not None and parent.type in ("await_expression", "parenthesized_expression"):
        parent = parent.parent
    target = parent.child_by_field_name("name") if parent is not None else None
    if parent is None or parent.type != "variable_declarator" or target is None:
        return []
    if target.type == "identifier":
        return [src.text(target)]
    names: list[str] = []
    for child in target.named_children if target.type == "object_pattern" else ():
        if child.type == "shorthand_property_identifier_pattern":
            names.append(src.text(child))
        elif child.type == "pair_pattern":
            value = child.child_by_field_name("value")
            if value is not None and value.type == "identifier":
                names.append(src.text(value))
    return names


def _mocked_modules(src: Source, imports: dict[str, Node]) -> list[SuiteProblem]:
    """jest.mock / vi.mock of the module the file is named after, which it then imports."""
    unit = unit_name(src.path).casefold()
    if not unit:
        return []
    unmocked: set[str] = set()
    mocks: list[tuple[str, Node]] = []
    for statement in src.tree.root_node.named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        call = statement.named_children[0]
        if call.type != "call_expression":
            continue
        head = src.text(call.child_by_field_name("function"))
        args = _args(call)
        spec = _string(src, args[0]) if args else None
        if not spec:
            continue
        if _JS_UNMOCK.match(head):
            unmocked.add(spec)
        elif _JS_MODULE_MOCK.match(head) and spec.startswith(LOCAL_SPECIFIERS):
            keeps_real = len(args) > 1 and _JS_ACTUAL.search(src.text(args[1]))
            if module_name(spec).casefold() == unit and not keeps_real:
                mocks.append((spec, call))
    problems: list[SuiteProblem] = []
    for spec, call in mocks:
        imported = imports.get(spec)
        if imported is None or spec in unmocked:
            continue
        problems.append(
            SuiteProblem(
                path=src.path,
                kind=SuiteProblemKind.MOCKED_MODULE,
                test="",
                test_line=src.first_line(call),
                use=_span(src, imported),
                mock=_span(src, call),
                module=spec,
            )
        )
    return problems


def _script_tests(src: Source) -> Iterator[tuple[str, Node]]:
    """it()/test() callbacks at top level and inside describe() blocks of any depth."""
    stack = [src.tree.root_node]
    while stack:
        container = stack.pop()
        for call in descendants(container, prune=lambda n: n.type in _JS_FUNCTIONS):
            if call.type != "call_expression":
                continue
            args = _args(call)
            callback = unwrap(args[1]) if len(args) >= 2 else None
            if callback is None or callback.type not in _JS_FUNCTIONS:
                continue
            callee = src.text(call.child_by_field_name("function"))
            if _JS_TEST.match(callee):
                name = _string(src, args[0]) or truncate(src.text(args[0]), 80)
                yield name, callback
            elif _JS_SUITE.match(callee):
                body = callback.child_by_field_name("body")
                if body is not None:
                    stack.append(body)


def _script_test(src: Source, name: str, callback: Node) -> _Test | None:
    body = callback.child_by_field_name("body")
    if body is None:
        return None
    test = _Test(name, callback)
    spies: dict[str, MockTarget] = {}
    for node in descendants(body):
        if node.type == "call_expression":
            _script_call(src, test, node, body, spies)
        elif node.type == "assignment_expression":
            _script_assignment(src, test, node, body)
        elif node.type == "variable_declarator":
            _script_declarator(src, test, node, spies)
        elif node.type == "expression_statement" and node.named_children:
            # chai property assertions: expect(value).to.be.true;
            chain = _expect_chain(src, node.named_children[0])
            if chain is not None:
                head, matcher, negated = chain
                constant = _js_constant_expect(src, head, matcher, negated, None)
                test.checks.append((node, constant, False))
    return test


def _script_call(
    src: Source, test: _Test, node: Node, body: Node, spies: dict[str, MockTarget]
) -> None:
    callee = node.child_by_field_name("function")
    text = src.text(callee)
    mocked = _js_mocked(src, node, spies)
    if mocked is not None:
        test.mocks.append(_Mock(mocked, node, node.end_byte, body.end_byte))
        return
    chain = _expect_chain(src, callee) if callee is not None else None
    if chain is not None:
        head, matcher, negated = chain
        constant = _js_constant_expect(src, head, matcher, negated, node)
        test.checks.append((node, constant, bool(_MOCK_CHECK.search(text))))
        return
    if text in ("expect", "chai.expect"):
        return  # the head of an assertion chain, judged at its matcher
    if _JS_ASSERT.match(text):
        test.checks.append((node, _js_constant_assert(src, text, node), False))
        return
    test.calls.append(node)
    if not _JS_HELPER.search(text) and _root_name(src, node) not in spies:
        test.runs_code = True


def _js_target(src: Source, owner: Node, name: str) -> MockTarget:
    """Spying on Class.prototype replaces the method for every instance."""
    text = src.text(owner)
    if text.endswith(".prototype"):
        return MockTarget(OwnerKind.CLASS, _simple(text.removesuffix(".prototype")), name)
    return MockTarget(OwnerKind.OBJECT, text, name)


def _spy_target(src: Source, spy: Node) -> MockTarget | None:
    args = _args(spy)
    name = _string(src, args[1]) if len(args) >= 2 else None
    return _js_target(src, args[0], name) if name else None


def _js_mocked(src: Source, call: Node, spies: dict[str, MockTarget]) -> MockTarget | None:
    """`jest.spyOn(api, "load").mockResolvedValue(x)` or `spy.mockReturnValue(x)` -> api.load."""
    callee = call.child_by_field_name("function")
    if callee is None or callee.type != "member_expression":
        return None
    if not _JS_BEHAVIOUR.match(src.text(callee.child_by_field_name("property"))):
        return None
    inner = callee.child_by_field_name("object")
    while inner is not None:
        if inner.type == "identifier":
            return spies.get(src.text(inner))
        if inner.type != "call_expression":
            return None
        head = inner.child_by_field_name("function")
        if head is None:
            return None
        if _JS_SPY.match(src.text(head)):
            return _spy_target(src, inner)
        if head.type != "member_expression":
            return None
        if not _JS_BEHAVIOUR.match(src.text(head.child_by_field_name("property"))):
            return None
        inner = head.child_by_field_name("object")
    return None


def _script_assignment(src: Source, test: _Test, node: Node, body: Node) -> None:
    """`api.load = jest.fn(...)` or `api.load = async () => [...]` replaces api.load."""
    left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
    if left is None or right is None:
        return
    value = unwrap(right)
    if left.type == "member_expression":
        head = value.child_by_field_name("function") if value.type == "call_expression" else None
        fake = value.type in _JS_FUNCTIONS or (
            head is not None and bool(_JS_MOCK_FN.match(src.text(head)))
        )
        owner = left.child_by_field_name("object")
        name = src.text(left.child_by_field_name("property"))
        if fake and owner is not None and name:
            target = _js_target(src, owner, name)
            test.mocks.append(_Mock(target, node, node.end_byte, body.end_byte))
    elif left.type == "identifier" and value.type == "new_expression":
        ctor = value.child_by_field_name("constructor")
        test.instances[src.text(left)] = _simple(src.text(ctor))


def _script_declarator(src: Source, test: _Test, node: Node, spies: dict[str, MockTarget]) -> None:
    name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
    if name is None or value is None or name.type != "identifier":
        return
    value = unwrap(value)
    if value.type == "new_expression":
        ctor = value.child_by_field_name("constructor")
        test.instances[src.text(name)] = _simple(src.text(ctor))
    elif value.type == "call_expression":
        head = value.child_by_field_name("function")
        if head is not None and _JS_SPY.match(src.text(head)):
            target = _spy_target(src, value)
            if target is not None:
                spies[src.text(name)] = target


def _expect_chain(src: Source, member: Node) -> tuple[Node, str, bool] | None:
    """expect(x)[.not|.resolves|.to|.be ...].matcher -> (the expect call, matcher, negated)."""
    if member.type != "member_expression":
        return None
    matcher = src.text(member.child_by_field_name("property"))
    negated = False
    node = member.child_by_field_name("object")
    while node is not None and node.type == "member_expression":
        negated = negated or src.text(node.child_by_field_name("property")) == "not"
        node = node.child_by_field_name("object")
    if node is None or node.type != "call_expression":
        return None
    if src.text(node.child_by_field_name("function")) not in ("expect", "chai.expect"):
        return None
    return node, matcher, negated


def _js_truthy(src: Source, node: Node) -> bool:
    value = unwrap(node)
    if value.type == "true":
        return True
    if value.type == "number":
        return any(ch in "123456789" for ch in src.text(value).lower().split("e", 1)[0])
    if value.type == "string":
        return bool(_string(src, value))
    return False


def _js_constant_expect(
    src: Source, head: Node, matcher: str, negated: bool, call: Node | None
) -> bool:
    """expect(true).toBe(true), expect(1).toBeTruthy(): hold whatever the code does."""
    subject = _args(head)
    if negated or len(subject) != 1 or unwrap(subject[0]).type not in _JS_LITERALS:
        return False
    if matcher in _JS_EQUALITY and call is not None:
        expected = _args(call)
        return len(expected) == 1 and src.text(expected[0]) == src.text(subject[0])
    return matcher in _JS_TRUTHY and _js_truthy(src, subject[0])


def _js_constant_assert(src: Source, callee: str, call: Node) -> bool:
    args = _args(call)
    if callee in _JS_ASSERT_TRUE:
        return bool(args) and _js_truthy(src, args[0])
    if _JS_ASSERT_EQUAL.match(callee) and len(args) >= 2:
        literal = unwrap(args[0]).type in _JS_LITERALS
        return literal and src.text(args[0]) == src.text(args[1])
    return False
