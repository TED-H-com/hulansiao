---
name: hulansiao
description: Audit a pitch deck (.pptx or PDF), guru or social post, code repository, paper (PDF, DOI, arXiv id) or news article for hype and unsupported claims with hulansiao, then report evidence-anchored findings in neutral wording. Use when the user asks whether a deck, post, README, paper or article is credible, inflated, cherry-picked or self-contradictory.
---

# hulansiao: evidence-grounded hype audits

hulansiao (唬爛洨) runs deterministic forensic checks on a target and returns a 0–100 Hulan
Score plus findings. Every finding names where its evidence is (slide and XML part, file and
line range, PDF page, image box, URL or registry entry) and quotes the audited text.

## Run an audit

One-off, without installing (needs [uv](https://docs.astral.sh/uv/)):

```bash
uvx --from git+https://github.com/TED-H-com/hulansiao hulansiao check <target> -f json,md -o hulansiao-out
```

With hulansiao installed, the command is `hulansiao check <target> -f json,md -o hulansiao-out`.

- `<target>` is a local file or directory, a URL, a DOI, an arXiv id, or the pasted text of a
  post (quote it).
- For a PDF file or direct `.pdf` link, check the selected engine and the report notices.
  hulansiao chooses deck or paper checks from the content. A PDF deck provides only
  selectable text. Cite the PDF page and quote. For image-only scans, request a searchable
  PDF or run OCR locally. Use the original `.pptx` to check speaker notes, hidden slides,
  cropped pictures and embedded workbooks.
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
- Every finished report is saved to the local audit history (unless `--no-history`).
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
- The adversarial LLM review is opt-in. `HULANSIAO_LLM` selects its provider; for one run of
  `check`, `serve` or `mcp`, `--llm PROVIDER` overrides it (`gemini`, `anthropic`, `openai`,
  `openrouter`, `ollama`, or `none` to turn the review off) and `--model MODEL` replaces the
  selected provider's model. The provider's key is still read from the environment or the
  `.env` file; a missing key stops the run with exit code `3` and names the variable.
- `hulansiao mock-upstream` serves keyless stand-ins for the LLM providers, scholarly
  indexes and fact-check services for offline demos and tests. It listens on `127.0.0.1` port
  8791 (`--port 0` picks a free port; `--host` accepts loopback addresses only) and prints the
  `export HULANSIAO_MOCK_UPSTREAM=<url>` line, which sends the LLM, scholarly and fact-check
  calls of later audits to it (audited URLs, repository clones and `registry verify` still go
  to their real hosts). `--data-dir DIR` scripts LLM answers (`llm/<model>.txt`).

## Use it as an MCP server

`hulansiao mcp` serves four tools over stdio: `audit_target` (any target, optional `out_dir`
for the report files), `diff_pptx_forensics` (.pptx or PDF decks), `verify_citations` (papers only)
and `trace_repo_claims` (repositories only). Relative paths resolve against the server's
working directory, so prefer absolute paths.

Claude Code:

```bash
claude mcp add hulansiao -- uvx --from git+https://github.com/TED-H-com/hulansiao hulansiao mcp
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.hulansiao]
command = "uvx"
args = ["--from", "git+https://github.com/TED-H-com/hulansiao", "hulansiao", "mcp"]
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

`INSUFFICIENT` means the findings carry too little weight to give a score (impact weight ×
confidence sums to less than 0.5), for example when nothing in a deck was flagged; say so
instead of quoting a number.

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
