"""The imports of a parsed source file, for the module reachability graph.

Python: `import a.b`, `from .x import y`, and `importlib.import_module` / `__import__` with a
literal name. JavaScript and TypeScript: `import ... from`, `export ... from`, `require()`,
`import()` and `import x = require()`. An import whose name is computed at run time is kept
with the literal prefix of its name (`import_module(f"plugins.{name}")` -> "plugins.").
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from tree_sitter import Node

from hulansiao.engines.repo_forensics.syntax import Source, descendants

_PY_DYNAMIC: Final = frozenset({"importlib.import_module", "import_module", "__import__"})
_Literal = Callable[[Source, Node | None], str | None]


@dataclass(frozen=True)
class ImportRef:
    """One import of a file.

    target: a Python module (leading dots for relative imports) or a JavaScript specifier.
    names: what a Python from-import takes from the module (submodules or attributes).
    computed: the name is built at run time; target holds its literal prefix.
    """

    target: str
    line: int
    names: tuple[str, ...] = ()
    computed: bool = False


def python_imports(src: Source) -> list[ImportRef]:
    refs: list[ImportRef] = []
    for node in descendants(src.tree.root_node):
        if node.type == "import_statement":
            for child in node.named_children:
                name = _aliased(child)
                if name is not None and name.type == "dotted_name":
                    refs.append(ImportRef(src.text(name), src.first_line(node)))
        elif node.type == "import_from_statement":
            module = node.child_by_field_name("module_name")
            if module is None:
                continue
            names = tuple(
                src.text(name)
                for child in node.children_by_field_name("name")
                if (name := _aliased(child)) is not None
            )
            target = "".join(src.text(module).split())
            refs.append(ImportRef(target, src.first_line(node), names))
        elif node.type == "call":
            function = node.child_by_field_name("function")
            if function is None or src.text(function) not in _PY_DYNAMIC:
                continue
            ref = _dynamic(src, node, _python_string)
            if ref is not None:
                refs.append(ref)
    return refs


def script_imports(src: Source) -> list[ImportRef]:
    refs: list[ImportRef] = []
    for node in descendants(src.tree.root_node):
        if node.type in ("import_statement", "export_statement"):
            source = node.child_by_field_name("source")
            if source is None:
                clause = next(
                    (c for c in node.named_children if c.type == "import_require_clause"), None
                )
                if clause is not None:
                    source = next((c for c in clause.named_children if c.type == "string"), None)
            literal = _script_string(src, source)
            if literal:
                refs.append(ImportRef(literal, src.first_line(node)))
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            if function is None:
                continue
            if function.type == "import" or (
                function.type == "identifier" and src.text(function) == "require"
            ):
                ref = _dynamic(src, node, _script_string)
                if ref is not None:
                    refs.append(ref)
    return refs


def _aliased(node: Node) -> Node | None:
    return node.child_by_field_name("name") if node.type == "aliased_import" else node


def _dynamic(src: Source, call: Node, literal_of: _Literal) -> ImportRef | None:
    arguments = call.child_by_field_name("arguments")
    first = arguments.named_children[0] if arguments is not None else None
    if first is None:
        return None
    literal = literal_of(src, first)
    if literal is not None:
        return ImportRef(literal, src.first_line(call)) if literal else None
    return ImportRef(_prefix(src, first, literal_of), src.first_line(call), computed=True)


def _python_string(src: Source, node: Node | None) -> str | None:
    """The value of a plain string literal (or adjacent ones); None for f-strings and
    expressions."""
    if node is not None and node.type == "concatenated_string":
        parts = [_python_string(src, part) for part in node.named_children]
        strings = [part for part in parts if part is not None]
        return "".join(strings) if len(strings) == len(parts) else None
    if node is None or node.type != "string":
        return None
    if any(child.type == "interpolation" for child in node.named_children):
        return None
    return "".join(src.text(c) for c in node.named_children if c.type == "string_content")


def _script_string(src: Source, node: Node | None) -> str | None:
    """The value of a string or substitution-free template literal; None otherwise."""
    if node is None or node.type not in ("string", "template_string"):
        return None
    if any(child.type == "template_substitution" for child in node.named_children):
        return None
    return "".join(src.text(c) for c in node.named_children if c.type == "string_fragment")


def _prefix(src: Source, node: Node, literal_of: _Literal) -> str:
    """The literal start of a computed name: `f"plugins.{name}"`, `"plugins." + name` and
    `` `./plugins/${name}` `` all give the prefix of the modules they may load."""
    following: list[Node] = []
    while node.type in ("binary_operator", "binary_expression"):
        operator = node.child_by_field_name("operator")
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if operator is None or src.text(operator) != "+" or left is None or right is None:
            return ""
        following.append(right)
        node = left  # `a + b + c` nests to the left, so the first term is the deepest
    prefix = ""
    for term in [node, *reversed(following)]:
        whole = literal_of(src, term)
        if whole is None:
            return prefix + _string_prefix(src, term, literal_of)
        prefix += whole
    return prefix


def _string_prefix(src: Source, node: Node, literal_of: _Literal) -> str:
    """The literal text before the first interpolation of a formatted string."""
    if node.type == "concatenated_string":
        prefix = ""
        for part in node.named_children:
            whole = literal_of(src, part)
            if whole is None:
                return prefix + _string_prefix(src, part, literal_of)
            prefix += whole
        return prefix
    if node.type not in ("string", "template_string"):
        return ""
    prefix = ""
    for child in node.named_children:
        if child.type == "string_start":
            continue
        if child.type not in ("string_content", "string_fragment", "escape_sequence"):
            break
        prefix += src.text(child)
    return prefix
