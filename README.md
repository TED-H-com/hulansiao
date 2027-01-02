# 唬爛洨 hulansiao

**The open-source bullshit, hype and forensics auditor for pitch decks, guru posts, code
repositories, papers and news articles. It accuses only with evidence.**

English · [繁體中文](README.zh-TW.md) · [Website and in-browser demo](https://ted-h-com.github.io/hulansiao/?lang=en#try)

**[Release v0.2.0](https://github.com/TED-H-com/hulansiao/releases/tag/v0.2.0)** · [Changelog](CHANGELOG.md)

[![CI](https://github.com/TED-H-com/hulansiao/actions/workflows/ci.yml/badge.svg)](https://github.com/TED-H-com/hulansiao/actions/workflows/ci.yml)
[![Pages](https://github.com/TED-H-com/hulansiao/actions/workflows/pages.yml/badge.svg)](https://ted-h-com.github.io/hulansiao/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)

*唬爛 (hū-lān) is Taiwanese slang for talking big without substance.* hulansiao reads a target
the way a skeptical analyst would. It parses the file itself, redoes the arithmetic, checks
the dates and the citations, and records exactly where each problem is: a slide and its XML
part, a file and line range, a PDF page, an image region, a workbook cell, a dated registry
entry or a URL. With enough checkable evidence, you get a 0–100 **Hulan Score**.
Otherwise the report says **Insufficient evidence**. The CLI writes a self-contained HTML
report, JSON, Markdown and a share card.

**Local checks are preliminary.** They work without a key. A completed AI review requires
a key and two passes by the selected provider. The second pass looks for counterevidence
without seeing the first answer. Only agreement on the evidence and issue can add a model
finding. These findings cite the input and can affect the local score, with confidence
capped at 0.6. They cannot trigger a score floor. An unfinished review, a mock or an
unkeyed local model stays preliminary.

![Share card for the fictional pitch-deck fixture](https://ted-h-com.github.io/hulansiao/reports/pitch-deck/hulan-card.png)

## Quickstart

1. **Install** with [uv](https://docs.astral.sh/uv/) and check the installed version.

   ```sh
   uv tool install git+https://github.com/TED-H-com/hulansiao@v0.2.0
   hulansiao --version
   ```

2. **Audit** a file, a URL, a DOI, an arXiv id, a repository or pasted text. To follow this
   example, save the [fictional pitch deck](tests/fixtures/fixture_pitch_deck_forensics.pptx) as `deck.pptx`.

   ```sh
   hulansiao check deck.pptx
   ```

3. **Read** `hulansiao-out/hulan-report.html` (next to it: `.json`, `.md` and `hulan-card.png`),
   or start the web app with `hulansiao serve` and open <http://127.0.0.1:8790>.

For a single run, use `uvx --from git+https://github.com/TED-H-com/hulansiao@v0.2.0 hulansiao check deck.pptx`.

The offline check of the fictional pitch deck found eight issues and read all 18 slides.
This excerpt omits the list of open statements. [Open the full report](https://ted-h-com.github.io/hulansiao/reports/pitch-deck/hulan-report.html).

```text
$ hulansiao check deck.pptx
霧角烘焙 A 輪募資簡報
Hulan Score 80/100 · Pure hulansiao (純唬爛) · 8 findings
初查 · Preliminary
查核清單 · Candidate statements 25 · 待複核或查證 / open 23 · 可讀頁面 / readable pages 18/18
…
┏━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ Severity ┃ Finding                                 ┃ Where                                   ┃
┡━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ Critical │ Slide 5 and its notes disagree on       │ slide 5 (p. 5), notes 5 (p. 5)          │
│          │ revenue: 3,800萬 vs 2,950萬             │                                         │
│ Critical │ Slide 5 says "零負債"; its notes record │ slide 5 (p. 5), notes 5 (p. 5)          │
│          │ debt                                    │                                         │
│ Critical │ Printed page numbers jump 15 → 20:      │ slide 15 (p. 15), slide 16 (p. 20)      │
│          │ pages 16–19 missing                     │                                         │
│ High     │ Slide 9: the chart of 營收（萬元） does │ slide 9 (p. 9), Sheet1!B5               │
│          │ not match its embedded workbook         │                                         │
│          │ (1,110萬 vs 980萬)                      │                                         │
│ High     │ Slide 7: revenue up 85% while stores    │ slide 7 (p. 7), slide 16 (p. 20)        │
│          │ went 1 → 2 and same-store sales were    │                                         │
│          │ -48%                                    │                                         │
│ High     │ Slide 6 measures related metrics over 3 │ slide 6 (p. 6)                          │
│          │ different windows: 1–9月 (Jan–Sep),     │                                         │
│          │ 1–11月 (Jan–Nov), 3–8月 (Mar–Aug)       │                                         │
│ High     │ 河灣店 is counted as operating on slide │ slide 8 (p. 8), slide 16 (p. 20), slide │
│          │ 8 but listed as planned for closure on  │ 10 (p. 10)                              │
│          │ slide 16                                │                                         │
│ Medium   │ Slide 10: the new-store monthly revenue │ slide 10 (p. 10)                        │
│          │ target is 3.2x the cited benchmark      │                                         │
│          │ (320萬 vs 100萬)                        │                                         │
└──────────┴─────────────────────────────────────────┴─────────────────────────────────────────┘
wrote hulansiao-out/hulan-report.html
wrote hulansiao-out/hulan-report.json
wrote hulansiao-out/hulan-report.md
wrote hulansiao-out/hulan-card.png
```

## Evidence review

Start with the local checks. For an AI review, choose a provider and configure its key.

- Run `hulansiao check report.pdf --llm gemini --require-review` with `GEMINI_API_KEY` set.
  Use `HULANSIAO_REQUIRE_REVIEW=1` to enforce this policy for the CLI, web service and MCP.
  A failed required review stops before export or history. Check `review_status` in JSON.
- Check the inventory for unresolved statements, exact passages and readable pages.
  A pasted post can flag conflicting revenue figures and recompute explicit shares, changes,
  totals and products. English financial sentences can compare one current amount with two
  stated baselines. The amounts must use the same currency and scale.
  The local web app supports uploads, streaming follow-ups, reading evidence and searching
  report passages. Scans can be transcribed locally with the OCR extra and reviewed before reuse.
- Use `--official-data` or `HULANSIAO_OFFICIAL_DATA=1` to compare eligible Taiwan monthly
  revenue or population statements against fixed public tables. Matching runs locally.
  Other opt-in searches can send text to third parties as described below.
- The [excerpt Demo and local quota console](docs/DEMO.zh-TW.md) use a separate service.
  Only an excerpt you submit goes to Gemini Flash-Lite. Each request runs two reviews.
  The public page disables AI requests when no gateway is configured.
- On a second set of 20 synthetic reports, the first run caught **1 of 10 errors**.
  After tuning, 10 of 10 were caught with no alerts on the 10 controls. The earlier 200
  development examples also pass. [Both sets and the results](docs/VALIDATION.zh-TW.md)
  cover the same text rendered as slides and PDFs. Real-world accuracy remains unmeasured.
  See [offline labelling and release criteria](docs/REPORT_LABELS.zh-TW.md).

## What it checks

| Target | What hulansiao looks for |
|---|---|
| **Pitch decks** (`.pptx` or PDF) | Gaps in printed page numbers (15 → 20 skips 16–19). Related metrics measured over different windows (3–8月, 1–9月, 1–11月). Total growth from new stores while same-store sales fell (−48%). Targets far above the cited benchmark (3.2×). Figures and store statuses that change between slides. The original `.pptx` also lets you check speaker notes against slides, charts against embedded workbooks, hidden slides, cropped pictures, reviewer comments and traces of removed slides. |
| **Guru and social posts** (text, a post folder with images, GIFs or video, a URL) | AI tools named as working after they were retired, or credited with capabilities they do not have, checked against a dated, source-quoted registry. `示意 (Demo)` badges on dashboards presented as live. Names that differ between the text and the image. Org charts whose roles are filled with AI product names. Animations stuck on one state, progress bars that loop. Engagement bait, and workforce claims with nothing to check them against. |
| **Code repositories** (a public https URL on github.com, gitlab.com, bitbucket.org or codeberg.org, or a directory) | README claims checked against the code: a function the README names whose every definition is a stub, and capabilities (AI models, agents, vector search) that rest only on hollow or unreachable code. Stubs, hard-coded data, sleep-then-return “work” and UI handlers that do nothing, found with tree-sitter in Python, JavaScript and TypeScript. Agent and engine modules that no entry point reaches. Tests that patch the very code they test, or assert constants. CI that cannot fail when the tests fail. Build and coverage badges whose result is written into the image URL. Licence, lockfile, tests and visible history. The audited code is never run, and git only reads. |
| **Papers** (PDF, DOI, arXiv id) | References that Crossref, OpenAlex, Semantic Scholar or arXiv cannot find. Retracted references. arXiv ids dated after the audit date. Numbered in-text citations beyond the end of the reference list. Sentences that cite a work for something its abstract does not say. State-of-the-art, significance and priority claims without baselines, variance or tests. |
| **News articles** (URL or HTML) | Headlines stronger than the body: absolute wording, dropped hedges, numbers or quotes the body does not carry. Figures that contradict each other. Fact-check lookups (optional Cofacts, TFC and MyGoPen searches, plus Google Fact Check Tools and vTaiwan leads). Outlet ratings from a Media Bias/Fact Check CSV you supply. |

**Checks you can reproduce offline**

- Decks, social posts, news and papers support explicit counts followed by a percentage.
  For example, `12 of 50 participants (60%)` gives 24%. The report quotes the original span
  and shows the calculation. It allows a one percentage point difference, skips ambiguous
  forms such as weighted estimates and caps each proportion check at 256 distinct results
  for presentations and posts or five discrepancies for news and papers.
- For ordinary 2D bar and column charts in PPTX, a cached value beyond an explicit axis
  bound gets a review notice with the slide, XML part and both XPaths. It adds no score.
- CI checks distinguish test execution from commands such as `pytest --collect-only`,
  `jest --listTests` and `cargo test --no-run`. The auditor only reads the configuration.
- News headline comparisons need a complete body. When an extraction limit cuts off a paper,
  the report skips missing-citation and overclaim checks but keeps local arithmetic and
  complete reference entries. Repeated reference numbers stay unlinked.

**Checking a PDF.** For files and direct `.pdf` links, `hulansiao check report.pdf` chooses
between report and paper checks. Read the scope notice to see which checks ran. For an
operations report, use `hulansiao check report.pdf --pdf-mode report` to check numbers across
pages. Use `--pdf-mode paper` for citations. The local web app offers the same choice per file.
The REST form and MCP tool `audit_target` accept `pdf_mode` (`auto`, `report`, or `paper`).
GitHub Pages always checks PDFs as reports. PDF findings quote the page text.
The native OCR extra can recover unverified scan excerpts for manual confirmation.

Findings describe what the evidence shows, in neutral words ("printed numbers skip pages
16–19", "not corroborated as of 2026-12-30"), and flag the claim for human review. They never
guess at intent.

## How the score works

```
score = 100 · Σ(wᵢ · cᵢ · fᵢ) / Σ(wᵢ · cᵢ)
```

Each finding has an impact weight wᵢ (core thesis 5.0, quantitative metric 3.0, supporting
detail 1.0, background trivia 0.2), a confidence cᵢ and a verdict factor fᵢ (verified 0,
unverified boast 0.55, cherry-picked 0.75, internal contradiction or contradicted by a source
0.9, fabricated or anachronistic 1.0). Verified arithmetic stays in the denominator. Matching repeated values and reference labels carry no weight. The score summarizes
the findings that were recorded. It does not measure the fraction of the document checked
or the probability that a claim is false. See the report stages for coverage.

Two veto floors apply only to confirmed, non-probabilistic evidence (confidence ≥ 0.9): any
fabrication or anachronism lifts the score to at least 70, and a financial deck with both a
critical omission and a slide-versus-notes contradiction to at least 65.

| Score | Band |
|---|---|
| 0–19 | Solid 紮實 |
| 20–39 | Mostly solid 大致可信 |
| 40–59 | Mixed 虛實參半 |
| 60–79 | Hype 過度炒作 |
| 80–100 | Pure hulansiao 純唬爛 |

With too little checkable evidence (Σ wᵢ · cᵢ below 0.5) the band is `INSUFFICIENT`
(Insufficient evidence). The CLI, web interface and rendered reports withhold the number.
JSON keeps the numeric fields for compatibility. Check `score.band` before using `score.value`.

## Ways to run it

- **Command line.** `hulansiao check <target>` with `-f html,json,md,png`, `-o DIR`,
  `--card portrait`, `--offline`, `--timeout SECONDS`, `--llm PROVIDER`, `--model MODEL` and
  `--browser-profile DIR`. Also `history list|show|delete`, `cache purge`,
  `registry list|show|verify`, `doctor` and `mock-upstream`. Exit codes: 0 audited, 2 bad input,
  3 configuration, 4 network, 5 timeout, 6 missing optional dependency, 130 cancelled.
- **Web app.** `hulansiao serve` (127.0.0.1:8790): drop a file or paste a URL, DOI or text, and
  watch the audit live. A path that is an http(s) URL is a target, so
  `http://127.0.0.1:8790/https://example.com/post` fills in the URL. With AI enabled, read
  the provider notice and click **Audit** to start. Bring your own LLM key in
  the browser, ask a model about one finding with **Interrogate this flaw**, and browse saved
  reports.
- **MCP server.** `hulansiao mcp` gives agents four tools: `audit_target`,
  `diff_pptx_forensics` (PowerPoint or PDF decks), `verify_citations` (papers) and
  `trace_repo_claims`.

  ```sh
  claude mcp add hulansiao -- uvx --from git+https://github.com/TED-H-com/hulansiao@v0.2.0 hulansiao mcp
  ```

  ```toml
  # ~/.codex/config.toml
  [mcp_servers.hulansiao]
  command = "uvx"
  args = ["--from", "git+https://github.com/TED-H-com/hulansiao@v0.2.0", "hulansiao", "mcp"]
  ```

  The agent skill in [`skills/hulansiao`](skills/hulansiao/SKILL.md) teaches an agent to run
  audits and report findings responsibly.
- **In your browser.** [Drop a file or paste text or a screenshot](https://ted-h-com.github.io/hulansiao/?lang=en#try).
  Local checks run in this tab. Selecting an excerpt lets you edit it before sending it
  for a separate keyword search or AI review.
- **Container.** `docker build -t hulansiao .` then
  `docker run --rm -p 127.0.0.1:8790:8790 -v hulansiao-data:/data hulansiao`.
- **As a user service.** `sh scripts/install.sh --service` installs the CLI with uv and runs the
  web app as a `systemd --user` service on 127.0.0.1 (`--port N`, `--wheel FILE`,
  `--uninstall`).

## Browser inputs

| Input | What the browser reads | Limit |
| --- | --- | --- |
| PPTX, PDF | Presentation checks for PPTX and report checks for selectable PDF text. Use the local app for scanned PDFs and paper citations. | 50 MiB |
| DOCX, XLSX | Word body paragraphs and tables, or stored cell values from visible sheets. Findings include paragraph or cell references. Cached values can be stale. Hidden rows or columns may appear. No formula execution, charts or macros. | 50 MiB file, 1 MiB extracted text |
| Pasted text, TXT, MD, Markdown, CSV, TSV | Post checks on the original text. Markdown stays as plain text. CSV and TSV metric comparisons respect quoted records and preserve source positions. Supports UTF-8, UTF-16 with BOM and round-trippable Big5 Chinese. | 1 MiB |
| JPG, JPEG, PNG, WebP, pasted screenshot | Local Traditional Chinese and English OCR. Compare against the image and correct the text before confirming. The report covers the confirmed text. | 15 MiB, 16 megapixels, 8,192 pixels per side |

The CLI and local web app use the same document extractor and post checks.
Try `hulansiao check report.docx` or `hulansiao check figures.xlsx`. Review applies to
the extracted text. Office drawings and embedded visuals need manual inspection.
For example, a spreadsheet can contain an image of a table whose values never appear
in cells. The service withholds a full review when it detects visual material it cannot check.

Save legacy PPT, DOC and XLS files as PPTX, DOCX or XLSX first. The first image loads
about 7.4 MiB of OCR assets from the same site. Cancelling a check keeps the text draft.
The browser test catches all three seeded issues in one fictional post, including
conflicting quarterly revenue, a 12/50 share labelled 60% and a discontinued tool described
as active. This is a regression test. It does not estimate accuracy on real reports.

The hosted **AI Demo** sends only the excerpt you explicitly submit (4–1,000 characters).
Two passes use the same Gemini Flash-Lite model. In one live test, both passes flagged
the same revenue discrepancy. The current service allows up to three checks per visitor
and 24 total per UTC day. The key stays on the server. Local checks work independently
of the AI service and its quota. The Demo leaves the score and report downloads unchanged.

## Following up on an unscored report

[Open the browser checker](https://ted-h-com.github.io/hulansiao/?lang=en#try). The deck rules
recalculate explicit proportions and changes. For example, a rise from 100 to 120 is 20%.
Insufficient evidence means the score has too little support. Claims remain open for review.
PDFs need selectable text.

Pick one of up to eight passages with page, slide or text positions, or type keywords without
opening a file. Review the text before clicking a search button. Only that field goes to
the selected site. Taiwan FactCheck Center (TFC) results come from its public WordPress
search. Google Fact Check Explorer and Cofacts open their own results. The vTaiwan link
opens a blank form. Searches leave the local score and report downloads unchanged.

### Optional lookups in the local service

Configured sources apply to news by default. To let them process selected passages from
decks, papers and posts, enable `HULANSIAO_FACTCHECK_REPORTS=1`. This example assumes
you installed the CLI above and left other providers unset.

```sh
HULANSIAO_OFFLINE=0 HULANSIAO_FACTCHECK_REPORTS=1 HULANSIAO_FACTCHECK_SITES=tfc hulansiao check report.pdf
```

The service selects up to three passages, skipping notes, hidden slides, comments and
derived summaries. Report lookups appear as unscored notices. Check `hulansiao doctor`
for provider settings. Offline mode disables lookups.

| Setting | Data sent and requirements |
|---|---|
| `HULANSIAO_FACTCHECK_SITES=tfc,mygopen` | Keywords go to the selected site searches. |
| `GOOGLE_FACTCHECK_API_KEY` | Keywords go to [Google Fact Check Tools](https://developers.google.com/fact-check/tools/api/reference/rest/v1alpha1/claims/search) filtered to TFC. The index can be incomplete. |
| `COFACTS_APP_SECRET` or `COFACTS_APP_ID` | [Register with Cofacts](https://api.cofacts.tw/) before using GraphQL. The server prefers the app secret. Selected text goes to Cofacts. |
| `HULANSIAO_VTAIWAN_URL` | Base URL of [self-hosted core](https://github.com/g0v/fact-check-core) or a managed gateway prefix. Sends only the first claim to `/fact-check`. The service may forward text to AI providers and Cofacts. The [public gateway](https://check.vtaiwan.tw/) requires x402. This client never signs a payment or retries. A configured gateway may charge. |

## Configuration

Everything is optional. Settings come from the environment; a `.env` file fills in what the
environment leaves unset: `~/.config/hulansiao/.env`, or the file given with `--env-file`. A
`.env` in the working directory is never read. Copy [`.env.example`](.env.example) to start.

```sh
# Second stage: gemini | anthropic | openai | openrouter | ollama | none
HULANSIAO_LLM=anthropic
ANTHROPIC_API_KEY=...            # read by name, never logged or stored
HULANSIAO_ANTHROPIC_MODEL=...    # optional per-provider model override

HULANSIAO_OFFLINE=1              # no network lookups at all
HULANSIAO_AUDIT_TIMEOUT=600      # seconds per audit
COFACTS_APP_ID=...               # enables Cofacts fact-check lookups
HULANSIAO_FACTCHECK_SITES=tfc,mygopen
HULANSIAO_MBFC_CSV=/path/to/your-licensed-export.csv
HULANSIAO_BROWSER_PROFILE=/path/to/chromium-profile   # posts behind your own login
HULANSIAO_HOME=/path/to/data     # SQLite history and lookup cache
```

LLM requests honour `HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY` and `NO_PROXY` from the environment
(not from `.env`; on macOS and Windows, when none of them is set, the system proxy settings); a
provider on a loopback address is always called directly. Only http:// and https:// proxies
work: a SOCKS proxy is refused with a configuration error.

`hulansiao doctor` shows what is configured (key names only), the data directory, fonts and
optional extras. `hulansiao mock-upstream` serves keyless, wire-compatible stand-ins for the
LLM providers, scholarly indexes and fact-check services, for demos and tests: point
`HULANSIAO_MOCK_UPSTREAM` at it (audited pages, repository clones and `registry verify` still go
to their real hosts).

Optional extras: `ocr` (RapidOCR for text in screenshots) and `browser` (Playwright for
`--browser-profile`); `ffmpeg` on `PATH` lets the post checks read video frames.

## Architecture

```mermaid
flowchart TD
    cli["cli: check · serve · mcp · history · cache · registry · doctor · mock-upstream"]
    web["web: REST · SSE · WebSocket · UI"]
    mcp["mcp: stdio server, 4 tools"]
    service["service: one audit pipeline · settings · composition"]
    engines["engines: pptx · social_guru · repo · paper · news · adversarial"]
    adapters["adapters: llm · net · store · vision · report · mock_upstream"]
    core["core: models · scoring · router · limits · ports · safe ZIP/XML"]
    cli --> web & mcp & service
    web --> service
    mcp --> service
    service --> engines & adapters
    engines --> core
    adapters --> core
```

Imports only point down, and `lint-imports` enforces it on every build. Engines reach the
network, language models, OCR, video frames, repository clones and page capture only through the
ports in `core.ports`; the repository engine runs read-only `git` itself on the repository it
audits. The deck engine, the core and the report renderers stay importable in Pyodide. Details:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Performance

Measured with `scripts/bench.py` on 2027-01-02 UTC at [a9f5432](https://github.com/TED-H-com/hulansiao/commit/a9f5432)
on Linux x86_64 with Python 3.12.13 and 56 CPUs. The inputs are the five fictional demos,
including the `ozzlewick` repository built by `tests/hulansiao_testkit/repos.py`.
Lookups and AI review were off. Each row shows 10 timed runs after two warm-up runs.

| Measurement | Runs | Median | Range |
|---|---:|---:|---:|
| Audit fixture_pitch_deck_forensics.pptx in-process (warm) | 10 | 43.4 ms | 42.5–45.5 ms |
| Audit guru_25d_office in-process (warm) | 10 | 246.4 ms | 242.0–252.1 ms |
| Audit ozzlewick in-process (warm) | 10 | 34.9 ms | 26.5–71.6 ms |
| Audit paper.pdf in-process (warm) | 10 | 6.1 ms | 5.9–6.6 ms |
| Audit article.html in-process (warm) | 10 | 8.4 ms | 8.3–8.6 ms |
| Render the HTML and Markdown reports | 10 | 1.4 ms | 1.4–1.5 ms |
| Render the PNG share card (1200×630) | 10 | 164.0 ms | 157.8–170.9 ms |
| CLI start-up: hulansiao --version (new process) | 10 | 368.1 ms | 362.8–388.7 ms |
| CLI: hulansiao check fixture_pitch_deck_forensics.pptx -f json (new process) | 10 | 774.9 ms | 764.2–790.2 ms |
| CLI: hulansiao check guru_25d_office -f json (new process) | 10 | 1158.4 ms | 1141.2–1169.8 ms |
| CLI: hulansiao check ozzlewick -f json (new process) | 10 | 529.6 ms | 520.1–549.2 ms |
| CLI: hulansiao check paper.pdf -f json (new process) | 10 | 789.9 ms | 777.7–802.6 ms |
| CLI: hulansiao check article.html -f json (new process) | 10 | 454.0 ms | 446.3–485.1 ms |

The performance section of the site is measured again on the GitHub runner every time the
site is built. To measure on your own machine, run `uv run python scripts/bench.py` in a
clone (it audits a generated deck), or pass it the files and folders to audit.

## Security and privacy

hulansiao treats everything it reads as hostile. ZIP and XML parts are size- and ratio-capped
with DTDs refused. Every URL taken from audited content goes through an SSRF-guarded fetcher
pinned to vetted public addresses, except a post page captured through a browser profile:
Chromium itself loads that page and everything it pulls in; hulansiao refuses only requests that
name `localhost` or a literal non-public IP address, and does not see the later hops of a
redirect. Repositories are cloned shallowly over https without running anything in them, and the
web app listens on loopback with Host, origin and CSRF checks. See [SECURITY.md](SECURITY.md)
for the full list and how to report a vulnerability privately.

## Development

```sh
uv sync --frozen
scripts/check.sh      # ruff, mypy --strict, import contracts, dead code, licences, pytest, build
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md). The people, companies and
amounts the fixtures audit are fictional. Real names appear only where a fixture refers to real
things, such as the AI products checked against the registry, and the arXiv paper the paper
fixture cites, with its authors.

## License

[MIT](LICENSE). Third-party notices: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
