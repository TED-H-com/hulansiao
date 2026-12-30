"""Licence gate: no GPL, AGPL or LGPL package among hulansiao's runtime dependencies.

The runtime closure comes from the lock file (`uv export --frozen --no-dev`), each licence from
the installed package's metadata: License-Expression, else License, else the trove classifiers.
Packages that are only installed on other platforms (Windows, Pyodide) cannot be read here;
PLATFORM_ONLY lists them with the licence their PyPI metadata declares, reviewed by hand. A new
package that is neither installed nor reviewed fails the gate, so nothing passes unchecked.

Usage: uv run --frozen python scripts/license_check.py [--verbose]
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]

#: Reviewed licences of runtime dependencies installed only on other platforms.
PLATFORM_ONLY: Final = {
    "colorama": "BSD-3-Clause",  # Windows (click)
    "pywin32": "PSF-2.0",  # Windows (mcp)
    "httpx2-jsfetch": "BSD-3-Clause",  # Pyodide (httpx2)
}

COPYLEFT: Final = re.compile(
    r"\b(?:A|L)?GPL|GNU (?:Affero |Lesser |Library )?General Public", re.IGNORECASE
)
REQUIREMENT: Final = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==")


@dataclass(frozen=True)
class Licence:
    package: str
    text: str
    source: str

    @property
    def copyleft(self) -> bool:
        return bool(COPYLEFT.search(self.text))


def runtime_packages(export: str) -> list[str]:
    """Package names from `uv export` output (requirements format, markers ignored)."""
    names = []
    for line in export.splitlines():
        match = REQUIREMENT.match(line.strip())
        if match:
            names.append(match.group(1).lower().replace("_", "-"))
    return sorted(set(names))


def declared(package: str, meta: metadata.PackageMetadata) -> Licence | None:
    expression = (meta.get("License-Expression") or "").strip()
    if expression:
        return Licence(package, expression, "License-Expression")
    text = (meta.get("License") or "").strip()
    if text:
        return Licence(package, text.splitlines()[0][:120], "License")
    classifiers = [
        c.split("::")[-1].strip()
        for c in meta.get_all("Classifier") or []
        if c.startswith("License ::")
    ]
    if classifiers:
        return Licence(package, "; ".join(classifiers), "classifier")
    return None


def licence_of(package: str) -> Licence | str:
    """The package's licence, or why it could not be determined."""
    try:
        meta = metadata.metadata(package)
    except metadata.PackageNotFoundError:
        if package in PLATFORM_ONLY:
            return Licence(package, PLATFORM_ONLY[package], "reviewed (other platforms only)")
        return "not installed here and not in PLATFORM_ONLY"
    found = declared(package, meta)
    return found if found is not None else "no licence in its metadata"


def problems(packages: Iterable[str], *, verbose: bool) -> list[str]:
    found = []
    for package in packages:
        result = licence_of(package)
        if isinstance(result, str):
            found.append(f"{package}: {result}")
        elif result.copyleft:
            found.append(f"{package}: copyleft licence {result.text!r} ({result.source})")
        elif verbose:
            print(f"ok  {package}: {result.text} ({result.source})")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--verbose", action="store_true", help="print every package's licence")
    args = parser.parse_args(argv)
    export = subprocess.run(
        ["uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    packages = runtime_packages(export)
    found = problems(packages, verbose=args.verbose)
    for problem in found:
        print(f"licence gate: {problem}", file=sys.stderr)
    if found:
        return 1
    noun = "package" if len(packages) == 1 else "packages"
    print(f"licence gate: {len(packages)} runtime {noun}, no GPL, AGPL or LGPL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
