# AGENTS.md: working rules for humans and coding agents

hulansiao audits pitch decks, guru posts, repositories, papers and news articles. It accuses
only with evidence, so the code that produces accusations is held to the same standard.

## Layout

```
src/hulansiao/
  core/        browser-safe data model, scoring, routing, limits, hardened ZIP/XML, numbers,
               process groups for git (core.processes)
  engines/     pptx_forensics, social_guru, repo_forensics, paper_forensics, news_forensics,
               adversarial (LLM second stage); engines see adapters only through core.ports
  llm/ net/ store/ vision/ report/ mock_upstream/   adapters and renderers (independent)
  service/     one audit pipeline + settings; the only place adapters are built and injected
  web/ mcp/    local web app (REST, SSE, WebSocket, UI) and MCP server over the service
  cli/         process entry point; `serve` and `mcp` launch the web app and MCP server
  browser.py   Pyodide facade for the in-browser deck check (browser-safe)
  data/        the dated AI tool registry (ai_tool_registry.yaml)
tests/         unit/, integration/, e2e/, regression/, fixtures/ (data, not collected),
               hulansiao_testkit/ (shared builders, importable as `hulansiao_testkit`)
```

`pyproject.toml` enforces the layering with import-linter: cli -> (web | mcp) -> service ->
(engines | adapters) -> core. Engines never import adapters, adapters never import engines,
and `core`, `engines.base`, `engines.pptx_forensics`, `report.html`, `report.markdown` and
the Pyodide facade `browser` must stay importable in Pyodide (no httpx, fastapi, starlette,
uvicorn, typer, rich, mcp).

## Gates

`scripts/check.sh` runs every gate of CI's main job: ruff check, ruff format --check,
mypy --strict, lint-imports, the orphan-code gate (`scripts/dead_code.py`), the licence gate
(`scripts/license_check.py`: no GPL, AGPL or LGPL among the runtime dependencies), pytest and
`uv build`. CI also smoke-tests the container image, `scripts/install.sh` and the wheel on
Windows and macOS.
Pytest markers: `sockets` (binds or connects TCP), `browser` (Playwright), `live` (real
third-party services, never in the default run), `slow`, `ocr` (needs the `ocr` extra).

## Rules

1. No stubs in production code: no TODO/FIXME, `NotImplementedError`, empty bodies, fake
   arrays standing in for data, or flags and buttons without wired behaviour.
2. Every finding carries at least one evidence anchor (`core.models.EvidenceAnchor`) that a
   reader can open: slide + part + XPath, `path:line_start-line_end`, image bbox, text
   span, external URL, registry entry, or workbook cell. The model rejects findings without one.
3. Deterministic checks first. LLM output is `Basis.PROBABILISTIC`, must quote the audited
   text verbatim (validated), has capped confidence, and can never trigger a veto floor.
4. Neutral wording: say what the evidence shows ("not corroborated as of 2026-12-30",
   "pages 16-19 are not in this file") and flag for human review. No insults, no intent.
5. Time comes from `EngineContext.clock`; dated facts (registry) are evaluated against the
   audit date, never the wall clock.
6. Fixtures use fictional people, companies and amounts only.
7. Untrusted input stays at the boundary: `SafeZip`, `parse_xml`, `Limits`, the SSRF-guarded
   fetcher (`trusted=False` for any URL that came from the audited content or the user).
8. No network in the default test run. Use fakes implementing `core.ports.Fetcher`, the
   Local Mock Upstream (`hulansiao.mock_upstream`), or `respx`.
9. Secrets are read from the environment by name, or, with bring your own key, from the
   `X-Hulansiao-LLM-Key` header of the one web request that uses it. They are never logged,
   echoed or stored; only the UI keeps a bring-your-own key, in the browser's local storage.
10. One logical change per commit, Conventional Commit messages, all gates green.
