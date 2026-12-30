"""`hulansiao` command line: one universal `check` command plus service commands."""

from __future__ import annotations

import codecs
import io
import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from hulansiao import __version__
from hulansiao.core.errors import ConfigError, HulansiaoError, InputError
from hulansiao.core.models import AuditReport
from hulansiao.core.ports import ProgressEvent
from hulansiao.report import files as report_files
from hulansiao.report.anchors import short_citation
from hulansiao.report.card import Layout
from hulansiao.report.labels import BAND_LABELS, SEVERITY_LABELS
from hulansiao.service.compose import open_runtime
from hulansiao.service.config import Settings, default_env_file, load_settings

#: Findings listed in the terminal summary; the report files hold all of them.
SUMMARY_ROWS = 10

app = typer.Typer(
    name="hulansiao",
    help="唬爛洨 hulansiao: evidence-grounded hype and bullshit auditor.",
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
# Soft wrap: never break long paths and messages with hard newlines; the terminal wraps them.
out_console = Console(highlight=False, soft_wrap=True)
err_console = Console(stderr=True, highlight=False, soft_wrap=True)


class ConsoleProgress:
    def __init__(self, console: Console) -> None:
        self.console = console

    def emit(self, event: ProgressEvent) -> None:
        self.console.print(f"[dim]· {escape(event.message)}[/dim]")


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
    err_console.print(f"[red]error[/red] ({exc.code}): {escape(exc.message)}")
    if exc.hint:
        err_console.print(f"hint: {escape(exc.hint)}")
    raise typer.Exit(exc.exit_code) from exc


EnvFileOption = Annotated[
    Path | None,
    typer.Option(
        "--env-file",
        help="Read settings and API keys from this .env file "
        "(default: ~/.config/hulansiao/.env when it exists).",
    ),
]


def settings_from(env_file: Path | None) -> Settings:
    """Environment variables, filled in by --env-file or the per-user .env when present."""
    dotenv = env_file if env_file is not None else default_env_file()
    if env_file is not None and not env_file.is_file():
        raise ConfigError(f"--env-file {env_file} does not exist")
    return load_settings(dotenv=dotenv)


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


def print_summary(report: AuditReport, written: list[Path]) -> None:
    band_en, band_zh = BAND_LABELS[report.score.band]
    count = len(report.findings)
    out_console.print(
        f"[bold]{escape(report.title)}[/bold]\nHulan Score [bold]{report.score.value:.0f}[/bold]"
        f"/100 · {band_en} ({band_zh}) · {count} finding{'' if count == 1 else 's'}"
    )
    if report.findings:
        table = Table(show_header=True, header_style="bold")
        table.add_column("Severity")
        table.add_column("Finding", overflow="fold")
        table.add_column("Where", overflow="fold")
        for finding in report.findings[:SUMMARY_ROWS]:
            table.add_row(
                SEVERITY_LABELS[finding.severity][0],
                escape(finding.title),
                escape(", ".join(dict.fromkeys(short_citation(a) for a in finding.evidence))),
            )
        out_console.print(table)
        if count > SUMMARY_ROWS:
            out_console.print(f"… and {count - SUMMARY_ROWS} more in the report files")
    for path in written:
        out_console.print(f"wrote {escape(str(path))}")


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
    no_history: Annotated[
        bool, typer.Option("--no-history", help="Do not save this report to the audit history.")
    ] = False,
    env_file: EnvFileOption = None,
) -> None:
    """Audit one target and write hulan-report.{html,json,md} and hulan-card.png."""
    formats = parse_formats(fmt)
    layout = parse_layout(card)
    progress = None if quiet else ConsoleProgress(err_console)
    try:
        settings = settings_from(env_file)
        if timeout is not None:
            settings = replace(settings, audit_timeout_s=timeout or None)
        if offline:
            settings = replace(settings, offline=True)
        with open_runtime(settings, history=not no_history) as runtime:
            if runtime.store_error is not None and not quiet:
                note_store_unavailable(runtime.store_error)
            report = runtime.service.audit(target, base_dir=Path.cwd(), progress=progress)
    except HulansiaoError as exc:
        fail(exc)
    deliver(report, out, formats, layout=layout, quiet=quiet)


def note_store_unavailable(error: HulansiaoError) -> None:
    err_console.print(
        f"[yellow]note[/yellow]: the audit store is unavailable, so this report is not saved "
        f"to the history and lookups are not cached: {escape(error.message)}"
    )
    if error.hint:
        err_console.print(f"hint: {escape(error.hint)}")


def deliver(
    report: AuditReport, out: Path, formats: list[str], *, layout: Layout, quiet: bool
) -> None:
    """Write the report files, then print the notes and the summary unless quiet."""
    notices: list[str] = []
    written = report_files.write_reports(report, out, formats, layout=layout, notices=notices)
    if not quiet:
        for notice in notices:
            err_console.print(f"[yellow]note[/yellow]: {escape(notice)}")
        print_summary(report, written)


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
    env_file: EnvFileOption = None,
) -> None:
    """Run the local web app: drop UI, REST API, SSE and WebSocket progress."""
    from hulansiao.web.app import WebConfig
    from hulansiao.web.server import allowed_hosts_for, check_bind
    from hulansiao.web.server import serve as run_server

    bare = host.strip("[]")
    try:
        check_bind(bare, allow_remote=allow_remote)
        config = WebConfig(
            settings=settings_from(env_file),
            allowed_hosts=allowed_hosts_for(bare, allow_host or ()),
            max_workers=jobs,
            history=not no_history,
        )
        shown = f"[{bare}]" if ":" in bare else bare
        err_console.print(
            escape(f"hulansiao {__version__}: http://{shown}:{port}/  (Ctrl+C to stop)")
        )
        run_server(config, host=bare, port=port, allow_remote=allow_remote)
    except HulansiaoError as exc:
        fail(exc)


@app.command()
def mcp(env_file: EnvFileOption = None) -> None:
    """Run the MCP server on stdio for Claude Code, Codex and other MCP clients."""
    from hulansiao.mcp.server import create_server

    try:
        runtime = open_runtime(settings_from(env_file))
    except HulansiaoError as exc:
        fail(exc)
    with runtime:
        if runtime.store_error is not None:
            note_store_unavailable(runtime.store_error)
        create_server(runtime.service).run(transport="stdio")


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
        typer.echo(
            json.dumps({"ok": not failed, "checks": [c.as_dict() for c in checks]}, indent=2)
        )
        raise typer.Exit(1 if failed else 0)
    colours = {"ok": "green", "warn": "yellow", "fail": "red"}
    table = Table(show_header=True, header_style="bold")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Detail", overflow="fold")
    for check in checks:
        status = f"[{colours[check.status]}]{check.status}[/{colours[check.status]}]"
        table.add_row(check.name, status, escape(check.detail))
    out_console.print(table)
    for check in checks:
        if check.hint and check.status != "ok":
            out_console.print(f"[bold]{check.name}[/bold]: {escape(check.hint)}")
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
