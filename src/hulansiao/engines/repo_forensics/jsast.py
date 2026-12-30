"""JavaScript, TypeScript and JSX facts for the AST detectors."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from tree_sitter import Node

from hulansiao.core.text import truncate
from hulansiao.engines.repo_forensics.syntax import (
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
    documented_noop,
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


@dataclass(frozen=True)
class _Scope:
    prefix: str = ""
    cls: ClassInfo | None = None
    exported: bool = False


def analyze_script(src: Source) -> tuple[list[FunctionInfo], list[ClassInfo], list[HandlerInfo]]:
    functions: list[FunctionInfo] = []
    classes: list[ClassInfo] = []
    attributes: list[Node] = []
    stack: list[tuple[Node, _Scope]] = [(src.tree.root_node, _Scope())]
    while stack:
        node, scope = stack.pop()
        kind = node.type
        if kind == "export_statement":
            inner = _Scope(scope.prefix, scope.cls, exported=True)
            stack.extend((child, inner) for child in reversed(node.named_children))
            continue
        if kind in _CLASSES:
            cls = _class_info(src, node, scope)
            classes.append(cls)
            body = node.child_by_field_name("body")
            if body is not None:
                stack.append((body, _Scope(cls.qualname, cls, scope.exported)))
            continue
        function, name = _function_node(src, node)
        if function is not None:
            info = _function_info(src, function, name, scope, node)
            functions.append(info)
            if scope.cls is not None and kind == "method_definition":
                scope.cls.methods.add(name)
            body = function.child_by_field_name("body")
            if body is not None:
                stack.append((body, _Scope(info.qualname)))
            continue
        if kind == "jsx_attribute":
            attributes.append(node)
        stack.extend((child, scope) for child in reversed(node.named_children))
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


def _class_info(src: Source, node: Node, scope: _Scope) -> ClassInfo:
    name_node = node.child_by_field_name("name")
    parent = node.parent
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
    return ClassInfo(
        path=src.path,
        name=name,
        qualname=f"{scope.prefix}.{name}" if scope.prefix else name,
        bases=tuple(bases),
        line_start=src.first_line(node),
        line_end=src.last_line(node),
        abstract=node.type == "abstract_class_declaration",
    )


def _function_info(
    src: Source, function: Node, name: str, scope: _Scope, anchor: Node
) -> FunctionInfo:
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
    used = {
        src.text(n)
        for n in descendants(body)
        if n.type in ("identifier", "shorthand_property_identifier")
    }
    info.ignored_params = tuple(p for p in params if not p.startswith("*") and p not in used)
    _classify(src, function, body, info)
    info.handler_kind = handler_kind(src, body)
    if info.kind in STUB_KINDS:
        info.intentional = documented_noop(src, anchor)
    elif scope.cls is not None and name == "constructor" and info.kind is BodyKind.REAL:
        info.stores_only = _stores_only(src, body)
    return info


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


def _classify(src: Source, function: Node, body: Node, info: FunctionInfo) -> None:
    if body.type != "statement_block":
        expr = unwrap(body)
        promised = _promised_literal(src, expr)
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
    marker_line, marker = marker_in(src, function)
    if not statements:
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
        if marker_line:
            info.kind, info.marker_line, info.marker = BodyKind.TODO_ONLY, marker_line, marker
        else:
            _mark(src, info, BodyKind.RETURN_ONLY, statements[0], None)
        return
    scripted = _scripted(src, statements)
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
    info.marker = src.text(node).strip().splitlines()[0] if src.text(node).strip() else ""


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
            if not src.text(node.child_by_field_name("left")).startswith(("this.", "this[")):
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
        if field is not None and src.text(inner.child_by_field_name(field)) not in _CONVERSIONS:
            return False
    return True


def _call_name(src: Source, node: Node) -> str:
    target = unwrap(node)
    if target.type == "await_expression" and target.named_children:
        target = unwrap(target.named_children[0])
    if target.type == "call_expression":
        return src.text(target.child_by_field_name("function"))
    if target.type == "new_expression":
        return "new " + src.text(target.child_by_field_name("constructor"))
    return ""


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


def _is_sleep(src: Source, node: Node) -> bool:
    name = _call_name(src, node)
    if name.rsplit(".", 1)[-1] in _SLEEP_NAMES:
        return True
    if name == "new Promise":
        return "setTimeout" in src.text(node)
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
    return bool(TODO_MARKER.search(src.text(thrown))) and (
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


def _promised_literal(src: Source, node: Node) -> tuple[Node, Literal] | None:
    """`new Promise(resolve => setTimeout(() => resolve(<literal>), ms))`."""
    if _call_name(src, node) != "new Promise" or "setTimeout" not in src.text(node):
        return None
    for call in descendants(node):
        if call.type == "call_expression" and _SETTER.match(_call_name(src, call)):
            args = _arguments(call)
            literal = _literal(src, args[0]) if len(args) == 1 else None
            if literal is not None:
                return node, literal
    return None


def _scripted(src: Source, statements: list[Node]) -> tuple[Node, Literal | None] | None:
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
            promised = _promised_literal(src, unwrap(value)) if value is not None else None
            if promised is not None:
                sleeps.append(promised[0])
                returned = promised[1]
            elif value is not None:
                returned = _returned_value(src, node, names)
                if returned is None:
                    return None
        elif kind == "expression_statement" and node.named_children:
            expr = node.named_children[0]
            if _is_sleep(src, expr):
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
            or (expr.type == "unary_expression" and src.text(expr).startswith("void"))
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


def _handlers(
    src: Source, attributes: list[Node], functions: list[FunctionInfo]
) -> list[HandlerInfo]:
    by_name: dict[str, list[FunctionInfo]] = {}
    for function in functions:
        by_name.setdefault(function.name, []).append(function)
    found: list[HandlerInfo] = []
    for attribute in attributes:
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
            detail = truncate(src.text(value), 160)
        if kind is None:
            continue
        element, label = _element(src, attribute)
        found.append(
            HandlerInfo(
                path=src.path,
                attribute=name,
                element=element,
                label=label,
                line_start=src.first_line(attribute),
                line_end=src.last_line(attribute),
                quote=truncate(src.text(attribute), 200),
                kind=kind,
                detail=detail,
                target=target,
            )
        )
    return found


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
    src: Source, value: Node, by_name: dict[str, list[FunctionInfo]], line: int
) -> FunctionInfo | None:
    if value.type == "identifier":
        name = src.text(value)
    elif (
        value.type == "member_expression"
        and src.text(value.child_by_field_name("object")) == "this"
    ):
        name = src.text(value.child_by_field_name("property"))
    else:
        return None
    candidates = by_name.get(name, [])
    before = [c for c in candidates if c.line_start <= line]
    if before:
        return max(before, key=lambda c: c.line_start)
    return candidates[0] if candidates else None


def _element(src: Source, attribute: Node) -> tuple[str, str]:
    opening = attribute.parent
    if opening is None:
        return "element", ""
    name = src.text(opening.child_by_field_name("name")) or "element"
    parts: list[str] = []
    element = opening.parent if opening.type == "jsx_opening_element" else None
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
