"""JavaScript, TypeScript and JSX facts for the AST detectors.

A node holds every function nested in it, so no check walks or decodes a whole function:
names, timers and settled promises come from one walk of the file (_Index), comments are read
only in bodies that hold no other function, and text is read from the start of a node only.
Parents and siblings come from the walk too (_Place): tree-sitter finds them by searching down
from the root. Reading each nested function again for every function around it, or searching
down to each one, took time quadratic in the nesting depth.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from tree_sitter import Node

from hulansiao.core.text import truncate
from hulansiao.engines.repo_forensics.syntax import (
    INTENTIONAL_NOOP,
    SCRIPT_LITERALS,
    STUB_KINDS,
    TODO_MARKER,
    BodyKind,
    ClassInfo,
    FunctionInfo,
    HandlerInfo,
    HandlerKind,
    Literal,
    Source,
    descendants,
    json_literal,
    literal_info,
    marker_in,
    unwrap,
)

_FUNCTION_VALUES: Final = frozenset(
    {"arrow_function", "function_expression", "function", "generator_function"}
)
_DECLARATIONS: Final = frozenset({"function_declaration", "generator_function_declaration"})
_CLASSES: Final = frozenset({"class_declaration", "class", "abstract_class_declaration"})
_SLEEP_NAMES: Final = frozenset({"sleep", "delay", "wait", "pause", "timeout"})
_CONSOLE = re.compile(r"^console\.\w+$")
_MESSAGE = re.compile(
    r"^(?:window\.)?alert$|^toast(?:\.\w+)?$|^message\.\w+$|^notification\.\w+$|"
    r"^notify\w*$|^Swal\.fire$"
)
#: Event calls that change nothing a user would see; stopPropagation is real behaviour.
_PLUMBING = re.compile(r"\.(?:preventDefault|persist)$")
_SETTER = re.compile(r"^(?:this\.)?set[A-Z]\w*$|^this\.setState$|^(?:resolve|res)$")
_HANDLER_ATTRIBUTE = re.compile(r"^on[A-Z]\w*$")
_LABEL_ATTRIBUTES: Final = ("aria-label", "title", "label", "value", "alt")
#: Calls and constructions that only convert or copy a value: `this.items = Array.from(items)`.
_CONVERSIONS: Final = frozenset(
    {
        "Array",
        "Array.from",
        "Boolean",
        "Map",
        "Number",
        "Object",
        "Object.assign",
        "Set",
        "String",
        "WeakMap",
        "WeakSet",
    }
)
#: Expressions that compute or define something rather than pass a value along.
_COMPUTING: Final = _FUNCTION_VALUES | {"class", "await_expression", "yield_expression"}
#: Nodes that wrap a definition; a comment right above the outermost one documents it.
_WRAPPERS: Final = frozenset(
    {
        "export_statement",
        "lexical_declaration",
        "variable_declaration",
        "variable_declarator",
        "expression_statement",
    }
)
_TIMER: Final = b"setTimeout"
#: How much of a node's text a check reads from its start (callee names: from both ends).
#: Markers are quoted to 120 characters, which 512 bytes always hold.
_READ_BYTES: Final = 512
#: A thrown value says TODO or "not implemented" within this many bytes of its start.
_MESSAGE_BYTES: Final = 256
#: How many characters of the names around a definition, and of a class's own name, its
#: qualname keeps (cut with "…"): a qualname repeated every name around it, which took
#: memory quadratic in the nesting depth. Methods' qualnames start with their class's whole.
_QUALNAME_CHARS: Final = 200


@dataclass(frozen=True)
class _Scope:
    prefix: str = ""
    cls: ClassInfo | None = None
    exported: bool = False


@dataclass(eq=False, slots=True)
class _Place:
    """Where the walk met a node: the place of its parent and its position among the
    parent's named children, which Node.parent and prev_named_sibling find again only by
    searching down from the root."""

    node: Node
    #: None at the root, and above a function that a declaration or a property names
    #: (`const f = () => {}`): no check climbs out of a function.
    up: _Place | None = None
    siblings: Sequence[Node] = ()
    position: int = 0
    #: Whether comments right above say the code does nothing on purpose; worked out once,
    #: as the declarators of one statement share them (`const a = () => {}, b = () => {};`).
    noted: bool | None = None

    def children(self) -> list[_Place]:
        nodes = self.node.named_children
        return [_Place(child, self, nodes, at) for at, child in enumerate(nodes)]

    def child(self, name: str) -> _Place | None:
        """The place of the child in field `name`."""
        node = self.node.child_by_field_name(name)
        if node is None:
            return None
        nodes = self.node.named_children
        return _Place(node, self, nodes, nodes.index(node))


@dataclass(frozen=True)
class _Index:
    """What the checks of each function look up, gathered in one walk of the file.

    The positions are byte offsets in ascending order, so asking whether a body reads a
    parameter or whether a promise starts a timer is a binary search, not another walk.
    """

    names: dict[str, list[int]]  # where each identifier is written
    timers: list[int]  # where "setTimeout" is written
    settles: list[int]  # setter calls with one literal argument, e.g. resolve({ ok: true })
    settled: list[Literal]  # the literal argument of each of those calls

    def reads(self, name: str, node: Node) -> bool:
        """Whether the identifier `name` is written inside node."""
        return _first(self.names.get(name, []), node.start_byte, node.end_byte) >= 0

    def mentions_timer(self, node: Node) -> bool:
        """Whether "setTimeout" is written inside node."""
        return _first(self.timers, node.start_byte, node.end_byte - len(_TIMER) + 1) >= 0

    def first_settled(self, node: Node) -> Literal | None:
        """The literal of the first setter call inside node that has one literal argument."""
        at = _first(self.settles, node.start_byte, node.end_byte)
        return self.settled[at] if at >= 0 else None


def _first(positions: list[int], start: int, end: int) -> int:
    """Index of the first position in [start, end); -1 when there is none."""
    at = bisect_left(positions, start)
    return at if at < len(positions) and positions[at] < end else -1


def _index(src: Source) -> _Index:
    names: dict[str, list[int]] = {}
    settles: list[int] = []
    settled: list[Literal] = []
    for node in descendants(src.tree.root_node):  # pre-order: ascending start offsets
        kind = node.type
        if kind in ("identifier", "shorthand_property_identifier"):
            names.setdefault(src.text(node), []).append(node.start_byte)
        elif kind == "call_expression" and _SETTER.match(_call_name(src, node)):
            args = _arguments(node)
            literal = _literal(src, args[0]) if len(args) == 1 else None
            if literal is not None:
                settles.append(node.start_byte)
                settled.append(literal)
    timers: list[int] = []
    at = src.data.find(_TIMER)
    while at >= 0:
        timers.append(at)
        at = src.data.find(_TIMER, at + 1)
    return _Index(names, timers, settles, settled)


def analyze_script(src: Source) -> tuple[list[FunctionInfo], list[ClassInfo], list[HandlerInfo]]:
    functions: list[FunctionInfo] = []
    classes: list[ClassInfo] = []
    attributes: list[_Place] = []
    index = _index(src)
    stack: list[tuple[_Place, _Scope]] = [(_Place(src.tree.root_node), _Scope())]
    while stack:
        place, scope = stack.pop()
        node = place.node
        kind = node.type
        if kind == "export_statement":
            inner = _Scope(scope.prefix, scope.cls, exported=True)
            stack.extend((child, inner) for child in reversed(place.children()))
            continue
        if kind in _CLASSES:
            cls = _class_info(src, place, scope)
            classes.append(cls)
            body = place.child("body")
            if body is not None:
                stack.append((body, _Scope(cls.qualname, cls, scope.exported)))
            continue
        function, name = _function_node(src, node)
        if function is not None:
            info = _function_info(src, function, name, scope, place, index=index)
            functions.append(info)
            if scope.cls is not None and kind == "method_definition":
                scope.cls.methods.add(name)
            body = (place if function == node else _Place(function)).child("body")
            if body is not None:
                stack.append((body, _Scope(truncate(info.qualname, _QUALNAME_CHARS))))
            continue
        if kind == "jsx_attribute":
            attributes.append(place)
        stack.extend((child, scope) for child in reversed(place.children()))
    return functions, classes, _handlers(src, attributes, functions)


def _function_node(src: Source, node: Node) -> tuple[Node | None, str]:
    """The function a node defines with a name: declarations, methods, `const f = () => {}`."""
    kind = node.type
    if kind in _DECLARATIONS or kind == "method_definition":
        return node, src.text(node.child_by_field_name("name"))
    if kind in ("variable_declarator", "pair", "assignment_expression"):
        field = {"variable_declarator": "value", "pair": "value"}.get(kind, "right")
        label = {"variable_declarator": "name", "pair": "key"}.get(kind, "left")
        value = node.child_by_field_name(field)
        target = node.child_by_field_name(label)
        if value is None or target is None or unwrap(value).type not in _FUNCTION_VALUES:
            return None, ""
        if kind == "variable_declarator" and target.type != "identifier":
            return None, ""
        return unwrap(value), src.text(target).rsplit(".", 1)[-1].strip("'\"")
    return None, ""


def _class_info(src: Source, place: _Place, scope: _Scope) -> ClassInfo:
    node = place.node
    name_node = node.child_by_field_name("name")
    parent = place.up.node if place.up is not None else None
    if name_node is None and parent is not None and parent.type == "variable_declarator":
        name_node = parent.child_by_field_name("name")
    name = src.text(name_node) or "default"
    bases: list[str] = []
    heritage = next((c for c in node.named_children if c.type == "class_heritage"), None)
    for clause in heritage.named_children if heritage is not None else ():
        if clause.type == "extends_clause":
            value = clause.child_by_field_name("value")
            if value is not None:
                bases.append(src.text(value))
        elif clause.type in ("identifier", "member_expression", "call_expression"):
            bases.append(src.text(clause))
    own = truncate(name, _QUALNAME_CHARS)
    return ClassInfo(
        path=src.path,
        name=name,
        qualname=f"{truncate(scope.prefix, _QUALNAME_CHARS)}.{own}" if scope.prefix else own,
        bases=tuple(bases),
        line_start=src.first_line(node),
        line_end=src.last_line(node),
        abstract=node.type == "abstract_class_declaration",
    )


def _function_info(
    src: Source, function: Node, name: str, scope: _Scope, place: _Place, *, index: _Index
) -> FunctionInfo:
    anchor = place.node
    params = _parameters(src, function)
    body = function.child_by_field_name("body")
    info = FunctionInfo(
        path=src.path,
        language=src.language,
        name=name,
        qualname=f"{scope.prefix}.{name}" if scope.prefix else name,
        class_name=scope.cls.name if scope.cls is not None else None,
        line_start=src.first_line(anchor),
        line_end=src.last_line(anchor),
        params=params,
        exported=scope.exported,
        member=anchor.type == "pair" or (anchor.type == "method_definition" and scope.cls is None),
    )
    if body is None or function.has_error:  # error recovery invents bodies; do not judge
        return info
    info.ignored_params = tuple(
        p for p in params if not p.startswith("*") and not index.reads(p, body)
    )
    _classify(src, function, body, info, index)
    info.handler_kind = handler_kind(src, body)
    # A body that throws says outright that the work is missing, so whether it is empty on
    # purpose is not asked. It is also the one stub that may hold other functions (in what
    # it logs or throws); reading all their comments again for it would be quadratic.
    if info.kind in STUB_KINDS and info.kind is not BodyKind.NOT_IMPLEMENTED:
        info.intentional = _documented(src, place)
    elif scope.cls is not None and name == "constructor" and info.kind is BodyKind.REAL:
        info.stores_only = _stores_only(src, body)
    return info


def _documented(src: Source, place: _Place) -> bool:
    """A comment inside the definition, or right above the statement it is in, says it does
    nothing on purpose: syntax.documented_noop, with the parent and siblings from the walk."""
    for node in descendants(place.node):
        if node.type == "comment" and INTENTIONAL_NOOP.search(src.text(node)):
            return True
    top = place
    while top.up is not None and top.up.node.type in _WRAPPERS:
        top = top.up
    if top.noted is None:
        top.noted = _noted_above(src, top)
    return top.noted


def _noted_above(src: Source, place: _Place) -> bool:
    """Whether the run of comments right above place says it does nothing on purpose."""
    row = place.node.start_point.row
    at = place.position
    while at > 0:
        at -= 1
        previous = place.siblings[at]
        if previous.type != "comment" or previous.end_point.row < row - 1:
            return False
        if INTENTIONAL_NOOP.search(src.text(previous)):
            return True
        row = previous.start_point.row
    return False


def _parameters(src: Source, function: Node) -> tuple[str, ...]:
    single = function.child_by_field_name("parameter")
    if single is not None:
        return (src.text(single),)
    params = function.child_by_field_name("parameters")
    names: list[str] = []
    for param in params.named_children if params is not None else ():
        names.extend(_bound_names(src, param))
    return tuple(names)


def _bound_names(src: Source, node: Node) -> list[str]:
    kind = node.type
    if kind == "identifier":
        return [src.text(node)]
    if kind in ("required_parameter", "optional_parameter"):
        pattern = node.child_by_field_name("pattern")
        return _bound_names(src, pattern) if pattern is not None else []
    if kind == "assignment_pattern":
        left = node.child_by_field_name("left")
        return _bound_names(src, left) if left is not None else []
    if kind == "rest_pattern":
        return ["*" + src.text(node).lstrip(".")]
    if kind in ("object_pattern", "array_pattern"):
        return [
            src.text(n)
            for n in descendants(node)
            if n.type in ("shorthand_property_identifier_pattern", "identifier")
        ]
    return []


# --------------------------------------------------------------------------- bodies


def _classify(src: Source, function: Node, body: Node, info: FunctionInfo, index: _Index) -> None:
    if body.type != "statement_block":
        expr = unwrap(body)
        promised = _promised_literal(src, expr, index)
        literal = _literal(src, expr)
        if promised is not None:
            _mark(src, info, BodyKind.SIMULATED, promised[0], promised[1])
        elif literal is not None:
            info.kind, info.literal, info.marker_line = (
                BodyKind.LITERAL_RETURN,
                literal,
                literal.line_start,
            )
        return
    statements = [c for c in body.named_children if c.type not in ("comment", "empty_statement")]
    # Placeholder comments are looked for only in bodies of comments and bare returns, which
    # hold no other function.
    if not statements:
        marker_line, marker = marker_in(src, function)
        info.kind = BodyKind.TODO_ONLY if marker_line else BodyKind.EMPTY
        info.marker_line, info.marker = marker_line or src.first_line(body), marker
        return
    last = statements[-1]
    if (
        last.type == "throw_statement"
        and _throws_placeholder(src, last)
        and all(_cosmetic_statement(src, s) for s in statements[:-1])
    ):
        _mark(src, info, BodyKind.NOT_IMPLEMENTED, last, None)
        return
    if all(_bare_return(s) for s in statements):
        marker_line, marker = marker_in(src, function)
        if marker_line:
            info.kind, info.marker_line, info.marker = BodyKind.TODO_ONLY, marker_line, marker
        else:
            _mark(src, info, BodyKind.RETURN_ONLY, statements[0], None)
        return
    scripted = _scripted(src, statements, index)
    if scripted is not None:
        _mark(src, info, BodyKind.SIMULATED, scripted[0], scripted[1])
        return
    literal = _returned_literal(src, statements)
    if literal is not None:
        info.kind, info.literal, info.marker_line = (
            BodyKind.LITERAL_RETURN,
            literal,
            literal.line_start,
        )


def _mark(
    src: Source, info: FunctionInfo, kind: BodyKind, node: Node, literal: Literal | None
) -> None:
    info.kind = kind
    info.literal = literal
    info.marker_line = src.first_line(node)
    info.marker = _first_line(src, node)


def _head(src: Source, node: Node, size: int) -> str:
    """The text of node's first `size` bytes."""
    end = min(node.end_byte, node.start_byte + size)
    return src.data[node.start_byte : end].decode("utf-8", "replace")


def _first_line(src: Source, node: Node) -> str:
    """The first line of node's text, stripped, read from its first _READ_BYTES bytes."""
    text = _head(src, node, _READ_BYTES)
    if node.end_byte - node.start_byte <= _READ_BYTES:
        text = text.strip()
    lines = text.lstrip().splitlines()
    return lines[0] if lines else ""


def _stores_only(src: Source, body: Node) -> bool:
    """Whether each statement keeps a value on the object (`this.limit = limit`) or hands
    values to the base constructor (`super(name)`), computing nothing beyond conversions."""
    for statement in body.named_children:
        if statement.type in ("comment", "empty_statement"):
            continue
        if statement.type != "expression_statement" or not statement.named_children:
            return False
        node = unwrap(statement.named_children[0])
        callee = node.child_by_field_name("function") if node.type == "call_expression" else None
        if node.type in ("assignment_expression", "augmented_assignment_expression"):
            left = node.child_by_field_name("left")
            if left is None or not _head(src, left, 5).startswith(("this.", "this[")):
                return False
            value = node.child_by_field_name("right")
        elif callee is not None and callee.type == "super":
            value = node.child_by_field_name("arguments")
        else:
            return False
        if value is not None and not _passes_values(src, value):
            return False
    return True


def _passes_values(src: Source, node: Node) -> bool:
    """No calls or constructions but conversions, and no functions, classes or awaits."""
    for inner in descendants(node):
        if inner.type in _COMPUTING:
            return False
        field = {"call_expression": "function", "new_expression": "constructor"}.get(inner.type)
        if field is not None and _callee(src, inner.child_by_field_name(field)) not in _CONVERSIONS:
            return False
    return True


def _call_name(src: Source, node: Node) -> str:
    target = unwrap(node)
    if target.type == "await_expression" and target.named_children:
        target = unwrap(target.named_children[0])
    if target.type == "call_expression":
        return _callee(src, target.child_by_field_name("function"))
    if target.type == "new_expression":
        return "new " + _callee(src, target.child_by_field_name("constructor"))
    return ""


def _callee(src: Source, node: Node | None) -> str:
    """A callee's text. A longer one than _READ_BYTES (an inline function, a chain of calls)
    keeps its two ends, which hold what the checks compare: the first and last names."""
    if node is None or node.end_byte - node.start_byte <= _READ_BYTES:
        return src.text(node)
    half = _READ_BYTES // 2
    tail = src.data[node.end_byte - half : node.end_byte].decode("utf-8", "replace")
    return _head(src, node, half) + "…" + tail


def _arguments(node: Node) -> list[Node]:
    target = unwrap(node)
    if target.type == "await_expression" and target.named_children:
        target = unwrap(target.named_children[0])
    args = target.child_by_field_name("arguments")
    return [a for a in args.named_children if a.type != "comment"] if args is not None else []


def _literal(src: Source, node: Node | None) -> Literal | None:
    if node is None:
        return None
    literal = literal_info(src, node, SCRIPT_LITERALS)
    if literal is not None:
        return literal
    if _call_name(src, node) == "JSON.parse":
        args = _arguments(node)
        if len(args) == 1 and args[0].type == "string":
            return json_literal(src, args[0], python=False)
    return None


def _is_sleep(src: Source, node: Node, index: _Index) -> bool:
    name = _call_name(src, node)
    if name.rsplit(".", 1)[-1] in _SLEEP_NAMES:
        return True
    if name == "new Promise":
        return index.mentions_timer(node)
    if name == "setTimeout":
        callbacks = [a for a in _arguments(node) if unwrap(a).type in _FUNCTION_VALUES]
        return all(_cosmetic_callback(src, unwrap(c)) for c in callbacks)
    return False


def _cosmetic_call(src: Source, node: Node) -> bool:
    name = _call_name(src, node)
    if _CONSOLE.match(name) or _MESSAGE.match(name) or _PLUMBING.search(name):
        return True
    if _SETTER.match(name):
        return all(_literal(src, a) is not None for a in _arguments(node))
    return False


def _cosmetic_statement(src: Source, node: Node) -> bool:
    return (
        node.type == "expression_statement"
        and bool(node.named_children)
        and _cosmetic_call(src, node.named_children[0])
    )


def _cosmetic_callback(src: Source, function: Node) -> bool:
    body = function.child_by_field_name("body")
    if body is None:
        return False
    if body.type != "statement_block":
        return _cosmetic_call(src, body)
    return all(
        c.type in ("comment", "empty_statement") or _cosmetic_statement(src, c)
        for c in body.named_children
    )


def _bare_return(node: Node) -> bool:
    if node.type != "return_statement":
        return False
    values = node.named_children
    return not values or values[0].type in ("null", "undefined")


def _throws_placeholder(src: Source, node: Node) -> bool:
    thrown = node.named_children[0] if node.named_children else None
    if thrown is None:
        return False
    name = _call_name(src, thrown)
    if "NotImplemented" in name:
        return True
    return bool(TODO_MARKER.search(_head(src, thrown, _MESSAGE_BYTES))) and (
        thrown.type in ("string", "template_string") or name.endswith("Error")
    )


def _declared_literals(src: Source, node: Node) -> dict[str, Literal] | None:
    """`const a = <literal>, b = <literal>` -> names; None when any value is not literal."""
    names: dict[str, Literal] = {}
    for declarator in node.named_children:
        if declarator.type != "variable_declarator":
            continue
        name = declarator.child_by_field_name("name")
        value = declarator.child_by_field_name("value")
        literal = _literal(src, value)
        if name is None or literal is None:
            return None
        names[src.text(name)] = literal
    return names


def _returned_value(src: Source, node: Node, names: dict[str, Literal]) -> Literal | None:
    value = node.named_children[0] if node.named_children else None
    if value is None:
        return None
    if value.type == "identifier":
        return names.get(src.text(value))
    return _literal(src, value)


def _returned_literal(src: Source, statements: list[Node]) -> Literal | None:
    names: dict[str, Literal] = {}
    for statement in statements[:-1]:
        if statement.type in ("lexical_declaration", "variable_declaration"):
            declared = _declared_literals(src, statement)
            if declared is None:
                return None
            names.update(declared)
        elif not _cosmetic_statement(src, statement):
            return None
    last = statements[-1]
    return _returned_value(src, last, names) if last.type == "return_statement" else None


def _promised_literal(src: Source, node: Node, index: _Index) -> tuple[Node, Literal] | None:
    """`new Promise(resolve => setTimeout(() => resolve(<literal>), ms))`."""
    if _call_name(src, node) != "new Promise" or not index.mentions_timer(node):
        return None
    literal = index.first_settled(node)
    return (node, literal) if literal is not None else None


def _scripted(
    src: Source, statements: list[Node], index: _Index
) -> tuple[Node, Literal | None] | None:
    """Waits plus console output, UI setters and literal values, then a literal or nothing."""
    sleeps: list[Node] = []
    cosmetic = 0
    names: dict[str, Literal] = {}
    returned: Literal | None = None
    stack = list(reversed(statements))
    while stack:
        node = stack.pop()
        kind = node.type
        if kind in ("comment", "empty_statement"):
            continue
        if kind == "statement_block":
            stack.extend(reversed(node.named_children))
        elif kind in ("for_statement", "while_statement", "do_statement", "for_in_statement"):
            if (
                kind == "for_in_statement"
                and _literal(src, node.child_by_field_name("right")) is None
            ):
                return None
            body = node.child_by_field_name("body")
            if body is not None:
                stack.append(body)
        elif kind in ("lexical_declaration", "variable_declaration"):
            declared = _declared_literals(src, node)
            if declared is None:
                return None
            names.update(declared)
        elif kind == "return_statement":
            value = node.named_children[0] if node.named_children else None
            promised = _promised_literal(src, unwrap(value), index) if value is not None else None
            if promised is not None:
                sleeps.append(promised[0])
                returned = promised[1]
            elif value is not None:
                returned = _returned_value(src, node, names)
                if returned is None:
                    return None
        elif kind == "expression_statement" and node.named_children:
            expr = node.named_children[0]
            if _is_sleep(src, expr, index):
                sleeps.append(node)
            elif _cosmetic_call(src, expr):
                cosmetic += 1
            elif expr.type == "update_expression" or (
                expr.type == "assignment_expression"
                and _literal(src, expr.child_by_field_name("right")) is not None
            ):
                continue
            else:
                return None
        else:
            return None
    if not sleeps or (returned is None and cosmetic == 0):
        return None
    return sleeps[0], returned


# --------------------------------------------------------------------------- JSX handlers


def handler_kind(src: Source, body: Node | None) -> HandlerKind | None:
    """What a handler body does when it does nothing real; None when it does real work."""
    if body is None:
        return None
    if body.type != "statement_block":
        expr = unwrap(body)
        name = _call_name(src, expr)
        if _CONSOLE.match(name):
            return HandlerKind.LOG_ONLY
        if _MESSAGE.match(name):
            return HandlerKind.MESSAGE_ONLY
        if (
            _PLUMBING.search(name)
            or expr.type in ("null", "undefined", "false", "true", "number")
            or (
                expr.type == "unary_expression"
                and src.data.startswith(b"void", expr.start_byte, expr.end_byte)
            )
        ):
            return HandlerKind.EMPTY
        return None
    logs = messages = 0
    for statement in body.named_children:
        if statement.type in ("comment", "empty_statement") or _bare_return(statement):
            continue
        if statement.type != "expression_statement" or not statement.named_children:
            return None
        name = _call_name(src, statement.named_children[0])
        if _PLUMBING.search(name):
            continue
        if _CONSOLE.match(name):
            logs += 1
        elif _MESSAGE.match(name):
            messages += 1
        else:
            return None
    if messages:
        return HandlerKind.MESSAGE_ONLY
    return HandlerKind.LOG_ONLY if logs else HandlerKind.EMPTY


@dataclass(frozen=True)
class _Named:
    """The functions of one name, in the order the walk found them and by first line, for
    finding the definition right above a handler by binary search."""

    found: list[FunctionInfo]
    ordered: list[FunctionInfo]  # by first line; equal lines keep the walk's order
    starts: list[int]

    @classmethod
    def of(cls, found: list[FunctionInfo]) -> _Named:
        ordered = sorted(found, key=lambda f: f.line_start)
        return cls(found, ordered, [f.line_start for f in ordered])

    def above(self, line: int) -> FunctionInfo | None:
        """The definition starting last on or before line (the first found of those starting
        on that same line), else the first found."""
        end = bisect_right(self.starts, line)
        if end == 0:
            return self.found[0] if self.found else None
        return self.ordered[bisect_left(self.starts, self.starts[end - 1])]


def _handlers(
    src: Source, attributes: list[_Place], functions: list[FunctionInfo]
) -> list[HandlerInfo]:
    grouped: dict[str, list[FunctionInfo]] = {}
    for function in functions:
        grouped.setdefault(function.name, []).append(function)
    by_name = {name: _Named.of(group) for name, group in grouped.items()}
    labels: dict[int, tuple[str, str]] = {}  # opening element's node id -> (element, label)
    found: list[HandlerInfo] = []
    for place in attributes:
        attribute = place.node
        name = src.text(attribute.named_children[0]) if attribute.named_children else ""
        holder = next((c for c in attribute.named_children if c.type == "jsx_expression"), None)
        if not _HANDLER_ATTRIBUTE.match(name) or holder is None or not holder.named_children:
            continue
        value = unwrap(holder.named_children[0])
        line = src.first_line(attribute)
        target: FunctionInfo | None = None
        kind: HandlerKind | None = None
        if value.type in _FUNCTION_VALUES:
            body = value.child_by_field_name("body")
            kind = handler_kind(src, body)
            callee = _delegate(body) if kind is None else None
            if callee is not None:
                target = _resolve(src, callee, by_name, line)
        else:
            target = _resolve(src, value, by_name, line)
        if target is not None:
            kind = target.handler_kind
            detail = f"{target.qualname} (lines {target.line_start}-{target.line_end})"
        else:
            detail = _quote(src, value, 160)
        if kind is None:
            continue
        key = place.up.node.id if place.up is not None else -1
        if key not in labels:
            labels[key] = _element(src, place)
        element, label = labels[key]
        found.append(
            HandlerInfo(
                path=src.path,
                attribute=name,
                element=element,
                label=label,
                line_start=src.first_line(attribute),
                line_end=src.last_line(attribute),
                quote=_quote(src, attribute, 200),
                kind=kind,
                detail=detail,
                target=target,
            )
        )
    return found


def _quote(src: Source, node: Node, limit: int) -> str:
    """truncate(src.text(node), limit), decoding only the start of a long node: a handler
    attribute holds every handler nested in the markup it renders."""
    if node.end_byte - node.start_byte <= 4 * limit:  # a longer node has more characters
        return truncate(src.text(node), limit)
    return truncate(_head(src, node, 4 * limit) + "…", limit)


def _delegate(body: Node | None) -> Node | None:
    """The callee of a wrapper that only forwards: `() => save()`, `e => { this.save(e); }`."""
    if body is None:
        return None
    expr = body
    if body.type == "statement_block":
        statements = [
            s for s in body.named_children if s.type not in ("comment", "empty_statement")
        ]
        if len(statements) != 1 or statements[0].type != "expression_statement":
            return None
        if not statements[0].named_children:
            return None
        expr = statements[0].named_children[0]
    call = unwrap(expr)
    if call.type == "await_expression" and call.named_children:
        call = unwrap(call.named_children[0])
    return call.child_by_field_name("function") if call.type == "call_expression" else None


def _resolve(
    src: Source, value: Node, by_name: dict[str, _Named], line: int
) -> FunctionInfo | None:
    if value.type == "identifier":
        name = src.text(value)
    elif value.type == "member_expression" and _is_this(src, value.child_by_field_name("object")):
        name = src.text(value.child_by_field_name("property"))
    else:
        return None
    named = by_name.get(name)
    return named.above(line) if named is not None else None


def _is_this(src: Source, node: Node | None) -> bool:
    """Whether node is `this`, without decoding an object expression of any length."""
    return node is not None and node.end_byte - node.start_byte == 4 and src.text(node) == "this"


def _element(src: Source, attribute: _Place) -> tuple[str, str]:
    if attribute.up is None:
        return "element", ""
    opening = attribute.up.node
    name = src.text(opening.child_by_field_name("name")) or "element"
    parts: list[str] = []
    above = attribute.up.up if opening.type == "jsx_opening_element" else None
    element = above.node if above is not None else None
    if element is not None and element.type == "jsx_element":
        for child in element.named_children:
            if child.type == "jsx_text":
                parts.append(src.text(child))
            elif child.type == "jsx_element":
                parts.extend(src.text(c) for c in child.named_children if c.type == "jsx_text")
    label = " ".join(" ".join(parts).split())
    if not label:
        for other in opening.named_children:
            if other.type != "jsx_attribute" or not other.named_children:
                continue
            key = src.text(other.named_children[0])
            value = other.named_children[-1]
            if key in _LABEL_ATTRIBUTES and value.type == "string":
                label = src.text(value).strip("\"'")
                break
    return name, truncate(label, 80)
