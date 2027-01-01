# Changelog

All notable changes to hulansiao are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Suggest page-linked claims from reports and search TFC on request in the browser.
  Add editable searches for Google Fact Check Explorer and Cofacts, and a vTaiwan link.
- Offer optional Google Fact Check Tools and vTaiwan lookups, support the registered
  Cofacts GraphQL app secret, and let users opt reports and posts into unscored lookups.
- Compare explicit start and end values with the stated direction and percentage change
  in PPTX and PDF reports.

- Recalculate explicit percentages from counts in decks, posts, papers and news.
- Show review notices for cached values outside explicit PPTX bar chart bounds.
- Record detector coverage in deck, social and news reports, including skipped checks.

- Check PDF pitch decks in the browser, on the command line, in the local web app and
  through MCP. Findings cite the PDF page and the extracted text. Scans need OCR first.
- Compare monthly targets with a reference store named on another slide. Check combined
  growth against changes in monthly figures disclosed in the speaker notes.
- The browser checker shows what it read, including pages without readable text and gaps in
  cached PowerPoint slide numbers that need confirmation.

### Fixed

- Skip whole-document conclusions when relevant text was cut off. Keep complete references,
  avoid treating confidence intervals as citations and leave repeated labels unlinked.
- Preserve PDF page numbers on model quotes and exclude derived context from quote matching.
- Distinguish CI discovery and compile-only modes from test runs. Repeated Python expressions
  with calls, property reads or custom equality no longer count as tautologies.
- Hide numeric scores when evidence is insufficient and surface audit notices in the CLI.

- PowerPoint decks using package-root paths could appear to contain zero slides. These
  paths now resolve to the slides and their supporting parts. An unreadable slide stops
  the check before later slides can be misnumbered.
- Recognize figures and reporting windows in separate labels, including stacked text boxes.
  Keep store counts for a promotion separate from company-wide totals.

- Pressing Ctrl+C while git started or just after cancellation or timeout could leave git
  and its helpers running. The cloner and repository history reader now defer Ctrl+C during
  startup and clean-up. The exit handler also waits up to five seconds for a worker thread
  to register a git process and defers Ctrl+C while stopping registered groups.
- On Windows, taskkill now runs in its own process group so a console Ctrl+C cannot
  interrupt it while it stops git and its helpers.
- The web app's key dialog now waits for the provider list and retries failed requests
  when reopened. If loading takes longer than ten seconds, the dialog displays an error
  and still lets the user remove a saved key.

### Known issues

- If Python exits without running clean-up, for example on SIGTERM or SIGHUP with their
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

[Unreleased]: https://github.com/TED-H-com/hulansiao/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/TED-H-com/hulansiao/releases/tag/v0.1.0
