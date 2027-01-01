"""`hulansiao` command line: one universal `check` command plus service commands."""

from __future__ import annotations

import codecs
import io
import os
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, NoReturn

import typer
from rich.console import Console
from rich.table import Table

from hulansiao import __version__
from hulansiao.cli.terminal import json_text, shown
from hulansiao.core.errors import ConfigError, HulansiaoError, InputError, NotFoundError
from hulansiao.core.models import AuditReport
from hulansiao.core.ports import ProgressEvent, SystemClock
from hulansiao.core.text import counted
from hulansiao.report import files as report_files
from hulansiao.report.anchors import short_citation
from hulansiao.report.card import Layout
from hulansiao.report.claims import inventory_heading, inventory_line
from hulansiao.report.labels import (
    BAND_LABELS,
    REVIEW_LABELS,
    SEVERITY_LABELS,
    score_label,
    verification_heading,
)
from hulansiao.service.compose import open_runtime, open_store
from hulansiao.service.config import (
    Settings,
    choose_llm,
    default_env_file,
    dotenv_present,
    load_settings,
)
from hulansiao.store.audits import MAX_LIST_LIMIT, AuditStore

if TYPE_CHECKING:
    from hulansiao.engines.social_guru.registry_verify import RegistryVerification
    from hulansiao.service.audit import PdfMode

#: Findings listed in the terminal summary; the report files hold all of them.
SUMMARY_ROWS = 10
#: Reports listed by `history list` unless --limit says otherwise.
HISTORY_ROWS = 20

app = typer.Typer(
    name="hulansiao",
    help="唬爛洨 hulansiao: evidence-grounded hype and bullshit auditor.",
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
history_app = typer.Typer(
    help="List, export and delete the reports saved by earlier audits.", no_args_is_help=True
)
app.add_typer(history_app, name="history")
cache_app = typer.Typer(help="Manage the cache of fetched web responses.", no_args_is_help=True)
app.add_typer(cache_app, name="cache")
registry_app = typer.Typer(
    help="Look up the bundled AI tool registry that the guru-post checks rely on.",
    no_args_is_help=True,
)
app.add_typer(registry_app, name="registry")
# Soft wrap: never break long paths and messages with hard newlines; the terminal wraps them.
out_console = Console(highlight=False, soft_wrap=True)
err_console = Console(stderr=True, highlight=False, soft_wrap=True)


class ConsoleProgress:
    def __init__(self, console: Console) -> None:
        self.console = console

    def emit(self, event: ProgressEvent) -> None:
        self.console.print(f"[dim]· {shown(event.message)}[/dim]")


def _version(value: bool) -> None:
    if value:
        out_console.print(f"hulansiao {__version__}")
        raise typer.Exit


@app.callback()
def root(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_version, is_eager=True, help="Show the version."),
    ] = False,
) -> None:
    """Audit pitch decks, guru posts, repositories, papers and news for hype."""
    del version


def fail(exc: HulansiaoError) -> NoReturn:
    """Print an expected error with its hint and exit with the error's exit code."""
    err_console.print(f"[red]error[/red] ({exc.code}): {shown(exc.message)}")
    if exc.hint:
        err_console.print(f"hint: {shown(exc.hint)}")
    raise typer.Exit(exc.exit_code) from exc


EnvFileOption = Annotated[
    Path | None,
    typer.Option(
        "--env-file",
        help="Read settings and API keys from this .env file "
        "(default: ~/.config/hulansiao/.env when it exists).",
    ),
]


LlmOption = Annotated[
    str | None,
    typer.Option(
        "--llm",
        metavar="PROVIDER",
        help="LLM provider for the adversarial review in this run: gemini, anthropic, openai, "
        "openrouter, ollama or none (overrides HULANSIAO_LLM). Its API key is read only from "
        "the environment or the .env file, never from the command line.",
    ),
]
ModelOption = Annotated[
    str | None,
    typer.Option(
        "--model",
        metavar="MODEL",
        help="Model of the selected LLM provider in this run "
        "(overrides HULANSIAO_<PROVIDER>_MODEL).",
    ),
]


def settings_from(
    env_file: Path | None, *, llm: str | None = None, model: str | None = None
) -> Settings:
    """Environment variables, filled in by --env-file or the per-user .env when present, with
    the LLM provider and model chosen by --llm and --model."""
    dotenv = env_file if env_file is not None else default_env_file()
    if env_file is not None and not dotenv_present(env_file):
        raise ConfigError(f"--env-file {env_file} does not exist")
    return choose_llm(load_settings(dotenv=dotenv), llm=llm, model=model)


def parse_formats(value: str) -> list[str]:
    try:
        return report_files.parse_formats(value)
    except InputError as exc:
        raise typer.BadParameter(f"{exc.message}; {exc.hint}") from exc


def parse_layout(value: str) -> Layout:
    if value == "landscape":
        return "landscape"
    if value == "portrait":
        return "portrait"
    raise typer.BadParameter(f"unknown card layout {value!r}; choose landscape or portrait")


def parse_pdf_mode(value: str) -> PdfMode:
    if value == "auto":
        return "auto"
    if value == "report":
        return "report"
    if value == "paper":
        return "paper"
    raise typer.BadParameter("Choose auto, report or paper.", param_hint="--pdf-mode")


def print_summary(report: AuditReport, written: list[Path]) -> None:
    band_en, band_zh = BAND_LABELS[report.score.band]
    score = score_label(report.score.value, report.score.band, scale=True)
    count = len(report.findings)
    out_console.print(
        f"[bold]{shown(report.title)}[/bold]\nHulan Score [bold]{score}[/bold]"
        f" · {band_en} ({band_zh}) · {counted(count, 'finding')}"
    )
    out_console.print(REVIEW_LABELS[report.review_status])
    if report.inventory.entries:
        out_console.print(shown(inventory_heading(report.inventory)))
        remaining = sorted(
            (
                e
                for e in report.inventory.entries
                if e.sources or e.status in ("unresolved", "review")
            ),
            key=lambda e: not e.sources,
        )
        for entry in remaining[:SUMMARY_ROWS]:
            out_console.print(shown(inventory_line(entry)))
    if report.verifications:
        out_console.print(f"{verification_heading(report)} {len(report.verifications)}")
        for check in report.verifications[:SUMMARY_ROWS]:
            out_console.print(shown(f"{short_citation(check.evidence[0])}  {check.explanation}"))
    if report.findings:
        table = Table(show_header=True, header_style="bold")
        table.add_column("Severity")
        table.add_column("Finding", overflow="fold")
        table.add_column("Where", overflow="fold")
        for finding in report.findings[:SUMMARY_ROWS]:
            table.add_row(
                SEVERITY_LABELS[finding.severity][0],
                shown(finding.title),
                shown(", ".join(dict.fromkeys(short_citation(a) for a in finding.evidence))),
            )
        out_console.print(table)
        if count > SUMMARY_ROWS:
            out_console.print(f"… and {count - SUMMARY_ROWS} more in the report files")
    for path in written:
        out_console.print(f"wrote {shown(str(path))}")


@app.command()
def check(
    target: Annotated[
        str, typer.Argument(help="File path, URL, DOI, arXiv id, or pasted text to audit.")
    ],
    fmt: Annotated[
        str,
        typer.Option("--format", "-f", help="Comma-separated report formats: html,json,md,png."),
    ] = "html,json,md,png",
    out: Annotated[
        Path, typer.Option("--out", "-o", help="Directory for the report files.")
    ] = Path("hulansiao-out"),
    quiet: Annotated[bool, typer.Option("--quiet", "-q", help="Print only errors.")] = False,
    card: Annotated[
        str,
        typer.Option("--card", help="Share card layout: landscape (1200x630) or portrait."),
    ] = "landscape",
    timeout: Annotated[
        float | None,
        typer.Option(
            "--timeout",
            min=0,
            help="Stop the audit after this many seconds; 0 for no limit "
            "(default: HULANSIAO_AUDIT_TIMEOUT or 600).",
        ),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Make no network lookups (same as HULANSIAO_OFFLINE=1)."),
    ] = False,
    official_data: Annotated[
        bool,
        typer.Option(
            "--official-data", help="Compare dated claims with public Taiwanese datasets locally."
        ),
    ] = False,
    pdf_mode: Annotated[
        str,
        typer.Option(
            "--pdf-mode",
            metavar="auto|report|paper",
            help="Detect PDFs automatically or choose report for deck and business checks "
            "or paper for scholarly checks.",
        ),
    ] = "auto",
    require_review: Annotated[
        bool, typer.Option("--require-review", help="Require two successful keyed AI passes.")
    ] = False,
    no_history: Annotated[
        bool, typer.Option("--no-history", help="Do not save this report to the audit history.")
    ] = False,
    browser_profile: Annotated[
        Path | None,
        typer.Option(
            "--browser-profile",
            help="Chromium user-data directory you logged in with yourself, to capture posts "
            "that need a login (same as HULANSIAO_BROWSER_PROFILE; needs the browser extra).",
        ),
    ] = None,
    llm: LlmOption = None,
    model: ModelOption = None,
    env_file: EnvFileOption = None,
) -> None:
    """Audit one target and write hulan-report.{html,json,md} and hulan-card.png."""
    formats = parse_formats(fmt)
    layout = parse_layout(card)
    mode = parse_pdf_mode(pdf_mode)
    progress = None if quiet else ConsoleProgress(err_console)
    try:
        settings = settings_from(env_file, llm=llm, model=model)
        if official_data:
            settings = replace(settings, official_data=True)
        if require_review:
            settings = replace(settings, require_review=True)
        if timeout is not None:
            settings = replace(settings, audit_timeout_s=timeout or None)
        if offline:
            settings = replace(settings, offline=True)
        if browser_profile is not None:
            settings = replace(settings, browser_profile=browser_profile.expanduser())
        with open_runtime(settings, history=not no_history) as runtime:
            if runtime.store_error is not None and not quiet:
                note_store_unavailable(runtime.store_error)
            service = runtime.service if mode == "auto" else replace(runtime.service, pdf_mode=mode)
            report = service.audit(target, base_dir=Path.cwd(), progress=progress)
            saved = not no_history and in_history(runtime.store, report.id)
    except HulansiaoError as exc:
        fail(exc)
    deliver(report, out, formats, layout=layout, quiet=quiet, saved=saved)


def in_history(store: AuditStore | None, report_id: str) -> bool:
    """Whether the history holds the report, so `history show` can write its files again."""
    if store is None:
        return False
    try:
        return any(row.id == report_id for row in store.list_reports(query=report_id))
    except HulansiaoError:
        return False


def note_store_unavailable(error: HulansiaoError) -> None:
    err_console.print(
        f"[yellow]note[/yellow]: the audit store is unavailable, so this report is not saved "
        f"to the history and lookups are not cached: {shown(error.message)}"
    )
    if error.hint:
        err_console.print(f"hint: {shown(error.hint)}")


def deliver(
    report: AuditReport,
    out: Path,
    formats: list[str],
    *,
    layout: Layout,
    quiet: bool,
    saved: bool,
) -> None:
    """Write the report files, then print the notes and the summary unless quiet.

    `saved` says whether the history holds the report: when the files cannot be written, the
    error then names the `hulansiao history show` command that writes them again.
    """
    notices: list[str] = []
    try:
        written = report_files.write_reports(report, out, formats, layout=layout, notices=notices)
    except InputError as exc:
        fail(not_written(exc, report.id if saved else None))
    if not quiet:
        for notice in dict.fromkeys((*report.notices, *notices)):
            err_console.print(f"[yellow]note[/yellow]: {shown(notice)}")
        print_summary(report, written)


def not_written(error: InputError, saved_id: str | None) -> InputError:
    """The error for report files that could not be written, with what to do about it."""
    hint = "-o/--out names a directory you can write to; it is created when it does not exist."
    if saved_id is None:
        return InputError(error.message, hint=hint)
    return InputError(
        f"{error.message}; report {saved_id} is saved in the history",
        hint=f"{hint} Write its files with `hulansiao history show {saved_id} -o DIR`.",
    )


@app.command()
def serve(
    host: Annotated[
        str, typer.Option(help="Address to listen on; loopback unless --allow-remote.")
    ] = "127.0.0.1",
    port: Annotated[int, typer.Option(min=1, max=65535, help="TCP port.")] = 8790,
    jobs: Annotated[
        int, typer.Option("--jobs", min=1, max=16, help="Audits that may run at the same time.")
    ] = 2,
    allow_host: Annotated[
        list[str] | None,
        typer.Option(
            "--allow-host",
            help="Extra Host header name to accept, e.g. your reverse proxy's. Repeatable.",
        ),
    ] = None,
    allow_remote: Annotated[
        bool,
        typer.Option(
            "--allow-remote", help="Allow a non-loopback --host. The web app has no login."
        ),
    ] = False,
    no_history: Annotated[
        bool, typer.Option("--no-history", help="Do not save finished reports to the history.")
    ] = False,
    llm: LlmOption = None,
    model: ModelOption = None,
    env_file: EnvFileOption = None,
) -> None:
    """Run the local web app: drop UI, REST API, SSE and WebSocket progress."""
    from hulansiao.service.adapters import preflight
    from hulansiao.web.app import WebConfig
    from hulansiao.web.server import allowed_hosts_for, check_bind
    from hulansiao.web.server import serve as run_server

    bare = host.strip("[]")
    try:
        check_bind(bare, allow_remote=allow_remote)
        settings = settings_from(env_file, llm=llm, model=model)
        preflight(settings)  # fail here, with a hint, rather than in the server's startup
        config = WebConfig(
            settings=settings,
            allowed_hosts=allowed_hosts_for(bare, allow_host or ()),
            max_workers=jobs,
            history=not no_history,
        )
        address = f"[{bare}]" if ":" in bare else bare
        err_console.print(
            shown(f"hulansiao {__version__}: http://{address}:{port}/  (Ctrl+C to stop)")
        )
        run_server(config, host=bare, port=port, allow_remote=allow_remote)
    except HulansiaoError as exc:
        fail(exc)


@app.command()
def mcp(llm: LlmOption = None, model: ModelOption = None, env_file: EnvFileOption = None) -> None:
    """Run the MCP server on stdio for Claude Code, Codex and other MCP clients."""
    from hulansiao.mcp.server import create_server

    try:
        runtime = open_runtime(settings_from(env_file, llm=llm, model=model))
    except HulansiaoError as exc:
        fail(exc)
    with runtime:
        if runtime.store_error is not None:
            note_store_unavailable(runtime.store_error)
        create_server(runtime.service).run(transport="stdio")


@app.command("mock-upstream")
def mock_upstream(
    host: Annotated[
        str,
        typer.Option("--host", help="Loopback address to listen on: 127.0.0.1, ::1 or localhost."),
    ] = "127.0.0.1",
    port: Annotated[
        int, typer.Option("--port", min=0, max=65535, help="TCP port; 0 picks a free one.")
    ] = 8791,
    data_dir: Annotated[
        Path | None,
        typer.Option(
            "--data-dir",
            help="Directory of scripted LLM answers: llm/<model>.txt is returned verbatim for "
            "requests to that model.",
        ),
    ] = None,
) -> None:
    """Serve the Local Mock Upstream: keyless stand-ins for the LLM and lookup APIs, on loopback.

    It mocks the LLM providers, the scholarly indexes and the fact-check services for offline
    demos and closed-loop tests. It prints the URL it listens on and the matching
    `export HULANSIAO_MOCK_UPSTREAM=<url>` line; audits run with that variable send their LLM,
    scholarly and fact-check calls to it, while audited URLs, repository clones and
    `registry verify` still go to their real hosts. Stop it with Ctrl+C.
    """
    from hulansiao.mock_upstream.server import run
    from hulansiao.web.server import is_loopback

    bare = host.strip("[]")
    try:
        if not is_loopback(bare):
            raise InputError(
                f"the mock upstream listens only on a loopback address, not {host}",
                hint="It accepts any API key, so it stays on this machine: use --host 127.0.0.1 "
                "(the default), ::1 or localhost.",
            )
        run(bare, port, data_dir=data_dir)
    except HulansiaoError as exc:
        fail(exc)


# ------------------------------------------------------------------- history and cache

ReportIdArgument = Annotated[
    str, typer.Argument(help="Report id, as shown by `hulansiao history list`.")
]


def existing_store(env_file: Path | None) -> AuditStore | None:
    """The audit store, or None when no audit has created it yet (nothing is created here)."""
    try:
        settings = settings_from(env_file)
        return open_store(settings) if settings.db_path.is_file() else None
    except HulansiaoError as exc:
        fail(exc)


def unknown_report(report_ids: list[str]) -> NotFoundError:
    noun = "report" if len(report_ids) == 1 else "reports"
    return NotFoundError(
        f"no saved {noun} with id {', '.join(report_ids)}",
        hint="List the saved reports with `hulansiao history list`.",
    )


@history_app.command("list")
def history_list(
    query: Annotated[
        str | None,
        typer.Option(
            "--query",
            help="Only reports whose target or title contains this text, an exact report id, "
            "or a target SHA-256 prefix (8+ hex digits).",
        ),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", min=1, max=MAX_LIST_LIMIT, help="Reports to list, newest first."),
    ] = HISTORY_ROWS,
    offset: Annotated[int, typer.Option("--offset", min=0, help="Skip this many reports.")] = 0,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of a table.")] = False,
    env_file: EnvFileOption = None,
) -> None:
    """List saved reports, newest first."""
    store = existing_store(env_file)
    summaries = []
    if store is not None:
        with store:
            try:
                summaries = store.list_reports(limit=limit, offset=offset, query=query)
            except HulansiaoError as exc:
                fail(exc)
    if as_json:
        rows = [summary.model_dump(mode="json") for summary in summaries]
        typer.echo(json_text(rows))
        return
    if not summaries:
        out_console.print("no saved reports match" if query else "no saved reports yet")
        return
    table = Table(show_header=True, header_style="bold")
    table.add_column("Report id", no_wrap=True)
    table.add_column("Saved (UTC)", no_wrap=True)
    table.add_column("Target", overflow="fold")
    table.add_column("Score", justify="right")
    table.add_column("Band")
    table.add_column("Findings", justify="right")
    for summary in summaries:
        table.add_row(
            shown(summary.id),
            summary.created_at.strftime("%Y-%m-%d %H:%M"),
            shown(summary.display_name),
            score_label(summary.score, summary.band),
            BAND_LABELS[summary.band][0],
            str(summary.finding_count),
        )
    out_console.print(table)


@history_app.command("show")
def history_show(
    report_id: ReportIdArgument,
    fmt: Annotated[
        str,
        typer.Option("--format", "-f", help="Comma-separated report formats: html,json,md,png."),
    ] = "html,json,md,png",
    out: Annotated[
        Path, typer.Option("--out", "-o", help="Directory for the report files.")
    ] = Path("hulansiao-out"),
    quiet: Annotated[bool, typer.Option("--quiet", "-q", help="Print only errors.")] = False,
    card: Annotated[
        str,
        typer.Option("--card", help="Share card layout: landscape (1200x630) or portrait."),
    ] = "landscape",
    env_file: EnvFileOption = None,
) -> None:
    """Write a saved report's files again, without auditing the target again."""
    formats = parse_formats(fmt)
    layout = parse_layout(card)
    wanted = report_id.strip().upper()
    store = existing_store(env_file)
    report = None
    if store is not None:
        with store:
            try:
                report = store.get_report(wanted)
            except HulansiaoError as exc:
                fail(exc)
    if report is None:
        fail(unknown_report([wanted]))
    deliver(report, out, formats, layout=layout, quiet=quiet, saved=True)


@history_app.command("delete")
def history_delete(
    report_ids: Annotated[
        list[str], typer.Argument(help="Report ids, as shown by `hulansiao history list`.")
    ],
    env_file: EnvFileOption = None,
) -> None:
    """Delete saved reports."""
    wanted = list(dict.fromkeys(report_id.strip().upper() for report_id in report_ids))
    store = existing_store(env_file)
    missing = wanted
    if store is not None:
        with store:
            try:
                missing = [report_id for report_id in wanted if not store.delete_report(report_id)]
            except HulansiaoError as exc:
                fail(exc)
    for report_id in wanted:
        if report_id not in missing:
            out_console.print(f"deleted {shown(report_id)}")
    if missing:
        fail(unknown_report(missing))


@cache_app.command("purge")
def cache_purge(env_file: EnvFileOption = None) -> None:
    """Remove every cached web response; later audits fetch fresh copies."""
    store = existing_store(env_file)
    removed = 0
    if store is not None:
        with store:
            try:
                removed = store.purge_cache()
            except HulansiaoError as exc:
                fail(exc)
    out_console.print(f"removed {removed} cached response{'' if removed == 1 else 's'}")


# ------------------------------------------------------------------- AI tool registry

RegistryIdArgument = Annotated[
    str,
    typer.Argument(metavar="ID", help="Registry id, as shown by `hulansiao registry list`."),
]


@registry_app.command("list")
def registry_list(
    day: Annotated[
        datetime | None,
        typer.Option(
            "--date",
            formats=["%Y-%m-%d"],
            metavar="YYYY-MM-DD",
            help="Show each tool's status on this day (default: today, UTC).",
        ),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of a table.")] = False,
) -> None:
    """List every tool: its status on a day, read-only or sunset date and public autonomous API.

    Statuses use only vendor statements public today; an event that had not taken effect when
    its quote was checked is marked as announced.
    """
    from hulansiao.engines.social_guru.registry import load_registry
    from hulansiao.engines.social_guru.registry_facts import list_tools

    today = SystemClock().today()
    try:
        registry = load_registry()
    except HulansiaoError as exc:
        fail(exc)
    listing = list_tools(registry, day.date() if day is not None else today, audit_date=today)
    if as_json:
        typer.echo(json_text(listing.as_dict()))
        return
    table = Table(show_header=True, header_style="bold")
    table.add_column("Id", no_wrap=True)
    table.add_column("Tool")
    table.add_column("Vendor")
    table.add_column(f"Status on {listing.day.isoformat()}", overflow="fold")
    table.add_column("Read-only or sunset")
    table.add_column("Public autonomous API")
    for tool in listing.tools:
        table.add_row(
            shown(tool.entry.id),
            shown(tool.entry.name),
            shown(tool.entry.vendor),
            shown(tool.status_text),
            shown(tool.sunset_text or "-"),
            shown(tool.api_text or "not recorded"),
        )
    out_console.print(table)
    as_of = listing.registry_as_of.isoformat()
    out_console.print(f"{len(listing.tools)} tools · registry as of {as_of}")
    if listing.day > listing.registry_as_of:
        out_console.print(
            f"[yellow]note[/yellow]: the registry was last checked on {as_of}; changes after "
            "that day are not in it, and announced events are the vendors' plans."
        )


@registry_app.command("show")
def registry_show(
    entry_id: RegistryIdArgument,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")] = False,
) -> None:
    """Show every quoted fact of one tool with its quote, source URL, published and as_of dates."""
    from hulansiao.engines.social_guru.registry import load_registry
    from hulansiao.engines.social_guru.registry_facts import select_entries, sourced_facts

    try:
        registry = load_registry()
        (entry,) = select_entries(registry, [entry_id])
    except HulansiaoError as exc:
        fail(exc)
    facts = sourced_facts(entry)
    if as_json:
        data = {
            "registry_as_of": registry.as_of.isoformat(),
            "id": entry.id,
            "name": entry.name,
            "vendor": entry.vendor,
            "category": entry.category,
            "aliases": [*entry.aliases],
            "aliases_zh": [*entry.aliases_zh],
            "context_aliases": [*entry.context_aliases],
            "facts": [ref.as_dict() for ref in facts],
        }
        typer.echo(json_text(data))
        return
    out_console.print(
        f"[bold]{shown(entry.name)}[/bold] ({shown(entry.id)}) · {shown(entry.vendor)} · "
        f"{shown(entry.category)}"
    )
    if entry.all_names:
        out_console.print(f"names matched in posts: {shown(', '.join(entry.all_names))}")
    for ref in facts:
        fact = ref.fact
        out_console.print(f"\n[bold]{shown(ref.field)}[/bold]  {shown(ref.summary)}")
        for note in ref.notes:
            out_console.print(f"  {shown(note)}")
        out_console.print(f"  quote: “{shown(fact.quote)}”")
        out_console.print(f"  source: {shown(fact.source_url)}")
        published = f"published {fact.published.isoformat()}, " if fact.published else ""
        out_console.print(f"  {published}quote checked {fact.as_of.isoformat()}")
    count = len(facts)
    out_console.print(
        f"\n{count} quoted fact{'' if count == 1 else 's'} · registry as of "
        f"{registry.as_of.isoformat()}"
    )


@registry_app.command("verify")
def registry_verify(
    entry_ids: Annotated[
        list[str] | None,
        typer.Argument(
            metavar="ID",
            help="Registry ids to check (default: every tool).",
            show_default=False,
        ),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of a table.")] = False,
    quiet: Annotated[bool, typer.Option("--quiet", "-q", help="Print no progress lines.")] = False,
    timeout: Annotated[
        float | None,
        typer.Option(
            "--timeout",
            min=0,
            help="Stop after this many seconds and report the pages not fetched by then as "
            "unreachable; 0 for no limit (default: HULANSIAO_AUDIT_TIMEOUT or 600).",
        ),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="Same as HULANSIAO_OFFLINE=1. This command needs the network, so it then "
            "stops with exit code 3.",
        ),
    ] = False,
    env_file: EnvFileOption = None,
) -> None:
    """Fetch the source pages and check that each quoted fact's quote is still on its page.

    Each fact ends confirmed, quote_not_found (the page may render its text with JavaScript,
    or may have changed since the quote was checked) or unreachable (an HTTP error status or
    a network failure). Exit code 0 when every quote was found, 1 otherwise.
    """
    from hulansiao.service.registry import verify_sources

    progress = None if quiet else ConsoleProgress(err_console)
    try:
        settings = settings_from(env_file)
        if timeout is not None:
            settings = replace(settings, audit_timeout_s=timeout or None)
        if offline:
            settings = replace(settings, offline=True)
        result = verify_sources(settings, entry_ids or (), progress=progress)
    except HulansiaoError as exc:
        fail(exc)
    if as_json:
        typer.echo(json_text(result.as_dict()))
    else:
        print_verification(result)
    raise typer.Exit(0 if result.ok else 1)


def print_verification(result: RegistryVerification) -> None:
    """One row per fact, the source pages to compare by hand, and the totals."""
    from hulansiao.engines.social_guru.registry_verify import Outcome

    colours = {
        Outcome.CONFIRMED: "green",
        Outcome.QUOTE_NOT_FOUND: "yellow",
        Outcome.UNREACHABLE: "red",
    }
    table = Table(show_header=True, header_style="bold")
    table.add_column("Tool", no_wrap=True)
    table.add_column("Fact", no_wrap=True)
    table.add_column("Result", no_wrap=True)
    table.add_column("Detail", overflow="fold")
    by_hand: dict[str, list[str]] = {}
    for check in result.checks:
        colour = colours[check.outcome]
        table.add_row(
            shown(check.ref.entry.id),
            shown(check.ref.field),
            f"[{colour}]{check.outcome.value}[/{colour}]",
            shown(check.detail),
        )
        if check.outcome is not Outcome.CONFIRMED:
            by_hand.setdefault(check.ref.fact.source_url, []).append(check.path)
    out_console.print(table)
    if by_hand:
        out_console.print("\nSource pages to compare by hand:")
        for url, paths in by_hand.items():
            out_console.print(f"  {shown(url)}  ({shown(', '.join(paths))})")
    totals = ", ".join(f"{count} {outcome.value}" for outcome, count in result.totals().items())
    facts, pages = len(result.checks), result.pages
    out_console.print(
        f"\n{facts} fact{'' if facts == 1 else 's'} on {pages} page{'' if pages == 1 else 's'}: "
        f"{totals} · registry as of {result.registry_as_of.isoformat()}"
    )


@app.command()
def doctor(
    as_json: Annotated[bool, typer.Option("--json", help="Print the checks as JSON.")] = False,
    env_file: EnvFileOption = None,
) -> None:
    """Check this installation: Python, settings, data home, LLM keys, fonts and extras."""
    from hulansiao.service.doctor import run_checks

    settings: Settings | None = None
    error: HulansiaoError | None = None
    try:
        settings = settings_from(env_file)
    except HulansiaoError as exc:
        error = exc
    checks = run_checks(settings, env_file=env_file or default_env_file(), settings_error=error)
    failed = any(check.status == "fail" for check in checks)
    if as_json:
        checked = {"ok": not failed, "checks": [c.as_dict() for c in checks]}
        typer.echo(json_text(checked, ensure_ascii=True))
        raise typer.Exit(1 if failed else 0)
    colours = {"ok": "green", "warn": "yellow", "fail": "red"}
    table = Table(show_header=True, header_style="bold")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Detail", overflow="fold")
    for check in checks:
        status = f"[{colours[check.status]}]{check.status}[/{colours[check.status]}]"
        table.add_row(check.name, status, shown(check.detail))
    out_console.print(table)
    for check in checks:
        if check.hint and check.status != "ok":
            out_console.print(f"[bold]{check.name}[/bold]: {shown(check.hint)}")
    raise typer.Exit(1 if failed else 0)


def _utf8_output() -> None:
    """Let stdout and stderr print the Chinese labels on every platform.

    Windows pipes and redirects default to the ANSI code page (often cp1252), where printing
    中文 raises UnicodeEncodeError. Such streams switch to UTF-8; if the user chose an encoding
    with PYTHONIOENCODING, it is kept and characters it cannot encode are replaced.
    """
    chosen = bool(os.environ.get("PYTHONIOENCODING"))
    for stream in (sys.stdout, sys.stderr):
        if not isinstance(stream, io.TextIOWrapper):
            continue
        if codecs.lookup(stream.encoding).name == "utf-8":
            continue
        if chosen:
            stream.reconfigure(errors="replace")
        else:
            stream.reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    _utf8_output()
    try:
        app()
    except KeyboardInterrupt:
        err_console.print("interrupted")
        sys.exit(130)
