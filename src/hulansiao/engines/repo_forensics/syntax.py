"""tree-sitter plumbing shared by the Python and JavaScript/TypeScript analysers.

Parsing runs under a per-file time budget (tree-sitter's progress callback halts a parse that
takes too long), every traversal is iterative so adversarially deep nesting cannot exhaust
Python's stack, and node text is always sliced from the file's own bytes.
"""

from __future__ import annotations

import ast
import json
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser, Tree

from hulansiao.engines.repo_forensics.tree import RepoFile

GRAMMARS: Final = {
    "python": Language(tree_sitter_python.language()),
    "javascript": Language(tree_sitter_javascript.language()),
    "typescript": Language(tree_sitter_typescript.language_typescript()),
    "tsx": Language(tree_sitter_typescript.language_tsx()),
}
FILE_PARSE_BUDGET_S: Final = 5.0
JSON_LITERAL_MAX_CHARS: Final = 1_000_000
_CHUNK: Final = 64 * 1024

#: Words that mark a placeholder in a comment, docstring or error message.
TODO_MARKER: Final = re.compile(
    r"\b(?:TODO|FIXME|XXX|TBD)\b|not (?:yet )?implemented|implement (?:me|this|later)|"
    r"coming soon|placeholder",
    re.IGNORECASE,
)


class BodyKind(StrEnum):
    REAL = "real"
    EMPTY = "empty"
    PASS = "pass"  # noqa: S105 (the Python statement, not a credential)
    ELLIPSIS = "ellipsis"
    DOCSTRING_ONLY = "docstring-only"
    RETURN_ONLY = "return-only"
    NOT_IMPLEMENTED = "not-implemented"
    TODO_ONLY = "todo-only"
    LITERAL_RETURN = "literal-return"
    SIMULATED = "sleep-then-literal"


STUB_KINDS: Final = frozenset(
    {
        BodyKind.EMPTY,
        BodyKind.PASS,
        BodyKind.ELLIPSIS,
        BodyKind.DOCSTRING_ONLY,
        BodyKind.RETURN_ONLY,
        BodyKind.NOT_IMPLEMENTED,
        BodyKind.TODO_ONLY,
    }
)


class HandlerKind(StrEnum):
    EMPTY = "does nothing"
    LOG_ONLY = "only logs to the console"
    MESSAGE_ONLY = "only shows a message"


@dataclass(frozen=True)
class Literal:
    """A literal value a function returns: where it is and whether it looks like records."""

    line_start: int
    line_end: int
    keys: tuple[str, ...]
    record_like: bool
    container: bool  # a mapping or sequence, not a scalar
    from_json: bool = False


@dataclass
class FunctionInfo:
    path: str
    language: str
    name: str
    qualname: str
    class_name: str | None
    line_start: int
    line_end: int
    kind: BodyKind = BodyKind.REAL
    params: tuple[str, ...] = ()
    ignored_params: tuple[str, ...] = ()
    decorators: tuple[str, ...] = ()
    exported: bool = False
    literal: Literal | None = None
    marker_line: int = 0  # the TODO, raise, sleep or return line that decided `kind`
    marker: str = ""
    handler_kind: HandlerKind | None = None  # JS: what the body does when used as a handler
    intentional: bool = False  # a comment or docstring says the empty body is deliberate
    fallback: bool = False  # defined in an `except` branch, e.g. after a failed optional import
    member: bool = False  # JS: a property of an object literal (`{ onProgress() {} }`)
    #: A constructor that only keeps values on the object (`self.limit = limit`): it computes
    #: nothing beyond conversions such as `list(items or [])`, so it does no work of its own.
    stores_only: bool = False

    @property
    def key(self) -> str:
        return f"{self.path}:{self.qualname}:{self.line_start}"


#: Words with which authors document that an empty body is deliberate.
INTENTIONAL_NOOP: Final = re.compile(
    r"\bno-?op\b|\bintentional(?:ly)?\b|\bdeliberate(?:ly)?\b|\bon purpose\b|"
    r"\bnothing to (?:do|free|clean|close|release|report|see)\b|"
    r"\bno (?:cleanup|clean-up|action|work) (?:is )?(?:needed|required)\b|"
    r"\b(?:not|no longer) (?:needed|required|used)\b|\bleft (?:empty|blank)\b|"
    r"\bdoes nothing\b(?! yet)",
    re.IGNORECASE,
)
#: Nodes that wrap a definition; a comment right above the outermost one documents it.
_WRAPPERS: Final = frozenset(
    {
        "decorated_definition",
        "export_statement",
        "lexical_declaration",
        "variable_declaration",
        "variable_declarator",
        "expression_statement",
    }
)


@dataclass
class ClassInfo:
    path: str
    name: str
    qualname: str
    bases: tuple[str, ...]
    line_start: int
    line_end: int
    abstract: bool = False
    methods: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class HandlerInfo:
    """A JSX event attribute (onClick, onSubmit...) and what its handler does."""

    path: str
    attribute: str
    element: str
    label: str
    line_start: int
    line_end: int
    quote: str
    kind: HandlerKind
    detail: str
    target: FunctionInfo | None = None


@dataclass
class Source:
    """A parsed file: its bytes, its syntax tree and text helpers."""

    file: RepoFile
    language: str
    tree: Tree

    @property
    def path(self) -> str:
        return self.file.path

    @property
    def data(self) -> bytes:
        return self.file.data or b""

    def text(self, node: Node | None) -> str:
        if node is None:
            return ""
        return self.data[node.start_byte : node.end_byte].decode("utf-8", "replace")

    @staticmethod
    def first_line(node: Node) -> int:
        return node.start_point.row + 1

    @staticmethod
    def last_line(node: Node) -> int:
        return node.end_point.row + 1


def parse_source(parser: Parser, data: bytes, budget_s: float = FILE_PARSE_BUDGET_S) -> Tree | None:
    """Parse with a time budget; None when the budget ran out."""
    deadline = time.monotonic() + max(0.0, budget_s)

    def read(offset: int, _point: object) -> bytes:
        return data[offset : offset + _CHUNK]

    def halt(_offset: int, _has_error: bool) -> bool:
        return time.monotonic() > deadline

    try:
        return parser.parse(read, progress_callback=halt)
    except ValueError:
        # A halted parser resumes the abandoned document on its next call unless reset.
        parser.reset()
        return None


def descendants(node: Node, prune: Callable[[Node], bool] | None = None) -> Iterator[Node]:
    """Pre-order traversal with a cursor; children of pruned nodes are not visited."""
    cursor = node.walk()
    depth = 0
    while True:
        current = cursor.node
        if current is None:
            return
        yield current
        if not (prune is not None and depth > 0 and prune(current)) and cursor.goto_first_child():
            depth += 1
            continue
        while depth > 0 and not cursor.goto_next_sibling():
            cursor.goto_parent()
            depth -= 1
        if depth == 0:
            return


def marker_in(src: Source, node: Node, comment_type: str = "comment") -> tuple[int, str]:
    """The first comment inside node that marks a placeholder (TODO, not implemented...)."""
    for child in descendants(node):
        if child.type == comment_type:
            text = src.text(child)
            if TODO_MARKER.search(text):
                return src.first_line(child), text.strip()
    return 0, ""


def documented_noop(src: Source, node: Node, docstring: str = "") -> bool:
    """A comment inside node or right above it (or its docstring) says it is a no-op."""
    if docstring and INTENTIONAL_NOOP.search(docstring):
        return True
    for child in descendants(node):
        if child.type == "comment" and INTENTIONAL_NOOP.search(src.text(child)):
            return True
    top = node
    while top.parent is not None and top.parent.type in _WRAPPERS:
        top = top.parent
    row = top.start_point.row
    previous = top.prev_named_sibling
    if previous is None and top.parent is not None and top.parent.type == "block":
        # Python attaches a comment above a block's first statement to the block's owner.
        previous = top.parent.prev_named_sibling
    while previous is not None and previous.type == "comment" and previous.end_point.row >= row - 1:
        if INTENTIONAL_NOOP.search(src.text(previous)):
            return True
        row = previous.start_point.row
        previous = previous.prev_named_sibling
    return False


# --------------------------------------------------------------------------- literals


@dataclass(frozen=True)
class Dialect:
    """Node type names that make up literal values in one grammar."""

    scalars: frozenset[str]
    containers: frozenset[str]
    mapping: str
    sequences: frozenset[str]
    interpolation: frozenset[str]
    keys: frozenset[str]


PYTHON_LITERALS: Final = Dialect(
    scalars=frozenset(
        {"string", "concatenated_string", "integer", "float", "true", "false", "none"}
    ),
    containers=frozenset(
        {"dictionary", "list", "tuple", "set", "parenthesized_expression", "unary_operator"}
    ),
    mapping="dictionary",
    sequences=frozenset({"list", "tuple", "set"}),
    interpolation=frozenset({"interpolation"}),
    keys=frozenset({"string", "integer", "float", "true", "false", "none"}),
)
SCRIPT_LITERALS: Final = Dialect(
    scalars=frozenset(
        {"string", "template_string", "number", "true", "false", "null", "undefined"}
    ),
    containers=frozenset({"object", "array", "parenthesized_expression", "unary_expression"}),
    mapping="object",
    sequences=frozenset({"array"}),
    interpolation=frozenset({"template_substitution"}),
    keys=frozenset({"property_identifier", "string", "number"}),
)


def unwrap(node: Node) -> Node:
    """Strip parentheses (and TypeScript `as const` / satisfies wrappers)."""
    current = node
    while current.type in ("parenthesized_expression", "as_expression", "satisfies_expression"):
        inner = current.named_children[0] if current.named_children else None
        if inner is None:
            break
        current = inner
    return current


def literal_info(src: Source, node: Node, dialect: Dialect) -> Literal | None:
    """Literal facts when node is a literal value (nested containers allowed), else None."""
    top = unwrap(node)
    stack = [top]
    record_like = False
    while stack:
        current = stack.pop()
        kind = current.type
        if kind in dialect.scalars:
            if any(c.type in dialect.interpolation for c in current.children):
                return None
            continue
        if kind == "comment":
            continue
        if kind == "pair":
            key = current.child_by_field_name("key")
            value = current.child_by_field_name("value")
            if key is None or value is None or key.type not in dialect.keys:
                return None
            stack.append(value)
            continue
        if kind not in dialect.containers:
            return None
        children = [c for c in current.named_children if c.type != "comment"]
        if kind == dialect.mapping and sum(1 for c in children if c.type == "pair") >= 3:
            record_like = True
        if kind in dialect.sequences and sum(1 for c in children if c.type == dialect.mapping) >= 2:
            record_like = True
        stack.extend(children)
    return Literal(
        line_start=src.first_line(top),
        line_end=src.last_line(top),
        keys=_keys(src, top, dialect),
        record_like=record_like,
        container=top.type == dialect.mapping or top.type in dialect.sequences,
    )


def _keys(src: Source, node: Node, dialect: Dialect) -> tuple[str, ...]:
    mapping = node
    if node.type in dialect.sequences:
        mapping = next((c for c in node.named_children if c.type == dialect.mapping), node)
    if mapping.type != dialect.mapping:
        return ()
    keys = []
    for pair in mapping.named_children:
        key = pair.child_by_field_name("key") if pair.type == "pair" else None
        if key is not None:
            keys.append(src.text(key).strip("\"'`"))
    return tuple(keys[:12])


def json_literal(src: Source, string_node: Node, *, python: bool) -> Literal | None:
    """Facts about a JSON document written as a string literal (json.loads / JSON.parse)."""
    raw = src.text(string_node)
    if len(raw) > JSON_LITERAL_MAX_CHARS:
        return None
    try:
        text = ast.literal_eval(raw) if python else raw[1:-1]
        value = json.loads(text) if isinstance(text, str) else None
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    if not isinstance(value, dict | list):
        return None
    record_like, keys = _json_shape(value)
    return Literal(
        line_start=src.first_line(string_node),
        line_end=src.last_line(string_node),
        keys=keys,
        record_like=record_like,
        container=True,
        from_json=True,
    )


def _json_shape(value: object) -> tuple[bool, tuple[str, ...]]:
    stack = [value]
    record_like = False
    first_keys: tuple[str, ...] = ()
    seen = 0
    while stack and seen < 100_000:
        current = stack.pop()
        seen += 1
        if isinstance(current, dict):
            if not first_keys:
                first_keys = tuple(str(k) for k in list(current)[:12])
            record_like = record_like or len(current) >= 3
            stack.extend(current.values())
        elif isinstance(current, list):
            record_like = record_like or sum(isinstance(i, dict) for i in current) >= 2
            stack.extend(current)
    return record_like, first_keys
