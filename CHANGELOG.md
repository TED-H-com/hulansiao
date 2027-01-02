# Changelog

All notable changes to hulansiao are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2027-01-02

Local checks still work without an API key. Reports now show which statements were
checked, which ones remain open and whether two independent AI passes completed.

### Added

- Check PDF reports by page. The CLI, local web app and MCP can choose between report
  and paper checks automatically or accept an explicit choice. Use `--pdf-mode report` for
  numbers or `--pdf-mode paper` for citations. The browser checker uses report mode.
- Check pasted text, TXT, Markdown, CSV, TSV, DOCX and XLSX in the browser and locally.
  Word findings cite body paragraphs, including those in tables. Excel findings cite
  stored cell values on visible sheets. Formulas are never executed, and embedded
  visuals need separate inspection.
- Read English and Traditional Chinese text from JPG, PNG, WebP and pasted screenshots
  in the browser. Review and correct the transcription before checking it. The native
  `ocr` extra can recover unverified text from scanned PDF pages for separate review.
- Compare repeated figures across report pages and tables or within a single post.
  Check percentages from counts in decks, posts, papers and news. Report checks also
  cover totals, averages, unit prices, percentage points, changes from two baselines
  and growth against figures in speaker notes.
- Inspect open statements, linked references, verified calculations and coverage gaps
  in reports. PowerPoint checks flag cached bar values outside explicit axis bounds for
  manual review and can compare monthly targets with another slide's reference store.
- Use `--official-data` to compare eligible Taiwanese monthly revenue and population claims
  locally with public TWSE and Ministry of the Interior tables. Reports include dates
  and sources.
- Search editable keywords with TFC, Google Fact Check Explorer or Cofacts in the
  browser, or open vTaiwan. Local audits can opt into Google Fact Check Tools, registered
  Cofacts GraphQL access and vTaiwan lookups. External searches may share selected text.
  Search results for reports and posts leave scores unchanged.
- Ask follow-up questions about a finding in the local app. Stream answers with cited
  passages and recent conversation context.
- Try two Gemini Flash-Lite passes on an excerpt you explicitly submit. The separate
  [Demo service](docs/DEMO.zh-TW.md) keeps the key on the server, enforces shared quotas
  and provides a local operator console. Excerpt reviews leave the file score unchanged.
- Label exact passages and physical pages for private, offline evaluation with the
  [report labelling tool](docs/REPORT_LABELS.zh-TW.md).

### Changed

- A completed AI review requires an API key and two passes with the same provider. The
  second pass cannot see the first answer. Only issues both passes identify at the same
  source location become model findings. Their confidence is capped at 0.6 and they
  cannot trigger score floors.
- Use `--require-review` for one CLI check or `HULANSIAO_REQUIRE_REVIEW=1` for the CLI,
  web app and MCP. An incomplete required review stops before export or history. JSON
  clients can check `review_status` for `DOUBLE_REVIEWED`.
- Verified arithmetic contributes to the score denominator. Matching repeated values and
  reference labels carry no weight. When evidence is insufficient, the CLI, web app and
  rendered reports hide the number. JSON clients should check `score.band` for
  `INSUFFICIENT` before using `score.value`.

### Fixed

- Require a click before auditing a URL opened in the local app when an AI provider
  is active. Block submission until the server's review policy is known. The key dialog
  retries provider loading when reopened and allows key removal after a timeout.
- Resolve PowerPoint links rooted at the package. Stop on unreadable slides to preserve
  numbering. Keep figures aligned with split labels, date ranges and wrapped PDF text.
  Preserve PDF page numbers on model quotes and exclude derived summaries from evidence.
- Withhold full review for incomplete extraction. Skip conclusions that depend on missing
  text or an incomplete repository inventory. Keep ambiguous citations unlinked and
  distinguish confidence intervals from citations.
- Distinguish CI test discovery and compilation from test execution. Repeated Python
  expressions involving calls, properties or custom equality no longer imply a tautology.
- Omit unavailable page counts from the statement list when checking text in the browser.
- Recover from stalled browser checks, close disconnected streams and release cancelled
  uploads and Demo reservations. Handle concurrent SQLite startup and quota updates.
- Defer Ctrl+C while starting or stopping git processes. Give Windows `taskkill` its
  own process group so the same interrupt cannot stop cleanup.

### Known issues

- Repeated low-severity findings for apparently inactive UI handlers can inflate a
  repository score. Check the handlers in the running app before drawing conclusions.
- Real-world accuracy remains unmeasured. The [validation results](docs/VALIDATION.zh-TW.md)
  describe synthetic examples used during development, including misses before tuning.
- If Python exits without running cleanup, for example on SIGTERM or SIGHUP with their
  default handlers, git can keep running. A clone can then exceed the size limit and leave
  files in a temporary directory. Stopping the systemd service stops its whole control group,
  including git.

## [0.1.0] - 2026-12-30

First release.

### Added

- **Pitch-deck forensics** (`.pptx`): printed page numbers against slide order, slides against
  their speaker notes, measurement windows that differ per metric, short samples stretched to a
  year, total growth against same-store sales, targets against cited benchmarks, figures and
  store statuses across slides, switched metric labels, charts against their embedded
  workbooks, cropped pictures, hidden slides, traces of removed slides, reviewer comments and
  file metadata.
- **Guru and social-post forensics**: a dated, source-quoted AI tool registry for retired tools
  and capability claims; demo badges, text-versus-image name mismatches and org charts whose
  roles are filled with AI product names in images (OCR with the `ocr` extra or sidecar files);
  stuck animations and cosmetic progress loops in GIFs and videos; engagement bait and
  unverifiable workforce claims. Posts behind a login can be captured with `--browser-profile`
  and your own Chromium profile.
- **Repository forensics**: a public https URL on GitHub, GitLab, Bitbucket or Codeberg, or a
  local directory. README claims are grounded in implemented, reachable code: a README that
  names, in a code span, a function whose every definition is a stub gets the
  FABRICATED_OR_ANACHRONISM verdict, and a headline resting on hollow or dead code gets the
  VAPORWARE label (a README that calls the project a prototype or a work in progress gets
  neither). tree-sitter detectors for stubs, hard-coded data, simulated work and no-op UI
  handlers in Python, JavaScript and TypeScript; agent and engine modules that no entry point
  reaches; tests that call mocks of the code they test; CI that cannot fail (GitHub Actions,
  GitLab CI and Jenkins in detail, nine more CI systems by their command keys); static status
  badges; licence, lockfile, tests and history. Idioms that only look hollow or unused (abstract
  and single-dispatch bases, interfaces whose methods raise `NotImplementedError`, import
  fallbacks, special methods, empty default callbacks, plugin discovery, Streamlit pages and the
  modules a computed import may load) do not lead to that verdict or that label. Crafted
  `.gitignore` patterns, README markup, deeply nested functions and elements with thousands of
  handlers are analysed without backtracking or quadratic blow-ups. Repositories are cloned
  shallowly by a hardened git (https only, allowlisted hosts pinned to public addresses unless
  `HTTPS_PROXY` or `ALL_PROXY` sends git through a proxy, no hooks, symlinks checked out as
  plain files, a size limit that holds while git downloads, size and file limits checked before
  the checkout writes, files written as committed). git is stopped with everything it started
  when the audit is cancelled, interrupted or runs out of time, a folder's history is read only
  from its own repository, and the audited code is never run.
- **Paper forensics** (PDF, DOI, arXiv id): reference existence in Crossref, OpenAlex, Semantic
  Scholar and arXiv; retracted references; arXiv anachronisms; dangling in-text citations;
  citation laundering against cited abstracts; overclaims without baselines, variance or tests.
- **News-article forensics**: headline-versus-body checks, contradicting figures, Cofacts
  fact-check lookups (with `COFACTS_APP_ID`), opt-in Taiwan FactCheck Center and MyGoPen site
  searches, and outlet ratings from a Media Bias/Fact Check CSV you supply.
- **Hulan Score**: impact-weighted 0–100 score with veto floors (70 for a confirmed
  fabrication, 65 for a financial deck with a confirmed omission and a slide-versus-notes
  contradiction) and five bands; every finding carries at least one evidence anchor.
- **Optional LLM second stage** with Gemini, Anthropic, OpenAI, OpenRouter and Ollama, each
  with streaming: persona-based adversarial review whose findings must quote the audited text
  verbatim, are capped at confidence 0.6 and never trigger a floor.
- **Reports**: self-contained HTML, JSON, Markdown and a PNG share card (landscape or
  portrait) with Chinese text.
- **Command line**: `check`, `serve`, `mcp`, `history list|show|delete`, `cache purge`,
  `registry list|show|verify`, `doctor` and `mock-upstream`, with `--offline`, `--timeout`,
  `--llm`, `--model`, `--browser-profile` and `--env-file`.
- **Web app**: universal drop and paste input, live progress over Server-Sent Events and
  WebSocket, `/<target_url>` route, bring-your-own-key dialog, "Interrogate this flaw" drawer,
  saved-reports panel, English and Traditional Chinese UI.
- **MCP server** with `audit_target`, `diff_pptx_forensics`, `verify_citations` and
  `trace_repo_claims`, plus an agent skill in `skills/hulansiao`.
- **Local Mock Upstream**: wire-compatible, keyless stand-ins for the five LLM providers, the
  scholarly indexes, the fact-check services and news pages, for demos and tests.
- **Storage**: SQLite (WAL) audit history and HTTP response cache.
- **Website** with demo reports, share cards, measured performance and an in-browser deck check
  that runs in WebAssembly without uploading the deck.
- **Delivery**: wheel and source archive on GitHub Releases, a non-root container that installs
  hash-pinned dependencies, and `scripts/install.sh` with an optional `systemd --user` service
  on 127.0.0.1.

### Security

- Hardened ZIP and XML readers (size, count and ratio caps; DTD and entity declarations refused
  in every encoding the XML parsers read, in deck parts and in every member of an embedded
  workbook), an SSRF-guarded fetcher pinned to vetted public addresses, hardened shallow git
  clones, uploads kept in private temporary directories, and a web app that refuses non-loopback
  addresses unless you pass `--allow-remote` (the container does, so publish its port on
  127.0.0.1 only), with Host, origin and CSRF checks. See [SECURITY.md](SECURITY.md).

### Known issues

- Opening a `/<target_url>` link in the web app starts the audit at once, with the LLM key saved
  in that browser or, without one, with the LLM provider the server was started with. A page on
  another site can therefore open such a link and make your local web app audit a URL of its
  choosing at your provider's expense. Stop the web app, or remove the saved key and run it
  without an LLM provider, while you are not using it.
- A directory with a `post.json` at its root is audited as a post bundle, even when it is also
  a code repository.
- A repository URL that names a branch, tag or commit (`/tree/<ref>`, `/-/tree/<ref>`) is
  audited at the latest commit of the default branch. To audit another ref, clone it and audit
  the folder.
- A clone checks out a symbolic link as a small file that holds the link's target path, while a
  folder audit reads the file that a link inside the folder points to. A repository whose README
  is a symbolic link is therefore audited correctly only from a folder you cloned.
- CI runs the test suite on Linux only. On Windows and macOS it installs the wheel and audits a
  deck; repository audits, which run git, are not tested there.

[Unreleased]: https://github.com/TED-H-com/hulansiao/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/TED-H-com/hulansiao/releases/tag/v0.2.0
[0.1.0]: https://github.com/TED-H-com/hulansiao/releases/tag/v0.1.0
