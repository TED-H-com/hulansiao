"""JavaScript, TypeScript and JSX facts: body kinds and what event handlers really do."""

from __future__ import annotations

import textwrap
import time
from collections.abc import Callable

import pytest
from tree_sitter import Parser

from hulansiao.engines.repo_forensics.jsast import analyze_script
from hulansiao.engines.repo_forensics.syntax import (
    GRAMMARS,
    BodyKind,
    ClassInfo,
    FunctionInfo,
    HandlerInfo,
    HandlerKind,
    Source,
    parse_source,
)
from hulansiao.engines.repo_forensics.tree import RepoFile

Analysis = tuple[dict[str, FunctionInfo], dict[str, ClassInfo], list[HandlerInfo]]


def _analyze(code: str, language: str = "javascript", path: str = "web/App.jsx") -> Analysis:
    data = textwrap.dedent(code).encode()
    syntax = parse_source(Parser(GRAMMARS[language]), data)
    assert syntax is not None
    assert not syntax.root_node.has_error
    functions, classes, handlers = analyze_script(
        Source(RepoFile(path, len(data), data), language, syntax)
    )
    return {f.qualname: f for f in functions}, {c.qualname: c for c in classes}, handlers


def test_function_forms_and_body_kinds() -> None:
    functions, classes, _ = _analyze(
        """
        export function deployAgents(config) {}

        function later() {
          // TODO: schedule the run
        }

        const stop = () => { return; };

        export const status = () => ({ state: "ok", agents: 64, uptime: 99.9 });

        class Engine {
          run(task) {
            throw new Error("Not implemented yet");
          }
          tick() {
            return this.clock.now();
          }
        }

        const api = {
          ping() {},
          async load(id) { return fetch(`/items/${id}`); },
        };

        module.exports.reset = function () {};
        """
    )
    kinds = {name: fn.kind for name, fn in functions.items()}
    assert kinds == {
        "deployAgents": BodyKind.EMPTY,
        "later": BodyKind.TODO_ONLY,
        "stop": BodyKind.RETURN_ONLY,
        "status": BodyKind.LITERAL_RETURN,
        "Engine.run": BodyKind.NOT_IMPLEMENTED,
        "Engine.tick": BodyKind.REAL,
        "ping": BodyKind.EMPTY,
        "load": BodyKind.REAL,
        "reset": BodyKind.EMPTY,
    }
    assert functions["deployAgents"].exported
    assert not functions["later"].exported
    assert functions["status"].exported
    assert functions["deployAgents"].ignored_params == ("config",)
    assert functions["later"].marker == "// TODO: schedule the run"
    assert functions["Engine.run"].class_name == "Engine"
    assert functions["Engine.run"].marker_line == 14
    assert functions["ping"].class_name is None
    assert classes["Engine"].methods == {"run", "tick"}


def test_sleep_then_literal_is_simulated() -> None:
    functions, _, _ = _analyze(
        """
        export const fetchMetrics = async (range) => {
          await sleep(1500);
          return { latency: 12, throughput: 9000, uptime: 99.99 };
        };

        export const later = () =>
          new Promise((resolve) => setTimeout(() => resolve({ a: 1, b: 2, c: 3 }), 900));

        export async function poll(job) {
          await delay(100);
          return job.result();
        }

        export const embedded = () => JSON.parse('[{"id": 1}, {"id": 2}]');
        """
    )
    metrics = functions["fetchMetrics"]
    assert metrics.kind is BodyKind.SIMULATED
    assert metrics.marker_line == 3
    assert metrics.marker == "await sleep(1500);"
    assert metrics.literal is not None
    assert metrics.literal.keys == (
        "latency",
        "throughput",
        "uptime",
    )
    later = functions["later"]
    assert later.kind is BodyKind.SIMULATED
    assert later.literal is not None
    assert later.literal.record_like
    assert functions["poll"].kind is BodyKind.REAL
    embedded = functions["embedded"].literal
    assert embedded is not None
    assert embedded.from_json
    assert embedded.record_like


def test_typescript_parameters_and_abstract_classes() -> None:
    functions, classes, _ = _analyze(
        """
        export abstract class Store<T> {
          abstract get(key: string): T;
          close(): void {}
        }

        export class Memory extends Store<string> {
          get(key: string, fallback?: string, ...rest: string[]): string {
            return key;
          }
        }

        export function build({ name, size }: Options, [first]: number[] = []): void {}
        """,
        language="typescript",
        path="src/store.ts",
    )
    assert classes["Store"].abstract
    assert classes["Memory"].bases == ("Store",)
    get = functions["Memory.get"]
    assert get.params == ("key", "fallback", "*rest")
    assert get.ignored_params == ("fallback",)
    assert functions["build"].params == ("name", "size", "first")


def test_jsx_handlers_that_do_nothing() -> None:
    _, _, handlers = _analyze(
        """
        import { useState } from "react";

        function handleSubmit(event) {
          event.preventDefault();
          console.log("submitted", event);
        }

        function save() {}

        export default function App() {
          const [count, setCount] = useState(0);
          return (
            <main>
              <button onClick={() => {}}>Deploy agents</button>
              <form onSubmit={handleSubmit}><input /></form>
              <button onClick={() => alert("Coming soon!")} aria-label="Export">
                <span>Export</span>
              </button>
              <button onClick={() => save()}>Save</button>
              <a href="#" onClick={(e) => e.preventDefault()} title="Docs" />
              <button onClick={() => setCount(count + 1)}>Count</button>
              <div onClick={(e) => e.stopPropagation()}>Panel</div>
              <button onClick={props.onClose}>Close</button>
            </main>
          );
        }
        """
    )
    found = {(h.attribute, h.label): h for h in handlers}
    assert set(found) == {
        ("onClick", "Deploy agents"),
        ("onSubmit", ""),
        ("onClick", "Export"),
        ("onClick", "Save"),
        ("onClick", "Docs"),
    }
    deploy = found[("onClick", "Deploy agents")]
    assert (deploy.kind, deploy.element, deploy.line_start) == (HandlerKind.EMPTY, "button", 15)
    assert deploy.quote == "onClick={() => {}}"
    assert deploy.target is None
    submit = found[("onSubmit", "")]
    assert submit.kind is HandlerKind.LOG_ONLY
    assert submit.target is not None
    assert submit.target.qualname == "handleSubmit"
    assert submit.detail == "handleSubmit (lines 4-7)"
    assert found[("onClick", "Export")].kind is HandlerKind.MESSAGE_ONLY
    saved = found[("onClick", "Save")]
    assert saved.kind is HandlerKind.EMPTY
    assert saved.target is not None
    assert saved.target.qualname == "save"
    assert found[("onClick", "Docs")].element == "a"


def test_class_component_handlers_resolve_methods() -> None:
    _, _, handlers = _analyze(
        """
        class Toolbar extends React.Component {
          onRun() {
            console.info("run");
          }
          render() {
            return <button onClick={this.onRun}>Run</button>;
          }
        }
        """
    )
    assert len(handlers) == 1
    assert handlers[0].kind is HandlerKind.LOG_ONLY
    assert handlers[0].target is not None
    assert handlers[0].target.qualname == "Toolbar.onRun"


def test_documented_no_ops_are_marked() -> None:
    functions, _, _ = _analyze(
        """
        export class TokenCounter {
          // No-op: nothing to free in pure JS
          free() {}
          reset() {}
        }

        // No cleanup needed for this worker
        export const onWorkerTermination = async () => {};
        """,
        language="typescript",
        path="src/counter.ts",
    )
    assert functions["TokenCounter.free"].intentional
    assert not functions["TokenCounter.reset"].intentional
    assert functions["onWorkerTermination"].intentional


def test_object_literal_members_are_marked() -> None:
    functions, _, _ = _analyze(
        """
        export const defaults = {
          onProgress(sent, total) {},
          onError: (error) => {},
        };

        export class Uploader {
          onDone() {}
        }

        export const onRequest = () => {};
        """
    )
    assert functions["onProgress"].member
    assert functions["onError"].member
    assert not functions["Uploader.onDone"].member
    assert not functions["onRequest"].member


def test_constructors_that_only_keep_their_arguments_are_marked() -> None:
    functions, _, _ = _analyze(
        """
        class Kept extends Base {
          constructor(agents, options = {}) {
            super(options);
            this.agents = agents ?? [];
            this.options = Object.assign({}, DEFAULTS, { ...options, retries: 3 });
            this.byName = new Map();
            this.count += 1;
          }
        }

        class Indexed {
          constructor(docs) {
            this.terms = new Set(docs.flatMap((doc) => doc.split(" ")));
          }
        }

        class Bound {
          constructor() {
            this.onClick = this.onClick.bind(this);
          }
        }

        class Checked {
          constructor(limit) {
            if (limit < 1) throw new RangeError("limit must be positive");
            this.limit = limit;
          }
        }
        """,
        language="typescript",
        path="src/kept.ts",
    )
    assert functions["Kept.constructor"].stores_only
    for name in ("Indexed.constructor", "Bound.constructor", "Checked.constructor"):
        assert not functions[name].stores_only, name


@pytest.mark.parametrize(
    "code",
    [
        "const x = " + "[" * 20000 + "]" * 20000 + ";\n",
        "export const f = () => " + "[" * 20000 + "]" * 20000 + ";\n",
        "export function f() {" + "{" * 5000 + "}" * 5000 + "}\n",
    ],
    ids=["deep-array", "deep-returned-array", "deep-blocks"],
)
def test_adversarially_deep_nesting_does_not_recurse(code: str) -> None:
    functions, _, _ = _analyze(code)
    assert all(isinstance(f, FunctionInfo) for f in functions.values())


def test_nested_definitions_keep_their_facts() -> None:
    functions, classes, handlers = _analyze(
        """
        export function setup(config, unused) {
          // Intentionally empty: the host replaces these callbacks
          const onOpen = () => {}, onClose = () => {};
          function later() {}
          const Panel = class {
            render(props) {
              return (
                <ul>
                  <li>
                    <button onClick={() => {}}>Remove</button>
                    <a onClick={() => {}} aria-label="Close" />
                  </li>
                </ul>
              );
            }
          };
          return () => config.mode;
        }
        """
    )
    assert functions["setup"].ignored_params == ("unused",)
    assert functions["setup.onOpen"].intentional
    assert functions["setup.onClose"].intentional
    assert not functions["setup.later"].intentional
    assert set(classes) == {"setup.Panel"}
    assert functions["setup.Panel.render"].class_name == "Panel"
    assert [(h.element, h.label) for h in handlers] == [("button", "Remove"), ("a", "Close")]


def test_deeply_nested_definitions_keep_short_qualnames() -> None:
    # Every qualname repeated the names of all the definitions around it: memory quadratic
    # in the nesting depth, gigabytes for a hostile file of 2 MB. The names around are cut,
    # and a method's qualname still starts with its class's.
    depth = 300
    functions, classes, _ = _analyze(
        "".join(f"function level{i}() {{\n" for i in range(depth))
        + "class Deep {\n  run() { return 1; }\n}\n"
        + "}\n" * depth
    )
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


def _source(code: str, language: str = "javascript") -> Source:
    data = code.encode()
    syntax = parse_source(Parser(GRAMMARS[language]), data)
    assert syntax is not None
    assert not syntax.root_node.has_error
    path = "web/App.tsx" if language == "tsx" else "web/app.js"
    return Source(RepoFile(path, len(data), data), language, syntax)


def _analysis_cpu_time(src: Source) -> float:
    """Least CPU time of three analyses of src."""
    runs = []
    for _ in range(3):
        started = time.process_time()
        analyze_script(src)
        runs.append(time.process_time() - started)
    return min(runs)


def _nested(
    prefix: str, opening: str, core: str, closing: str, suffix: str
) -> Callable[[int], str]:
    """A script of `depth` levels: each `opening` (@ is the level's number), then `core`, then
    a `closing` for each level."""

    def script(depth: int) -> str:
        levels = "".join(opening.replace("@", str(level)) for level in range(depth))
        return prefix + levels + core + closing * depth + suffix

    return script


@pytest.mark.parametrize(
    ("language", "script", "depth", "shallow"),
    [
        pytest.param(
            "javascript", _nested("", "function f@(a) {\n", "", "}\n", ""), 400, 20, id="functions"
        ),
        pytest.param(
            "javascript",
            _nested(
                "const o = {\n",
                "f@() { console.log({\n",
                "",
                '}); throw new Error("not implemented"); }\n',
                "};\n",
            ),
            400,
            20,
            id="stubs-in-logged-objects",
        ),
        pytest.param(
            "javascript",
            _nested(
                "", "const f@ = () => new Promise((r) => setTimeout(() => {\n", "", "}, 9));\n", ""
            ),
            400,
            20,
            id="timers-in-promises",
        ),
        pytest.param(
            "javascript",
            _nested(
                "const o = {\n", "async f@() { await sleep({\n", "", "}); return 1; }\n", "};\n"
            ),
            400,
            20,
            id="sleeps-in-arguments",
        ),
        pytest.param(
            "javascript",
            _nested("const o = {\n", 'f@() { throw new Error("x" + {\n', "", "}); }\n", "};\n"),
            400,
            20,
            id="objects-in-thrown-messages",
        ),
        # tree-sitter finds a parent or a sibling by searching down from the root: asking for
        # them once per function shows at depths in the thousands.
        pytest.param(
            "javascript",
            _nested("", "function f@(a) {\n  function g@() {}\n", "", "}\n", ""),
            1000,
            50,
            id="empty-functions-at-each-level",
        ),
        pytest.param(
            "javascript",
            _nested("", "const C@ = class {\n  m@() {\n", "", "}\n};\n", ""),
            1000,
            50,
            id="classes-in-methods",
        ),
        pytest.param(
            "tsx",
            _nested(
                "const App = () => (", "<b onClick={() => console.log(\n", "1", ")} />\n", ");\n"
            ),
            3000,
            30,
            id="handlers-in-handlers",
        ),
    ],
)
def test_nested_functions_are_analysed_in_linear_time(
    language: str, script: Callable[[int], str], depth: int, shallow: int
) -> None:
    # A function holds every function nested in it. Reading them all again for each function
    # around them (identifiers, comments, thrown text, timers) or asking tree-sitter for
    # parents took time quadratic in the nesting depth: minutes for a hostile file of a few
    # hundred kilobytes, and no cancel is seen while a file is analysed. One deep file now
    # costs about as much as many shallow files of the same size.
    deep_time = _analysis_cpu_time(_source(script(depth), language))
    shallow_time = _analysis_cpu_time(_source(script(shallow) * (depth // shallow), language))
    # Linear work gives a ratio near 1, quadratic work a ratio near depth / shallow.
    resolution = time.get_clock_info("process_time").resolution
    assert deep_time < 8 * shallow_time + 10 * resolution


def test_declarators_share_the_comments_above_their_statement() -> None:
    # The comments right above a statement document each function it declares. Reading the
    # whole run of comments again for every declarator took time quadratic in its length.
    def script(count: int) -> str:
        declarators = ", ".join(f"f{i} = () => {{}}" for i in range(count))
        return "// callbacks the host replaces\n" * count + f"const {declarators};\n"

    one_statement = _analysis_cpu_time(_source(script(1000)))
    many_statements = _analysis_cpu_time(_source(script(50) * 20))
    resolution = time.get_clock_info("process_time").resolution
    assert one_statement < 8 * many_statements + 10 * resolution


def _components(handlers: int) -> str:
    """A component whose one element carries `handlers` click handlers and no label."""
    attributes = " ".join(["onClick={() => {}}"] * handlers)
    return f"const A = () => <b {attributes} />;\n"


def test_handlers_of_one_element_are_labelled_in_linear_time() -> None:
    # Every handler attribute searched its element's other attributes for a label (and read
    # its text) again: an element with thousands of handlers took time quadratic in their
    # number. The label is now worked out once per element.
    one_element = _analysis_cpu_time(_source(_components(2000), "tsx"))
    many_elements = _analysis_cpu_time(_source(_components(50) * 40, "tsx"))
    resolution = time.get_clock_info("process_time").resolution
    assert one_element < 8 * many_elements + 10 * resolution


def test_every_handler_of_an_element_gets_its_label() -> None:
    code = (
        "const A = () => (\n"
        "  <button onClick={() => {}} onKeyDown={() => {}}>Save <b>now</b></button>\n"
        ");\n"
        'const B = () => <i onClick={() => {}} aria-label="Close" onFocus={() => {}} />;\n'
    )
    _functions, _classes, handlers = analyze_script(_source(code, "tsx"))
    labels = [(h.attribute, h.element, h.label) for h in handlers]
    assert labels == [
        ("onClick", "button", "Save now"),
        ("onKeyDown", "button", "Save now"),
        ("onClick", "i", "Close"),
        ("onFocus", "i", "Close"),
    ]


def test_a_handler_resolves_to_the_nearest_definition_above_it() -> None:
    code = (
        "function save() { console.log('first'); }\n"
        "const A = () => <b onClick={save}>One</b>;\n"
        "function save() {}\n"
        "const B = () => <i onClick={save}>Two</i>;\n"
        "const C = () => <u onClick={later}>Three</u>;\n"
        "function later() { console.log('x'); }\n"
    )
    _functions, _classes, handlers = analyze_script(_source(code, "tsx"))
    targets = {h.label: h.target for h in handlers}
    first, second, third = targets["One"], targets["Two"], targets["Three"]
    assert first is not None
    assert first.line_start == 1
    assert second is not None
    assert second.line_start == 3
    assert third is not None
    assert third.line_start == 6  # none above: the first definition of the name
