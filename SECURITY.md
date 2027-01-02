# Security policy

hulansiao reads hostile material for a living: decks, posts, papers, articles and repositories
written by people who may not want them audited. Everything it receives is treated as untrusted,
and so is every URL found inside it.

## Supported versions

| Version | Supported |
|---|---|
| 0.2.x | yes |
| 0.1.x | yes, upgrade for the URL confirmation change below |

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: open the repository's **Security** tab
and choose **Report a vulnerability**. Do not open a public issue for a security problem.

Include the hulansiao version (`hulansiao --version`), how you ran it (CLI, web app, MCP server,
container or the Pages site), and the smallest input that shows the problem. Do not attach
someone else's private documents; a fictional reproduction is always enough. Fixes are
released as a patch version with a CHANGELOG entry that credits the reporter unless you ask
otherwise.

## What is protected, and how

**Files.** Files larger than 200 MB are refused, except that the CLI and the MCP server accept a
video file, or the clip a post bundle names as its `video`, of up to 300 MB; from a repository
at most 200 MB of file content is read, and the files beyond that are skipped. `.pptx`, `.docx` and
`.xlsx` containers are read through `core.zipsafe.SafeZip` without extracting anything to disk:
entry count, member size, total size and compression ratio are capped, and a member that lies
about its size is stopped by the read cap. XML parts that declare a DTD or entities are refused
(billion laughs, XXE), in every encoding expat or lxml reads: `core.xmlsafe.declares_dtd`
searches the bytes, reads the prolog with expat in the part's own encoding, such as UTF-16, and
hands a part expat cannot read, such as one in UTF-32, to lxml. Every member of an embedded
workbook gets this check before openpyxl reads the workbook, whatever the member is named, since
openpyxl finds its parts through `[Content_Types].xml` and the relationships.
`core.xmlsafe.parse_xml` parses deck parts with entity resolution, DTD loading and network
access turned off, and also refuses a parsed tree that has a DTD. Images are capped by pixel
count before decoding; video frames are extracted by `ffmpeg` with a byte cap, a frame cap and a
time limit. Limits live in `core.limits.Limits`.

**PDF files.** The CLI, local web app and MCP server read the text layer of a PDF file or
direct `.pdf` link once, then use its content to select deck or paper checks. The reader
processes at most 400 pages, with text limits of 200,000 characters per page and 2,000,000
per document by default. The optional native OCR extra can transcribe scanned pages for
manual review. Only the paper checks query scholarly indexes.
Automatic detection can misclassify a document. For confidential material, use a local file
with `hulansiao check deck.pdf --offline --llm none --no-history` to disable network lookups,
model review and history storage. The command still writes report files to the output directory.

**URLs.** Every URL that came from the user or from audited content is fetched by the
SSRF-guarded fetcher (`net.http`) with `trusted=False`, except a repository URL, which git
clones (see **Repositories**), and a post opened through a browser profile (see **Pages that
need a login**). The fetcher takes http and https only, on ports 80 and 443, and every address
the host resolves to must be public. The connection goes to the vetted IP address with the
original Host header and TLS name check, so DNS rebinding cannot redirect it. Redirects are
followed by hand and every hop is vetted again; credential headers are dropped when a hop
leaves the original origin. Bodies stream under a size cap, environment proxies, `.netrc` files
and cookie jars are never used, and query parameters that look like credentials are masked in
reports, logs, errors and the cache.

**Repositories.** `net.clone.GitCloner` makes shallow, partial https clones of public
repositories on an allowlist of hosts (github.com, gitlab.com, bitbucket.org, codeberg.org).
The host must resolve to public addresses, and git is pinned to exactly those addresses, unless
`HTTPS_PROXY` or `ALL_PROXY` sends it through a proxy; an HTTP proxy then resolves the host
itself. Every transport except https is disabled, hooks point at `/dev/null`, symlinks are
checked out as plain files, submodules, fsmonitor, redirects, credential prompts and the system
and global git configuration are off, and HOME is empty. Files of 2 MB or more are never
downloaded. The 400 MB clone limit holds while git runs, the download included, and the files
and directories at HEAD are counted against the 20,000-file limit before anything is checked
out; the checkout then writes every file exactly as committed, with no line-ending, ident,
filter or encoding conversion. Each git command leads a process group of its own, which is
killed with everything git started (on Windows, its process tree) at the deadline, when the
audit is cancelled or runs out of time, on a Python KeyboardInterrupt and during normal exit.
The exit handler waits up to five seconds for a worker to register a starting git process.
A longer startup can escape clean-up. So can termination that bypasses Python's exit handlers,
including SIGTERM and SIGHUP by default, or a custom signal handler that calls `os._exit`.
In those cases git can keep running without the clone size limit and leave downloaded files
in a temporary directory.

The history of a folder you audit is read with read-only git commands (rev-parse, rev-list, log
without patches, ls-tree, for-each-ref) that run no filters, hooks or transports. Its `.git`
must be a directory inside the folder, or the gitfile of a linked worktree whose repository
names this folder back; a `.git` symlink, any other gitfile that points outside the folder, a
`commondir` that names another repository, borrowed objects (`objects/info/alternates`) and
symbolic links inside the git directory are refused, so a folder cannot make the audit read
another repository's history. Nothing in an audited repository is built, installed or
executed; the repository engine only reads files.

**Pages that need a login.** `--browser-profile` (or `HULANSIAO_BROWSER_PROFILE`) points at a
Chromium profile you logged in with yourself. With it, headless Chromium loads a social-media
post and whatever the page requests. hulansiao aborts only requests to `localhost`, names under
`.localhost` and literal IP addresses that are not public unicast (private, loopback,
link-local, shared 100.64.0.0/10, multicast, reserved or unspecified). Its route handler never
sees the later hops of a redirect, so Chromium follows a redirect to such an address; a post
page that itself ends on one is refused. It does not resolve host names or restrict ports there.
hulansiao never handles credentials, never logs in for you and does not try to hide from bot
detection. The profile is never used in offline mode.

**Language models.** Local preliminary checks work without a key. A completed AI review
requires two passes with a keyed provider. The second pass receives the audited material
independently. Agreed findings can affect the local score. Only the selected provider
receives the model input. Requests to the provider go through the `http://` or `https://` proxy that
the environment names for its URL (`HTTP_PROXY` or `HTTPS_PROXY` by scheme, else `ALL_PROXY`),
unless `NO_PROXY` lists its host or the host is a loopback address; any other kind of proxy,
such as SOCKS, is a configuration error. On macOS and Windows, when no `*_PROXY` variable is set
at all, the system proxy settings and their bypass list are used instead. Lookups are separate:
unless you run offline, the references of an audited paper are sent to Crossref, OpenAlex,
Semantic Scholar and arXiv, and the claims of an audited article to the fact-check services you
enable. With `HULANSIAO_FACTCHECK_REPORTS=1` these services also process up to three selected
passages from decks, papers and posts. TFC, MyGoPen and Google receive keywords, Cofacts
receives claim text and vTaiwan receives the first claim only. A configured vTaiwan gateway
can forward the text to third parties and incur charges. Use only trusted service settings.
Leave this option off for confidential reports. Model findings are marked probabilistic,
require verified quotes, carry confidence of at most 0.6 and cannot trigger a score floor.
The two review passes have no tools. In a separate follow-up conversation users can allow
the model to read evidence and search passages in the current report.

**Keys.** API keys are read from environment variables by name, from
`$XDG_CONFIG_HOME/hulansiao/.env` (`~/.config/hulansiao/.env` when XDG_CONFIG_HOME is not set),
or from a file you name with `--env-file`. A `.env` in the working directory is never read,
because an audited repository could plant one that points a provider base URL at a server of
its choosing. Keys are never logged, echoed, written to reports, saved in the history or put in
the response cache. In the web app, a key you enter stays in your browser's localStorage and is
sent only to the local server, in request headers, with the audit or question it is meant for.
The server uses it for that request only, always with the provider URL from its own settings,
and does not store or log it. In 0.2.0 a `/<target_url>` link fills in the URL and waits for
a click when a server provider or browser key is configured. No audit starts until the
configuration is available. With neither configured the app can audit the URL automatically.

**Earlier versions.** In 0.1.0 opening a `/<target_url>` link starts the
audit at once, with the key saved in the browser or, without one, with the provider
`hulansiao serve` was started with, so a page on another site can open such a link and spend
your provider credit on a URL of its choosing. While you are not using the web app, stop it, or
remove the saved key and run `hulansiao serve` without an LLM provider.

**Command line.** Before the CLI prints text from audited content, file names, URLs or saved
reports to the terminal, it replaces newlines (LF or CR LF) and tabs with spaces and every other
C0 or C1 control character and every bidi embedding, override or isolate character with U+FFFD
(JSON output escapes them instead), so an escape sequence in a post cannot clear the screen,
hide the real score, add a hidden link or write the clipboard.

**Web app.** `hulansiao serve` listens on 127.0.0.1 by default and refuses any non-loopback
address unless you pass `--allow-remote`, which you should only do behind your own
authentication. Every request must carry an allowed Host header (DNS rebinding); state-changing
requests must be same-origin and carry the custom `X-Hulansiao: 1` header (CSRF), and must
declare a Content-Length within the upload limit. Uploads go to a private temporary directory
that is removed afterwards, and text input never names a server-side path.

**MCP server.** `hulansiao mcp` speaks MCP over stdio and runs as the local user, so it accepts
local file paths, exactly like the CLI. URLs go through the same guarded fetcher.

**Pages site.** Local document, text and image checks run in the browser. PDF checks use
report mode. Image OCR requires confirmation of the text. Files stay on your device.
Selecting a passage prepares editable keywords in memory.
Searching sends the field to the selected site. Search URLs can enter browser history or
provider logs. The vTaiwan link opens a blank form. Review and redact keywords before
searching. The site's content security policy allows direct cross-origin fetches to TFC's
report search and, when configured, the excerpt Demo gateway. Sending an excerpt explicitly
submits the displayed text to that gateway for two Gemini Flash-Lite passes. Remove sensitive
data first. The Demo leaves file scores unchanged. No API keys are embedded in the site.
See [Demo data handling and quotas](docs/DEMO.zh-TW.md).

**Supply chain.** Dependencies are locked with hashes in `uv.lock`; the CI gates install them
with `uv sync --frozen` (the wheel and install-script smoke tests install the built wheel with
`uv tool install`, which resolves its dependencies from PyPI), and the container installs the
runtime dependencies with `pip --require-hashes`. GitHub Actions are pinned to full commit SHAs.
`scripts/license_check.py` fails the build if a GPL, AGPL or LGPL package enters the runtime
dependencies.

## Out of scope

- Findings you disagree with. hulansiao flags evidence for human review; open a normal issue
  with the report attached if a detector is wrong.
- Running `hulansiao serve --allow-remote` on a network without your own authentication.
- Problems in a language model provider's service, or in content a model returns that is
  clearly labelled as model output.
