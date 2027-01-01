"""MCP server: audit_target, diff_pptx_forensics, verify_citations and trace_repo_claims.

The server runs as the local user over stdio, so local file paths are accepted (relative
paths resolve against the server's working directory). Every tool returns the same compact,
evidence-anchored summary (`hulansiao.report.summary`). Audits run on a worker thread;
progress goes back as MCP progress notifications and a client cancellation cancels the
audit cooperatively.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Final

import anyio
import anyio.from_thread
import anyio.to_thread
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, JsonValue

from hulansiao import __version__
from hulansiao.core.errors import HulansiaoError
from hulansiao.core.models import AuditReport, TargetKind
from hulansiao.core.ports import CancelToken, ProgressEvent
from hulansiao.core.router import Target, route
from hulansiao.report import files as report_files
from hulansiao.report.summary import summarize
from hulansiao.service.audit import AuditService, PdfMode

INSTRUCTIONS: Final = """\
hulansiao audits pitch decks (.pptx or PDF), guru posts (text, screenshots, short videos), code \
repositories, papers (PDF, DOI, arXiv id) and news articles for hype. It returns a 0-100 \
Hulan Score and findings, each with the evidence location (slide and XML part, file:line, \
PDF page, image box, URL or registry entry) and a verbatim quote.

- audit_target accepts any target and picks the engine; the other tools run one engine and \
refuse other kinds of target.
- When you relay a finding, cite its evidence location and quote, and keep the wording \
neutral: the evidence flags claims for human review, it does not establish intent.
- Findings whose basis is PROBABILISTIC come from an LLM and always need human review.
"""

KIND_NAMES: Final = {
    TargetKind.PPTX: "PowerPoint deck (.pptx) or PDF pitch deck",
    TargetKind.PAPER: "paper (PDF, DOI, arXiv id or paper URL)",
    TargetKind.REPO: "code repository (local directory or repository URL)",
    TargetKind.NEWS: "news article (URL or saved .html)",
    TargetKind.SOCIAL: "social post (text, screenshot, video or post bundle)",
}

TargetArg = Annotated[
    str,
    Field(description="Local path, URL, DOI, arXiv id, or the pasted text of a post."),
]
PdfModeArg = Annotated[
    PdfMode,
    Field(
        description="Detect PDFs automatically or choose report for deck and business checks "
        "or paper for scholarly checks. Use auto for non-PDF targets."
    ),
]
OutDirArg = Annotated[
    str | None,
    Field(
        description="Optional directory for hulan-report.html/.json/.md and hulan-card.png; "
        "relative paths resolve against the server's working directory."
    ),
]


@dataclass
class _ToolProgress:
    """Forwards engine progress from the audit thread to the client, as a running count."""

    ctx: Context[Any, Any]
    count: int = 0

    def emit(self, event: ProgressEvent) -> None:
        self.count += 1
        anyio.from_thread.run(self.ctx.report_progress, float(self.count), None, event.message)


def _tool_error(exc: HulansiaoError) -> ToolError:
    text = f"{exc.code}: {exc.message}"
    return ToolError(f"{text} (hint: {exc.hint})" if exc.hint else text)


def create_server(service: AuditService, *, base_dir: Path | None = None) -> MCPServer:
    """Build the MCP server around one AuditService; `base_dir` resolves relative paths."""
    root = base_dir or Path.cwd()
    server = MCPServer(
        name="hulansiao",
        title="hulansiao 唬爛洨",
        description="Evidence-grounded hype and bullshit auditor.",
        instructions=INSTRUCTIONS,
        version=__version__,
    )

    def resolve(target: str, tool: str, expected: TargetKind | None) -> Target:
        try:
            routed = route(target, base_dir=root)
        except HulansiaoError as exc:
            raise _tool_error(exc) from exc
        # The audit worker identifies PDF decks from their contents before running any checks.
        if expected is TargetKind.PPTX and routed.is_pdf:
            return routed
        if expected is not None and routed.kind is not expected:
            raise ToolError(
                f"{tool} needs a {KIND_NAMES[expected]}, but {routed.display_name} is a "
                f"{KIND_NAMES[routed.kind]}. Use audit_target for any kind of target."
            )
        return routed

    async def run(
        ctx: Context[Any, Any],
        routed: Target,
        expected: TargetKind | None = None,
        *,
        pdf_mode: PdfMode = "auto",
    ) -> AuditReport:
        token = CancelToken()
        selected = service if pdf_mode == "auto" else replace(service, pdf_mode=pdf_mode)
        job = partial(
            selected.audit_target,
            routed,
            progress=_ToolProgress(ctx),
            cancel=token,
            required_pdf_kind=expected,
        )
        try:
            return await anyio.to_thread.run_sync(job, abandon_on_cancel=True)
        except anyio.get_cancelled_exc_class():
            token.cancel("cancelled by the MCP client")
            raise
        except HulansiaoError as exc:
            raise _tool_error(exc) from exc

    async def audit(
        ctx: Context[Any, Any], target: str, tool: str, expected: TargetKind | None
    ) -> dict[str, JsonValue]:
        return summarize(await run(ctx, resolve(target, tool, expected), expected))

    read_only = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=True)

    @server.tool(
        name="audit_target",
        title="Audit any target for hype",
        description="Detect the kind of target (deck, post, repository, paper, article), run "
        "its forensic checks and return the Hulan Score with evidence-anchored findings. "
        "Optionally write the HTML/JSON/Markdown reports and the PNG share card to out_dir.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
        ),
    )
    async def audit_target(
        target: TargetArg,
        ctx: Context[Any, Any],
        out_dir: OutDirArg = None,
        pdf_mode: PdfModeArg = "auto",
    ) -> dict[str, JsonValue]:
        report = await run(ctx, resolve(target, "audit_target", None), pdf_mode=pdf_mode)
        summary = summarize(report)
        if out_dir:
            directory = Path(out_dir).expanduser()
            directory = directory if directory.is_absolute() else root / directory
            try:
                written = await anyio.to_thread.run_sync(
                    partial(report_files.write_reports, report, directory, report_files.FORMATS)
                )
            except HulansiaoError as exc:
                raise _tool_error(exc) from exc
            summary["files"] = [str(path) for path in written]
        return summary

    @server.tool(
        name="diff_pptx_forensics",
        title="Pitch deck forensics",
        description="Check .pptx and PDF pitch decks for printed page-number gaps, changes "
        "in reporting windows or metrics and inconsistent figures. PowerPoint files also "
        "support checks of hidden slides, speaker notes and embedded workbooks.",
        annotations=read_only,
    )
    async def diff_pptx_forensics(path: TargetArg, ctx: Context[Any, Any]) -> dict[str, JsonValue]:
        return await audit(ctx, path, "diff_pptx_forensics", TargetKind.PPTX)

    @server.tool(
        name="verify_citations",
        title="Verify a paper's citations",
        description="Check that a paper's references exist (OpenAlex, Crossref, Semantic "
        "Scholar, arXiv) and whether the cited work supports or contradicts the claim it is "
        "cited for.",
        annotations=read_only,
    )
    async def verify_citations(target: TargetArg, ctx: Context[Any, Any]) -> dict[str, JsonValue]:
        return await audit(ctx, target, "verify_citations", TargetKind.PAPER)

    @server.tool(
        name="trace_repo_claims",
        title="Trace a repository's README claims to code",
        description="Match README feature claims to the code that implements them (file:line) "
        "and flag stubs, fake data, mocked units under test, dummy CI and dead modules.",
        annotations=read_only,
    )
    async def trace_repo_claims(target: TargetArg, ctx: Context[Any, Any]) -> dict[str, JsonValue]:
        return await audit(ctx, target, "trace_repo_claims", TargetKind.REPO)

    return server
