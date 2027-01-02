---
name: hulansiao
description: Audit a pitch deck (PPTX or PDF), document (DOCX, XLSX), social post, screenshot, text export, code repository, paper (PDF, DOI, arXiv id) or news article for hype and unsupported claims with hulansiao. Use when the user asks whether figures agree, a source supports a claim, or a presentation, post, README, paper or article is credible. Report findings with evidence and neutral wording.
---

# hulansiao: evidence-grounded hype audits

hulansiao (唬爛洨) runs deterministic checks first. It gives a 0–100 Hulan Score when the
evidence is sufficient. Every finding points back to its evidence, such as a slide, file and
line range, PDF page, paragraph, spreadsheet cell, image region, URL or registry entry.

## Run an audit

For a one-off check of a local file with [uv](https://docs.astral.sh/uv/), run

```bash
uvx --from git+https://github.com/TED-H-com/hulansiao@v0.2.0 hulansiao check deck.pptx --offline --llm none -f json,md -o hulansiao-out
```

The first `uvx` run downloads the tool and dependencies. With hulansiao already installed,
use `hulansiao check TARGET -f json,md -o hulansiao-out`. For private material, use a local
file with `--offline --llm none --no-history` and keep the generated files private.

- Replace `TARGET` with a local file or directory, a URL, a DOI, an arXiv id, or the quoted
  text of a post (at least 12 characters).
- TXT, Markdown, CSV and TSV use the post checks. DOCX checks cover body paragraphs
  and tables. XLSX checks read stored values on visible sheets, including potentially stale
  formula results. Cite the paragraph or cell. Check drawings and formulas separately.
  Convert legacy PPT, DOC and XLS files to PPTX, DOCX and XLSX first.
- For a PDF file or direct `.pdf` link, check the selected engine and the report notices.
  The default `--pdf-mode auto` uses the content. Choose `--pdf-mode report` for a
  business report or deck, or `--pdf-mode paper` for scholarly checks. Cite the PDF page
  and quote. The local `ocr` extra can transcribe excerpts from up to six candidate PDF
  pages for manual review. Check them against the scan before reuse. Use the original
  `.pptx` for speaker notes, hidden slides, cropped pictures and embedded workbooks.
- `--official-data` compares eligible dated claims against public Taiwanese datasets
  locally after downloading the tables. With permission, `HULANSIAO_FACTCHECK_REPORTS=1`
  enables separate external lookups for decks, papers and posts. These can send excerpts
  or keywords to configured providers. External leads in the claim inventory are unscored.
- `-f/--format` takes any of `html,json,md,png` (default: all four). `-o/--out` is the output
  directory (default `hulansiao-out`). `--card portrait` renders a portrait share card.
  `--timeout SECONDS` stops a long audit (default 600; `0` for no limit). `--offline` makes
  no network lookups (checks that need one are listed in `notices`). For a link to a post
  that needs a login, `--browser-profile DIR` captures it through a Chromium profile the user
  logged in with themselves (needs the `browser` extra); without one only the public link
  preview is read.
- Read `hulansiao-out/hulan-report.json` for the full result and `hulan-report.md` for a
  human-readable version. `hulan-report.html` is self-contained; `hulan-card.png` is a share card.
- Exit codes: `0` audited (whatever the score), `2` bad input, `3` configuration error,
  `4` network error, `5` timeout, `6` missing optional dependency, `130` cancelled.
- By default the tool saves finished reports to local history when the store is available.
  `hulansiao history list` shows saved reports newest first (`--query TEXT` filters by target,
  title, report id or SHA-256 prefix; `--json` for machine-readable output);
  `hulansiao history show <id> -f md -o DIR` writes a saved report's files again without
  re-auditing; `hulansiao history delete <id>` removes one. `hulansiao cache purge` empties
  the cache of fetched web responses.
- `hulansiao doctor` checks the installation (settings, the selected LLM provider and whether
  its key is set, lookups, the audit store, fonts, extras) and exits 1 when something needed
  is broken; `--json` gives the same as JSON.
- API keys and settings come from environment variables or `~/.config/hulansiao/.env`
  (see `.env.example`); `--env-file PATH` picks another file. Never put keys on the command line.
- The optional AI review sends extracted material to the chosen provider. Confirm permission
  before enabling it. `HULANSIAO_LLM` selects the provider. For one run of
  `check`, `serve` or `mcp`, `--llm PROVIDER` overrides it (`gemini`, `anthropic`, `openai`,
  `openrouter`, `ollama`, or `none` to turn the review off) and `--model MODEL` replaces the
  selected provider's model. A missing required key stops the run with exit code `3`.
- Add `--require-review` to `check` or set `HULANSIAO_REQUIRE_REVIEW=1` for the CLI, web
  app or MCP to require two complete passes with a keyed provider. If either pass fails,
  strict mode withholds the report and history entry. A mock or unkeyed provider cannot
  satisfy this requirement. An offline run requires preliminary checks to be allowed.
- `hulansiao mock-upstream` serves keyless stand-ins for the LLM providers, scholarly
  indexes and fact-check services for offline demos and tests. It listens on `127.0.0.1` port
  8791 (`--port 0` picks a free port; `--host` accepts loopback addresses only) and prints the
  `export HULANSIAO_MOCK_UPSTREAM=<url>` line, which sends the LLM, scholarly and fact-check
  calls of later audits to it (audited URLs, repository clones and `registry verify` still go
  to their real hosts). `--data-dir DIR` scripts LLM answers (`llm/<model>.txt`).

## Use it as an MCP server

`hulansiao mcp` serves four tools over stdio. Use absolute paths because relative paths
resolve against the server's working directory.

- `audit_target` accepts any supported `target`. It defaults to `pdf_mode="auto"`.
  For a PDF file or direct PDF link, use `"report"` or `"paper"` to override detection.
  Supply `out_dir` to write all four report formats.
- `diff_pptx_forensics` checks a PPTX or PDF deck supplied as `path`.
- `verify_citations` checks a paper supplied as `target`.
- `trace_repo_claims` checks a repository supplied as `target`.

Each summary includes up to 25 findings, 25 verifications and 25
inventory entries. Check `omitted_findings`, `omitted_verifications`, `inventory.omitted`
and `inventory.truncated` before describing coverage.

Claude Code:

```bash
claude mcp add hulansiao -- uvx --from git+https://github.com/TED-H-com/hulansiao@v0.2.0 hulansiao mcp
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.hulansiao]
command = "uvx"
args = ["--from", "git+https://github.com/TED-H-com/hulansiao@v0.2.0", "hulansiao", "mcp"]
```

To install this skill, copy the `skills/hulansiao` folder to `~/.claude/skills/` (Claude
Code) or `~/.codex/skills/` (Codex).

## Read the result

| Score | Band |
| --- | --- |
| 0–19 | Solid 紮實 |
| 20–39 | Mostly solid 大致可信 |
| 40–59 | Mixed 虛實參半 |
| 60–79 | Hype 過度炒作 |
| 80–100 | Pure hulansiao 純唬爛 |

Read `score.band` in the JSON report or `band` in the MCP summary first. If it is
`INSUFFICIENT`, report insufficient evidence and omit the numeric score. For example,
verified arithmetic alone may justify a zero, while an empty set of checks cannot.

Include `review_status`. `PRELIMINARY` means the full keyed review did not complete.
`DOUBLE_REVIEWED` records two completed keyed passes. Only matching verdicts with the
same validated evidence can contribute model findings to the score. Their confidence is
capped at 0.6. Check `notices` for disagreements and `inventory` for unresolved claims.

Each finding has:

- `verdict`: `VERIFIED`, `UNVERIFIED_BOAST`, `CHERRY_PICKED`, `INTERNAL_CONTRADICTION`,
  `CONTRADICTED_BY_SOURCE` or `FABRICATED_OR_ANACHRONISM`.
- `basis`: `DETERMINISTIC` (parsed from the file itself), `REGISTRY` (dated entry in the bundled
  AI tool registry), `EXTERNAL_LOOKUP` (a scholarly or fact-check API answer, with URL) or
  `PROBABILISTIC` (heuristic or LLM inference).
- `confidence` (0–1), `severity` and one or more `evidence` anchors with a quote.

`floors` lists the veto floors that apply, and the score is never below them: a confirmed
fabrication sets at least 70, and a financial deck with a confirmed critical omission plus a
slide-versus-notes contradiction sets at least 65. Only non-probabilistic findings with
confidence ≥ 0.9 can trigger a floor.

## Look up the AI tool registry

`REGISTRY` findings cite entries such as `registry jules.status_timeline[2]`.

- `hulansiao registry list` shows every tool with its status on a day (`--date YYYY-MM-DD`,
  default today), its read-only or sunset date and whether the vendor documents a public API
  for autonomous use. Only statements public by today count, and an event that had not taken
  effect when its quote was checked is marked `announced`: it is the vendor's plan, not an
  observed status.
- `hulansiao registry show ID` prints every quoted fact of one tool: what it states, the
  verbatim quote, the source URL, the date the source was published and the date the quote
  was last checked (`as_of`). An unknown id exits with code `2` and names the closest ids.
- `hulansiao registry verify [ID ...]` fetches the source pages (of every tool, or of the
  ids given) and looks for each quote in the text a reader sees, ignoring typography such as
  curly quotes, dash variants and spacing. Each fact ends `confirmed`, `quote_not_found` (the
  page may render its text with JavaScript, or may have changed since `as_of`) or
  `unreachable` (an HTTP error status or a network failure). The quotes of a page that is not
  HTML or text, or that cannot be read as text, also end `quote_not_found`, with a detail that
  says to compare the page by hand, and the run goes on with the other pages. Exit code `0`
  when every quote was found, `1` otherwise; it needs the network, so `--offline` or
  `HULANSIAO_OFFLINE` stops it with exit code `3`. `--timeout SECONDS` (default 600, the audit
  limit; `0` for none) reports the pages not fetched by then as unreachable; `-q` hides the
  progress lines.
- All three take `--json`.

## Report findings responsibly

- Cite the evidence for every finding you repeat: the location and the quoted text, for
  example "slide 15 (`ppt/slides/slide15.xml`) prints 15, the next slide prints 20".
- Describe what the evidence shows, not motives: "pages 16–19 are not in this file", "not
  corroborated as of 2026-12-30", "the cited paper reports the opposite result". Do not call
  anyone a liar or a fraud, and do not guess at intent.
- Mark `PROBABILISTIC` findings as needing human review, and keep dated findings dated: a
  registry fact is true as of the audit date (`audited_at` in the MCP summary, the date of
  `finished_at` in `hulan-report.json`).
- A low score is not a certificate of truth; it means the checks that ran found little.
  Pass on anything listed in `notices`, such as a check that could not run.
- Keep the audited material private: do not upload decks or reports elsewhere unless the user
  asks.
