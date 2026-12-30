"""Code-level findings: stubs, hard-coded data, simulated work and no-op UI handlers."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from hulansiao.core.limits import Limits
from hulansiao.core.models import (
    Basis,
    FileLinesAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Severity,
    Verdict,
)
from hulansiao.engines.repo_forensics.codeindex import build_index
from hulansiao.engines.repo_forensics.gitinfo import read_git_info
from hulansiao.engines.repo_forensics.smells import CAP_PER_DETECTOR, CodeFindings, code_findings
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.tree import walk_repo
from hulansiao_testkit.repos import git_available, make_repo, write_files

ORCHESTRATOR = '''\
"""Coordinates the agent fleet."""


class MultiAgentOrchestrator:
    def __init__(self, agents):
        self.agents = agents

    def dispatch(self, task):
        pass

    def replan(self, task):
        """Re-plan the task when an agent fails."""

    def evaluate(self, task):
        raise NotImplementedError("coming soon")

    def summary(self):
        # TODO: aggregate agent reports
        pass

    def size(self):
        return len(self.agents)
'''


def _run(root: Path, files: dict[str, str]) -> CodeFindings:
    write_files(root, files)
    return _audit(root)


def _audit(root: Path) -> CodeFindings:
    tree = walk_repo(root, Limits())
    snap = Snapshot(tree, read_git_info(root), date(2026, 12, 30), "demo")
    return code_findings(snap, build_index(tree, lambda: None))


def _titles(found: CodeFindings, detector: str = "") -> list[str]:
    return [f.title for f in found.findings if f.detector.startswith(detector)]


def _anchor(finding: Finding, index: int = 0) -> FileLinesAnchor:
    anchor = finding.evidence[index]
    assert isinstance(anchor, FileLinesAnchor)
    return anchor


def test_stub_methods_are_reported_with_anchors(tmp_path: Path) -> None:
    found = _run(tmp_path, {"src/fleet/orchestrator.py": ORCHESTRATOR})
    assert _titles(found) == [
        "MultiAgentOrchestrator.dispatch only contains pass",
        "MultiAgentOrchestrator.replan has a docstring but no code",
        "MultiAgentOrchestrator.evaluate raises a not-implemented error",
        "MultiAgentOrchestrator.summary is a TODO placeholder",
    ]
    dispatch = found.findings[0]
    assert dispatch.detector == "repo.code.stub"
    assert dispatch.tags == (FindingTag.STUB_CODE,)
    assert dispatch.verdict is Verdict.UNVERIFIED_BOAST
    assert dispatch.basis is Basis.DETERMINISTIC
    assert dispatch.confidence == 0.95
    assert dispatch.claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert dispatch.severity is Severity.LOW
    anchor = _anchor(dispatch)
    assert (anchor.path, anchor.line_start, anchor.line_end) == (
        "src/fleet/orchestrator.py",
        8,
        9,
    )
    assert anchor.quote == "def dispatch(self, task):\n        pass"
    assert anchor.commit is None  # not a git repository
    assert len(dispatch.evidence) == 1  # the marker line is visible in the quote
    assert dispatch.trace == {
        "symbol": "MultiAgentOrchestrator.dispatch",
        "kind": "pass",
        "language": "python",
        "lines": "8-9",
    }
    evaluate = found.findings[2]
    assert 'raises a not-implemented error (raise NotImplementedError("coming soon"))' in (
        evaluate.explanation
    )
    assert "As of 2026-12-30" in evaluate.explanation
    assert "Flagged for human review" in evaluate.explanation


def test_long_functions_add_an_anchor_for_the_deciding_line(tmp_path: Path) -> None:
    doc = "\n".join(f"    Step {n}: describe the planner in detail." for n in range(12))
    found = _run(tmp_path, {"src/plan.py": f'def plan(goal):\n    """\n{doc}\n    """\n    pass\n'})
    (finding,) = found.findings
    assert len(finding.evidence) == 2
    assert (_anchor(finding, 1).line_start, _anchor(finding, 1).quote) == (16, "pass")


@pytest.mark.skipif(not git_available(), reason="git is not installed")
def test_anchor_carries_the_commit_when_the_file_is_committed(tmp_path: Path) -> None:
    head = make_repo(tmp_path, {"src/fleet/orchestrator.py": ORCHESTRATOR})
    found = _audit(tmp_path)
    assert {_anchor(f).commit for f in found.findings} == {head}


def test_intentional_no_ops_are_exempt(tmp_path: Path) -> None:
    found = _run(
        tmp_path,
        {
            "src/app/hooks.py": (
                "import abc\nimport click\nimport logging\nfrom typing import Protocol\n\n"
                "class Store(Protocol):\n    def get(self, key): ...\n\n"
                "class Plugin(abc.ABC):\n    @abc.abstractmethod\n    def run(self): ...\n\n"
                "class Agent:\n    def act(self):\n        pass\n\n"
                "class Miner(Agent):\n    def act(self):\n        return 1\n\n"
                "class NullAgent:\n    def act(self):\n        pass\n\n"
                "class Quiet(logging.Handler):\n    def emit(self, record):\n        pass\n\n"
                "class Visitor:\n    def on_start(self):\n        pass\n"
                "    def __enter__(self):\n        pass\n\n"
                "class BaseStep:\n    def apply(self):\n        raise NotImplementedError\n\n"
                "class _Target:\n    def data(self, text):\n        pass\n\n"
                "@click.group()\ndef cli():\n    pass\n\n"
                "def noop(*args):\n    pass\n\n"
                "def _hook():\n    pass\n\n"
                "def ignore(_event, _context):\n    return None\n\n"
                "def flush():\n    pass  # no-op: writes are unbuffered\n\n"
                "try:\n    from fastlib import speedup\nexcept ImportError:\n"
                "    def speedup(data):\n        pass\n"
            ),
            "src/web/widgets.jsx": (
                "const local = () => {};\n"
                "export function Empty() { return null; }\n"
                "export class Panel extends Base { componentDidMount() {} }\n"
                "export class Card { constructor() {} }\n"
            ),
            "tests/test_core.py": "def test_later():\n    pass\n",
            "examples/demo.py": "def run():\n    pass\n",
            "src/web/setupTests.js": "export function polyfill() {}\n",
            "gen/api_pb2.py": "def call():\n    pass\n",
        },
    )
    assert found.findings == []


def test_single_dispatch_bases_are_exempt(tmp_path: Path) -> None:
    found = _run(
        tmp_path,
        {
            "src/render.py": (
                "import functools\nfrom functools import singledispatch, singledispatchmethod\n\n"
                "@singledispatch\ndef to_markdown(node):\n"
                "    raise NotImplementedError(type(node).__name__)\n\n"
                "@to_markdown.register\ndef _(node: int):\n    return str(node)\n\n"
                "@functools.singledispatch\ndef to_text(node):\n    pass\n\n"
                "class Writer:\n    @singledispatchmethod\n    def write(self, node):\n"
                "        raise NotImplementedError\n\n"
                "    @functools.singledispatchmethod\n    def close(self, node):\n"
                "        raise NotImplementedError\n\n"
                "def to_html(node):\n    raise NotImplementedError\n"
            ),
        },
    )
    assert _titles(found) == ["to_html raises a not-implemented error"]


def test_import_fallbacks_are_exempt_whatever_their_body(tmp_path: Path) -> None:
    found = _run(
        tmp_path,
        {
            "src/scanner/__init__.py": (
                "try:\n    from scanner._native import count, scan, tokenize\n"
                "except ImportError:  # the compiled extension was not built\n\n"
                "    def tokenize(line):\n"
                '        raise NotImplementedError("build the extension first")\n\n'
                "    def scan(data):\n        pass  # TODO: a pure-Python scanner\n\n"
                "    def count(data):\n        pass\n\n\n"
                "def measure(data):\n    raise NotImplementedError\n"
            ),
        },
    )
    assert _titles(found) == ["measure raises a not-implemented error"]


def test_empty_default_callbacks_in_options_objects_are_exempt(tmp_path: Path) -> None:
    found = _run(
        tmp_path,
        {
            "src/upload.js": (
                "export const DEFAULTS = {\n"
                "  chunkSize: 1 << 20,\n"
                "  onProgress(sent, total) {},\n"
                "  onError: (error) => {},\n"
                "  onDone: function () { return; },\n"
                "  upload(file) {},\n"
                "};\n\n"
                "export const onRequest = (context) => {};\n"
                "export function onConnect(socket) {}\n"
            ),
        },
    )
    # Only the callbacks of the options object are defaults that callers replace.
    assert sorted(_titles(found)) == [
        "onConnect has an empty body",
        "onRequest has an empty body",
        "upload has an empty body",
    ]


def test_unresolved_hooks_are_still_stubs(tmp_path: Path) -> None:
    found = _run(
        tmp_path,
        {
            "src/core.py": (
                "class Agent:\n    def act(self):\n        pass\n\n"
                "class Worker(Agent):\n    def plan(self):\n        pass\n"
                "    def act(self):\n        pass\n"
            ),
            "src/web/api.js": (
                "export function deploy(config) {}\n"
                "export class Engine { run(task) { throw new Error('Not implemented'); } }\n"
                "function later() {\n  // TODO: schedule\n}\n"
            ),
        },
    )
    assert sorted(_titles(found)) == [
        "Agent.act only contains pass",
        "Engine.run raises a not-implemented error",
        "Worker.act only contains pass",
        "Worker.plan only contains pass",
        "deploy has an empty body",
        "later is a TODO placeholder",
    ]


def test_hard_coded_records_with_ignored_inputs(tmp_path: Path) -> None:
    found = _run(
        tmp_path,
        {
            "src/insights.py": (
                "def fetch_leads(region):\n"
                "    return [\n"
                '        {"name": "Ada", "company": "Quillfeather", "score": 91},\n'
                '        {"name": "Bo", "company": "Brambleford", "score": 87},\n'
                "    ]\n\n"
                "def predict_churn():\n"
                '    return {"churn": 0.02, "confidence": 0.97, "segment": "all"}\n\n'
                "def default_settings(region):\n"
                '    return {"a": 1, "b": 2, "c": 3}\n\n'
                "def to_row(record):\n"
                '    return {"a": 1, "b": 2, "c": 3}\n\n'
                "def fetch_count(region):\n"
                "    return 3\n"
            ),
            "src/mock_api.py": (
                'def fetch_users(team):\n    return [{"id": 1}, {"id": 2}, {"id": 3}]\n'
            ),
        },
    )
    fake = [f for f in found.findings if f.detector == "repo.code.fake_data"]
    assert [f.title for f in fake] == [
        "fetch_leads returns hard-coded records",
        "predict_churn returns hard-coded records",
    ]
    leads, churn = fake
    assert leads.basis is Basis.DETERMINISTIC
    assert leads.confidence == 0.9
    assert leads.tags == (FindingTag.FAKE_DATA,)
    assert "takes region but returns the literal written at lines 2-5" in leads.explanation
    assert "(fields name, company, score)" in leads.explanation
    assert [(_anchor(leads, i).line_start, _anchor(leads, i).line_end) for i in (0, 1)] == [
        (1, 1),
        (2, 5),
    ]
    assert churn.basis is Basis.PROBABILISTIC
    assert churn.confidence == 0.7
    assert len(churn.evidence) == 2


def test_simulated_work(tmp_path: Path) -> None:
    found = _run(
        tmp_path,
        {
            "src/engine.py": (
                "import time, asyncio\n\n"
                "def analyze_market(ticker):\n"
                "    time.sleep(2)\n"
                '    print("Analyzing", ticker)\n'
                '    return {"ticker": "ACME", "score": 0.93, "trend": "up"}\n\n'
                "async def train(model):\n"
                "    for epoch in range(10):\n"
                "        await asyncio.sleep(0.5)\n"
                '        print(f"epoch {epoch}")\n\n'
                "def wait_ready():\n"
                "    time.sleep(1)\n"
                "    return True\n\n"
                "def simulate_load():\n"
                "    time.sleep(1)\n"
                '    return {"a": 1, "b": 2, "c": 3}\n'
            ),
            "src/web/metrics.js": (
                "export const fetchMetrics = async (range) => {\n"
                "  await sleep(1500);\n"
                "  return { latency: 12, throughput: 9000, uptime: 99.99 };\n"
                "};\n"
            ),
        },
    )
    simulated = {f.title: f for f in found.findings if f.detector == "repo.code.simulated_work"}
    assert set(simulated) == {
        "analyze_market waits, then returns a hard-coded result",
        "train only waits and prints progress",
        "fetchMetrics waits, then returns a hard-coded result",
    }
    market = simulated["analyze_market waits, then returns a hard-coded result"]
    assert market.basis is Basis.DETERMINISTIC
    assert market.confidence == 0.9
    assert market.tags == (FindingTag.SIMULATED_WORK, FindingTag.FAKE_DATA)
    assert "waits with `time.sleep(2)` (line 4)" in market.explanation
    assert [(_anchor(market, i).line_start, _anchor(market, i).line_end) for i in (0,)] == [(3, 6)]
    train = simulated["train only waits and prints progress"]
    assert train.basis is Basis.PROBABILISTIC
    assert train.tags == (FindingTag.SIMULATED_WORK,)


def test_noop_handlers(tmp_path: Path) -> None:
    found = _run(
        tmp_path,
        {
            "web/src/App.jsx": (
                "function handleSubmit(event) {\n"
                "  event.preventDefault();\n"
                '  console.log("submitted", event);\n'
                "}\n\n"
                "export default function App() {\n"
                "  return (\n"
                "    <main>\n"
                "      <button onClick={() => {}}>Deploy agents</button>\n"
                "      <form onSubmit={handleSubmit}><input /></form>\n"
                "      <input value={1} onChange={() => {}} readOnly />\n"
                '      <input onChange={(e) => console.log(e.target.value)} aria-label="Name" />\n'
                "    </main>\n"
                "  );\n"
                "}\n"
            ),
        },
    )
    assert _titles(found) == [
        'onClick handler of <button> does nothing ("Deploy agents")',
        "onSubmit handler of <form> only logs to the console",
        'onChange handler of <input> only logs to the console ("Name")',
    ]
    deploy, submit, _ = found.findings
    assert deploy.detector == "repo.ui.noop_handler"
    assert deploy.tags == (FindingTag.NOOP_HANDLER,)
    assert deploy.basis is Basis.DETERMINISTIC
    assert deploy.claim.text == 'The "Deploy agents" <button> control does something when used'
    first = _anchor(deploy)
    assert (first.path, first.line_start, first.quote) == (
        "web/src/App.jsx",
        9,
        "onClick={() => {}}",
    )
    assert [(_anchor(submit, i).line_start, _anchor(submit, i).line_end) for i in (0, 1)] == [
        (10, 10),
        (1, 4),
    ]
    assert submit.trace["target"] == "handleSubmit"
    # handleSubmit is reported as a handler, not a second time as a stub function.
    assert not any(f.detector == "repo.code.stub" for f in found.findings)


def test_findings_are_capped_per_detector(tmp_path: Path) -> None:
    body = "".join(f"def step_{n:02d}(x):\n    pass\n\n" for n in range(CAP_PER_DETECTOR + 5))
    found = _run(tmp_path, {"src/steps.py": body})
    assert len(found.findings) == CAP_PER_DETECTOR
    assert found.findings[0].title == "step_00 only contains pass"
    assert found.notices == [
        (
            f"{CAP_PER_DETECTOR + 5} stub functions were found; the first {CAP_PER_DETECTOR} by "
            "path are reported."
        )
    ]
