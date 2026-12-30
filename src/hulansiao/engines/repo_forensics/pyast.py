"""Python facts for the AST detectors: functions, classes and what each body really does.

A function holds every function nested in it, so no check reads a whole function: the
names a body reads come from one walk of the file, and comments are read only in bodies
that hold no other function. Reading each nested function again for every function around
it took time quadratic in the nesting depth.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass
from typing import Final

from tree_sitter import Node

from hulansiao.core.text import truncate
from hulansiao.engines.repo_forensics.syntax import (
    PYTHON_LITERALS,
    STUB_KINDS,
    TODO_MARKER,
    BodyKind,
    ClassInfo,
    FunctionInfo,
    Literal,
    Source,
    descendants,
    documented_noop,
    json_literal,
    literal_info,
    marker_in,
    unwrap,
)

#: Statement nodes that can contain definitions; expressions are never walked for defs.
_CONTAINERS: Final = frozenset(
    {
        "module",
        "block",
        "if_statement",
        "elif_clause",
        "else_clause",
        "try_statement",
        "except_clause",
        "except_group_clause",
        "finally_clause",
        "with_statement",
        "for_statement",
        "while_statement",
        "match_statement",
        "case_clause",
        "decorated_definition",
        "function_definition",
        "class_definition",
    }
)
_ABSTRACT_BASES: Final = frozenset({"Protocol", "ABC"})
#: How many characters of the names around a definition, and of a class's own name, its
#: qualname keeps (cut with "…"): a qualname repeated every name around it, which took
#: memory quadratic in the nesting depth. Methods' qualnames start with their class's whole.
_QUALNAME_CHARS: Final = 200
_SLEEP_SUFFIX: Final = ".sleep"
_COSMETIC_NAMES: Final = frozenset(
    {"print", "pprint", "click.echo", "typer.echo", "rich.print", "sys.stdout.write"}
)
_COSMETIC_METHOD = re.compile(
    r"\.(?:debug|info|warning|warn|error|exception|critical|log|success|write|echo|print|"
    r"update|set_description|set_postfix|progress|status|toast|markdown|text|caption)$"
)
_CONSTRUCTORS: Final = frozenset({"__init__", "__post_init__"})
#: Calls that only convert or copy a value, as in `self.items = list(items or [])`.
_CONVERSIONS: Final = frozenset(
    {"bool", "bytes", "dict", "float", "frozenset", "int", "list", "set", "str", "tuple"}
)
#: Expressions that compute or define something rather than pass a value along.
_COMPUTING: Final = frozenset(
    {
        "await",
        "lambda",
        "generator_expression",
        "list_comprehension",
        "set_comprehension",
        "dictionary_comprehension",
    }
)


@dataclass(frozen=True)
class _Scope:
    prefix: str = ""
    cls: ClassInfo | None = None
    fallback: bool = False


def analyze_python(src: Source) -> tuple[list[FunctionInfo], list[ClassInfo]]:
    functions: list[FunctionInfo] = []
    classes: list[ClassInfo] = []
    reads = _read_names(src)
    stack: list[tuple[Node, _Scope, tuple[str, ...]]] = [(src.tree.root_node, _Scope(), ())]
    while stack:
        node, scope, decorators = stack.pop()
        if node.type == "decorated_definition":
            definition = node.child_by_field_name("definition")
            names = tuple(
                src.text(d).lstrip("@").split("(", 1)[0].strip()
                for d in node.named_children
                if d.type == "decorator"
            )
            if definition is not None:
                stack.append((definition, scope, names))
            continue
        if node.type == "class_definition":
            cls = _class_info(src, node, scope)
            classes.append(cls)
            body = node.child_by_field_name("body")
            if body is not None:
                stack.append((body, _Scope(cls.qualname, cls), ()))
            continue
        if node.type == "function_definition":
            function = _function_info(src, node, scope, decorators, reads=reads)
            functions.append(function)
            if scope.cls is not None:
                scope.cls.methods.add(function.name)
            body = node.child_by_field_name("body")
            if body is not None:
                stack.append((body, _Scope(truncate(function.qualname, _QUALNAME_CHARS)), ()))
            continue
        if node.type in ("except_clause", "except_group_clause"):
            scope = _Scope(scope.prefix, scope.cls, fallback=True)
        stack.extend(
            (child, scope, ())
            for child in reversed(node.named_children)
            if child.type in _CONTAINERS
        )
    return functions, classes


def _class_info(src: Source, node: Node, scope: _Scope) -> ClassInfo:
    name = src.text(node.child_by_field_name("name"))
    bases: list[str] = []
    abstract = False
    superclasses = node.child_by_field_name("superclasses")
    for base in superclasses.named_children if superclasses is not None else ():
        if base.type == "keyword_argument":
            abstract = abstract or "ABCMeta" in src.text(base)
            continue
        text = src.text(base).split("[", 1)[0]
        bases.append(text)
        abstract = abstract or text.rsplit(".", 1)[-1] in _ABSTRACT_BASES
    own = truncate(name, _QUALNAME_CHARS)
    return ClassInfo(
        path=src.path,
        name=name,
        qualname=f"{truncate(scope.prefix, _QUALNAME_CHARS)}.{own}" if scope.prefix else own,
        bases=tuple(bases),
        line_start=src.first_line(node),
        line_end=src.last_line(node),
        abstract=abstract,
    )


def _function_info(
    src: Source,
    node: Node,
    scope: _Scope,
    decorators: tuple[str, ...],
    *,
    reads: dict[str, list[int]],
) -> FunctionInfo:
    name = src.text(node.child_by_field_name("name"))
    params = _parameters(src, node.child_by_field_name("parameters"))
    owner = params[0] if params else ""
    if scope.cls is not None and params and "staticmethod" not in decorators:
        params = params[1:]
    real_params = tuple(p for p in params if not p.startswith(("*", "_")))
    body = node.child_by_field_name("body")
    info = FunctionInfo(
        path=src.path,
        language=src.language,
        name=name,
        qualname=f"{scope.prefix}.{name}" if scope.prefix else name,
        class_name=scope.cls.name if scope.cls is not None else None,
        line_start=src.first_line(node),
        line_end=src.last_line(node),
        params=params,
        decorators=decorators,
        exported=not name.startswith("_"),
        fallback=scope.fallback,
    )
    if body is None or node.has_error:  # error recovery invents bodies; do not judge them
        return info
    info.ignored_params = tuple(p for p in real_params if not _reads(reads, p, body))
    _classify(src, node, body, info)
    if info.kind in STUB_KINDS:
        first = body.named_children[0] if body.named_children else None
        docstring = src.text(first) if first is not None and _is_docstring(first) else ""
        info.intentional = documented_noop(src, node, docstring)
    elif scope.cls is not None and name in _CONSTRUCTORS and info.kind is BodyKind.REAL:
        info.stores_only = _stores_only(src, body, owner)
    return info


def _parameters(src: Source, node: Node | None) -> tuple[str, ...]:
    names: list[str] = []
    for param in node.named_children if node is not None else ():
        kind = param.type
        if kind == "identifier":
            names.append(src.text(param))
        elif kind in ("default_parameter", "typed_default_parameter"):
            names.append(src.text(param.child_by_field_name("name")))
        elif kind == "typed_parameter":
            inner = param.named_children[0] if param.named_children else None
            if inner is not None and inner.type == "identifier":
                names.append(src.text(inner))
            elif inner is not None:
                names.append("*" + src.text(inner).lstrip("*"))
        elif kind in ("list_splat_pattern", "dictionary_splat_pattern"):
            names.append("*" + src.text(param).lstrip("*"))
    return tuple(names)


def _read_names(src: Source) -> dict[str, list[int]]:
    """Where each identifier is read in the file, in ascending byte offsets; attribute names
    (x.attr) and keyword names (f(name=...)) are not reads."""
    names: dict[str, list[int]] = {}
    stack = [src.tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "identifier":
            names.setdefault(src.text(node), []).append(node.start_byte)
        elif node.type == "attribute":
            target = node.child_by_field_name("object")
            if target is not None:
                stack.append(target)
        elif node.type == "keyword_argument":
            value = node.child_by_field_name("value")
            if value is not None:
                stack.append(value)
        else:
            stack.extend(reversed(node.named_children))
    return names


def _reads(names: dict[str, list[int]], name: str, node: Node) -> bool:
    """Whether the identifier `name` is read inside node."""
    positions = names.get(name, [])
    at = bisect_left(positions, node.start_byte)
    return at < len(positions) and positions[at] < node.end_byte


# --------------------------------------------------------------------------- bodies


def _classify(src: Source, node: Node, body: Node, info: FunctionInfo) -> None:
    statements = [c for c in body.named_children if c.type != "comment"]
    docstring = statements.pop(0) if statements and _is_docstring(statements[0]) else None
    if not statements:
        marker_line, marker = _marker(src, node, docstring)
        kind = BodyKind.DOCSTRING_ONLY if docstring is not None else BodyKind.EMPTY
        _set(info, BodyKind.TODO_ONLY if marker_line else kind, marker_line, marker, docstring)
        return
    last = statements[-1]
    if (
        last.type == "raise_statement"
        and _raises_placeholder(src, last)
        and all(_cosmetic_statement(src, s) for s in statements[:-1])
    ):
        _set(info, BodyKind.NOT_IMPLEMENTED, src.first_line(last), src.text(last), None)
        return
    trivial = [_trivial_kind(s) for s in statements]
    first = trivial[0]
    if first is not None and all(k is not None for k in trivial):
        marker_line, marker = _marker(src, node, docstring)
        if marker_line:
            _set(info, BodyKind.TODO_ONLY, marker_line, marker, None)
        else:
            _set(info, first, src.first_line(statements[0]), src.text(statements[0]), None)
        return
    scripted = _scripted(src, statements)
    if scripted is not None:
        sleep, literal = scripted
        info.kind = BodyKind.SIMULATED
        info.literal = literal
        info.marker_line, info.marker = src.first_line(sleep), src.text(sleep).strip()
        return
    literal = _returned_literal(src, statements)
    if literal is not None:
        info.kind = BodyKind.LITERAL_RETURN
        info.literal = literal
        info.marker_line = literal.line_start


def _marker(src: Source, node: Node, docstring: Node | None) -> tuple[int, str]:
    """The comment in a function that marks a placeholder, else a docstring that says TODO.
    Asked only of bodies that hold no other function (no statements, or only trivial ones)."""
    marker_line, marker = marker_in(src, node)
    if not marker_line and docstring is not None and TODO_MARKER.search(src.text(docstring)):
        return src.first_line(docstring), src.text(docstring).strip()
    return marker_line, marker


def _set(info: FunctionInfo, kind: BodyKind, line: int, text: str, fallback: Node | None) -> None:
    info.kind = kind
    info.marker_line = line or (fallback.start_point.row + 1 if fallback is not None else 0)
    info.marker = text.strip().splitlines()[0] if text.strip() else ""


def _is_docstring(node: Node) -> bool:
    if node.type != "expression_statement" or node.named_child_count != 1:
        return False
    child = node.named_children[0]
    return child.type in ("string", "concatenated_string")


def _trivial_kind(node: Node) -> BodyKind | None:
    if node.type == "pass_statement":
        return BodyKind.PASS
    if node.type == "expression_statement" and node.named_child_count == 1:
        if node.named_children[0].type == "ellipsis":
            return BodyKind.ELLIPSIS
        return None
    if node.type == "return_statement":
        value = node.named_children[0] if node.named_children else None
        if value is None or value.type == "none":
            return BodyKind.RETURN_ONLY
    return None


def _stores_only(src: Source, body: Node, owner: str) -> bool:
    """Whether each statement keeps a value on the object (`self.limit = limit`) or hands
    values to a base constructor, computing nothing beyond conversions on the way."""
    statements = [c for c in body.named_children if c.type != "comment"]
    if statements and _is_docstring(statements[0]):
        statements = statements[1:]
    for statement in statements:
        if statement.type == "pass_statement":
            continue
        if statement.type != "expression_statement" or statement.named_child_count != 1:
            return False
        node = statement.named_children[0]
        callee = node.child_by_field_name("function") if node.type == "call" else None
        if node.type in ("assignment", "augmented_assignment"):
            left = node.child_by_field_name("left")
            targets = [] if left is None else [left]
            if left is not None and left.type in ("pattern_list", "tuple_pattern"):
                targets = left.named_children
            if not targets or not all(src.text(t).startswith(f"{owner}.") for t in targets):
                return False
            value = node.child_by_field_name("right")
        elif callee is not None and src.text(callee).endswith(".__init__"):
            value = node.child_by_field_name("arguments")  # super().__init__(name)
        else:
            return False
        if value is not None and not _passes_values(src, value):
            return False
    return True


def _passes_values(src: Source, node: Node) -> bool:
    """No calls but conversions, and no lambdas, comprehensions or awaits."""
    for inner in descendants(node):
        if inner.type in _COMPUTING:
            return False
        callee = inner.child_by_field_name("function") if inner.type == "call" else None
        if callee is not None and src.text(callee) not in _CONVERSIONS:
            return False
    return True


def _raises_placeholder(src: Source, node: Node) -> bool:
    """raise NotImplementedError, or any exception whose message says TODO/not implemented."""
    raised = node.named_children[0] if node.named_children else None
    if raised is None:
        return False
    callee = raised.child_by_field_name("function") if raised.type == "call" else raised
    if src.text(callee).rsplit(".", 1)[-1] == "NotImplementedError":
        return True
    return raised.type == "call" and bool(TODO_MARKER.search(src.text(raised)))


def _call_name(src: Source, node: Node) -> str:
    target = unwrap(node)
    if target.type == "await":
        inner = target.named_children[0] if target.named_children else None
        target = inner if inner is not None else target
    if target.type != "call":
        return ""
    return src.text(target.child_by_field_name("function"))


def _is_sleep(name: str) -> bool:
    return name == "sleep" or name.endswith(_SLEEP_SUFFIX)


def _is_cosmetic(name: str) -> bool:
    return name in _COSMETIC_NAMES or bool(_COSMETIC_METHOD.search(name))


def _cosmetic_statement(src: Source, node: Node) -> bool:
    if node.type != "expression_statement" or not node.named_children:
        return False
    return _is_cosmetic(_call_name(src, node.named_children[0]))


def _literal(src: Source, node: Node | None) -> Literal | None:
    if node is None:
        return None
    literal = literal_info(src, node, PYTHON_LITERALS)
    if literal is not None:
        return literal
    target = unwrap(node)
    if target.type == "call" and src.text(target.child_by_field_name("function")) in (
        "json.loads",
        "loads",
    ):
        args = target.child_by_field_name("arguments")
        strings = [a for a in args.named_children if a.type == "string"] if args else []
        if args is not None and len(strings) == 1 and args.named_child_count == 1:
            return json_literal(src, strings[0], python=True)
    return None


def _assigned_literal(src: Source, node: Node) -> tuple[str, Literal] | None:
    if node.type != "expression_statement" or not node.named_children:
        return None
    expr = node.named_children[0]
    if expr.type != "assignment":
        return None
    left = expr.child_by_field_name("left")
    literal = _literal(src, expr.child_by_field_name("right"))
    if left is None or left.type != "identifier" or literal is None:
        return None
    return src.text(left), literal


def _returned_literal(src: Source, statements: list[Node]) -> Literal | None:
    """`[assignments of literals | log calls]* return <literal or literal variable>`."""
    names: dict[str, Literal] = {}
    for statement in statements[:-1]:
        assigned = _assigned_literal(src, statement)
        if assigned is not None:
            names[assigned[0]] = assigned[1]
        elif not _cosmetic_statement(src, statement):
            return None
    last = statements[-1]
    if last.type != "return_statement" or not last.named_children:
        return None
    value = last.named_children[0]
    if value.type == "identifier":
        return names.get(src.text(value))
    return _literal(src, value)


def _scripted(src: Source, statements: list[Node]) -> tuple[Node, Literal | None] | None:
    """Sleeps plus printing, literal assignments and loops, then a literal or nothing."""
    sleeps: list[Node] = []
    cosmetic = 0
    names: dict[str, Literal] = {}
    returned: Literal | None = None
    stack = list(reversed(statements))
    while stack:
        node = stack.pop()
        kind = node.type
        if kind in ("comment", "pass_statement"):
            continue
        if kind == "block":
            stack.extend(reversed(node.named_children))
        elif kind in ("for_statement", "while_statement", "with_statement"):
            if kind == "for_statement" and not _counted_loop(src, node):
                return None
            body = node.child_by_field_name("body")
            if body is not None:
                stack.append(body)
        elif kind == "return_statement":
            value = node.named_children[0] if node.named_children else None
            if value is None:
                continue
            literal = (
                names.get(src.text(value)) if value.type == "identifier" else _literal(src, value)
            )
            if literal is None:
                return None
            returned = literal
        elif kind == "expression_statement" and node.named_children:
            expr = node.named_children[0]
            name = _call_name(src, expr)
            assigned = _assigned_literal(src, node)
            if _is_sleep(name):
                sleeps.append(node)
            elif _is_cosmetic(name):
                cosmetic += 1
            elif assigned is not None:
                names[assigned[0]] = assigned[1]
            elif expr.type == "string":
                continue
            elif expr.type == "augmented_assignment":
                if _literal(src, expr.child_by_field_name("right")) is None:
                    return None
            elif expr.type == "yield" and expr.named_children:
                if _literal(src, expr.named_children[0]) is None:
                    return None
                cosmetic += 1
            else:
                return None
        else:
            return None
    if not sleeps or (returned is None and cosmetic == 0):
        return None
    return sleeps[0], returned


def _counted_loop(src: Source, node: Node) -> bool:
    """for x in range(<literal>) / a literal list / tqdm(range(...)): no data is consumed."""
    iterable = node.child_by_field_name("right")
    if iterable is None:
        return False
    if literal_info(src, iterable, PYTHON_LITERALS) is not None:
        return True
    text = src.text(iterable).replace(" ", "")
    return bool(re.fullmatch(r"(?:tqdm\()?(?:range)\([0-9_,]+\)\)?", text))
