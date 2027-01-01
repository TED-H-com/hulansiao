"""Test-suite audit: tests that call a mock of the code they test, and constant assertions."""

from __future__ import annotations

import textwrap
from datetime import date
from pathlib import Path

from tree_sitter import Parser

from hulansiao.core.limits import Limits
from hulansiao.core.models import Basis, FileLinesAnchor, Finding, FindingTag, ImpactTier
from hulansiao.engines.repo_forensics.codeindex import build_index
from hulansiao.engines.repo_forensics.gitinfo import read_git_info
from hulansiao.engines.repo_forensics.layout import language_of
from hulansiao.engines.repo_forensics.smells import code_findings
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.syntax import GRAMMARS, Source, parse_source
from hulansiao.engines.repo_forensics.testsuite import (
    MockTarget,
    OwnerKind,
    SuiteProblem,
    SuiteProblemKind,
    analyze_python_tests,
    analyze_script_tests,
    module_name,
    unit_name,
)
from hulansiao.engines.repo_forensics.tree import RepoFile, walk_repo
from hulansiao_testkit.repos import write_files

MOCKED = SuiteProblemKind.MOCKED_UNIT
TAUTOLOGY = SuiteProblemKind.TAUTOLOGY


def _problems(path: str, code: str) -> list[SuiteProblem]:
    data = textwrap.dedent(code).encode()
    language = language_of(path)
    assert language is not None
    syntax = parse_source(Parser(GRAMMARS[language]), data)
    assert syntax is not None
    src = Source(RepoFile(path, len(data), data), language, syntax)
    return analyze_python_tests(src) if language == "python" else analyze_script_tests(src)


def _by_test(problems: list[SuiteProblem]) -> dict[str, SuiteProblem]:
    return {p.test: p for p in problems}


def test_patched_method_called_through_an_instance() -> None:
    problems = _problems(
        "tests/test_engine.py",
        """\
        from unittest.mock import patch

        from ozz.engine import Engine


        @patch("ozz.engine.Engine.run_task", return_value={"status": "done"})
        def test_run_task(mock_run):
            result = Engine().run_task("forecast")
            assert result["status"] == "done"
            assert mock_run.called


        @patch.object(Engine, "plan")
        def test_plan(plan_mock):
            engine = Engine()
            engine.plan("x")
            plan_mock.assert_called_once_with("x")
        """,
    )
    run, plan = problems
    assert run.kind is MOCKED
    assert run.test == "test_run_task"
    assert run.target == MockTarget(OwnerKind.CLASS, "Engine", "run_task", "ozz.engine.Engine")
    assert run.mock is not None
    assert (run.mock.line_start, run.use.line_start, run.test_line) == (6, 8, 7)
    assert run.use.quote == 'Engine().run_task("forecast")'
    assert not run.mock_checks_only  # it also asserts on the result
    assert plan.target is not None
    assert plan.target.label == "Engine.plan"
    assert plan.use.line_start == 16
    assert plan.mock_checks_only


def test_with_blocks_aliases_modules_and_spies() -> None:
    problems = _by_test(
        _problems(
            "tests/test_score.py",
            """\
            from unittest import mock

            import ozz.engine as eng
            from ozz import engine


            def test_alias_is_called_directly():
                with mock.patch("ozz.engine.score") as score:
                    score.return_value = 3
                    assert score(1) == 3


            def test_through_the_module(mocker):
                mocker.patch("ozz.engine.score", return_value=3)
                assert engine.score(1) == 3


            def test_through_an_import_alias(monkeypatch):
                monkeypatch.setattr("ozz.engine.score", lambda x: 3)
                assert eng.score(1) == 3


            def test_after_the_with_block_the_code_is_real():
                with mock.patch("ozz.engine.score"):
                    pass
                assert engine.score(1) == 1


            def test_wraps_keeps_behaviour():
                with mock.patch.object(engine, "score", wraps=engine.score) as spy:
                    assert engine.score(1) == 1
                spy.assert_called_once()


            def test_a_mocked_dependency_is_fine(mocker):
                get = mocker.patch("ozz.engine.requests.get")
                get.return_value.json.return_value = {"v": 1}
                assert engine.fetch_value() == 1


            def test_object_attribute_replaced(monkeypatch):
                def fake_score(x):
                    return 3

                engine.Scorer.best = fake_score
                monkeypatch.setattr(engine.cache, "lookup", fake_score)
                assert engine.cache.lookup(1) == 3
            """,
        )
    )
    assert sorted(problems) == [
        "test_alias_is_called_directly",
        "test_object_attribute_replaced",
        "test_through_an_import_alias",
        "test_through_the_module",
    ]
    module_target = MockTarget(OwnerKind.MODULE, "ozz.engine", "score", "ozz.engine")
    assert problems["test_alias_is_called_directly"].target == module_target
    assert problems["test_alias_is_called_directly"].use.quote == "score(1)"
    assert problems["test_through_the_module"].target == module_target
    assert problems["test_through_an_import_alias"].use.quote == "eng.score(1)"
    replaced = problems["test_object_attribute_replaced"].target
    # the owner's name was imported with `from ozz import engine`
    assert replaced == MockTarget(OwnerKind.OBJECT, "engine.cache", "lookup", "ozz.engine")


def test_injected_mocks_follow_the_decorator_order() -> None:
    (problem,) = _problems(
        "tests/test_order.py",
        """\
        import unittest
        from unittest.mock import patch


        class EngineTests(unittest.TestCase):
            @patch("ozz.engine.Engine.plan")
            @patch("ozz.engine.Engine.run_task")
            def test_order(self, run_task, plan):
                run_task.return_value = 1
                self.assertEqual(plan(), run_task.return_value)
        """,
    )
    assert problem.test == "EngineTests.test_order"
    assert problem.target is not None
    assert problem.target.label == "Engine.plan"  # the lowest decorator is the first argument
    assert problem.mock is not None
    assert problem.mock.line_start == 6


def test_constant_assertions() -> None:
    problems = _by_test(
        _problems(
            "tests/test_constants.py",
            """\
            import pytest


            def test_placeholder():
                assert True


            def test_tuple_assert():
                assert (1 == 2, "never fails")


            def test_smoke():
                build_report()
                assert 1


            class TestEngine:
                def test_equal_literals(self):
                    self.assertEqual(1, 1)

                def test_same_expression(self):
                    value = compute()
                    assert value is value

                def test_raises_counts(self):
                    with pytest.raises(ValueError):
                        compute(-1)
                    assert True

                def test_real(self):
                    assert compute(2) == 4

                def test_false_literal_is_not_constant_true(self):
                    assert 0.0


            @pytest.mark.skip(reason="flaky")
            def test_skipped():
                assert True
            """,
        )
    )
    shapes = {name: (p.kind, p.smoke, p.use.line_start) for name, p in problems.items()}
    assert shapes == {
        "test_placeholder": (TAUTOLOGY, False, 5),
        "test_tuple_assert": (TAUTOLOGY, False, 9),
        "test_smoke": (TAUTOLOGY, True, 14),
        "TestEngine.test_equal_literals": (TAUTOLOGY, False, 19),
        "TestEngine.test_same_expression": (TAUTOLOGY, True, 23),
    }
    assert problems["test_placeholder"].use.quote == "assert True"


def test_repeated_python_expressions_can_observe_different_values() -> None:
    problems = _problems(
        "tests/test_readings.py",
        """\
        def test_sequence(it):
            assert next(it) == next(it)

        def test_property(sensor):
            assert sensor.value <= sensor.value

        def test_index(cache):
            assert cache["entry"] is cache["entry"]

        def test_nan(value):
            assert value == value

        def test_fstring(it):
            assert f"{next(it)}" == f"{next(it)}"

        def test_new_lists():
            assert list() is list()

        class TestQueue:
            def test_pops(self):
                self.assertEqual(queue.pop(), queue.pop())

            def test_instances(self):
                self.assertIs(Engine(), Engine())
        """,
    )
    assert problems == []


def test_script_spies_prototypes_and_placeholders() -> None:
    problems = _by_test(
        _problems(
            "web/test/widgets.spec.js",
            """\
            import { api } from "../src/api";
            import { Engine } from "../src/engine";

            describe("widgets", () => {
              describe("nested", () => {
                it("returns the canned list", async () => {
                  jest.spyOn(api, "fetchAll").mockResolvedValue([1, 2]);
                  expect(await api.fetchAll()).toEqual([1, 2]);
                });
              });

              it("calls through a bare spy", async () => {
                const spy = jest.spyOn(api, "fetchAll");
                await api.fetchAll();
                expect(spy).toHaveBeenCalled();
              });

              it("reaches instances through the prototype", () => {
                Engine.prototype.run = jest.fn().mockReturnValue("done");
                const engine = new Engine();
                expect(engine.run()).toBe("done");
              });

              it("gives the spy a behaviour later", () => {
                const spy = jest.spyOn(api, "count");
                spy.mockReturnValue(3);
                expect(api.count()).toBe(3);
              });

              it("is a placeholder", () => {
                expect(true).toBe(true);
              });

              it.skip("is skipped", () => {
                expect(1).toBeTruthy();
              });

              test("uses chai", () => {
                expect(true).to.be.true;
              });

              test("checks a real value", () => {
                expect(new Engine().size()).toBe(3);
              });
            });
            """,
        )
    )
    shapes = {name: (p.kind, p.target.label if p.target else "") for name, p in problems.items()}
    assert shapes == {
        "returns the canned list": (MOCKED, "api.fetchAll"),
        "reaches instances through the prototype": (MOCKED, "Engine.run"),
        "gives the spy a behaviour later": (MOCKED, "api.count"),
        "is a placeholder": (TAUTOLOGY, ""),
        "uses chai": (TAUTOLOGY, ""),
    }
    canned = problems["returns the canned list"]
    assert canned.mock is not None
    assert (canned.mock.line_start, canned.use.line_start) == (7, 8)
    assert problems["reaches instances through the prototype"].target == MockTarget(
        OwnerKind.CLASS, "Engine", "run", "../src/engine"
    )
    spied = problems["returns the canned list"].target
    assert spied is not None
    assert spied.origin == "../src/api"


def test_a_test_file_that_mocks_its_own_module() -> None:
    mocked = _problems(
        "web/src/__tests__/engine.test.ts",
        """\
        import { runTask } from "../engine";

        jest.mock("../engine", () => ({ runTask: jest.fn(() => ({ status: "done" })) }));
        jest.mock("../api");

        test("runs", () => {
          expect(runTask("x")).toEqual({ status: "done" });
        });
        """,
    )
    (problem,) = mocked
    assert problem.kind is SuiteProblemKind.MOCKED_MODULE
    assert problem.module == "../engine"
    assert problem.mock is not None
    assert (problem.use.line_start, problem.mock.line_start) == (1, 3)
    partial = _problems(
        "web/src/engine.test.ts",
        """\
        import { runTask } from "./engine";

        jest.mock("./engine", () => ({ ...jest.requireActual("./engine"), log: jest.fn() }));

        test("runs", () => {
          expect(runTask("x")).toEqual({ status: "done" });
        });
        """,
    )
    assert partial == []


def test_unit_and_module_names() -> None:
    assert unit_name("web/src/engine.test.ts") == "engine"
    assert unit_name("web/src/engine.e2e.spec.js") == "engine"
    assert unit_name("web/src/__tests__/Card.jsx") == "Card"
    assert unit_name("web/src/helpers.js") == ""
    assert module_name("../src/engine.js") == "engine"
    assert module_name("./agents/index") == "agents"
    assert module_name("@/lib/engine") == "engine"


ENGINE = """\
class Engine:
    def run_task(self, task):
        return {"task": task, "status": self.plan(task)}

    def plan(self, task):
        return sorted(task.split())
"""


def _findings(root: Path, files: dict[str, str]) -> list[Finding]:
    write_files(root, files)
    tree = walk_repo(root, Limits())
    snap = Snapshot(tree, read_git_info(root), date(2026, 12, 30), "demo")
    found = code_findings(snap, build_index(tree, lambda: None))
    return [f for f in found.findings if f.detector.startswith("repo.tests.")]


def _anchor(finding: Finding, index: int) -> FileLinesAnchor:
    anchor = finding.evidence[index]
    assert isinstance(anchor, FileLinesAnchor)
    return anchor


def test_findings_only_for_code_the_repository_defines(tmp_path: Path) -> None:
    tests = textwrap.dedent(
        """\
        import os
        from unittest.mock import patch

        from ozz.engine import Engine


        @patch("ozz.engine.Engine.run_task", return_value={"status": "done"})
        def test_run_task(mock_run):
            assert Engine().run_task("x")["status"] == "done"


        @patch("os.path.exists", return_value=True)
        def test_exists(mock_exists):
            assert os.path.exists("/nowhere")


        def test_placeholder():
            assert True


        def test_smoke():
            Engine().plan("a b")
            assert True
        """
    )
    found = _findings(
        tmp_path,
        {
            "src/ozz/__init__.py": "",
            "src/ozz/engine.py": ENGINE,
            "tests/test_engine.py": tests,
            "tests/fixtures/sample_test.py": "def test_sample():\n    assert True\n",
            "web/src/engine.ts": "export function runTask(task) { return task; }\n",
            "web/src/__tests__/engine.test.ts": (
                'import { runTask } from "../engine";\njest.mock("../engine");\n'
                'test("runs", () => { expect(runTask("x")).toBe(undefined); });\n'
            ),
            "web/src/__tests__/ghost.test.ts": (
                'import { haunt } from "../ghost";\njest.mock("../ghost");\n'
                'test("haunts", () => { expect(haunt()).toBe(undefined); });\n'
            ),
            "web/src/api.ts": "export const api = { async load() { return fetchRows(); } };\n",
            "web/src/clock.ts": "export function now() { return performance.now(); }\n",
            "web/test/api.spec.ts": textwrap.dedent(
                """\
                import { api } from "../src/api";

                test("loads", async () => {
                  jest.spyOn(api, "load").mockResolvedValue([1]);
                  expect(await api.load()).toEqual([1]);
                });

                test("freezes time", () => {
                  jest.spyOn(Date, "now").mockReturnValue(0);
                  expect(Date.now()).toBe(0);
                });
                """
            ),
        },
    )
    titles = {f.title: f for f in found}
    # Date.now is not the repository's code even though web/src/clock.ts defines now().
    assert sorted(titles) == [
        "engine.test.ts mocks the module it tests (../engine)",
        "loads calls a mock of api.load",
        "test_placeholder asserts only conditions that always hold",
        "test_run_task calls a mock of Engine.run_task",
        "test_smoke asserts only conditions that always hold",
    ]
    mocked = titles["test_run_task calls a mock of Engine.run_task"]
    assert mocked.detector == "repo.tests.mocked_unit"
    assert mocked.tags == (FindingTag.MOCKED_UNIT_UNDER_TEST,)
    assert mocked.basis is Basis.DETERMINISTIC
    assert mocked.confidence == 0.9
    assert mocked.claim.impact is ImpactTier.SUPPORTING_DETAIL
    decorator, call = _anchor(mocked, 0), _anchor(mocked, 1)
    assert (decorator.path, decorator.line_start, call.line_start) == ("tests/test_engine.py", 7, 9)
    assert decorator.quote is not None
    assert decorator.quote.startswith('@patch("ozz.engine.Engine.run_task"')
    assert "As of 2026-12-30" in mocked.explanation
    assert "Flagged for human review" in mocked.explanation
    placeholder = titles["test_placeholder asserts only conditions that always hold"]
    assert placeholder.claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert "calls no code" in placeholder.explanation
    smoke = titles["test_smoke asserts only conditions that always hold"]
    assert smoke.claim.impact is ImpactTier.BACKGROUND_TRIVIA
    module = titles["engine.test.ts mocks the module it tests (../engine)"]
    assert module.detector == "repo.tests.mocked_module"
    assert [_anchor(module, i).line_start for i in range(2)] == [2, 1]
