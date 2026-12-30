"""JavaScript, TypeScript and JSX facts: body kinds and what event handlers really do."""

from __future__ import annotations

import textwrap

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
