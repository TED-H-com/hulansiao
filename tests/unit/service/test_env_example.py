"""Every setting the code reads from the environment is documented in .env.example."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NAME = re.compile(
    r"""["']((?:HULANSIAO_[A-Z0-9_]*[A-Z0-9])|[A-Z_]+_API_KEY|COFACTS_APP_(?:ID|SECRET)|OLLAMA_HOST)["']"""
)


def test_env_example_lists_every_variable_the_code_reads() -> None:
    documented = set(re.findall(r"(?m)^([A-Z][A-Z0-9_]*)=", (ROOT / ".env.example").read_text()))
    used = {
        name
        for path in (ROOT / "src" / "hulansiao").rglob("*.py")
        for name in NAME.findall(path.read_text("utf-8"))
    }
    assert used, "expected the code to read some settings"
    assert used <= documented, f"missing from .env.example: {sorted(used - documented)}"
