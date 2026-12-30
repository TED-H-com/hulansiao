"""Honest Python and JavaScript idioms whose bodies look like stubs.

A README may name such code without the report calling the claim fabricated, holding the score
at the fabrication floor or labelling the repository vaporware. Every repository here is
fictional and audited through the service, as a user would run it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.core.models import AuditReport, Basis, Finding, Verdict
from hulansiao.core.ports import FixedClock
from hulansiao.service.audit import AuditService
from hulansiao_testkit.repos import write_files

CLOCK = FixedClock(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))


def _audit(root: Path, files: dict[str, str]) -> AuditReport:
    write_files(root, files)
    return AuditService(clock=CLOCK).audit(str(root))


def _assert_not_accused(report: AuditReport) -> None:
    fabricated = Verdict.FABRICATED_OR_ANACHRONISM
    assert [f.title for f in report.findings if f.verdict is fabricated] == []
    assert report.score.floors == ()
    assert report.labels == ()


def _claims(report: AuditReport) -> list[Finding]:
    return [f for f in report.findings if f.detector == "repo.claims.readme"]


# --------------------------------------------------------------------------- abstract methods

QUILLFERN_CORE = '''\
"""Journal records and the storage interface."""

from __future__ import annotations


class Storage:
    """Where records are kept; backend packages provide the implementations."""

    def save(self, record: dict) -> None:
        raise NotImplementedError


class Journal:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        self.count = 0

    def append(self, record: dict) -> int:
        if not record.get("account") or "amount" not in record:
            raise ValueError("a record needs an account and an amount")
        self.storage.save(record)
        self.count += 1
        return self.count
'''
#: The test double is duck-typed: nothing in the repository subclasses Storage.
QUILLFERN_TESTS = """\
from quillfern.core import Journal


class MemoryStorage:
    def __init__(self):
        self.rows = []

    def save(self, record):
        self.rows.append(record)


def test_append_stores_the_record():
    store = MemoryStorage()
    assert Journal(store).append({"account": "cash", "amount": 12}) == 1
    assert store.rows == [{"account": "cash", "amount": 12}]
"""
QUILLFERN_OPENING = "Quillfern keeps an append-only journal of bookkeeping records for small shops."
BACKENDS = (
    "Storage backends such as `quillfern-s3` and `quillfern-sqlite` implement `Storage.save()`"
)
INTERFACE = (
    "`Storage` is the interface that the `quillfern-s3` and `quillfern-sqlite` packages implement"
)


def _quillfern(opening: str, architecture: str) -> dict[str, str]:
    return {
        "README.md": (
            f"# Quillfern\n\n{opening}\n\n## Architecture\n\n{architecture}"
            "- `Journal.append()` validates each record before it is stored\n\n"
            "## Installation\n\n    pip install quillfern quillfern-sqlite\n"
        ),
        "pyproject.toml": '[project]\nname = "quillfern"\nversion = "2.1.0"\n',
        "LICENSE": "MIT License\n\nCopyright (c) 2026 Quillfern contributors\n",
        "src/quillfern/__init__.py": (
            "from quillfern.core import Journal, Storage\n\n__all__ = ['Journal', 'Storage']\n"
        ),
        "src/quillfern/core.py": QUILLFERN_CORE,
        "tests/test_journal.py": QUILLFERN_TESTS,
    }


@pytest.mark.parametrize(
    ("opening", "architecture"),
    [
        (QUILLFERN_OPENING, f"- {BACKENDS}\n"),
        (QUILLFERN_OPENING, f"- {INTERFACE}\n"),
        (f"{QUILLFERN_OPENING}\n\n{BACKENDS}.", ""),
    ],
    ids=["feature-names-the-method", "feature-names-the-class", "headline-names-the-method"],
)
def test_an_interface_method_that_raises_not_implemented_is_not_fabricated(
    tmp_path: Path, opening: str, architecture: str
) -> None:
    report = _audit(tmp_path / "quillfern", _quillfern(opening, architecture))
    _assert_not_accused(report)
    # The stub stays visible for review, and the claim naming it stays unverified.
    stubs = [f.title for f in report.findings if f.detector == "repo.code.stub"]
    assert stubs == ["Storage.save raises a not-implemented error"]
    [storage] = [f for f in _claims(report) if "Storage" in f.claim.text]
    assert (storage.verdict, storage.basis) == (Verdict.UNVERIFIED_BOAST, Basis.PROBABILISTIC)


PELLMOOR_CORE = '''\
"""Transports deliver messages; plugin packages provide them."""


class Transport:
    def send(self, topic: str, body: bytes) -> None:
        raise NotImplementedError

    def receive(self, topic: str) -> bytes:
        raise NotImplementedError("transport plugins receive messages")
'''


def test_a_headline_about_an_interface_is_not_vaporware(tmp_path: Path) -> None:
    files = {
        "README.md": (
            "# Pellmoor\n\n"
            "Pellmoor's `Transport.send()` and `Transport.receive()` are implemented by plugin "
            "packages such as `pellmoor-http`.\n"
        ),
        "pyproject.toml": '[project]\nname = "pellmoor"\nversion = "1.4.0"\n',
        "pellmoor/__init__.py": "from pellmoor.core import Transport\n",
        "pellmoor/core.py": PELLMOOR_CORE,
    }
    report = _audit(tmp_path / "pellmoor", files)
    _assert_not_accused(report)
    [headline] = _claims(report)
    assert headline.verdict is Verdict.UNVERIFIED_BOAST


# --------------------------------------------------------------------------- generic functions

MARROWDOWN_NODES = """\
from dataclasses import dataclass


@dataclass(frozen=True)
class Heading:
    level: int
    text: str


@dataclass(frozen=True)
class Paragraph:
    text: str
"""
#: The base of a single-dispatch generic function raises for types nobody registered.
MARROWDOWN_RENDER = '''\
"""Rendering, one implementation per node type."""

import functools
from functools import singledispatch

from marrowdown.nodes import Heading, Paragraph


@singledispatch
def to_markdown(node: object) -> str:
    raise NotImplementedError(f"no Markdown renderer for {type(node).__name__}")


@to_markdown.register
def _(node: Heading) -> str:
    return "#" * node.level + " " + node.text


@to_markdown.register
def _(node: Paragraph) -> str:
    return " ".join(node.text.split())


@functools.singledispatch
def to_text(node: object) -> str:
    raise NotImplementedError(type(node).__name__)


@to_text.register
def _(node: Heading) -> str:
    return node.text.upper()


class HtmlWriter:
    @functools.singledispatchmethod
    def write(self, node: object) -> str:
        raise NotImplementedError(type(node).__name__)

    @write.register
    def _(self, node: Heading) -> str:
        return f"<h{node.level}>{node.text}</h{node.level}>"
'''
MARROWDOWN_FEATURES = (
    "- `to_markdown()` renders headings and paragraphs as Markdown text\n"
    "- `to_text()` renders the same nodes as plain text for terminals\n"
    "- `HtmlWriter.write()` renders a node as an HTML fragment\n"
)


@pytest.mark.parametrize(
    ("opening", "features"),
    [
        ("Marrowdown renders a small document tree as text for static sites.", MARROWDOWN_FEATURES),
        ("Marrowdown's `to_markdown()` renders a small document tree for static sites.", ""),
    ],
    ids=["features-name-them", "headline-names-one"],
)
def test_a_single_dispatch_generic_function_is_not_fabricated(
    tmp_path: Path, opening: str, features: str
) -> None:
    files = {
        "README.md": f"# Marrowdown\n\n{opening}\n\n## Features\n\n{features}",
        "pyproject.toml": (
            '[project]\nname = "marrowdown"\nversion = "1.2.0"\n\n'
            '[project.scripts]\nmarrowdown = "marrowdown.cli:main"\n'
        ),
        "marrowdown/__init__.py": "",
        "marrowdown/nodes.py": MARROWDOWN_NODES,
        "marrowdown/render.py": MARROWDOWN_RENDER,
        "marrowdown/cli.py": (
            "import sys\n\nfrom marrowdown.nodes import Paragraph\n"
            "from marrowdown.render import to_markdown\n\n\n"
            "def main() -> None:\n    print(to_markdown(Paragraph(' '.join(sys.argv[1:]))))\n"
        ),
        "tests/test_render.py": (
            "from marrowdown.nodes import Heading\nfrom marrowdown.render import to_markdown\n\n\n"
            "def test_heading():\n    assert to_markdown(Heading(2, 'Hi')) == '## Hi'\n"
        ),
    }
    report = _audit(tmp_path / "marrowdown", files)
    _assert_not_accused(report)
    assert [f.title for f in report.findings if f.detector == "repo.code.stub"] == []


# --------------------------------------------------------------------------- import fallbacks

LOOMWHISTLE_RUST = """\
use pyo3::prelude::*;

#[pyfunction]
fn fast_tokenize(line: &str) -> Vec<String> {
    line.split_whitespace().map(str::to_owned).collect()
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(fast_tokenize, m)?)
}
"""


@pytest.mark.parametrize(
    ("caught", "body"),
    [
        ("ImportError", 'raise NotImplementedError("build the extension first: maturin develop")'),
        ("ModuleNotFoundError", "raise NotImplementedError"),
        ("ImportError", "pass  # TODO: a pure-Python tokenizer"),
    ],
    ids=["not-implemented-with-a-message", "not-implemented", "todo"],
)
def test_an_import_fallback_does_not_make_an_extension_function_fabricated(
    tmp_path: Path, caught: str, body: str
) -> None:
    files = {
        "README.md": (
            "# Loomwhistle\n\nLoomwhistle reads server log lines and returns their tokens.\n\n"
            "## Features\n\n- `fast_tokenize()` splits a log line into typed tokens in Rust\n"
        ),
        "pyproject.toml": (
            '[build-system]\nrequires = ["maturin>=1.5"]\nbuild-backend = "maturin"\n\n'
            '[project]\nname = "loomwhistle"\nversion = "0.4.0"\n\n'
            '[tool.maturin]\npython-source = "python"\nmodule-name = "loomwhistle._native"\n'
        ),
        "Cargo.toml": '[package]\nname = "loomwhistle"\nversion = "0.4.0"\nedition = "2021"\n',
        "src/lib.rs": LOOMWHISTLE_RUST,
        "python/loomwhistle/__init__.py": (
            "try:\n    from loomwhistle._native import fast_tokenize\n"
            f"except {caught}:  # a source checkout without the compiled extension\n\n"
            f"    def fast_tokenize(line):\n        {body}\n"
        ),
        "tests/test_tokens.py": (
            "from loomwhistle import fast_tokenize\n\n\ndef test_split():\n"
            "    assert fast_tokenize('load 0.5') == ['load', '0.5']\n"
        ),
    }
    report = _audit(tmp_path / "loomwhistle", files)
    _assert_not_accused(report)
    assert [f.title for f in report.findings if f.detector == "repo.code.stub"] == []


# --------------------------------------------------------------------------- callable classes

#: A decorator class: the constructor keeps the rate, __call__ does the throttling.
GATEWREN_GATE = '''\
"""Call throttling."""

import functools
import time


class ThrottleGate:
    """Decorator that lets a function run at most `per_second` times a second."""

    def __init__(self, per_second: float) -> None:
        self.interval = 1.0 / per_second
        self.last = 0.0

    def __call__(self, fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            wait = self.last + self.interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            return fn(*args, **kwargs)

        return wrapper
'''
GATEWREN_TESTS = """\
import time

from gatewren.gate import ThrottleGate


def test_spacing():
    calls = []
    fn = ThrottleGate(per_second=50)(lambda: calls.append(time.monotonic()))
    fn()
    fn()
    assert calls[1] - calls[0] >= 0.019
"""
#: Here the constructor does the work: it reads the quota file into a table.
GATEWREN_QUOTAS = '''\
"""Quota files."""

from pathlib import Path


class QuotaTable:
    """The calls per second each service allows, read from a `service = rate` file."""

    def __init__(self, path: str) -> None:
        lines = Path(path).read_text().splitlines()
        pairs = (line.split("=", 1) for line in lines if "=" in line)
        self.rates = {name.strip(): float(rate) for name, rate in pairs}
'''
GATEWREN_README = (
    "# Gatewren\n\nGatewren keeps scripts that call rate-limited web services under their "
    "quota.\n\n## Features\n\n"
    "- `ThrottleGate` spaces out calls to a wrapped function so a quota is never exceeded\n"
    "- `QuotaTable` reads the calls per second each service allows from a quota file\n"
)


@pytest.mark.parametrize(
    ("named", "hook", "body"),
    [
        ("ThrottleGate", "reset", '"""Extension hook: subclasses may clear cached state."""'),
        ("ThrottleGate", "close", "pass"),
        ("QuotaTable", "refresh", "pass"),
    ],
    ids=["docstring-hook", "pass-hook", "constructor-does-the-work"],
)
def test_a_class_whose_special_methods_do_the_work_is_not_fabricated(
    tmp_path: Path, named: str, hook: str, body: str
) -> None:
    extra = f"\n    def {hook}(self) -> None:\n        {body}\n"
    files = {
        "README.md": GATEWREN_README,
        "LICENSE": "MIT License\n\nCopyright (c) 2026 Gatewren authors\n",
        "pyproject.toml": '[project]\nname = "gatewren"\nversion = "1.0.0"\n',
        "gatewren/__init__.py": (
            "from gatewren.gate import ThrottleGate\nfrom gatewren.quotas import QuotaTable\n\n"
            "__all__ = ['QuotaTable', 'ThrottleGate']\n"
        ),
        "gatewren/gate.py": GATEWREN_GATE + (extra if named == "ThrottleGate" else ""),
        "gatewren/quotas.py": GATEWREN_QUOTAS + (extra if named == "QuotaTable" else ""),
        "tests/test_gate.py": GATEWREN_TESTS,
    }
    report = _audit(tmp_path / "gatewren", files)
    _assert_not_accused(report)
    # The placeholder method stays visible for review, and the class counts as implemented.
    stubs = [f.title for f in report.findings if f.detector == "repo.code.stub"]
    assert [title.split(" ", 1)[0] for title in stubs] == [f"{named}.{hook}"]
    assert [f.verdict for f in _claims(report)] == [Verdict.VERIFIED, Verdict.VERIFIED]


# --------------------------------------------------------------------------- default callbacks

#: Callers pass their own onProgress; the exported default does nothing.
PARCELKITE_SEND = """\
export async function sendFile(url, file, options = {}) {
  const opts = { ...DEFAULT_OPTIONS, ...options };
  let sent = 0;
  while (sent < file.size) {
    const chunk = file.slice(sent, sent + opts.chunkSize);
    const res = await fetch(url, { method: "PUT", body: chunk });
    if (!res.ok) throw new Error(`upload failed with ${res.status}`);
    sent += chunk.size;
    opts.onProgress(sent, file.size);
  }
  return sent;
}
"""
PARCELKITE_TEST = """\
import { test } from "node:test";
import assert from "node:assert/strict";
import { DEFAULT_OPTIONS } from "../src/index.js";

test("default chunk size", () => {
  assert.equal(DEFAULT_OPTIONS.chunkSize, 1048576);
});
"""


@pytest.mark.parametrize(
    "callback",
    [
        "onProgress(sent, total) {}",
        "onProgress: (sent, total) => {}",
        "onProgress: function (sent, total) {}",
    ],
    ids=["method", "arrow", "function"],
)
def test_an_empty_default_callback_in_an_options_object_is_not_fabricated(
    tmp_path: Path, callback: str
) -> None:
    files = {
        "README.md": (
            "# parcelkite\n\nparcelkite uploads large files to a server in resumable chunks "
            "from the browser.\n\n## Features\n\n"
            "- `onProgress` reports the bytes sent after every chunk, for progress bars\n"
        ),
        "LICENSE": "MIT License\n\nCopyright (c) 2026 parcelkite authors\n",
        "package.json": (
            '{\n  "name": "parcelkite",\n  "version": "2.1.0",\n  "type": "module",\n'
            '  "main": "src/index.js",\n  "scripts": { "test": "node --test" }\n}\n'
        ),
        "src/index.js": (
            f"export const DEFAULT_OPTIONS = {{\n  chunkSize: 1 << 20,\n  {callback},\n}};\n\n"
            f"{PARCELKITE_SEND}"
        ),
        "test/index.test.js": PARCELKITE_TEST,
    }
    report = _audit(tmp_path / "parcelkite", files)
    _assert_not_accused(report)
    assert [f.title for f in report.findings if f.detector == "repo.code.stub"] == []
