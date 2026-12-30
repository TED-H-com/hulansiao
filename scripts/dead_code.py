"""Orphan-code gate: fail on unused functions, methods, classes, properties and imports.

Vulture also reports unused dataclass / pydantic fields and enum members, but those are read
through serialisation (JSON reports, API responses), so only callable code and imports count.
Framework hooks vulture cannot see are listed in scripts/vulture_allowlist.py.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Final

from vulture.core import Vulture

ROOT: Final = Path(__file__).resolve().parent.parent
CHECKED_TYPES: Final = frozenset(
    {"function", "method", "class", "property", "import", "unreachable_code"}
)
#: Functions registered on a typer / FastAPI `app` (or a typer sub-app) or an MCP `server` are
#: framework hooks.
FRAMEWORK_DECORATORS: Final = [
    "@app.*",
    "@history_app.*",
    "@cache_app.*",
    "@registry_app.*",
    "@server.tool",
]


def main() -> int:
    scanner = Vulture(verbose=False, ignore_decorators=FRAMEWORK_DECORATORS)
    scanner.scavenge(
        [str(ROOT / "src" / "hulansiao"), str(ROOT / "scripts" / "vulture_allowlist.py")]
    )
    orphans = [
        item for item in scanner.get_unused_code(min_confidence=60) if item.typ in CHECKED_TYPES
    ]
    for item in orphans:
        path = Path(item.filename).resolve().relative_to(ROOT)
        print(f"{path}:{item.first_lineno}: {item.message} ({item.confidence}% confidence)")
    print(f"dead-code gate: {len(orphans)} orphan(s)")
    return 1 if orphans else 0


if __name__ == "__main__":
    sys.exit(main())
