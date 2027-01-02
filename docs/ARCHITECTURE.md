# Architecture

hulansiao is one Python package with five forensic engines behind one audit pipeline. The
command line, local web app and MCP server use that pipeline. The browser facade
(`hulansiao.browser`) shares the deck and social engines, document readers and scoring
(`core.assemble`). Its worker has a three-minute deadline and keeps no audit history.
AI excerpt review runs separately. This page describes how the pieces fit
and which rules hold them together.

## Layers

```mermaid
flowchart TD
    cli["cli<br/>check · serve · mcp · history · cache · registry · doctor · mock-upstream"]
    web["web<br/>REST · SSE · WebSocket · UI"]
    mcp["mcp<br/>stdio server, 4 tools"]
    service["service<br/>audit pipeline · settings · runtime composition"]
    engines["engines<br/>pptx · social_guru · repo · paper · news · adversarial"]
    adapters["adapters<br/>llm · net · store · vision · report · mock_upstream"]
    core["core<br/>models · scoring · router · limits · ports · safe ZIP/XML · processes"]
    cli --> web
    cli --> mcp
    cli --> service
    web --> service
    mcp --> service
    service --> engines
    service --> adapters
    engines --> core
    adapters --> core
```

Imports only point down. `lint-imports` enforces three contracts on every build:

1. **Layers**: `cli` → `web | mcp` → `service` → `engines | llm | report | store | net | vision
   | mock_upstream` → `core`. Siblings in a layer never import each other, so engines never see
   an adapter and adapters never see an engine.
2. **The Local Mock Upstream is a test double**: `service`, `web` and `mcp` may not import
   `hulansiao.mock_upstream`; only the CLI can start it.
3. **Browser-safe core**: `core`, `engines.base`, `engines.pptx_forensics`, `report.html`,
   `report.markdown` and the Pyodide facade `hulansiao.browser` import no server, CLI or
   network library (httpx, fastapi, starlette, uvicorn, typer, rich, mcp), so the deck check
   runs unchanged in WebAssembly.

## One audit

```mermaid
flowchart LR
    input["path · URL · DOI · arXiv id · text"] --> router["core.router<br/>Target"]
    router -- "PDF file or direct .pdf link" --> pdf["engines.pdf.read_pages<br/>deck or paper?"]
    pdf --> engine["deterministic engine<br/>findings + material"]
    router -- "other inputs" --> engine
    engine --> llm{"LLM configured?"}
    llm -- yes --> adversarial["engines.adversarial<br/>independent review and challenge"]
    llm -- no --> assemble
    adversarial --> assemble["core.assemble<br/>score · rank · label · stamp"]
    assemble --> policy{"Required review satisfied<br/>or optional?"}
    policy -- yes --> report["AuditReport"]
    policy -- no --> stop["Withhold report and skip history"]
    report --> renderers["report: HTML · Markdown · JSON · PNG card"]
    report --> history["store: SQLite history"]
```

1. **Route.** `core.router.route` turns the raw input into a `Target`. It inspects file
   signatures for PDF and media and requires a single recognized root in Office archives.
   DOCX and XLSX must also have matching extensions. The web app routes pasted text with
   `allow_local=False` so it cannot select files on the server.
2. **Run the engine.** `service.audit` normally picks the engine for the target kind and calls
   `engine.analyze(target, ctx)`. For PDF files and direct `.pdf` links, the worker reads the
   pages once with `engines.pdf.read_pages`. It uses `is_pdf_deck` to check for pitch language,
   financial metrics, page layout, operating figures and scholarly headings. A per-request
   `pdf_mode` of `report` or `paper` bypasses classification. The selected deck or paper engine
   receives those same pages through `analyze_pdf(pages, ctx)`. Only papers go on to scholarly
   lookups. DOI and arXiv inputs, including arXiv PDF links, retain the paper workflow.
   The `EngineContext` carries the limits, the clock, a cancel
   token, a progress sink and the injected ports (fetcher, LLM, OCR, frame extractor,
   repository cloner, page capturer). An engine returns deterministic findings and the
   material a second stage may read.
3. **Review stage.** With a language model configured, `engines.adversarial`
   re-reads that material in the voice of the engine's persona (a VC analyst for decks, a peer
   reviewer for papers, a code auditor for repositories, an investigative journalist for news,
   a social-media skeptic for guru posts). Its findings must quote the material verbatim, are
   `Basis.PROBABILISTIC`, are capped at confidence 0.6, and can never confirm a veto floor.
   A separate challenge pass looks for rebuttals without the first answer. The same provider
   gets up to three requests per pass. Both passes must agree on the verdict and exact evidence
   anchors, including any counter-quote. The lower of the two confidence values applies.
   Only two completed passes on a keyed provider yield `DOUBLE_REVIEWED`. Incomplete replies,
   skipped passes and mocks leave the status at `PRELIMINARY`.
4. **Assemble.** `core.assemble` scores, ranks and labels the findings and stamps the report
   with the version, the engine, the audit date and the timings.
5. **Validate and deliver.** Strict mode (`check --require-review` or
   `HULANSIAO_REQUIRE_REVIEW=1`) checks for a keyed provider up front and requires
   `DOUBLE_REVIEWED` before saving or returning the report. The service archives the report
   when history is enabled. The CLI writes the requested formats from self-contained HTML,
   Markdown, JSON and a PNG share card.

A per-audit time limit (`HULANSIAO_AUDIT_TIMEOUT`, `check --timeout`) bounds the whole run;
the LLM stage only gets what is left after the deterministic stage, and a deadline during it
keeps the preliminary report unless required review is enabled. In that case the service
fails before export and persistence.

## Evidence model

A `Finding` holds the claim it is about, a verdict, a basis, a calibrated confidence, an impact
tier and at least one `EvidenceAnchor`. The model refuses a finding without an anchor.

| Anchor | Points at |
|---|---|
| `SlideAnchor` | slide number, OOXML part and XPath |
| `FileLinesAnchor` | `path:line_start-line_end` in a repository |
| `ImageRegionAnchor` | an image and a bounding box |
| `TextSpanAnchor` | a character span in a text, with the PDF page when there is one |
| `TableCellAnchor` | a workbook sheet and cell |
| `RegistryAnchor` | an entry and fact in the AI tool registry |
| `ExternalSourceAnchor` | a URL, retrieved at a stated time |

**Basis**: `DETERMINISTIC` (parsed from the artifact: XML, AST, arithmetic, exact text),
`REGISTRY` (a dated, source-quoted registry fact), `EXTERNAL_LOOKUP` (a scholarly or fact-check
API answer with its URL) or `PROBABILISTIC` (heuristics and model output). Only the first three
can confirm a veto floor.

## Score

```
score = 100 · Σ(wᵢ · cᵢ · fᵢ) / Σ(wᵢ · cᵢ)
```

| Symbol | Meaning | Values |
|---|---|---|
| wᵢ | impact weight of the claim | core thesis 5.0, quantitative metric 3.0, supporting detail 1.0, background trivia 0.2 |
| cᵢ | confidence of the finding | 0–1 |
| fᵢ | verdict factor | verified 0.0, unverified boast 0.55, cherry-picked 0.75, internal contradiction 0.9, contradicted by source 0.9, fabricated or anachronism 1.0 |

Verified arithmetic stays in the denominator. Repeated values, citation labels and
external inventory sources are unscored. A core claim weighs 25 times a piece of trivia. Veto floors then lift the score when
proof is confirmed (non-probabilistic basis, confidence at least 0.9):

- any confirmed fabrication or anachronism: score at least 70;
- a financial deck with a confirmed critical omission and a confirmed slide-versus-notes
  contradiction: score at least 65.

Bands: below 20 `SOLID`, below 40 `MOSTLY_SOLID`, below 60 `MIXED`, below 80 `HYPE`, otherwise
`PURE_HULANSIAO`. With too little evidence to weigh (total mass below 0.5) the band is
`INSUFFICIENT`. Machine-readable results retain numeric fields for compatibility. Check
the band before displaying a score.

## Engines

| Engine | Input | What it checks |
|---|---|---|
| `pptx_forensics` | `.pptx` or PDF pitch deck | printed page numbers against slide order, measurement windows that differ per metric, short samples, total growth against same-store growth, targets against benchmarks, figures and store statuses across slides, metric labels that switch. PowerPoint also supports comparisons with speaker notes and embedded workbooks, checks for cropped pictures, hidden slides, traces of removed slides, reviewer comments and file metadata |
| `social_guru` | plain text, Markdown, CSV, TSV, DOCX, XLSX, post bundles, images, GIFs and videos, social URLs | AI tools named as working after they were retired, or credited with capabilities they do not have (dated AI tool registry); demo badges on dashboards; names that disagree between the text and the image; org charts filled with product names; stuck animations and cosmetic progress loops; engagement bait; workforce claims with nothing to check them against |
| `repo_forensics` | public git repositories, local directories | README claims against implemented, reachable code (FABRICATED when a README names a function that is only a stub; the VAPORWARE label), stubs, hard-coded data, simulated work and no-op UI handlers found with tree-sitter (Python, JavaScript, TypeScript), modules no entry point reaches, tests that call mocks of the code they test, CI that cannot fail, static status badges, repository hygiene; git runs read-only |
| `paper_forensics` | PDF, DOI, arXiv id | references that cannot be found in Crossref, OpenAlex, Semantic Scholar or arXiv; retracted references; arXiv identifiers dated after the audit date; numbered in-text citations beyond the end of the reference list; sentences that cite a work for something its abstract does not say (citation laundering); claims of state-of-the-art results, significance or priority without the baselines, variance or tests to back them |
| `news_forensics` | article URLs and HTML | headlines against the body (absolute wording, dropped hedges, numbers and quotes the body does not carry), figures that contradict each other, fact-check lookups (registered Cofacts clients, TFC and MyGoPen site searches, plus optional Google and vTaiwan leads), outlet ratings from a CSV you supply |

PDF deck checks use selectable text and preserve printed numbers. Each physical PDF page
corresponds to one slide. Findings use `TextSpanAnchor` with the page and character offsets
in its normalized text. The PDF reader has no access to the original PowerPoint OOXML
parts. The paper reader separately removes running headers and footers and rejoins wrapped
sentences. With the local `ocr` extra, `vision.pdf_ocr.PdfiumOcr` can transcribe excerpts
from up to six candidate pages. The excerpts stay separate from selectable text and are
presented for manual review.

`engines.office_text` extracts DOCX body paragraphs (including tables) and stored cell
values from visible XLSX sheets. It passes text to the social engine, keeping source
labels separate from claim text. Findings and verifications retain paragraph or cell
locations. Cached values may be stale and formulas are never executed. Detected drawings
or embedded objects that require visual review block the model stage.

## Ports and adapters

Engines depend on the protocols in `core.ports`; `service.compose.open_runtime` builds the
adapters from the settings and injects them.

| Port | Adapter | Notes |
|---|---|---|
| `Fetcher` | `net.http.HttpFetcher` | SSRF guard, pinned connections, retries with backoff, response cache in the store, offline mode |
| `LLMClient` | `llm.gemini`, `llm.anthropic`, `llm.openai`, `llm.openrouter`, `llm.ollama` | streaming and non-streaming; tested against the Local Mock Upstream |
| `RepoCloner` | `net.clone.GitCloner` | shallow, partial https clones from allowlisted hosts |
| `OcrEngine` | `vision.ocr.RapidOcrEngine` | only with the `ocr` extra; OCR sidecar files need no adapter |
| `PdfOcr` | `vision.pdf_ocr.PdfiumOcr` | local PDFium rendering and OCR for manual review when an OCR engine is available |
| `FrameExtractor` | `vision.frames.FfmpegFrames` | GIFs in-process, videos through `ffmpeg` |
| `PageCapturer` | `vision.capture.PlaywrightCapture` | only with `--browser-profile` or `HULANSIAO_BROWSER_PROFILE`, never offline |
| `ReportArchive` | `store.audits.AuditStore` | SQLite in WAL mode: history and HTTP cache |
| `Clock` | `SystemClock`, `FixedClock` | engines read dates only from the context clock |

Engines run one program themselves: the repository engine reads the history of the repository
it audits with read-only `git` commands (`engines.repo_forensics.gitinfo`). It and the cloner
start git through `core.processes`, where each git command leads a process group of its own
(a POSIX session, or a Windows process group) that is killed with everything git started when
the audit is cancelled, interrupted or out of time, or when the program exits.
On the main thread, `core.processes.run_group` defers Ctrl+C during startup and clean-up.
Between wait slices it delivers pending interrupts to the program's handler. A raised
`KeyboardInterrupt` stops the group. The exit handler waits up to five seconds for a worker
to finish registering a group. A longer startup can outlast that wait. If Python terminates
without running clean-up (for example on SIGTERM or SIGHUP by default, or a custom handler
that terminates the process directly), git can keep running.

## Entry points

- **CLI** (`cli.app`) exposes `check`, `serve`, `mcp`, `history list|show|delete`, `cache purge`,
  `registry list|show|verify`, `doctor` and `mock-upstream`. Use `check --pdf-mode report`
  or `check --pdf-mode paper` to override automatic PDF routing. The `--official-data`
  option enables local comparisons with public tables during an online check.
- **Web app** (`web.app`): REST endpoints under `/api`, progress over Server-Sent Events and
  WebSocket, a bounded pool of background jobs, and a static UI. A path that is itself an
  http(s) URL is treated as a target, so `http://127.0.0.1:8790/https://example.com/post`
  pre-fills that URL. When a provider is active, starting the audit requires a click.
  If the server policy cannot be loaded, the UI blocks submission. Other unknown paths
  return 404. The UI keeps a bring-your-own-key
  setting in the browser's local storage and sends it in request headers with each audit; the
  server uses it for that request only, always with the configured provider URL. The
  "Interrogate this flaw" drawer streams a model's answer to a question about one finding, and
  a panel lists, searches and deletes saved reports.
- **MCP server** (`mcp.server`): `audit_target`, `diff_pptx_forensics`, `verify_citations` and
  `trace_repo_claims` over stdio. For a PDF, `audit_target` defaults to `pdf_mode="auto"`.
  Use `pdf_mode="report"` or `pdf_mode="paper"` to override detection for a PDF file or
  direct PDF link. The deck and citation tools reject a mismatched document before running
  checks. Each summary includes review status, notices and up to 25 entries each for
  findings, verifications and claim inventory, with omission counts. Pass `out_dir` to
  `audit_target` for all four report files.
- **Pages site** runs `hulansiao.browser.audit_pptx` in a cancellable Pyodide worker.
  PPTX and PDF use the deck engine. Text, Markdown and delimited files use the social
  engine. DOCX and XLSX are read through bounded Office extractors with separate source
  locations. A second short-lived worker loads pinned Tesseract assets on demand. Only
  text confirmed by the reader enters the checker. Files stay in the tab. The optional
  excerpt gateway receives one explicit text submission and keeps the API key server-side.

### Optional fact checks

`engines.claim_queries` selects visible passages from the first 200,000 eligible characters.
The browser returns suggestions separately from the report and sends editable keywords only
when a visitor chooses a provider. The local service runs `news_forensics.lookups` for
news, and for decks, papers and posts only with `HULANSIAO_FACTCHECK_REPORTS=1`.
The latter path adds stages and notices while preserving deterministic scores.
Conflicting news ratings, indexed Google reviews and vTaiwan suggestions remain unscored.
Google, Cofacts and vTaiwan use the single-attempt fetcher without redirects or caching.

The local inventory retains up to 256 candidate statements, with direct evidence and optional
provider links. The official-data option downloads fixed TWSE and MOI tables for local joins.
The [separate Demo](DEMO.zh-TW.md) runs with `python -m hulansiao.web.demo`. It accepts
one excerpt of 4–1,000 characters for two passes with a fixed lightweight model. Its results
leave the local score and downloads unchanged. The loopback-only operator console
(`python -m hulansiao.web.demo_admin`) uses a separate credential and a shared SQLite
quota store.

## Storage and configuration

Settings come from the process environment. A `.env` file fills in only what the environment
leaves unset: the file passed with `--env-file`, otherwise `~/.config/hulansiao/.env`
(`$XDG_CONFIG_HOME/hulansiao/.env`). The one exception among the variables in `.env.example`
is `HULANSIAO_FONT`, which the share card reads from the process environment only. A `.env` in
the working directory is never read, so an audited repository cannot redirect a provider or
capture a key. The history and the HTTP cache share one SQLite file in WAL mode under the data
directory (`HULANSIAO_HOME`, else the XDG data directory). Migrations run forward only; a store
that cannot be opened degrades to an audit without history instead of stopping it.

## Testing

| Suite | What it covers |
|---|---|
| `tests/unit` | every module, with fakes for the ports |
| `tests/integration` | the LLM closed loop against the Local Mock Upstream, persona wiring |
| `tests/regression` | the fixtures and their expected verdicts and scores |
| `tests/e2e` | the real CLI as a subprocess, `serve` over HTTP, the MCP server over stdio, the web UI and the built Pages site in headless Chromium at 1440 and 390 px |

The default run never touches the network: external services are replaced by fakes that
implement `core.ports.Fetcher`, by `respx`, or by the Local Mock Upstream
(`python -m hulansiao.mock_upstream`), which speaks the wire formats of the five LLM
providers, the scholarly indexes and the fact-check services.
