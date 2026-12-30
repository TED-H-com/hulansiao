"""DEAD_MODULE: agent, orchestrator and engine modules that no entry point reaches."""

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
    Verdict,
)
from hulansiao.engines.repo_forensics.codeindex import build_index
from hulansiao.engines.repo_forensics.gitinfo import read_git_info
from hulansiao.engines.repo_forensics.imports import ImportRef
from hulansiao.engines.repo_forensics.reach import (
    CAP_FINDINGS,
    Reach,
    is_capability_named,
    module_names,
    reach_findings,
)
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.tree import walk_repo
from hulansiao_testkit.repos import write_files

PYPROJECT = (
    '[project]\nname = "ozzlewick"\nversion = "0.1.0"\n\n'
    '[project.scripts]\nozzlewick = "ozzlewick.cli:main"\n'
)
ORCHESTRATOR = "class Orchestrator:\n    def dispatch(self, task):\n        return task\n"
APP = {
    "pyproject.toml": PYPROJECT,
    "ozzlewick/__init__.py": '__version__ = "0.1.0"\n',
    "ozzlewick/cli.py": "import sys\nfrom ozzlewick.ledger import total\n\n"
    "def main():\n    print(total(sys.argv))\n",
    "ozzlewick/ledger.py": "def total(rows):\n    return len(rows)\n",
    "ozzlewick/agents/__init__.py": "",
    "ozzlewick/agents/orchestrator.py": ORCHESTRATOR,
    "ozzlewick/agents/worker.py": "from .orchestrator import Orchestrator\n\n"
    "class Worker(Orchestrator):\n    pass\n",
    "tests/test_orchestrator.py": "from ozzlewick.agents.orchestrator import Orchestrator\n\n"
    "def test_dispatch():\n    assert Orchestrator().dispatch(1) == 1\n",
}
#: The same code run as an application (a Procfile command), not an installable package.
SCRIPT_APP = {
    **{path: text for path, text in APP.items() if path != "pyproject.toml"},
    "Procfile": "worker: python -m ozzlewick.cli\n",
}
DISTRIBUTION_NOTE = "The project is an installable Python package"


def _reach(root: Path, files: dict[str, str]) -> Reach:
    write_files(root, files)
    tree = walk_repo(root, Limits())
    snap = Snapshot(tree, read_git_info(root), date(2026, 12, 30), "demo")
    return reach_findings(snap, build_index(tree, lambda: None))


def _spans(finding: Finding) -> list[tuple[str, int, int]]:
    spans = []
    for anchor in finding.evidence:
        assert isinstance(anchor, FileLinesAnchor)
        spans.append((anchor.path, anchor.line_start, anchor.line_end))
    return spans


def _titles(result: Reach) -> list[str]:
    return [f.title for f in result.findings]


def _imports(root: Path, files: dict[str, str]) -> dict[str, list[ImportRef]]:
    write_files(root, files)
    index = build_index(walk_repo(root, Limits()), lambda: None)
    return {path: facts.imports for path, facts in index.files.items()}


def test_python_imports_cover_static_relative_and_computed_forms(tmp_path: Path) -> None:
    imports = _imports(
        tmp_path,
        {
            "a.py": "import os.path as p, sys\nfrom . import agents, worker as w\n"
            "from ..pkg.mod import (x, y)\n",
            "b.py": "import importlib\nm = importlib.import_module('ozz.engine')\n"
            "p = importlib.import_module(f'ozz.agents.{name}')\n"
            "q = __import__('ozz.' + kind)\nr = import_module('ozz.' 'jobs')\n"
            "s = import_module(name)\n",
        },
    )
    assert imports["a.py"] == [
        ImportRef("os.path", 1),
        ImportRef("sys", 1),
        ImportRef(".", 2, ("agents", "worker")),
        ImportRef("..pkg.mod", 3, ("x", "y")),
    ]
    assert imports["b.py"] == [
        ImportRef("importlib", 1),
        ImportRef("ozz.engine", 2),
        ImportRef("ozz.agents.", 3, computed=True),
        ImportRef("ozz.", 4, computed=True),
        ImportRef("ozz.jobs", 5),
        ImportRef("", 6, computed=True),
    ]


def test_script_imports_cover_esm_commonjs_and_dynamic_forms(tmp_path: Path) -> None:
    imports = _imports(
        tmp_path,
        {
            "a.ts": "import { run } from './engine';\nexport * from './agents';\n"
            "import fs = require('fs');\nimport './side-effect';\n"
            "const p = await import(`./plugins/${name}`);\nconst q = require('./q' + n);\n"
            "const r = require(`./fixed`);\n",
        },
    )
    assert imports["a.ts"] == [
        ImportRef("./engine", 1),
        ImportRef("./agents", 2),
        ImportRef("fs", 3),
        ImportRef("./side-effect", 4),
        ImportRef("./plugins/", 5, computed=True),
        ImportRef("./q", 6, computed=True),
        ImportRef("./fixed", 7),
    ]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("ozzlewick/agents/worker.py", True),
        ("multi_agent.py", True),
        ("src/MultiAgentRunner.ts", True),
        ("src/multiagent.ts", True),
        ("orchestration/core.py", True),
        ("search_engine/views.py", True),
        ("swarm.js", True),
        ("engineer.py", False),
        ("reagent.py", False),
        ("agenda/agendas.py", False),
        ("management/commands.py", False),
    ],
)
def test_is_capability_named(path: str, expected: bool) -> None:
    assert is_capability_named(path) is expected


def test_module_names_cover_every_possible_source_root() -> None:
    assert module_names("src/ozz/agents/__init__.py") == ["src.ozz.agents", "ozz.agents", "agents"]
    assert module_names("ozz/engine.py") == ["ozz.engine", "engine"]


def test_unreached_agent_package_is_reported_with_its_definitions(tmp_path: Path) -> None:
    result = _reach(tmp_path, APP)
    assert _titles(result) == ["Package ozzlewick/agents/ is not reached from any entry point"]
    finding = result.findings[0]
    assert finding.detector == "repo.reach.dead_module"
    assert finding.tags == (FindingTag.DEAD_MODULE,)
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.basis is Basis.PROBABILISTIC
    # An installable package may be imported by its users, which the repository cannot show.
    assert finding.confidence == 0.55
    assert DISTRIBUTION_NOTE in finding.explanation
    assert finding.claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert finding.claim.text == "ozzlewick/agents/ is part of the code the project runs"
    assert "(3 files)" in finding.explanation
    assert "as of 2026-12-30" in finding.explanation
    assert "Only tests import it: tests/test_orchestrator.py." in finding.explanation
    assert finding.explanation.count("console script ozzlewick (pyproject.toml:6)") == 1
    assert "Flag for human review." in finding.explanation
    # Files with definitions are shown, the empty package marker is not, then the entry.
    assert _spans(finding) == [
        ("ozzlewick/agents/orchestrator.py", 1, 1),
        ("ozzlewick/agents/worker.py", 3, 3),
        ("pyproject.toml", 6, 6),
    ]
    first = finding.evidence[0]
    assert isinstance(first, FileLinesAnchor)
    assert first.quote == "class Orchestrator:"
    assert sorted(result.reached) == [
        "ozzlewick/__init__.py",
        "ozzlewick/cli.py",
        "ozzlewick/ledger.py",
    ]
    assert [e.describe() for e in result.entries] == [
        "console script ozzlewick (pyproject.toml:6)",
        "console script ozzlewick (pyproject.toml:6)",
    ]
    assert result.notices == []


def test_application_outside_a_distribution_is_reported_with_more_confidence(
    tmp_path: Path,
) -> None:
    result = _reach(tmp_path, SCRIPT_APP)
    assert _titles(result) == ["Package ozzlewick/agents/ is not reached from any entry point"]
    finding = result.findings[0]
    assert finding.confidence == 0.75
    assert DISTRIBUTION_NOTE not in finding.explanation
    assert "Entry points found: a command in Procfile (Procfile:1)." in finding.explanation
    assert _spans(finding)[-1] == ("Procfile", 1, 1)
    # Nothing that runs loads modules by computed names, so the claims stage may call it dead.
    assert result.dead == {
        "ozzlewick/agents/__init__.py",
        "ozzlewick/agents/orchestrator.py",
        "ozzlewick/agents/worker.py",
    }


def test_package_imported_from_the_entry_point_is_not_reported(tmp_path: Path) -> None:
    cli = "from ozzlewick.agents.worker import Worker\n\ndef main():\n    Worker().dispatch(1)\n"
    result = _reach(tmp_path, {**APP, "ozzlewick/cli.py": cli})
    assert result.findings == []
    # The worker imports the orchestrator, and importing a module runs its package.
    assert {"ozzlewick/agents/__init__.py", "ozzlewick/agents/orchestrator.py"} <= result.reached


def test_relative_imports_are_followed(tmp_path: Path) -> None:
    cli = "from .agents import worker\n\ndef main():\n    worker.Worker()\n"
    result = _reach(tmp_path, {**APP, "ozzlewick/cli.py": cli})
    assert result.findings == []
    assert "ozzlewick/agents/orchestrator.py" in result.reached


def test_module_imported_only_by_unreached_code_names_its_importers(tmp_path: Path) -> None:
    files = {
        **APP,
        "ozzlewick/engine.py": "def run(task):\n    return task\n",
        "ozzlewick/legacy.py": "from ozzlewick.engine import run\n",
    }
    result = _reach(tmp_path, files)
    engine = next(f for f in result.findings if f.title.startswith("Module ozzlewick/engine.py"))
    assert "(1 file" not in engine.explanation
    assert (
        "It is imported only by modules that no entry point reaches either: ozzlewick/legacy.py."
        in engine.explanation
    )


def test_computed_import_covers_the_modules_under_its_prefix(tmp_path: Path) -> None:
    cli = (
        "import importlib\n\ndef main(kind):\n"
        "    return importlib.import_module(f'ozzlewick.agents.{kind}')\n"
    )
    files = {
        **SCRIPT_APP,
        "ozzlewick/cli.py": cli,
        "ozzlewick/engine.py": "def run():\n    return 1\n",
    }
    result = _reach(tmp_path, files)
    # agents/ may be loaded by the computed name; engine.py is outside the prefix.
    assert _titles(result) == ["Module ozzlewick/engine.py is not reached from any entry point"]
    assert result.findings[0].confidence == 0.75


def test_what_modules_under_a_computed_prefix_import_is_reached(tmp_path: Path) -> None:
    # The modules a computed import may load were kept out of the report, but what they
    # import was not followed, so a module only they import was called dead.
    cli = (
        "import importlib\n\ndef main(kind):\n"
        "    return importlib.import_module(f'ozzlewick.agents.{kind}')\n"
    )
    files = {
        **SCRIPT_APP,
        "ozzlewick/cli.py": cli,
        "ozzlewick/agents/orchestrator.py": f"from ozzlewick.engine import run\n\n{ORCHESTRATOR}",
        "ozzlewick/engine.py": "def run(task):\n    return task\n",
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert {
        "ozzlewick/agents/orchestrator.py",
        "ozzlewick/agents/worker.py",
        "ozzlewick/engine.py",
    } <= result.reached
    assert result.dead == frozenset()


def test_script_modules_under_a_computed_prefix_are_followed(tmp_path: Path) -> None:
    files = {
        "package.json": '{"name": "ozz", "main": "src/index.js"}\n',
        "src/index.js": "export const load = (name) => import(`./agents/${name}.js`);\n",
        "src/agents/planner.js": "import { plan } from '../engine/core.js';\nexport { plan };\n",
        "src/engine/core.js": "export function plan(task) {\n  return [task];\n}\n",
    }
    result = _reach(tmp_path, files)
    assert {"src/agents/planner.js", "src/engine/core.js"} <= result.reached
    assert result.findings == []


def test_many_computed_prefixes_make_every_module_loadable(tmp_path: Path) -> None:
    # Past COMPUTED_PREFIXES distinct prefixes they are not expanded one by one: code that runs
    # may then load any module, so none is passed on as dead.
    lines = [f"    importlib.import_module(f'ozzlewick.p{i}.{{kind}}')\n" for i in range(80)]
    cli = "import importlib\n\ndef main(kind):\n" + "".join(lines)
    files = {
        **SCRIPT_APP,
        "ozzlewick/cli.py": cli,
        "ozzlewick/engine.py": "def run():\n    return 1\n",
    }
    result = _reach(tmp_path, files)
    assert result.dead == frozenset()
    assert all("names computed at run time" in f.explanation for f in result.findings)


def test_fully_computed_import_lowers_confidence(tmp_path: Path) -> None:
    cli = "import importlib\n\ndef main(name):\n    return importlib.import_module(name)\n"
    result = _reach(tmp_path, {**SCRIPT_APP, "ozzlewick/cli.py": cli})
    assert _titles(result) == ["Package ozzlewick/agents/ is not reached from any entry point"]
    assert result.findings[0].confidence == 0.55
    assert "imports modules by names computed at run time" in result.findings[0].explanation
    # The computed name may be any module, so the claims stage is not told that it is dead.
    assert result.dead == frozenset()


def test_plugin_discovery_in_reached_code_lowers_confidence(tmp_path: Path) -> None:
    cli = (
        "import pkgutil\n\ndef main():\n"
        "    return [m.name for m in pkgutil.iter_modules(['plugins'])]\n"
    )
    result = _reach(tmp_path, {**SCRIPT_APP, "ozzlewick/cli.py": cli})
    finding = result.findings[0]
    assert finding.confidence == 0.55
    assert "discovers modules at run time (ozzlewick/cli.py:4)" in finding.explanation
    # The discovery may load it, so the claims stage is not told that it is dead.
    assert result.dead == frozenset()


#: Ways a package imports every module it holds, found at run time (the plugin idiom).
PLUGIN_LOADERS = {
    "packaging guide": (
        "    for _finder, name, _ispkg in pkgutil.iter_modules(__path__, __name__ + '.'):\n"
        "        found.append(importlib.import_module(name))\n"
    ),
    "absolute f-string": (
        "    for info in pkgutil.iter_modules(__path__):\n"
        "        found.append(importlib.import_module(f'{__name__}.{info.name}'))\n"
    ),
    "relative": (
        "    for info in pkgutil.iter_modules(__path__):\n"
        "        found.append(importlib.import_module('.' + info.name, __name__))\n"
    ),
    "relative f-string": (
        "    for info in pkgutil.iter_modules(__path__):\n"
        "        found.append(importlib.import_module(f'.{info.name}', package=__name__))\n"
    ),
    "own directory": (
        "    here = os.path.dirname(__file__)\n"
        "    for info in pkgutil.walk_packages([here], prefix=__name__ + '.'):\n"
        "        found.append(importlib.import_module(info.name))\n"
    ),
    "spec loader": (
        "    for finder, name, _ispkg in pkgutil.iter_modules(__path__):\n"
        "        spec = finder.find_spec(name)\n"
        "        module = importlib.util.module_from_spec(spec)\n"
        "        spec.loader.exec_module(module)\n"
        "        found.append(module)\n"
    ),
}


def _plugin_package(loader: str) -> str:
    return (
        '"""Every module of this package is one agent."""\n\n'
        "import importlib\nimport importlib.util\nimport os\nimport pkgutil\n\n\n"
        f"def load():\n    found = []\n{loader}    return found\n"
    )


@pytest.mark.parametrize("loader", PLUGIN_LOADERS.values(), ids=PLUGIN_LOADERS.keys())
def test_modules_a_reached_package_discovers_and_imports_are_reached(
    tmp_path: Path, loader: str
) -> None:
    files = {
        **SCRIPT_APP,
        "ozzlewick/cli.py": "from ozzlewick.agents import load\n\ndef main():\n    load()\n",
        "ozzlewick/agents/__init__.py": _plugin_package(loader),
        "ozzlewick/agents/orchestrator.py": f"from ozzlewick.engine import run\n\n{ORCHESTRATOR}",
        "ozzlewick/engine.py": "def run(task):\n    return task\n",
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    # The agents are loaded, and so is what they import.
    assert {
        "ozzlewick/agents/orchestrator.py",
        "ozzlewick/agents/worker.py",
        "ozzlewick/engine.py",
    } <= result.reached
    assert result.dead == frozenset()


def test_modules_of_a_package_scanned_by_its_name_are_reached(tmp_path: Path) -> None:
    cli = (
        "import importlib\nimport pkgutil\n\nimport ozzlewick.agents\n\n\ndef main():\n"
        "    scan = pkgutil.iter_modules(ozzlewick.agents.__path__, 'ozzlewick.agents.')\n"
        "    return [importlib.import_module(info.name) for info in scan]\n"
    )
    result = _reach(tmp_path, {**SCRIPT_APP, "ozzlewick/cli.py": cli})
    assert result.findings == []
    assert {"ozzlewick/agents/orchestrator.py", "ozzlewick/agents/worker.py"} <= result.reached


def test_discovery_that_imports_nothing_reaches_nothing(tmp_path: Path) -> None:
    init = "import pkgutil\n\nNAMES = [m.name for m in pkgutil.iter_modules(__path__)]\n"
    cli = "from ozzlewick.agents import NAMES\n\ndef main():\n    print(NAMES)\n"
    files = {**SCRIPT_APP, "ozzlewick/cli.py": cli, "ozzlewick/agents/__init__.py": init}
    result = _reach(tmp_path, files)
    assert _titles(result) == [
        "Module ozzlewick/agents/orchestrator.py is not reached from any entry point",
        "Module ozzlewick/agents/worker.py is not reached from any entry point",
    ]
    assert {f.confidence for f in result.findings} == {0.55}
    assert result.dead == frozenset()


def test_relative_computed_import_covers_the_importers_package(tmp_path: Path) -> None:
    init = (
        "import importlib\n\nNAMES = ('orchestrator', 'worker')\n\n\ndef load():\n"
        "    return [importlib.import_module('.' + name, __name__) for name in NAMES]\n"
    )
    files = {
        **SCRIPT_APP,
        "ozzlewick/cli.py": "from ozzlewick.agents import load\n\ndef main():\n    load()\n",
        "ozzlewick/agents/__init__.py": init,
        "ozzlewick/engine.py": "def run(task):\n    return task\n",
    }
    result = _reach(tmp_path, files)
    # The agents may be loaded by the computed name; engine.py is outside the package.
    assert _titles(result) == ["Module ozzlewick/engine.py is not reached from any entry point"]
    assert result.findings[0].confidence == 0.75
    assert result.dead == {"ozzlewick/engine.py"}


def test_module_named_in_configuration_is_not_reported(tmp_path: Path) -> None:
    config = "orchestrator: ozzlewick.agents.orchestrator:Orchestrator\n"
    result = _reach(tmp_path, {**APP, "config/agents.yaml": config})
    assert result.findings == []


def test_module_named_in_a_string_of_code_that_runs_is_not_reported(tmp_path: Path) -> None:
    cli = (
        'PLUGINS = ["ozzlewick.agents.orchestrator:Orchestrator"]\n\n'
        "def main():\n    return PLUGINS\n"
    )
    result = _reach(tmp_path, {**SCRIPT_APP, "ozzlewick/cli.py": cli})
    assert result.findings == []


def test_attribute_chains_and_strings_in_unreached_code_are_not_mentions(tmp_path: Path) -> None:
    cli = "def main(app):\n    return app.agents.orchestrator\n"
    legacy = 'PLUGINS = ["ozzlewick.agents.orchestrator"]\n'
    files = {**SCRIPT_APP, "ozzlewick/cli.py": cli, "ozzlewick/legacy.py": legacy}
    result = _reach(tmp_path, files)
    assert _titles(result) == ["Package ozzlewick/agents/ is not reached from any entry point"]


def test_module_named_only_in_an_import_line_of_unreached_code_is_still_reported(
    tmp_path: Path,
) -> None:
    files = {**APP, "ozzlewick/legacy.py": "from ozzlewick.agents import orchestrator\n"}
    result = _reach(tmp_path, files)
    assert _titles(result) == ["Package ozzlewick/agents/ is not reached from any entry point"]


def test_library_without_entry_points_is_noted_not_reported(tmp_path: Path) -> None:
    files = {**APP, "pyproject.toml": '[project]\nname = "ozzlewick"\n'}
    del files["ozzlewick/cli.py"]
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert [e.why for e in result.entries] == [
        "package ozzlewick, which users of the distribution import"
    ]
    assert result.notices == [
        (
            "The repository is a Python library without entry points of its own, so 3 agent, "
            "orchestrator or engine modules its users may import were not checked for use."
        )
    ]


def test_distribution_with_only_tooling_entries_is_treated_as_a_library(tmp_path: Path) -> None:
    files = {
        **APP,
        "pyproject.toml": '[project]\nname = "ozzlewick"\n',
        "noxfile.py": (
            "import nox\n\n@nox.session\ndef tests(session):\n    session.run('pytest')\n"
        ),
        "scripts/release.py": (
            "def main():\n    return 0\n\nif __name__ == '__main__':\n    main()\n"
        ),
    }
    del files["ozzlewick/cli.py"]
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert result.notices[0].startswith("The repository is a Python library without entry points")


def test_python_code_without_python_entry_points_gives_a_notice(tmp_path: Path) -> None:
    files = {
        "package.json": '{"name": "ozz", "main": "src/index.ts"}\n',
        "src/index.ts": "export const ready = true;\n",
        "agents/orchestrator.py": ORCHESTRATOR,
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert result.notices == [
        (
            "No Python entry points (console scripts, `__main__` blocks, commands) were found, so "
            "1 Python agent, orchestrator or engine modules were not checked for use."
        )
    ]


def test_no_entry_points_gives_a_notice(tmp_path: Path) -> None:
    files = {
        "ozzlewick/agents/orchestrator.py": ORCHESTRATOR,
        "ozzlewick/ledger.py": "def total(rows):\n    return len(rows)\n",
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert result.entries == []
    assert result.notices == [
        (
            "No entry points (declared scripts, `__main__` blocks, commands) were found, so "
            "whether 1 agent, orchestrator or engine modules are used was not evaluated."
        )
    ]


def test_files_frameworks_load_by_name_are_entry_points(tmp_path: Path) -> None:
    files = {
        "manage.py": (
            "import os\n\nif __name__ == '__main__':\n    os.environ.setdefault('X', '1')\n"
        ),
        "search_engine/__init__.py": "",
        "search_engine/views.py": "from .engine import rank\n",
        "search_engine/engine.py": "def rank(rows):\n    return sorted(rows)\n",
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert "search_engine/engine.py" in result.reached


#: A Streamlit multipage app: `streamlit run Home.py` also runs every script in pages/.
STREAMLIT_HOME = "import streamlit as st\n\nst.title('Ozzlewick')\n"
STREAMLIT_PAGE = (
    "import streamlit as st\n\nfrom ozzlewick.agents.orchestrator import Orchestrator\n\n"
    "st.write(Orchestrator().dispatch(st.text_input('Task')))\n"
)
STREAMLIT_RUN = "# Ozzlewick\n\n```\nstreamlit run Home.py\n```\n"
#: The page without streamlit: it calls code that draws on the page itself.
PLAIN_PAGE = (
    "from ozzlewick.agents.orchestrator import Orchestrator\n\nOrchestrator().dispatch('daily')\n"
)


@pytest.mark.parametrize(
    ("readme", "home", "page"),
    [
        (STREAMLIT_RUN, STREAMLIT_HOME, STREAMLIT_PAGE),
        ("# Ozzlewick\n", STREAMLIT_HOME, PLAIN_PAGE),
        ("# Ozzlewick\n", "print('Ozzlewick')\n", STREAMLIT_PAGE),
        (STREAMLIT_RUN, "print('Ozzlewick')\n", PLAIN_PAGE),
    ],
    ids=["streamlit app", "home imports streamlit", "page imports streamlit", "readme runs it"],
)
def test_scripts_in_the_pages_directory_of_a_streamlit_app_are_entry_points(
    tmp_path: Path, readme: str, home: str, page: str
) -> None:
    files = {
        "README.md": readme,
        "app/Home.py": home,
        "app/pages/1_Planner.py": page,
        "ozzlewick/__init__.py": "",
        "ozzlewick/agents/__init__.py": "",
        "ozzlewick/agents/orchestrator.py": ORCHESTRATOR,
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert "ozzlewick/agents/orchestrator.py" in result.reached
    assert "a Streamlit page, which Streamlit runs by its location (app/pages/1_Planner.py:1)" in [
        e.describe() for e in result.entries
    ]


def test_a_pages_package_outside_a_streamlit_app_is_not_an_entry_point(tmp_path: Path) -> None:
    report = (
        "from ozzlewick.agents.orchestrator import Orchestrator\n\n\n"
        "def render():\n    return Orchestrator().dispatch('report')\n"
    )
    files = {**SCRIPT_APP, "ozzlewick/pages/__init__.py": "", "ozzlewick/pages/report.py": report}
    result = _reach(tmp_path, files)
    assert "ozzlewick/pages/report.py" not in result.reached
    assert _titles(result) == ["Package ozzlewick/agents/ is not reached from any entry point"]


def test_main_guard_makes_a_module_an_entry_point(tmp_path: Path) -> None:
    files = {
        "tools_x/run_jobs.py": "from orchestrator import plan\n\n"
        "if __name__ == '__main__':\n    plan()\n",
        "orchestrator.py": "def plan():\n    return []\n",
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert [e.describe() for e in result.entries] == [
        '`if __name__ == "__main__":` block (tools_x/run_jobs.py:3)'
    ]


def test_empty_capability_files_are_not_reported(tmp_path: Path) -> None:
    files = {**APP, "ozzlewick/agents/orchestrator.py": "\n", "ozzlewick/agents/worker.py": ""}
    result = _reach(tmp_path, files)
    assert result.findings == []


def test_capability_code_without_definitions_is_not_reported(tmp_path: Path) -> None:
    files = {**APP, "ozzlewick/engines/__init__.py": "from typing import Final\n"}
    cli = "from ozzlewick.agents.worker import Worker\n\ndef main():\n    Worker()\n"
    result = _reach(tmp_path, {**files, "ozzlewick/cli.py": cli})
    assert result.findings == []


def test_lone_package_index_is_not_reported(tmp_path: Path) -> None:
    files = {
        "package.json": '{"name": "ozz", "main": "src/ozz.ts"}\n',
        "src/ozz.ts": "import { Orchestrator } from './agents/orchestrator';\n",
        "src/agents/orchestrator.ts": "export class Orchestrator {\n  dispatch() {}\n}\n",
        "src/agents/index.ts": "export function load() {\n  return 1;\n}\n",
    }
    result = _reach(tmp_path, files)
    assert "src/agents/index.ts" not in result.reached
    assert result.findings == []


def test_findings_are_capped(tmp_path: Path) -> None:
    extra = {f"ozzlewick/engine_{i}.py": f"def run_{i}():\n    return {i}\n" for i in range(12)}
    result = _reach(tmp_path, {**APP, **extra})
    assert len(result.findings) == CAP_FINDINGS
    assert result.notices == [
        (
            "13 agent, orchestrator or engine modules or packages are not reached from any "
            f"entry point; the first {CAP_FINDINGS} are reported."
        )
    ]


def test_package_json_main_is_an_entry_point(tmp_path: Path) -> None:
    files = {
        "package.json": '{"name": "ozz", "main": "src/ozz.ts"}\n',
        "src/ozz.ts": "import { run } from './engine';\nrun();\n",
        "src/engine.ts": "export function run() {\n  return 1;\n}\n",
        "src/agents/orchestrator.ts": "export class Orchestrator {\n  dispatch() {}\n}\n",
        "src/agents/index.ts": "export * from './orchestrator';\n",
    }
    result = _reach(tmp_path, files)
    assert _titles(result) == ["Package src/agents/ is not reached from any entry point"]
    assert _spans(result.findings[0]) == [
        ("src/agents/orchestrator.ts", 1, 1),
        ("src/agents/index.ts", 1, 1),
        ("package.json", 1, 1),
    ]
    assert "No other file imports it." in result.findings[0].explanation
    assert "src/engine.ts" in result.reached


def test_a_bare_file_name_in_a_command_means_one_file_only_when_unambiguous(
    tmp_path: Path,
) -> None:
    files = {
        "package.json": '{"name": "ozz", "scripts": {"start": "node dist/index.js"}}\n',
        "src/index.ts": "export const ready = true;\n",
        "src/agents/index.ts": "export * from './orchestrator';\n",
        "src/agents/orchestrator.ts": "export class Orchestrator {\n  dispatch() {}\n}\n",
        "Dockerfile": 'FROM node:22\nWORKDIR /srv/ozz\nCMD ["node", "boot_engine.js"]\n',
        "services/ozz/boot_engine.js": "exports.boot = function boot() {\n  return 1;\n};\n",
    }
    result = _reach(tmp_path, files)
    # dist/index.js is built from src/index.ts, not from every index file in the tree.
    assert _titles(result) == ["Package src/agents/ is not reached from any entry point"]
    assert "a command in Dockerfile (Dockerfile:3)" in [e.describe() for e in result.entries]
    assert "services/ozz/boot_engine.js" in result.reached


def test_build_output_named_by_package_json_maps_back_to_sources(tmp_path: Path) -> None:
    files = {
        "package.json": (
            '{"name": "ozz", "main": "dist/ozz.js", "scripts": {"serve": "node build/worker.js"}}\n'
        ),
        "src/ozz.ts": "import { Orchestrator } from './agents/orchestrator.js';\n",
        "src/agents/orchestrator.ts": "export class Orchestrator {\n  dispatch() {}\n}\n",
        "src/worker.ts": "import { run } from './engine';\nrun();\n",
        "src/engine.ts": "export function run() {\n  return 1;\n}\n",
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert {"src/agents/orchestrator.ts", "src/engine.ts"} <= result.reached


def test_package_without_a_main_file_starts_at_index(tmp_path: Path) -> None:
    files = {
        "packages/ozz/package.json": '{"name": "@ozz/core"}\n',
        "packages/ozz/index.js": "const { run } = require('./engine');\nrun();\n",
        "packages/ozz/engine.js": "exports.run = function run() {\n  return 1;\n};\n",
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert [e.describe() for e in result.entries] == [
        "package.json default main (packages/ozz/package.json:1)"
    ]


def test_workspace_package_imported_by_name_is_reached(tmp_path: Path) -> None:
    files = {
        "package.json": '{"name": "ozz-app", "main": "app.js"}\n',
        "app.js": "const { run } = require('@ozz/engine');\nrun();\n",
        "packages/engine/package.json": '{"name": "@ozz/engine", "main": "lib/run.js"}\n',
        "packages/engine/lib/run.js": "exports.run = () => 1;\n",
        "packages/engine/lib/orchestrator.js": "exports.plan = () => [];\n",
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert "packages/engine/lib/orchestrator.js" in result.reached


def test_module_run_by_a_dockerfile_command_is_reached(tmp_path: Path) -> None:
    files = {
        "Dockerfile": 'FROM python:3.12\nCMD ["python", "-m", "ozzlewick.agents.orchestrator"]\n',
        "ozzlewick/__init__.py": "",
        "ozzlewick/agents/__init__.py": "",
        "ozzlewick/agents/orchestrator.py": ORCHESTRATOR,
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert "a command in Dockerfile (Dockerfile:2)" in [e.describe() for e in result.entries]


def test_readme_code_example_is_an_entry_point(tmp_path: Path) -> None:
    readme = (
        "# Ozzlewick\n\n```python\nfrom ozzlewick.agents.orchestrator import Orchestrator\n```\n"
    )
    result = _reach(tmp_path, {**APP, "README.md": readme})
    assert _titles(result) == [
        "Module ozzlewick/agents/worker.py is not reached from any entry point"
    ]
    finding = result.findings[0]
    assert (
        "Entry points found: console script ozzlewick (pyproject.toml:6); a code example "
        "(README.md:4)." in finding.explanation
    )
    assert _spans(finding) == [("ozzlewick/agents/worker.py", 3, 3), ("pyproject.toml", 6, 6)]


def test_from_import_in_a_code_example_reaches_the_named_submodule(tmp_path: Path) -> None:
    readme = (
        "# Ozzlewick\n\n```python\n>>> from ozzlewick.agents import orchestrator, worker\n```\n"
    )
    result = _reach(tmp_path, {**APP, "README.md": readme})
    assert result.findings == []
    assert {"ozzlewick/agents/orchestrator.py", "ozzlewick/agents/worker.py"} <= result.reached


def test_file_tree_in_the_readme_is_not_an_entry_point(tmp_path: Path) -> None:
    readme = (
        "# Ozzlewick\n\n```\nozzlewick/\n  agents/\n    orchestrator.py   # plans the work\n"
        "    worker.py\n```\n\n    ozzlewick/agents/worker.py\n"
    )
    result = _reach(tmp_path, {**APP, "README.md": readme})
    assert _titles(result) == ["Package ozzlewick/agents/ is not reached from any entry point"]


def test_dockerfile_copy_is_not_a_command(tmp_path: Path) -> None:
    dockerfile = (
        "FROM python:3.12\nCOPY ozzlewick/agents/orchestrator.py /app/\n"
        'CMD ["python", "-m", "ozzlewick.cli"]\n'
    )
    result = _reach(tmp_path, {**SCRIPT_APP, "Dockerfile": dockerfile})
    assert "ozzlewick/agents/orchestrator.py" not in result.reached
    # The image ships the file, so it is named where it may be run, and not reported.
    assert result.findings == []


def test_prose_mentions_in_the_readme_are_not_entry_points(tmp_path: Path) -> None:
    readme = "# Ozzlewick\n\nThe ozzlewick.agents.orchestrator module plans the work.\n"
    result = _reach(tmp_path, {**APP, "README.md": readme})
    assert _titles(result) == ["Package ozzlewick/agents/ is not reached from any entry point"]


def test_html_script_tag_is_an_entry_point(tmp_path: Path) -> None:
    files = {
        "public/index.html": '<html><script type="module" src="../src/orchestrator.js"></script>',
        "src/orchestrator.js": "export function plan() {\n  return [];\n}\n",
    }
    result = _reach(tmp_path, files)
    assert result.findings == []
    assert [e.describe() for e in result.entries] == ["<script> in HTML (public/index.html:1)"]


def test_code_imported_only_from_a_component_file_is_reached(tmp_path: Path) -> None:
    files = {
        "package.json": '{"name": "ozz", "main": "src/main.ts"}\n',
        "src/main.ts": "import App from './App.vue';\nApp.mount('#app');\n",
        "src/App.vue": (
            '<template><div /></template>\n<script setup lang="ts">\n'
            "import { Orchestrator } from './agents/orchestrator';\n</script>\n"
        ),
        "src/agents/orchestrator.ts": "export class Orchestrator {\n  dispatch() {}\n}\n",
        "src/agents/planner.ts": "export function plan() {\n  return [];\n}\n",
    }
    result = _reach(tmp_path, files)
    assert {"src/App.vue", "src/agents/orchestrator.ts"} <= result.reached
    # Nothing uses the planner, so only it is reported.
    assert _titles(result) == ["Module src/agents/planner.ts is not reached from any entry point"]


def test_malformed_manifests_are_ignored(tmp_path: Path) -> None:
    files = {
        **SCRIPT_APP,
        "pyproject.toml": "project = 1\n[tool]\npoetry = 'x'\n",
        "web/package.json": "[1, 2]\n",
        "deep/package.json": "[" * 5000 + "]" * 5000,
        "bad/package.json": '{"name": 3, "main": {"a": [1, {"b": null}]}, "scripts": []}\n',
        "setup.cfg": "[options.entry_points]\nconsole_scripts =\n    ozz = ozzlewick.cli:main\n",
    }
    result = _reach(tmp_path, files)
    assert _titles(result) == ["Package ozzlewick/agents/ is not reached from any entry point"]
    assert "entry point (setup.cfg:3)" in [e.describe() for e in result.entries]
