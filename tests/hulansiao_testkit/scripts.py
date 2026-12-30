"""Load a file of the repository's scripts/ directory as a module.

scripts/ is not on sys.path, so tests that call a script's functions load it from its file.
Type checkers resolve ``from scripts import build_site`` from the repository root, so tests
import a script that way under ``TYPE_CHECKING`` and call `load_script` at run time.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Final

SCRIPTS: Final = Path(__file__).resolve().parents[2] / "scripts"


def load_script(name: str) -> ModuleType:
    """Import scripts/<name>.py once per process (dataclasses need it in sys.modules)."""
    module_name = f"scripts.{name}"
    loaded = sys.modules.get(module_name)
    if loaded is not None:
        return loaded
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[module_name]
        raise
    return module
