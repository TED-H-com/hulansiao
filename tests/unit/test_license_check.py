"""scripts/license_check.py: the licence gate over the runtime dependency closure."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from email.message import Message
from importlib import metadata
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "license_check.py"

EXPORT = """\
-e .
annotated-types==0.7.0 \\
    # via pydantic
colorama==0.4.6 ; sys_platform == 'win32' \\
    # via click
PyYAML==6.0.3
typing_extensions==4.15.0
    # via pydantic
"""


@pytest.fixture(scope="module")
def gate() -> Iterator[ModuleType]:
    spec = importlib.util.spec_from_file_location("license_check", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        del sys.modules[spec.name]


def meta(**headers: str | list[str]) -> Message:
    message = Message()
    for name, value in headers.items():
        for item in value if isinstance(value, list) else [value]:
            message[name.replace("_", "-")] = item
    return message


def installed(monkeypatch: pytest.MonkeyPatch, gate: ModuleType, **packages: Message) -> None:
    """Only `packages` are installed, as far as the gate can tell."""

    def lookup(name: str) -> Message:
        if name not in packages:
            raise metadata.PackageNotFoundError(name)
        return packages[name]

    monkeypatch.setattr(
        gate,
        "metadata",
        SimpleNamespace(metadata=lookup, PackageNotFoundError=metadata.PackageNotFoundError),
    )


def test_the_closure_is_every_pinned_requirement_normalised(gate: ModuleType) -> None:
    assert gate.runtime_packages(EXPORT) == [
        "annotated-types",
        "colorama",
        "pyyaml",
        "typing-extensions",
    ]


def test_the_licence_expression_wins_then_the_license_field_then_classifiers(
    gate: ModuleType,
) -> None:
    both = meta(License_Expression="MIT", License="BSD", Classifier="License :: Other")
    assert gate.declared("a", both).text == "MIT"
    assert gate.declared("a", both).source == "License-Expression"
    text = gate.declared("b", meta(License="Apache License 2.0\n\nlong text follows"))
    assert (text.text, text.source) == ("Apache License 2.0", "License")
    classifiers = meta(
        Classifier=[
            "Programming Language :: Python",
            "License :: OSI Approved :: BSD License",
            "License :: OSI Approved :: MIT License",
        ]
    )
    found = gate.declared("c", classifiers)
    assert (found.text, found.source) == ("BSD License; MIT License", "classifier")
    assert gate.declared("d", meta(Summary="no licence")) is None


@pytest.mark.parametrize(
    "text",
    [
        "GPL-3.0-or-later",
        "LGPL-2.1-only",
        "AGPL-3.0",
        "GNU Lesser General Public License v3 (LGPLv3)",
        "GNU Affero General Public License v3",
        "MPL-2.0 OR GPL-2.0-or-later",
    ],
)
def test_copyleft_licences_are_recognised(gate: ModuleType, text: str) -> None:
    assert gate.Licence("pkg", text, "License-Expression").copyleft


@pytest.mark.parametrize(
    "text", ["MIT", "BSD-3-Clause", "Apache-2.0", "MPL-2.0", "PSF-2.0", "ISC", "MIT-CMU"]
)
def test_permissive_licences_pass(gate: ModuleType, text: str) -> None:
    assert not gate.Licence("pkg", text, "License-Expression").copyleft


def test_packages_only_installed_elsewhere_need_a_reviewed_entry(
    monkeypatch: pytest.MonkeyPatch, gate: ModuleType
) -> None:
    installed(monkeypatch, gate)
    reviewed = gate.licence_of("colorama")
    assert (reviewed.text, reviewed.source) == ("BSD-3-Clause", "reviewed (other platforms only)")
    assert gate.licence_of("brand-new-dep") == "not installed here and not in PLATFORM_ONLY"


def test_every_problem_is_reported_and_clean_packages_stay_quiet(
    monkeypatch: pytest.MonkeyPatch, gate: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    installed(
        monkeypatch,
        gate,
        fine=meta(License_Expression="Apache-2.0"),
        viral=meta(Classifier="License :: OSI Approved :: GNU General Public License v3 (GPLv3)"),
        silent=meta(Summary="nothing about licences"),
    )
    found = gate.problems(["fine", "viral", "silent", "unknown"], verbose=False)
    assert found == [
        "viral: copyleft licence 'GNU General Public License v3 (GPLv3)' (classifier)",
        "silent: no licence in its metadata",
        "unknown: not installed here and not in PLATFORM_ONLY",
    ]
    assert capsys.readouterr().out == ""
    assert gate.problems(["fine"], verbose=True) == []
    assert capsys.readouterr().out == "ok  fine: Apache-2.0 (License-Expression)\n"


def test_main_fails_on_a_copyleft_dependency_and_passes_a_clean_closure(
    monkeypatch: pytest.MonkeyPatch, gate: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    exports = iter(["fine==1.0\nviral==2.0\n", "fine==1.0\n"])
    calls: list[list[str]] = []

    def run(command: list[str], **_: object) -> SimpleNamespace:
        calls.append(command)
        return SimpleNamespace(stdout=next(exports))

    monkeypatch.setattr(gate, "subprocess", SimpleNamespace(run=run))
    installed(
        monkeypatch,
        gate,
        fine=meta(License_Expression="MIT"),
        viral=meta(License_Expression="AGPL-3.0-only"),
    )
    assert gate.main([]) == 1
    assert "licence gate: viral: copyleft licence 'AGPL-3.0-only'" in capsys.readouterr().err
    assert gate.main([]) == 0
    assert capsys.readouterr().out == "licence gate: 1 runtime package, no GPL, AGPL or LGPL\n"
    assert calls[0][:2] == ["uv", "export"]
    assert {"--frozen", "--no-dev"} <= set(calls[0])
