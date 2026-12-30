"""Snapshot anchors: line ranges stay inside the lines a reader can open."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from hulansiao.core.limits import Limits
from hulansiao.engines.repo_forensics.gitinfo import read_git_info
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.tree import RepoFile, walk_repo
from hulansiao_testkit.repos import write_files


@pytest.mark.parametrize(
    ("data", "count"),
    [
        (b"", 1),
        (b"one", 1),
        (b"one\n", 1),
        (b"one\ntwo\n", 2),
        (b"one\r\ntwo\r\n", 2),
        (b"one\n\n", 2),
        (b"one\ntwo", 2),
    ],
)
def test_line_count_ignores_the_end_of_the_final_line(data: bytes, count: int) -> None:
    assert RepoFile("a.txt", len(data), data).line_count == count


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (1, 3, (1, 2)),
        (2, None, (2, 2)),
        (3, 9, (2, 2)),
        (0, 1, (1, 1)),
    ],
)
def test_anchor_lines_are_clamped_to_the_file(
    tmp_path: Path, start: int, end: int | None, expected: tuple[int, int]
) -> None:
    write_files(tmp_path, {"src/app.py": "import os\nprint(os.sep)\n"})
    tree = walk_repo(tmp_path, Limits())
    snap = Snapshot(tree, read_git_info(tmp_path), date(2026, 12, 30), "demo")
    file = tree.get("src/app.py")
    assert file is not None
    anchor = snap.anchor(file, start, end)
    assert (anchor.line_start, anchor.line_end) == expected
