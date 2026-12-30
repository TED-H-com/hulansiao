"""The audited repository as every detector sees it: files, git facts, audit date, anchors."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from typing import Final

from hulansiao.core.models import FileLinesAnchor, TextSpanAnchor
from hulansiao.core.text import truncate
from hulansiao.engines.repo_forensics.gitinfo import GitInfo
from hulansiao.engines.repo_forensics.layout import is_readme
from hulansiao.engines.repo_forensics.tree import RepoFile, RepoTree

LISTING_DOCUMENT: Final = "repository root listing"
GIT_LOG_DOCUMENT: Final = "git log HEAD"
QUOTE_LIMIT: Final = 240
_LISTING_QUOTE_LIMIT: Final = 400
_GIT_LOG_LINES: Final = 12


@dataclass
class Snapshot:
    tree: RepoTree
    git: GitInfo
    audit_date: date
    name: str
    _commits: dict[str, str | None] = field(default_factory=dict, repr=False)

    @property
    def as_of(self) -> str:
        return self.audit_date.isoformat()

    @cached_property
    def readme(self) -> RepoFile | None:
        """The root README; Markdown wins over other formats when several exist."""
        candidates = [f for f in self.tree.files if is_readme(f.path) and f.data is not None]
        candidates.sort(key=lambda f: (f.suffix not in (".md", ".markdown"), f.path.lower()))
        return candidates[0] if candidates else None

    def commit_of(self, file: RepoFile) -> str | None:
        if file.path not in self._commits:
            self._commits[file.path] = self.git.commit_for(file.path, file.data)
        return self._commits[file.path]

    def anchor(
        self, file: RepoFile, start: int, end: int | None = None, *, quote: str | None = None
    ) -> FileLinesAnchor:
        """FileLinesAnchor on 1-based lines; the commit is set only if the file equals HEAD."""
        last = max(1, len(file.lines))
        start = min(max(1, start), last)
        end = min(max(start, end or start), last)
        if quote is None:
            quote = excerpt(file, start, end)
        return FileLinesAnchor(
            path=file.path,
            line_start=start,
            line_end=end,
            quote=quote or None,
            commit=self.commit_of(file),
        )

    @cached_property
    def listing(self) -> str:
        """One root entry per line, directories with a trailing slash."""
        return "\n".join(self.tree.top_level()) or "(no files)"

    def listing_anchor(self) -> TextSpanAnchor:
        text = self.listing
        if len(text) > _LISTING_QUOTE_LIMIT:
            cut = text.rfind("\n", 0, _LISTING_QUOTE_LIMIT)
            text = text[: cut if cut > 0 else _LISTING_QUOTE_LIMIT]
        return TextSpanAnchor(document=LISTING_DOCUMENT, start=0, end=len(text), quote=text)

    @cached_property
    def git_log(self) -> str:
        """The newest commits, one per line: short id, date, subject."""
        return "\n".join(
            f"{c.sha[:12]} {c.at.date().isoformat()} {truncate(c.subject, 120)}"
            for c in self.git.commits[:_GIT_LOG_LINES]
        )

    def git_log_anchor(self) -> TextSpanAnchor | None:
        text = self.git_log
        if not text:
            return None
        return TextSpanAnchor(document=GIT_LOG_DOCUMENT, start=0, end=len(text), quote=text)


def excerpt(file: RepoFile, start: int, end: int) -> str:
    """The quoted lines (1-based, inclusive), shortened to the report quote limit."""
    lines = file.lines[start - 1 : end]
    return truncate("\n".join(line.rstrip() for line in lines), QUOTE_LIMIT)
