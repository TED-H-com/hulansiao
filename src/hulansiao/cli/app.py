"""`hulansiao` command line: one universal `check` command plus service commands."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Annotated, Final, NoReturn

import typer
from rich.console import Console
from rich.table import Table

from hulansiao import __version__
from hulansiao.core.errors import ConfigError, HulansiaoError
from hulansiao.core.models import AuditReport
from hulansiao.core.ports import ProgressEvent
from hulansiao.report.card import Layout, render_card
from hulansiao.report.html import render_html
from hulansiao.report.labels import BAND_LABELS, SEVERITY_LABELS
from hulansiao.report.markdown import render_markdown
from hulansiao.service.audit import AuditService
from hulansiao.service.config import Settings, default_env_file, engine_options, load_settings

FORMATS: Final = ("html", "json", "md", "png")
REPORT_NAMES: Final = {
    "html": "hulan-report.html",
    "json": "hulan-report.json",
    "md": "hulan-report.md",
    "png": "hulan-card.png",
}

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
        self.console.print(f"[dim]· {event.message}[/dim]")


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
    err_console.print(f"[red]error[/red] ({exc.code}): {exc.message}")
    if exc.hint:
        err_console.print(f"hint: {exc.hint}")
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
    formats = [f.strip().lower() for f in value.split(",") if f.strip()]
    unknown = sorted(set(formats) - set(FORMATS))
    if unknown or not formats:
        raise typer.BadParameter(
            f"unknown format {', '.join(unknown) or '(none)'}; choose from {', '.join(FORMATS)}"
        )
    return list(dict.fromkeys(formats))


def parse_layout(value: str) -> Layout:
    if value == "landscape":
        return "landscape"
    if value == "portrait":
        return "portrait"
    raise typer.BadParameter(f"unknown card layout {value!r}; choose landscape or portrait")


def write_reports(
    report: AuditReport,
    out: Path,
    formats: list[str],
    *,
    layout: Layout = "landscape",
    notices: list[str] | None = None,
) -> list[Path]:
    """Write the requested report files atomically; card notices go to `notices`."""
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for fmt in formats:
        if fmt == "html":
            data = render_html(report).encode("utf-8")
        elif fmt == "json":
            data = report.model_dump_json(indent=2).encode("utf-8")
        elif fmt == "png":
            card = render_card(report, layout=layout)
            data = card.png
            if notices is not None:
                notices.extend(card.notices)
        else:
            data = render_markdown(report).encode("utf-8")
        path = out / REPORT_NAMES[fmt]
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        written.append(path)
    return written


def print_summary(report: AuditReport, written: list[Path]) -> None:
    band_en, band_zh = BAND_LABELS[report.score.band]
    out_console.print(
        f"[bold]{report.title}[/bold]\nHulan Score [bold]{report.score.value:.0f}[/bold]/100 · "
        f"{band_en} ({band_zh}) · {len(report.findings)} findings"
    )
    if report.findings:
        table = Table(show_header=True, header_style="bold")
        table.add_column("Severity")
        table.add_column("Finding", overflow="fold")
        table.add_column("Where", overflow="fold")
        for finding in report.findings[:10]:
            anchor = finding.evidence[0]
            where = getattr(anchor, "slide_index", None)
            table.add_row(
                SEVERITY_LABELS[finding.severity][0],
                finding.title,
                f"slide {where}" if where is not None else anchor.kind,
            )
        out_console.print(table)
    for path in written:
        out_console.print(f"wrote {path}")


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
    env_file: EnvFileOption = None,
) -> None:
    """Audit one target and write hulan-report.{html,json,md} and hulan-card.png."""
    formats = parse_formats(fmt)
    layout = parse_layout(card)
    progress = None if quiet else ConsoleProgress(err_console)
    try:
        settings = settings_from(env_file)
        service = AuditService(options=engine_options(settings))
        report = service.audit(target, base_dir=Path.cwd(), progress=progress)
    except HulansiaoError as exc:
        fail(exc)
    notices: list[str] = []
    written = write_reports(report, out, formats, layout=layout, notices=notices)
    if not quiet:
        for notice in notices:
            err_console.print(f"[yellow]note[/yellow]: {notice}")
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
        )
        shown = f"[{bare}]" if ":" in bare else bare
        err_console.print(f"hulansiao {__version__}: http://{shown}:{port}/  (Ctrl+C to stop)")
        run_server(config, host=bare, port=port, allow_remote=allow_remote)
    except HulansiaoError as exc:
        fail(exc)


def main() -> None:
    try:
        app()
    except KeyboardInterrupt:
        err_console.print("interrupted")
        sys.exit(130)
