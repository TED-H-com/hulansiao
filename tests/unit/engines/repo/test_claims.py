"""README claim grounding: claims backed by implemented, reachable code, and vaporware."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hulansiao.core.limits import Limits
from hulansiao.core.models import (
    Basis,
    EngineId,
    FileLinesAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    ReportLabel,
    Severity,
    Verdict,
)
from hulansiao.core.ports import FixedClock
from hulansiao.core.router import route
from hulansiao.engines.base import EngineContext
from hulansiao.engines.repo_forensics import RepoEngine
from hulansiao.engines.repo_forensics.claims import (
    CAP_CLAIMS,
    CONCEPTS,
    DEAD_CONFIDENCE,
    DISCLOSED_FACTOR,
    FABRICATED_CONFIDENCE,
    GROUNDED_CONFIDENCE,
    NAMED_GROUNDED_CONFIDENCE,
    PROVEN_HOLLOW_CONFIDENCE,
    VAPORWARE_CONFIDENCE,
    ClaimFindings,
    claim_findings,
    content_stems,
    name_words,
    stem,
)
from hulansiao.engines.repo_forensics.codeindex import build_index
from hulansiao.engines.repo_forensics.gitinfo import read_git_info
from hulansiao.engines.repo_forensics.reach import reach_findings
from hulansiao.engines.repo_forensics.smells import code_findings
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.tree import walk_repo
from hulansiao_testkit.repos import write_files

CLOCK = FixedClock(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
PYPROJECT = (
    '[project]\nname = "ozzlewick"\nversion = "0.1.0"\n\n'
    '[project.scripts]\nozzlewick = "ozzlewick.cli:main"\n'
)
INTRO = (
    "Ozzlewick orchestrates a swarm of autonomous AI agents that analyze markets, plan trades\n"
    "and dispatch work across your cluster.\n"
)
README = (
    "# Ozzlewick: Enterprise Multi-Agent Engine\n\n"
    f"{INTRO}\n"
    "## Features\n\n"
    "- Multi-agent orchestration: `Orchestrator.dispatch()` routes every task to the best agent\n"
    "- Market analysis that predicts price moves for any ticker\n"
    "- Self-healing workers that scale to thousands of nodes\n\n"
    "## Installation\n\n"
    "    pip install ozzlewick\n"
)
#: README lines: 1 title, 3-4 opening paragraph, 8-10 feature bullets.
TITLE, OPENING, DISPATCH, MARKET = 1, 3, 8, 9
VAPOR = {
    "README.md": README,
    "pyproject.toml": PYPROJECT,
    "ozzlewick/__init__.py": '__version__ = "0.1.0"\n',
    "ozzlewick/cli.py": (
        "from ozzlewick.market import analyze_market\n\n\n"
        "def main():\n    print(analyze_market('BRMB'))\n"
    ),
    "ozzlewick/market.py": (
        "def analyze_market(ticker):\n"
        '    return {"ticker": "BRMB", "signal": "buy", "confidence": 0.97}\n'
    ),
    "ozzlewick/agents/__init__.py": "",
    "ozzlewick/agents/orchestrator.py": (
        "class Orchestrator:\n    def dispatch(self, task):\n        pass\n\n"
        "    def plan(self, goal):\n        raise NotImplementedError\n"
    ),
}
LEDGER = "def reconcile_ledgers(bank, books):\n    return [row for row in bank if row in books]\n"
REAL = {
    **VAPOR,
    "ozzlewick/cli.py": (
        "from ozzlewick.agents.orchestrator import Orchestrator\n"
        "from ozzlewick.market import analyze_market\n\n\n"
        "def main():\n    print(analyze_market('BRMB', [1.0, 2.0]), Orchestrator([]))\n"
    ),
    "ozzlewick/market.py": (
        "import statistics\n\n\ndef analyze_market(ticker, prices):\n"
        "    mean = statistics.fmean(prices)\n    return {'ticker': ticker, 'mean': mean}\n"
    ),
    "ozzlewick/agents/orchestrator.py": (
        "import openai\n\n\nclass Orchestrator:\n    def __init__(self, agents):\n"
        "        self.agents = agents\n\n    def dispatch(self, task):\n"
        "        best = max(self.agents, key=lambda a: a.score(task))\n"
        "        return best.run(task)\n\n    def plan(self, goal):\n"
        "        return [step for step in goal.split(';') if step]\n"
    ),
}


def _claims(root: Path, files: dict[str, str]) -> ClaimFindings:
    write_files(root, files)
    tree = walk_repo(root, Limits())
    snap = Snapshot(tree, read_git_info(root), date(2026, 12, 30), root.name)
    index = build_index(tree, lambda: None)
    return claim_findings(snap, index, code_findings(snap, index), reach_findings(snap, index))


def _line(finding: Finding) -> int:
    anchor = finding.claim.anchors[0]
    assert isinstance(anchor, FileLinesAnchor)
    assert anchor.path == "README.md"
    return anchor.line_start


def _spans(finding: Finding) -> list[tuple[str, int, int]]:
    spans = []
    for anchor in finding.evidence:
        assert isinstance(anchor, FileLinesAnchor)
        spans.append((anchor.path, anchor.line_start, anchor.line_end))
    return spans


def _by_line(result: ClaimFindings) -> dict[int, Finding]:
    return {_line(f): f for f in result.findings if f.detector == "repo.claims.readme"}


def _summary(result: ClaimFindings) -> Finding | None:
    return next((f for f in result.findings if f.detector == "repo.claims.vaporware"), None)


def _check_rules(result: ClaimFindings) -> None:
    for finding in result.findings:
        assert finding.engine is EngineId.REPO
        assert finding.evidence
        assert _spans(finding)[0][0] == "README.md"
        if finding.basis is Basis.PROBABILISTIC:
            assert finding.confidence <= 0.85


def test_unbacked_headline_is_labelled_vaporware(tmp_path: Path) -> None:
    result = _claims(tmp_path / "ozzlewick", VAPOR)
    _check_rules(result)
    assert result.labels == (ReportLabel.VAPORWARE,)
    assert (result.read, result.checked) == (5, 4)
    by_line = _by_line(result)
    assert sorted(by_line) == [TITLE, OPENING, DISPATCH, MARKET]
    for line in (TITLE, OPENING):
        finding = by_line[line]
        assert finding.verdict is Verdict.UNVERIFIED_BOAST
        assert finding.basis is Basis.PROBABILISTIC
        assert finding.claim.impact is ImpactTier.CORE_THESIS
        assert finding.severity is Severity.MEDIUM
        assert finding.confidence == PROVEN_HOLLOW_CONFIDENCE
        expected = {FindingTag.CAPABILITY_MISMATCH, FindingTag.STUB_CODE, FindingTag.DEAD_MODULE}
        assert expected <= set(finding.tags)
    title = by_line[TITLE]
    assert (
        title.title
        == 'README claim not backed by working code: "Ozzlewick: Enterprise Multi-Agent Engine"'
    )
    assert (
        "Code for agents is not implemented: no method of Orchestrator is implemented "
        "(ozzlewick/agents/orchestrator.py:1; no entry point reaches it); Orchestrator.dispatch "
        "only contains pass (ozzlewick/agents/orchestrator.py:2; no entry point reaches it)"
    ) in title.explanation
    assert title.explanation.startswith(
        'As of 2026-12-30, README.md:1 says "Ozzlewick: Enterprise Multi-Agent Engine".'
    )
    assert _spans(title)[:3] == [
        ("README.md", 1, 1),
        ("ozzlewick/agents/orchestrator.py", 1, 1),
        ("ozzlewick/agents/orchestrator.py", 2, 3),
    ]
    opening = by_line[OPENING]
    assert _spans(opening)[0] == ("README.md", 3, 4)
    assert FindingTag.FAKE_DATA in opening.tags
    assert "Orchestrator.dispatch (above)" in opening.explanation
    assert (
        "analyze_market returns hard-coded records (ozzlewick/market.py:1)" in opening.explanation
    )
    # Missing AI code is context next to the hollow agents, never a reason on its own.
    assert "No code for AI or machine-learning models was found" in opening.explanation


def test_readme_crediting_a_stub_by_name_is_fabricated(tmp_path: Path) -> None:
    result = _claims(tmp_path / "ozzlewick", VAPOR)
    finding = _by_line(result)[DISPATCH]
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.confidence == FABRICATED_CONFIDENCE
    assert finding.claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert finding.severity is Severity.HIGH
    assert finding.title == "README credits Orchestrator.dispatch(), which is not implemented"
    assert _spans(finding)[:2] == [
        ("README.md", DISPATCH, DISPATCH),
        ("ozzlewick/agents/orchestrator.py", 2, 3),
    ]
    assert finding.explanation.count("Orchestrator.dispatch only contains pass") == 1
    assert "Flag for human review." in finding.explanation
    market = _by_line(result)[MARKET]
    assert market.verdict is Verdict.UNVERIFIED_BOAST
    assert market.severity is Severity.LOW
    assert FindingTag.FAKE_DATA in market.tags


def test_vaporware_summary_finding(tmp_path: Path) -> None:
    summary = _summary(_claims(tmp_path / "ozzlewick", VAPOR))
    assert summary is not None
    assert summary.title == "README headline claims are not backed by working code"
    assert summary.tags == (FindingTag.VAPORWARE, FindingTag.CAPABILITY_MISMATCH)
    assert summary.verdict is Verdict.UNVERIFIED_BOAST
    assert summary.basis is Basis.PROBABILISTIC
    assert summary.confidence == VAPORWARE_CONFIDENCE
    assert summary.claim.impact is ImpactTier.CORE_THESIS
    assert (
        "As of 2026-12-30, none of the 2 headline claims checked in README.md is backed by "
        "working code"
    ) in summary.explanation
    assert "None of the 2 feature claims checked is backed either." in summary.explanation
    assert _spans(summary)[:3] == [
        ("README.md", 1, 1),
        ("README.md", 3, 4),
        ("ozzlewick/agents/orchestrator.py", 1, 1),
    ]


def test_implemented_reachable_code_verifies_claims(tmp_path: Path) -> None:
    result = _claims(tmp_path / "ozzlewick", REAL)
    _check_rules(result)
    assert result.labels == ()
    assert [(_line(f), f.verdict, f.confidence) for f in result.findings] == [
        (TITLE, Verdict.VERIFIED, GROUNDED_CONFIDENCE),
        (OPENING, Verdict.VERIFIED, GROUNDED_CONFIDENCE),
        (DISPATCH, Verdict.VERIFIED, NAMED_GROUNDED_CONFIDENCE),
    ]
    for finding in result.findings:
        assert finding.severity is Severity.INFO
        assert finding.basis is Basis.PROBABILISTIC
        assert finding.tags == ()
        assert finding.title.startswith("README claim matches implemented code: ")
    assert (
        "`Orchestrator.dispatch()` is implemented: Orchestrator.dispatch "
        "(ozzlewick/agents/orchestrator.py:8)."
    ) in result.findings[2].explanation
    assert "imports openai (ozzlewick/agents/orchestrator.py:1)" in result.findings[0].explanation
    # A feature sentence that merely shares words with some function is not reported.
    assert MARKET not in {_line(f) for f in result.findings}


def test_one_backed_headline_claim_prevents_the_label(tmp_path: Path) -> None:
    files = {
        **VAPOR,
        "README.md": README.replace(
            INTRO, f"{INTRO}\nOzzlewick reconciles bank ledgers nightly.\n"
        ),
        "ozzlewick/ledger.py": LEDGER,
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert result.labels == ()
    assert _summary(result) is None
    by_line = _by_line(result)
    assert by_line[TITLE].verdict is Verdict.UNVERIFIED_BOAST
    assert by_line[6].verdict is Verdict.VERIFIED


def test_missing_capability_alone_is_not_a_finding(tmp_path: Path) -> None:
    files = {
        "README.md": (
            "# Ozzlewick: AI-Powered Ledger Reconciliation\n\n"
            "Ozzlewick uses machine learning to reconcile bank ledgers.\n"
        ),
        "ozzlewick/__init__.py": "",
        "ozzlewick/ledger.py": LEDGER,
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert (result.read, result.checked) == (2, 0)
    assert result.findings == []
    assert result.labels == ()


def test_code_no_entry_point_reaches_does_not_back_a_claim(tmp_path: Path) -> None:
    files = {
        "README.md": "# Ozzlewick: Multi-Agent Ledger Engine\n",
        "pyproject.toml": PYPROJECT,
        "ozzlewick/__init__.py": "",
        "ozzlewick/cli.py": "import sys\n\n\ndef main():\n    print(len(sys.argv))\n",
        "ozzlewick/agents/__init__.py": "",
        "ozzlewick/agents/planner.py": (
            "class AgentPlanner:\n    def plan(self, goal):\n"
            "        return [step for step in goal.split(';') if step]\n"
        ),
    }
    result = _claims(tmp_path / "ozzlewick", files)
    finding = _by_line(result)[TITLE]
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.confidence == DEAD_CONFIDENCE
    assert FindingTag.DEAD_MODULE in finding.tags
    assert (
        "Code for agents is implemented only in modules that no entry point reaches: "
        "AgentPlanner (ozzlewick/agents/planner.py:1; no entry point reaches it)"
    ) in finding.explanation
    assert result.labels == (ReportLabel.VAPORWARE,)


def _agent(task: str) -> str:
    return (
        "from openai import OpenAI\n\n\ndef reply(ticket):\n"
        f"    return OpenAI().responses.create(model='m', input=f'{task}: {{ticket}}')\n"
    )


#: An honest agent team: the console script loads every module of the agents package, found
#: at run time with pkgutil, and each agent calls a model.
PLUGINS = {
    "README.md": (
        "# Ozzlewick\n\nOzzlewick drafts replies to support tickets with a team of AI agents.\n"
    ),
    "pyproject.toml": PYPROJECT,
    "ozzlewick/__init__.py": "",
    "ozzlewick/cli.py": (
        "import sys\n\nfrom ozzlewick.agents import load\n\n\n"
        "def main():\n    for agent in load():\n        print(agent.reply(sys.argv[1]))\n"
    ),
    "ozzlewick/agents/__init__.py": (
        "import importlib\nimport pkgutil\n\n\ndef load():\n    return [\n"
        "        importlib.import_module(f'{__name__}.{info.name}')\n"
        "        for info in pkgutil.iter_modules(__path__)\n    ]\n"
    ),
    "ozzlewick/agents/triage.py": _agent("Label the ticket"),
    "ozzlewick/agents/writer.py": _agent("Draft an answer"),
}


@pytest.mark.parametrize(
    "load",
    [
        "importlib.import_module(f'{__name__}.{info.name}')",
        "importlib.import_module('.' + info.name, __name__)",
        "importlib.import_module(f'.{info.name}', package=__name__)",
    ],
)
def test_agents_a_package_loads_at_run_time_back_the_headline(tmp_path: Path, load: str) -> None:
    init = PLUGINS["ozzlewick/agents/__init__.py"].replace(
        "importlib.import_module(f'{__name__}.{info.name}')", load
    )
    result = _claims(tmp_path / "ozzlewick", {**PLUGINS, "ozzlewick/agents/__init__.py": init})
    assert result.labels == ()
    assert _summary(result) is None
    claims = list(_by_line(result).values())
    assert claims
    assert all(f.verdict is Verdict.VERIFIED for f in claims)
    assert not any(FindingTag.DEAD_MODULE in f.tags for f in result.findings)


def test_agents_a_streamlit_page_runs_back_the_headline(tmp_path: Path) -> None:
    files = {
        "README.md": (
            "# Ozzlewick\n\nOzzlewick summarises meeting notes with an AI agent and shows the "
            "result in a\nStreamlit app.\n\n## Run\n\n```\npip install -r requirements.txt\n"
            "streamlit run Home.py\n```\n"
        ),
        "requirements.txt": "streamlit==1.40.0\nopenai==1.55.0\n",
        "Home.py": "import streamlit as st\n\nst.title('Ozzlewick')\nst.write('Pick a page.')\n",
        "pages/1_Welcome.py": "import streamlit as st\n\nst.header('Welcome')\n",
        # Streamlit runs every script in pages/ by its location; nothing imports this one.
        "pages/2_Notes_Agent.py": (
            "import streamlit as st\n\nfrom ozzlewick.agent import summarize_notes\n\n"
            "notes = st.text_area('Meeting notes')\n"
            "if st.button('Summarise') and notes:\n    st.markdown(summarize_notes(notes))\n"
        ),
        "ozzlewick/__init__.py": "",
        "ozzlewick/agent.py": (
            "from openai import OpenAI\n\nPROMPT = 'Summarise these notes in five bullets.'\n\n\n"
            "def summarize_notes(notes):\n"
            "    reply = OpenAI().responses.create(model='m', instructions=PROMPT, input=notes)\n"
            "    return reply.output_text\n"
        ),
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert result.labels == ()
    assert _summary(result) is None
    claims = list(_by_line(result).values())
    assert claims
    assert all(f.verdict is Verdict.VERIFIED for f in claims)
    assert not any(FindingTag.DEAD_MODULE in f.tags for f in result.findings)


def test_code_that_reached_discovery_may_load_is_not_called_dead(tmp_path: Path) -> None:
    files = {
        "README.md": "# Ozzlewick: Multi-Agent Ledger Engine\n",
        "pyproject.toml": PYPROJECT,
        "ozzlewick/__init__.py": "",
        # The scanned directory comes from configuration, so what it loads is not known.
        "ozzlewick/cli.py": (
            "import importlib\nimport pkgutil\n\nPLUGIN_DIRS = ['plugins']\n\n\n"
            "def main():\n    for info in pkgutil.iter_modules(PLUGIN_DIRS):\n"
            "        importlib.import_module(info.name)\n"
        ),
        "ozzlewick/agents/__init__.py": "",
        "ozzlewick/agents/planner.py": (
            "class AgentPlanner:\n    def plan(self, goal):\n"
            "        return [step for step in goal.split(';') if step]\n"
        ),
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert result.labels == ()
    assert _summary(result) is None
    assert _by_line(result)[TITLE].verdict is Verdict.VERIFIED
    assert not any(FindingTag.DEAD_MODULE in f.tags for f in result.findings)


FILTERED = """\
# Ozzlewick

Ozzlewick dispatches agents across your cluster.

## Features

- Agents will soon plan trades for you.
- Why do agents need a cluster at all?
- Install the agents extra before the first run.
- In a new terminal, run the agent worker.
- The agents work with these brokers:
- [ ] Agent orchestration across many regions
- [x] Agents dispatch work to every worker node

> | Agents | Planner | Worker | Broker |

## Installation

Agents run on every node of the cluster.
"""


def test_plans_questions_instructions_and_tables_are_not_claims(tmp_path: Path) -> None:
    files = {
        "README.md": FILTERED,
        "ozzlewick/__init__.py": "",
        "ozzlewick/agents/orchestrator.py": (
            "class Orchestrator:\n    def dispatch(self, task):\n        pass\n"
        ),
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert result.read == 2
    assert sorted(_by_line(result)) == [3, 13]
    assert _by_line(result)[13].claim.text == "Agents dispatch work to every worker node"


@pytest.mark.parametrize(
    ("note", "phrase"),
    [
        ("> **Status:** prototype, not production-ready.", "prototype"),
        ("This project is under construction.", "under construction"),
    ],
)
def test_a_disclosed_prototype_gets_no_label_and_no_fabrication(
    tmp_path: Path, note: str, phrase: str
) -> None:
    files = {**VAPOR, "README.md": README.replace(INTRO, f"{INTRO}\n{note}\n")}
    result = _claims(tmp_path / "ozzlewick", files)
    assert result.labels == ()
    assert _summary(result) is None
    findings = list(_by_line(result).values())
    assert findings
    assert all(f.verdict is Verdict.UNVERIFIED_BOAST for f in findings)
    dispatch = _by_line(result)[DISPATCH + 2]
    assert dispatch.basis is Basis.PROBABILISTIC
    assert dispatch.confidence == round(PROVEN_HOLLOW_CONFIDENCE * DISCLOSED_FACTOR, 3)
    assert f'The README describes the project as "{phrase}" (README.md:6).' in (
        dispatch.explanation
    )


def test_a_code_span_resolves_to_the_owner_it_names(tmp_path: Path) -> None:
    files = {
        "README.md": (
            "# Ozzlewick: Ledger Reconciliation Toolkit\n\n## Features\n\n"
            "- `Ledger.reconcile()` matches bank lines to ledger entries\n"
            "- `reconcile()` pairs every statement line with a booking\n"
            "- Works anywhere `fetch()` is available in the runtime\n"
        ),
        "ozzlewick/__init__.py": "",
        "ozzlewick/ledger.py": "class Ledger:\n    def reconcile(self, bank):\n        pass\n",
        "ozzlewick/bank.py": (
            "class Bank:\n    def reconcile(self, ledger):\n"
            "        return [row for row in ledger if row in self.rows]\n"
        ),
        "ozzlewick/net.py": "def fetch(url):\n    pass\n",
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert [(_line(f), f.verdict) for f in result.findings] == [
        (5, Verdict.FABRICATED_OR_ANACHRONISM),
        (6, Verdict.VERIFIED),
    ]
    assert result.findings[0].title == (
        "README credits Ledger.reconcile(), which is not implemented"
    )
    assert result.findings[1].confidence == NAMED_GROUNDED_CONFIDENCE
    assert result.labels == ()


@pytest.mark.parametrize(
    ("code", "verdict"),
    [
        (
            "def reconcile(bank):\n    raise NotImplementedError\n",
            Verdict.FABRICATED_OR_ANACHRONISM,
        ),
        (
            "class Ledger:\n    def reconcile(self, bank):\n        raise NotImplementedError\n",
            Verdict.UNVERIFIED_BOAST,
        ),
    ],
)
def test_an_interface_method_is_unverified_rather_than_fabricated(
    tmp_path: Path, code: str, verdict: Verdict
) -> None:
    files = {
        "README.md": (
            "# Ozzlewick\n\n## Features\n\n- `reconcile()` pairs every statement line with a "
            "booking\n"
        ),
        "ozzlewick/__init__.py": "",
        "ozzlewick/ledger.py": code,
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert [(_line(f), f.verdict) for f in result.findings] == [(5, verdict)]
    assert result.labels == ()


def test_code_spans_belong_to_the_sentence_that_quotes_them(tmp_path: Path) -> None:
    files = {
        "README.md": (
            "# Ozzlewick\n\n## Features\n\n"
            "- Ozzlewick can reconcile every ledger nightly. `Ledger.reconcile()` pairs bank "
            "lines with bookings.\n"
        ),
        "ozzlewick/__init__.py": "",
        "ozzlewick/ledger.py": "class Ledger:\n    def reconcile(self, bank):\n        pass\n",
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert [(f.claim.text, f.verdict) for f in result.findings] == [
        ("Ozzlewick can reconcile every ledger nightly.", Verdict.UNVERIFIED_BOAST),
        (
            "Ledger.reconcile() pairs bank lines with bookings.",
            Verdict.FABRICATED_OR_ANACHRONISM,
        ),
    ]


@pytest.mark.parametrize(
    ("bases", "verdicts"),
    [("", [Verdict.FABRICATED_OR_ANACHRONISM]), ("(BaseOrchestrator)", [])],
)
def test_a_class_that_inherits_is_not_called_hollow(
    tmp_path: Path, bases: str, verdicts: list[Verdict]
) -> None:
    files = {
        "README.md": (
            "# Ozzlewick\n\n## Features\n\n- `Orchestrator` routes every task to the right worker\n"
        ),
        "ozzlewick/__init__.py": "",
        "ozzlewick/base.py": (
            "class BaseOrchestrator:\n    def dispatch(self, task):\n        return task.run()\n"
        ),
        "ozzlewick/orchestrator.py": (
            "from ozzlewick.base import BaseOrchestrator\n\n\n"
            f"class Orchestrator{bases}:\n    def plan(self, goal):\n        pass\n"
        ),
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert [f.verdict for f in result.findings] == verdicts


#: Special methods next to a placeholder method: do they do the work of the class?
STORES = "    def __init__(self, workers=None):\n        self.workers = list(workers or [])\n"
BUILDS = "    def __init__(self, workers):\n        self.routes = {w.topic: w for w in workers}\n"
ROUTES = (
    "    def __call__(self, task):\n"
    "        return next(w for w in self.workers if w.accepts(task)).run(task)\n"
)
PLAN = "    def plan(self, goal):\n        pass\n"
JS_STORES = "  constructor(workers) {\n    this.workers = workers ?? [];\n  }\n"
JS_BUILDS = (
    "  constructor(workers) {\n    this.routes = new Map(workers.map((w) => [w.topic, w]));\n  }\n"
)
JS_PLAN = "  plan(goal) {}\n"
FABRICATED = Verdict.FABRICATED_OR_ANACHRONISM


@pytest.mark.parametrize(
    ("path", "code", "verdict"),
    [
        ("orchestrator.py", f"class Orchestrator:\n{STORES}\n{PLAN}", FABRICATED),
        ("orchestrator.js", f"class Orchestrator {{\n{JS_STORES}\n{JS_PLAN}}}\n", FABRICATED),
        ("orchestrator.py", f"class Orchestrator:\n{BUILDS}\n{PLAN}", Verdict.VERIFIED),
        ("orchestrator.py", f"class Orchestrator:\n{STORES}\n{ROUTES}\n{PLAN}", Verdict.VERIFIED),
        ("orchestrator.js", f"class Orchestrator {{\n{JS_BUILDS}\n{JS_PLAN}}}\n", Verdict.VERIFIED),
    ],
    ids=["stores-its-arguments", "js-stores", "init-works", "call-works", "js-constructor-works"],
)
def test_a_class_whose_special_methods_work_is_implemented(
    tmp_path: Path, path: str, code: str, verdict: Verdict
) -> None:
    # A constructor that only keeps its arguments does no work: that class stays hollow.
    files = {
        "README.md": (
            "# Ozzlewick\n\n## Features\n\n- `Orchestrator` routes every task to the right worker\n"
        ),
        "ozzlewick/__init__.py": "",
        f"ozzlewick/{path}": code,
    }
    result = _claims(tmp_path / "ozzlewick", files)
    hollow = "no method of Orchestrator is implemented"
    assert [(f.verdict, hollow in f.explanation) for f in result.findings] == [
        (verdict, verdict is FABRICATED)
    ]


@pytest.mark.parametrize(
    ("title", "labels"),
    [
        ("Ozzlewick: Ledger Sync Engine", ()),
        ("Ozzlewick: Quantum Ledger Sync", (ReportLabel.VAPORWARE,)),
    ],
)
def test_the_label_needs_corroboration(
    tmp_path: Path, title: str, labels: tuple[ReportLabel, ...]
) -> None:
    files = {
        "README.md": f"# {title}\n",
        "ozzlewick/__init__.py": "",
        "ozzlewick/sync.py": "def sync_ledger(rows):\n    pass\n",
        "ozzlewick/books.py": "def total(rows):\n    return sum(rows)\n",
    }
    result = _claims(tmp_path / "ozzlewick", files)
    _check_rules(result)
    assert _by_line(result)[TITLE].verdict is Verdict.UNVERIFIED_BOAST
    assert result.labels == labels


def test_a_local_package_is_not_mistaken_for_a_library(tmp_path: Path) -> None:
    files = {
        "README.md": "# Ozzlewick: Autonomous Agents for Ledgers\n",
        "agents/__init__.py": "",
        "agents/planner.py": "def plan_reconciliation(goal):\n    pass\n",
        "app.py": (
            "from agents.planner import plan_reconciliation\n\n"
            "plan_reconciliation('close the books')\n"
        ),
    }
    finding = _by_line(_claims(tmp_path / "ozzlewick", files))[TITLE]
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert "imports agents" not in finding.explanation
    assert "plan_reconciliation only contains pass (agents/planner.py:1" in finding.explanation


@pytest.mark.parametrize(
    ("line", "verdict"),
    [
        ('URL = "https://api.openai.com/v1/chat/completions"\n', Verdict.VERIFIED),
        ("# URL: https://api.openai.com/v1/chat/completions\n", Verdict.UNVERIFIED_BOAST),
    ],
)
def test_an_ai_endpoint_called_from_a_string_grounds_ai_claims(
    tmp_path: Path, line: str, verdict: Verdict
) -> None:
    files = {
        "README.md": "# Ozzlewick: AI Ledger Assistant\n",
        "ozzlewick/__init__.py": "",
        "ozzlewick/client.py": f"import urllib.request\n\n{line}\n\ndef predict_balance(rows):\n"
        "    pass\n",
    }
    finding = _by_line(_claims(tmp_path / "ozzlewick", files))[TITLE]
    assert finding.verdict is verdict
    called = "calls api.openai.com (ozzlewick/client.py:3)" in finding.explanation
    assert called is (verdict is Verdict.VERIFIED)


def test_reported_claims_are_capped_with_a_notice(tmp_path: Path) -> None:
    words = [
        "amber", "birch", "cedar", "delta", "ember", "fjord", "grove", "heron", "ivory",
        "juniper", "kestrel", "linden", "maple", "nettle",
    ]  # fmt: skip
    bullets = "".join(f"- `tally_{w}()` totals the {w} column of the books\n" for w in words)
    code = "".join(f"def tally_{w}(rows):\n    return sum(rows)\n\n\n" for w in words)
    files = {
        "README.md": f"# Ozzlewick\n\n## Features\n\n{bullets}",
        "ozzlewick/__init__.py": "",
        "ozzlewick/tallies.py": code,
    }
    result = _claims(tmp_path / "ozzlewick", files)
    assert len(result.findings) == CAP_CLAIMS
    assert all(f.verdict is Verdict.VERIFIED for f in result.findings)
    notice = (
        f"{len(words)} README claims were checked against the code; the first {CAP_CLAIMS} "
        "(headline and unbacked claims first) are reported."
    )
    assert result.notices == [notice]


def test_missing_capabilities_are_not_looked_for_when_most_code_is_not_parsed(
    tmp_path: Path,
) -> None:
    native = {
        f"native/ledger_{i}.go": f"package native\n\nconst Rows{i} = {i}\n" for i in range(20)
    }
    result = _claims(tmp_path / "ozzlewick", {**VAPOR, **native})
    opening = _by_line(result)[OPENING]
    assert "No code for AI or machine-learning models was found" not in opening.explanation
    notice = (
        "Only 5 of 25 source files outside tests were parsed (hulansiao parses Python, "
        "JavaScript and TypeScript, not minified bundles), so capabilities the README names "
        "were not looked for in the rest."
    )
    assert result.notices == [notice]


def test_engine_reports_the_vaporware_label_and_claims_stage(tmp_path: Path) -> None:
    root = tmp_path / "ozzlewick"
    write_files(root, VAPOR)
    ctx = EngineContext(workdir=tmp_path / "work", clock=CLOCK)
    result = RepoEngine().analyze(route(str(root)), ctx)
    assert result.labels == (ReportLabel.VAPORWARE,)
    stage = next(s for s in result.stages if s.name == "repo.claims")
    assert stage.detail == "5 README claims read, 4 matched to code"
    assert any(f.detector == "repo.claims.vaporware" for f in result.findings)


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("analysis", "analyz"),
        ("analyzer", "analyz"),
        ("analysing", "analyz"),
        ("orchestrates", "orchestr"),
        ("Orchestrator", "orchestr"),
        ("dispatcher", "dispatch"),
        ("running", "run"),
        ("planner", "plan"),
        ("classification", "classifi"),
        ("classifier", "classifi"),
        ("embeddings", "embed"),
        ("libraries", "librari"),
        ("status", "status"),
        ("process", "process"),
    ],
)
def test_stem(word: str, expected: str) -> None:
    assert stem(word) == expected


def test_words_and_content_stems() -> None:
    assert name_words("analyzeMarketHTTPServer_v2 web3") == {
        "analyze", "market", "http", "server", "v2", "web3",
    }  # fmt: skip
    claim = "Ozzlewick is a blazing fast, enterprise-grade AI agent platform for ledgers"
    assert content_stems(claim, frozenset({"ozzlewick"})) == {"agent", "ledg"}


@pytest.mark.parametrize(
    ("key", "text", "mentioned"),
    [
        ("ai", "AI-assisted ledger tools", True),
        ("ai", "Plain ledger tools, no AI needed", False),
        ("ai", "Built on large language models", True),
        ("agents", "Parses user agent strings", False),
        ("agents", "A multi-agent planner", True),
        ("quantum", "Post-quantum signatures for ledgers", False),
        ("quantum", "A quantum leap for bookkeeping", False),
        ("quantum", "Runs ledgers on quantum hardware", True),
        ("blockchain", "Settles invoices on-chain", True),
        ("vector", "Semantic search over every receipt", True),
    ],
)
def test_capability_mentions(key: str, text: str, mentioned: bool) -> None:
    concept = next(c for c in CONCEPTS if c.key == key)
    assert concept.mentioned_in(text) is mentioned


@pytest.mark.parametrize(
    ("target", "library"),
    [
        ("openai.types.chat", "openai"),
        ("google.generativeai.types", "google.generativeai"),
        ("@anthropic-ai/sdk/resources", "@anthropic-ai/sdk"),
        ("langchain_openai", "langchain_openai"),
        ("openaix", None),
        ("google.cloud.storage", None),
    ],
)
def test_ai_library_imports(target: str, library: str | None) -> None:
    concept = next(c for c in CONCEPTS if c.key == "ai")
    assert concept.library(target) == library
