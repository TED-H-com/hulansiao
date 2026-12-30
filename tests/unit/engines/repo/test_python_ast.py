"""Python body classification: what each function really does, from its syntax tree."""

from __future__ import annotations

import textwrap
import time
from collections.abc import Callable

import pytest
from tree_sitter import Parser

from hulansiao.engines.repo_forensics.pyast import analyze_python
from hulansiao.engines.repo_forensics.syntax import (
    GRAMMARS,
    BodyKind,
    ClassInfo,
    FunctionInfo,
    Source,
    parse_source,
)
from hulansiao.engines.repo_forensics.tree import RepoFile


def _analyze(code: str) -> tuple[dict[str, FunctionInfo], dict[str, ClassInfo]]:
    data = textwrap.dedent(code).encode()
    syntax = parse_source(Parser(GRAMMARS["python"]), data)
    assert syntax is not None
    functions, classes = analyze_python(
        Source(RepoFile("pkg/mod.py", len(data), data), "python", syntax)
    )
    return {f.qualname: f for f in functions}, {c.qualname: c for c in classes}


def _kinds(code: str) -> dict[str, BodyKind]:
    return {name: fn.kind for name, fn in _analyze(code)[0].items()}


def test_placeholder_bodies_are_told_apart() -> None:
    kinds = _kinds(
        '''
        def a(x):
            pass

        def b(x):
            ...

        def c(x):
            """Does the thing."""

        def d(x):
            raise NotImplementedError

        def e(x):
            raise NotImplementedError("coming soon")

        def f(x):
            # TODO: wire the planner
            pass

        def g(x):
            return None

        def h(x):
            return x + 1

        def i(x):
            logger.info("starting %s", x)
            raise RuntimeError("not implemented yet")

        def j(x):
            """Plan the route.

            TODO: call the planner.
            """
        '''
    )
    assert kinds == {
        "a": BodyKind.PASS,
        "b": BodyKind.ELLIPSIS,
        "c": BodyKind.DOCSTRING_ONLY,
        "d": BodyKind.NOT_IMPLEMENTED,
        "e": BodyKind.NOT_IMPLEMENTED,
        "f": BodyKind.TODO_ONLY,
        "g": BodyKind.RETURN_ONLY,
        "h": BodyKind.REAL,
        "i": BodyKind.NOT_IMPLEMENTED,
        "j": BodyKind.TODO_ONLY,
    }


def test_real_work_before_a_raise_is_not_a_placeholder() -> None:
    kinds = _kinds(
        """
        def guard(x):
            if x is None:
                raise NotImplementedError
            return x

        def validate(x):
            check(x)
            raise ValueError("bad input")
        """
    )
    assert kinds == {"guard": BodyKind.REAL, "validate": BodyKind.REAL}


def test_marker_line_points_at_the_deciding_statement() -> None:
    functions, _ = _analyze(
        """
        class Orchestrator:
            def dispatch(self, task):
                '''Send task to every agent.'''
                pass

            def replan(self, task):
                # TODO: re-plan when an agent fails
                pass
        """
    )
    dispatch, replan = functions["Orchestrator.dispatch"], functions["Orchestrator.replan"]
    assert (dispatch.line_start, dispatch.line_end, dispatch.marker_line) == (3, 5, 5)
    assert dispatch.marker == "pass"
    assert replan.marker_line == 8
    assert replan.marker == "# TODO: re-plan when an agent fails"


def test_methods_drop_self_and_record_ignored_parameters() -> None:
    functions, classes = _analyze(
        """
        class Engine:
            def run(self, task, budget, *args, _hint=None, **kwargs):
                return task

            @staticmethod
            def build(config):
                pass

            @classmethod
            def load(cls, path):
                return cls()
        """
    )
    run = functions["Engine.run"]
    assert run.params == ("task", "budget", "*args", "_hint", "*kwargs")
    assert run.ignored_params == ("budget",)
    assert run.class_name == "Engine"
    assert functions["Engine.build"].params == ("config",)
    assert functions["Engine.build"].decorators == ("staticmethod",)
    assert functions["Engine.load"].params == ("path",)
    assert classes["Engine"].methods == {"run", "build", "load"}


def test_literal_returns_capture_record_shape() -> None:
    functions, _ = _analyze(
        """
        import json

        def leads(region):
            return [
                {"name": "Ada", "company": "Quillfeather", "score": 91},
                {"name": "Bo", "company": "Brambleford", "score": 87},
            ]

        def metrics():
            result = {"accuracy": 0.97, "recall": 0.95, "f1": 0.96}
            print("done")
            return result

        def embedded():
            return json.loads('[{"id": 1}, {"id": 2}]')

        def label(x):
            return f"value {x}"

        def pair():
            return (1, 2)
        """
    )
    leads = functions["leads"]
    assert leads.kind is BodyKind.LITERAL_RETURN
    assert leads.literal is not None
    assert (leads.literal.line_start, leads.literal.line_end) == (5, 8)
    assert leads.literal.keys == ("name", "company", "score")
    assert leads.literal.record_like
    assert leads.literal.container
    assert leads.ignored_params == ("region",)
    metrics = functions["metrics"]
    assert metrics.kind is BodyKind.LITERAL_RETURN
    assert metrics.literal is not None
    assert metrics.literal.line_start == 11
    embedded = functions["embedded"]
    assert embedded.literal is not None
    assert embedded.literal.from_json
    assert embedded.literal.record_like
    assert functions["label"].kind is BodyKind.REAL
    pair = functions["pair"].literal
    assert pair is not None
    assert pair.container
    assert not pair.record_like


def test_sleep_then_literal_is_simulated_work() -> None:
    functions, _ = _analyze(
        """
        import asyncio, time

        def analyze_market(ticker):
            time.sleep(2)
            print("Analyzing", ticker)
            return {"ticker": "ACME", "score": 0.93, "trend": "up"}

        async def train(model):
            for epoch in range(10):
                await asyncio.sleep(0.5)
                print(f"epoch {epoch}")

        def poll(job):
            while True:
                time.sleep(1)
                if job.done():
                    return job.result()
        """
    )
    market = functions["analyze_market"]
    assert market.kind is BodyKind.SIMULATED
    assert market.marker_line == 5
    assert market.marker == "time.sleep(2)"
    assert market.literal is not None
    assert market.literal.keys == ("ticker", "score", "trend")
    train = functions["train"]
    assert train.kind is BodyKind.SIMULATED
    assert train.literal is None
    assert functions["poll"].kind is BodyKind.REAL


def test_classes_record_bases_and_abstractness() -> None:
    _, classes = _analyze(
        """
        from abc import ABC, ABCMeta
        from typing import Generic, Protocol, TypeVar

        T = TypeVar("T")

        class Store(Protocol[T]):
            def get(self, key: str) -> T: ...

        class Base(ABC):
            pass

        class Meta(metaclass=ABCMeta):
            pass

        class Concrete(Base, Generic[T]):
            class Inner:
                pass
        """
    )
    assert classes["Store"].abstract
    assert classes["Store"].bases == ("Protocol",)
    assert classes["Base"].abstract
    assert classes["Meta"].abstract
    assert not classes["Concrete"].abstract
    assert classes["Concrete"].bases == ("Base", "Generic")
    assert classes["Concrete.Inner"].qualname == "Concrete.Inner"


def test_nested_definitions_get_qualified_names() -> None:
    functions, _ = _analyze(
        """
        def outer():
            def inner():
                pass
            return inner

        if True:
            def conditional():
                pass
        """
    )
    assert set(functions) == {"outer", "outer.inner", "conditional"}


def test_documented_no_ops_and_import_fallbacks_are_marked() -> None:
    functions, _ = _analyze(
        '''
        try:
            from fastlib import speedup
        except ImportError:
            def speedup(data):
                pass

        class Sink:
            # No-op: the sink drops everything on purpose.
            def write(self, data):
                pass

            def flush(self):
                """Does nothing: writes are unbuffered."""

            def close(self):
                pass  # intentionally empty

            def open(self):
                pass

            # Reconnect after a dropped link.
            def reconnect(self):
                pass
        '''
    )
    assert functions["speedup"].fallback
    assert functions["Sink.write"].intentional
    assert functions["Sink.flush"].intentional
    assert functions["Sink.close"].intentional
    for name in ("Sink.open", "Sink.reconnect"):
        assert not functions[name].intentional
        assert not functions[name].fallback


def test_constructors_that_only_keep_their_arguments_are_marked() -> None:
    functions, _ = _analyze(
        '''
        class Kept:
            def __init__(self, agents=None, *, limit: int = 20):
                """Keeps what it is given."""
                self.agents = list(agents or [])
                self.limit: int = limit
                self.first, self.rest = None, ()
                self.seen = self.calls = 0
                self.label = f"{limit} agents"
                super().__init__()

        class Indexed:
            def __init__(self, docs):
                self.terms = {word for doc in docs for word in doc.split()}

        class Loaded:
            def __init__(self, path):
                self.data = json.loads(Path(path).read_text())

        class Checked:
            def __init__(self, limit):
                if limit < 1:
                    raise ValueError("limit must be positive")
                self.limit = limit

        class Registered:
            def __init__(self, name):
                REGISTRY[name] = self

        class Totals:
            def __post_init__(self):
                self.total = sum(row.amount for row in self.rows)

            def configure(self, limit):
                self.limit = limit

        def __init__(self, value):
            self.value = value
        '''
    )
    assert functions["Kept.__init__"].stores_only
    for name in (
        "Indexed.__init__",
        "Loaded.__init__",
        "Checked.__init__",
        "Registered.__init__",
        "Totals.__post_init__",
        "Totals.configure",
        "__init__",
    ):
        assert not functions[name].stores_only, name


def test_decorators_are_recorded_without_arguments() -> None:
    functions, _ = _analyze(
        """
        @click.group(help="tools")
        def cli():
            pass

        @abc.abstractmethod
        def plan(self):
            ...
        """
    )
    assert functions["cli"].decorators == ("click.group",)
    assert functions["plan"].decorators == ("abc.abstractmethod",)


@pytest.mark.parametrize(
    "code",
    [
        "x = " + "[" * 20000 + "]" * 20000 + "\n",
        "def f(a):\n    return " + "[" * 20000 + "]" * 20000 + "\n",
        "def f(a):\n    return " + "{'k': " * 3000 + "1" + "}" * 3000 + "\n",
        "if a:\n" + "".join(" " * i + "if a:\n" for i in range(1, 300)) + " " * 300 + "pass\n",
    ],
    ids=["deep-list", "deep-returned-list", "deep-dict", "deep-blocks"],
)
def test_adversarially_deep_nesting_does_not_recurse(code: str) -> None:
    functions, _ = _analyze(code)
    assert all(isinstance(f, FunctionInfo) for f in functions.values())


def test_functions_with_parse_errors_are_not_judged() -> None:
    data = b"def broken(:\n\ndef fine(x):\n    pass\n"
    syntax = parse_source(Parser(GRAMMARS["python"]), data)
    assert syntax is not None
    functions, _ = analyze_python(Source(RepoFile("pkg/bad.py", len(data), data), "python", syntax))
    kinds = {f.name: f.kind for f in functions}
    assert kinds.get("broken", BodyKind.REAL) is BodyKind.REAL


def test_parameters_read_by_nested_functions_are_used() -> None:
    functions, _ = _analyze(
        """
        def handler(event, timeout, name):
            def respond():
                return event.body
            return send(respond(), timeout=5, label=config.name)
        """
    )
    assert functions["handler"].ignored_params == ("timeout", "name")
    assert functions["handler.respond"].kind is BodyKind.REAL


def test_deeply_nested_definitions_keep_short_qualnames() -> None:
    # Every qualname repeated the names of all the definitions around it: memory quadratic
    # in the nesting depth. The names around are cut, and a method's qualname still starts
    # with its class's.
    depth = 300
    code = "".join(" " * i + f"def level{i}():\n" for i in range(depth))
    code += " " * depth + "class Deep:\n" + " " * (depth + 1) + "def run(self):\n"
    functions, classes = _analyze(code + " " * (depth + 2) + "return 1\n")
    assert len(functions) == depth + 1
    assert max(len(qualname) for qualname in functions) < 300
    innermost = next(f for f in functions.values() if f.name == f"level{depth - 1}")
    assert innermost.qualname.startswith("level0.level1.level2.")
    assert innermost.qualname.endswith(f".level{depth - 1}")
    (deep,) = classes.values()
    assert deep.qualname.endswith(".Deep")
    assert len(deep.qualname) < 300
    run = next(f for f in functions.values() if f.name == "run")
    assert run.qualname == f"{deep.qualname}.run"
    assert run.class_name == "Deep"


def _nested_functions(depth: int) -> str:
    return "".join(" " * i + f"def f{i}(a):\n" for i in range(depth)) + " " * depth + "pass\n"


def _nested_classes(depth: int) -> str:
    lines = []
    for i in range(depth):
        lines.append(" " * (2 * i) + f"class C{i}:\n")
        lines.append(" " * (2 * i + 1) + f"def m{i}(self, a):\n")
    return "".join(lines) + " " * (2 * depth) + "pass\n"


def _analysis_cpu_time(code: str) -> float:
    """Least CPU time of three analyses of code (parsed once, outside the timing)."""
    data = code.encode()
    syntax = parse_source(Parser(GRAMMARS["python"]), data)
    assert syntax is not None
    assert not syntax.root_node.has_error
    src = Source(RepoFile("pkg/mod.py", len(data), data), "python", syntax)
    runs = []
    for _ in range(3):
        started = time.process_time()
        analyze_python(src)
        runs.append(time.process_time() - started)
    return min(runs)


@pytest.mark.parametrize(
    ("script", "depth", "shallow"),
    [
        pytest.param(_nested_functions, 400, 20, id="functions"),
        pytest.param(_nested_classes, 200, 10, id="classes-and-methods"),
    ],
)
def test_nested_functions_are_analysed_in_linear_time(
    script: Callable[[int], str], depth: int, shallow: int
) -> None:
    # A function holds every function nested in it. Reading them all again for each function
    # around them (the names its body reads, its comments) took time quadratic in the nesting
    # depth. One deep file now costs about as much as many shallow files of the same size.
    deep_time = _analysis_cpu_time(script(depth))
    shallow_time = _analysis_cpu_time(script(shallow) * (depth // shallow))
    # Linear work gives a ratio near 1, quadratic work a ratio near depth / shallow.
    resolution = time.get_clock_info("process_time").resolution
    assert deep_time < 8 * shallow_time + 10 * resolution
