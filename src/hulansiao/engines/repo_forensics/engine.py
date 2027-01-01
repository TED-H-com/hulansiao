"""repo_forensics engine: deterministic repository forensics before any LLM call."""

from __future__ import annotations

import os
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from hulansiao.core.errors import InputError
from hulansiao.core.models import EngineId, Finding, StageRecord, StageStatus
from hulansiao.core.router import Target
from hulansiao.core.text import agree, counted, truncate
from hulansiao.engines.base import (
    AuditDocument,
    AuditMaterial,
    EngineContext,
    EngineResult,
    dedupe,
)
from hulansiao.engines.repo_forensics.ci import ci_findings
from hulansiao.engines.repo_forensics.claims import claim_findings
from hulansiao.engines.repo_forensics.codeindex import build_index, index_notices
from hulansiao.engines.repo_forensics.gitinfo import read_git_info
from hulansiao.engines.repo_forensics.hygiene import hygiene_findings
from hulansiao.engines.repo_forensics.layout import language_of
from hulansiao.engines.repo_forensics.markdown import parse_markdown
from hulansiao.engines.repo_forensics.reach import reach_findings
from hulansiao.engines.repo_forensics.smells import code_findings
from hulansiao.engines.repo_forensics.snapshot import GIT_LOG_DOCUMENT, LISTING_DOCUMENT, Snapshot
from hulansiao.engines.repo_forensics.tree import SkipReason, walk_repo

CLONE_DIR: Final = "repo"
_SKIP_WORDS: Final = {
    SkipReason.BINARY: "binary",
    SkipReason.SIZE_LIMIT: "above the per-file size limit",
    SkipReason.READ_BUDGET: "beyond the total read budget",
    SkipReason.SYMLINK_OUTSIDE: "symlinks leaving the repository",
    SkipReason.SYMLINK_DIRECTORY: "directory symlinks",
    SkipReason.SPECIAL: "not regular files",
    SkipReason.UNREADABLE: "unreadable",
}


class RepoEngine:
    engine_id = EngineId.REPO

    def analyze(self, target: Target, ctx: EngineContext) -> EngineResult:
        stages: list[StageRecord] = []
        root = self._materialise(target, ctx, stages)
        return self.analyze_dir(root, target.display_name, ctx, stages=stages)

    def analyze_dir(
        self, root: Path, name: str, ctx: EngineContext, *, stages: Sequence[StageRecord] = ()
    ) -> EngineResult:
        """Audit a checked-out repository or plain code tree at root."""
        records = list(stages)
        ctx.step("repo.walk", f"listing the files of {name}", 0.1)
        tick = time.perf_counter()
        tree = walk_repo(root, ctx.limits, ctx.cancel.raise_if_cancelled)
        records.append(_record("repo.walk", counted(len(tree.files), "file"), tick))

        ctx.step("repo.git", "reading git metadata", 0.15)
        tick = time.perf_counter()
        git = read_git_info(tree.root, cancel=ctx.cancel)
        status = StageStatus.RAN if git.available else StageStatus.SKIPPED
        detail = counted(git.commit_count, "commit") if git.available else git.note
        records.append(_record("repo.git", detail, tick, status))
        snap = Snapshot(tree=tree, git=git, audit_date=ctx.clock.today(), name=name)

        ctx.step("repo.parse", "parsing Python, JavaScript and TypeScript sources", 0.2)
        tick = time.perf_counter()
        index = build_index(tree, ctx.cancel.raise_if_cancelled)
        parsed = f"{counted(len(index.files), 'source file')} parsed"
        records.append(_record("repo.parse", parsed, tick))

        findings: list[Finding] = []
        ctx.step(
            "repo.code",
            "looking for stubs, hard-coded results, no-op handlers and tests of mocks",
            0.6,
        )
        tick = time.perf_counter()
        code = code_findings(snap, index)
        findings.extend(code.findings)
        records.append(_record("repo.code", counted(len(code.findings), "finding"), tick))

        # With missing files even a valid test suite, entry point or licence can appear
        # to be absent. Keep observations on the inspected code, not tree-wide claims.
        if (
            tree.truncated
            or tree.unreadable_dirs
            or any(
                f.skipped in (SkipReason.UNREADABLE, SkipReason.READ_BUDGET, SkipReason.SIZE_LIMIT)
                for f in tree.files
            )
        ):
            reason = "incomplete repository inventory"
            records.extend(
                StageRecord(name=stage, status=StageStatus.SKIPPED, detail=reason)
                for stage in ("repo.reach", "repo.ci", "repo.claims", "repo.hygiene")
            )
            return EngineResult(
                title=title_of(snap),
                findings=dedupe(findings),
                notices=(
                    *notices(snap),
                    *index_notices(index),
                    *code.notices,
                    "Repository-wide checks were skipped because the inventory is incomplete.",
                ),
                stages=tuple(records),
                target_sha256=tree.digest,
                target_size=tree.total_bytes,
                review_skip_reason=reason,
            )

        ctx.step("repo.reach", "following imports from the entry points", 0.7)
        tick = time.perf_counter()
        reach = reach_findings(snap, index)
        findings.extend(reach.findings)
        entries = counted(len(reach.entries), "entry point")
        detail = f"{entries}, {counted(len(reach.reached), 'module')} reached"
        records.append(_record("repo.reach", detail, tick))

        ctx.step("repo.ci", "checking whether CI runs the tests and can fail", 0.8)
        tick = time.perf_counter()
        ci = ci_findings(snap)
        findings.extend(ci.findings)
        records.append(_record("repo.ci", counted(len(ci.findings), "finding"), tick))

        ctx.step("repo.claims", "matching README claims to the code", 0.85)
        tick = time.perf_counter()
        claims = claim_findings(snap, index, code, reach)
        findings.extend(claims.findings)
        records.append(
            _record(
                "repo.claims",
                f"{counted(claims.read, 'README claim')} read, {claims.checked} matched to code",
                tick,
            )
        )

        ctx.step("repo.hygiene", "checking licence, tests, CI, lockfiles and README", 0.9)
        tick = time.perf_counter()
        hygiene = hygiene_findings(snap)
        findings.extend(hygiene)
        records.append(_record("repo.hygiene", counted(len(hygiene), "finding"), tick))
        return EngineResult(
            title=title_of(snap),
            findings=dedupe(findings),
            labels=claims.labels,
            notices=(
                *notices(snap),
                *index_notices(index),
                *code.notices,
                *reach.notices,
                *ci.notices,
                *claims.notices,
            ),
            stages=tuple(records),
            target_sha256=tree.digest,
            target_size=tree.total_bytes,
            material=material(snap),
        )

    def _materialise(self, target: Target, ctx: EngineContext, stages: list[StageRecord]) -> Path:
        if target.path is not None:
            return target.path
        if target.url is None:
            raise InputError(
                f"{target.display_name} is not a directory or a repository URL",
                hint="Pass a local directory or an https URL of a public repository.",
            )
        if ctx.cloner is None:
            raise InputError(
                f"{target.url} has to be cloned, which needs network access",
                hint="Run without --offline, or clone the repository yourself and pass its "
                "directory.",
            )
        ctx.step("repo.clone", f"cloning {target.display_name}", 0.02)
        tick = time.perf_counter()
        root = ctx.cloner.clone(target.url, ctx.workdir / CLONE_DIR, cancel=ctx.cancel)
        stages.append(_record("repo.clone", target.display_name, tick))
        return root


def title_of(snap: Snapshot) -> str:
    """The README title (its level-1 heading) when it has words, else the target's name."""
    readme = snap.readme
    if readme is not None:
        title = parse_markdown(readme.lines, rst=readme.suffix == ".rst").title
        if title is not None and any(ch.isalnum() for ch in title.text):
            return truncate(title.text, 120)
    return snap.name


def notices(snap: Snapshot) -> tuple[str, ...]:
    tree, git = snap.tree, snap.git
    read = sum(1 for f in tree.files if f.data is not None)
    counts = Counter(f.skipped for f in tree.files if f.skipped is not None)
    parts = [f"Inspected {counted(len(tree.files), 'file')} ({read} read"]
    if counts:
        skipped = ", ".join(f"{n} {_SKIP_WORDS[reason]}" for reason, n in sorted(counts.items()))
        parts.append(f"; not read: {skipped}")
    parts.append(")")
    languages = Counter(lang for f in tree.files if (lang := language_of(f.path)))
    if languages:
        shown_languages = ", ".join(f"{n} {lang}" for lang, n in languages.most_common())
        parts.append(f"; parsable sources: {shown_languages}")
    if tree.pruned:
        names = Counter(p.rsplit("/", 1)[-1] for p in tree.pruned)
        shown = [f"{name} ({n}x)" if n > 1 else name for name, n in sorted(names.items())]
        more = f" and {len(shown) - 8} more" if len(shown) > 8 else ""
        parts.append(f"; skipped directories {', '.join(shown[:8])}{more}")
    if git.head is not None:
        parts.append(f"; git HEAD {git.head[:12]}, {counted(git.commit_count, 'commit')}")
    out = ["".join(parts) + "."]
    if tree.truncated:
        out.append(
            f"The file-count limit was reached after {len(tree.files)} files; later files were "
            "not inspected."
        )
    if tree.unreadable_dirs:
        out.append(f"Directories that could not be listed: {tree.unreadable_dirs}.")
    if not git.available or (git.head is None and git.note):
        out.append(f"Git metadata: {git.note}.")
    elif git.shallow:
        out.append("History depth was not evaluated because the clone is shallow.")
    absent = _absent_tracked(snap)
    if absent:
        out.append(
            f"{counted(absent, 'file')} tracked at HEAD {agree(absent, 'is', 'are')} not in the "
            "working tree (deleted, or not checked out because "
            f"{agree(absent, 'it exceeds', 'they exceed')} the per-file size limit)."
        )
    return tuple(out)


def _absent_tracked(snap: Snapshot) -> int:
    """Files committed at HEAD that do not exist on disk (partial checkout or deletion)."""
    present = {f.path for f in snap.tree.files}
    root = snap.tree.root
    return sum(
        1 for path in snap.git.blobs if path not in present and not os.path.lexists(root / path)
    )


def material(snap: Snapshot) -> AuditMaterial:
    documents: list[AuditDocument] = []
    readme = snap.readme
    if readme is not None:
        documents.append(AuditDocument("readme", readme.path, readme.text))
    documents.append(AuditDocument("listing", LISTING_DOCUMENT, snap.listing))
    if snap.git_log:
        documents.append(AuditDocument("git-log", GIT_LOG_DOCUMENT, snap.git_log))
    return AuditMaterial(
        persona="code_auditor",
        documents=tuple(documents),
        focus=(
            "You see the README, the file listing and the git log, not the source code: the "
            "deterministic stages have read the code. Check whether the README's claims fit "
            "the files that exist and the history; do not say that code is missing, hollow or "
            "untested unless the listing or the log shows it. Names, docstrings and comments "
            "are claims, not proof."
        ),
    )


def _record(
    name: str, detail: str, tick: float, status: StageStatus = StageStatus.RAN
) -> StageRecord:
    return StageRecord(
        name=name,
        status=status,
        detail=detail,
        duration_ms=round((time.perf_counter() - tick) * 1000, 2),
    )
