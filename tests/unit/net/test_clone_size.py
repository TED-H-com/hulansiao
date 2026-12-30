"""The clone's size and file limits hold before the checkout writes anything past them.

Each remote is a bare repository written with git fast-import, so nothing large exists
before the clone: a git bomb (one blob under many paths), distinct blobs that compress to
almost nothing, a download larger than the limit, more files or directories than the file
limit, and attributes that would grow files as they are checked out. The real GitCloner and
run_git clone them over file:// (LoopbackRunner hands git the local URL in place of the
validated https URL, in tests only); the runner below notes each git command and the bytes
under the destination once it has finished.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Final

import pytest

from hulansiao.core.errors import LimitExceededError
from hulansiao.core.limits import Limits
from hulansiao.net.clone import GitCloner
from hulansiao.net.deadline import Cancellable
from hulansiao_testkit.git_hosts import LoopbackRunner
from hulansiao_testkit.repos import AUTHOR_EMAIL, AUTHOR_NAME, git, git_available, git_env

URL: Final = "https://github.com/quillby/assets"
LIMIT: Final = 1024 * 1024
COMMANDS: Final = frozenset({"clone", "ls-tree", "cat-file", "rev-list", "read-tree"})

pytestmark = pytest.mark.skipif(not git_available(), reason="git is not installed")


def bare_remote(path: Path, files: Mapping[str, bytes]) -> Path:
    """A bare remote at path whose one commit holds `files` (path -> content), written by
    git fast-import: equal contents share one blob, and no file is ever checked out."""
    path.mkdir(parents=True)
    git(path, "init", "--quiet", "--bare", "--initial-branch=main", "--object-format=sha1")
    git(path, "config", "uploadpack.allowFilter", "true")
    marks: dict[bytes, int] = {}
    stream = bytearray()
    for content in files.values():
        if content not in marks:
            marks[content] = len(marks) + 1
            stream += b"blob\nmark :%d\ndata %d\n%s\n" % (marks[content], len(content), content)
    message = b"Initial commit\n"
    stream += b"commit refs/heads/main\ncommitter %s <%s> 1772442000 +0000\ndata %d\n%s" % (
        AUTHOR_NAME.encode(),
        AUTHOR_EMAIL.encode(),
        len(message),
        message,
    )
    for name, content in files.items():
        stream += b"M 100644 :%d %s\n" % (marks[content], name.encode())
    stream += b"\n"
    subprocess.run(
        ["git", "fast-import", "--quiet"],
        cwd=path,
        env=git_env(),
        input=bytes(stream),
        capture_output=True,
        timeout=120,
        check=True,
    )
    return path


def bytes_under(folder: Path) -> int:
    return sum(
        os.lstat(os.path.join(parent, name)).st_size
        for parent, _dirs, names in os.walk(folder)
        for name in names
    )


class Recording:
    """Clones from a local bare remote; notes each git command and the bytes under dest
    once the command has finished (files only grow while git runs)."""

    def __init__(self, bare: Path, dest: Path) -> None:
        self.inner = LoopbackRunner(URL, bare.as_uri())
        self.dest = dest
        self.commands: list[str] = []
        self.sizes: list[int] = []

    def __call__(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        timeout: float,
        cwd: Path | None = None,
        cancel: Cancellable | None = None,
        max_output: int | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        self.commands.append(next(arg for arg in argv if arg in COMMANDS))
        try:
            return self.inner(
                argv, env=env, timeout=timeout, cwd=cwd, cancel=cancel, max_output=max_output
            )
        finally:
            self.sizes.append(bytes_under(self.dest))


def cloner_for(
    tmp_path: Path, files: Mapping[str, bytes], limits: Limits
) -> tuple[GitCloner, Recording]:
    """A cloner of a remote holding `files`, into tmp_path/audit/repo (runner.dest)."""
    runner = Recording(bare_remote(tmp_path / "remote.git", files), tmp_path / "audit" / "repo")
    return GitCloner(limits=limits, resolver=lambda _host: ["8.8.8.8"], runner=runner), runner


def git_bomb() -> dict[str, bytes]:
    """512 paths of one 16 KiB blob: an 8 MiB checkout from a download of a few KiB."""
    part = b"\0" * (16 * 1024)
    files = {
        f"assets/level{a}/level{b}/part{c}.bin": part
        for a in range(8)
        for b in range(8)
        for c in range(8)
    }
    return {"README.md": b"# Quillby\n\nA fictional asset pack.\n", **files}


def compressible() -> dict[str, bytes]:
    """12 distinct blobs of 200,000 bytes, mostly zeros: 2.4 MB that pack into a few KiB."""
    return {f"maps/tile{n:02d}.dat": b"%d\n" % n + b"\0" * 199_990 for n in range(12)}


def incompressible() -> dict[str, bytes]:
    """3 distinct blobs of 512 KiB that do not compress (hashes of a counter): a download
    of 1.5 MiB."""
    return {
        f"media/clip{n}.bin": b"".join(
            hashlib.sha256(b"clip %d block %d" % (n, block)).digest()
            for block in range(512 * 1024 // 32)
        )
        for n in range(3)
    }


@pytest.mark.parametrize(
    ("files", "bounded"),
    [(git_bomb, True), (compressible, True), (incompressible, False)],
    ids=["one-blob-under-many-paths", "compressible-blobs", "download-past-the-limit"],
)
def test_a_repository_over_the_size_limit_is_refused_before_its_files_are_written(
    tmp_path: Path, files: Callable[[], dict[str, bytes]], bounded: bool
) -> None:
    """The checkout never runs, so a small hostile repository cannot fill TMPDIR (a RAM disk
    on many hosts) before the limit is checked; the clone is removed."""
    cloner, runner = cloner_for(tmp_path, files(), Limits(clone_max_bytes=LIMIT))
    dest = runner.dest
    with pytest.raises(LimitExceededError, match=f"larger than {LIMIT} bytes"):
        cloner.clone(URL, dest)
    assert "read-tree" not in runner.commands, runner.commands
    assert not dest.exists()
    if bounded:  # what was downloaded stays under the limit too
        assert max(runner.sizes) <= LIMIT, list(zip(runner.commands, runner.sizes, strict=True))


def test_more_files_than_the_file_limit_are_refused_before_checkout(tmp_path: Path) -> None:
    """Empty files have no bytes to count: 64 of them pass any size limit, and a hostile
    repository could ask for millions (one inode each)."""
    files = {f"cache/{a}/{b}.txt": b"" for a in range(8) for b in range(8)}
    cloner, runner = cloner_for(tmp_path, files, Limits(repo_max_files=50))
    dest = runner.dest
    with pytest.raises(LimitExceededError, match="more than 50 files at HEAD"):
        cloner.clone(URL, dest)
    assert "read-tree" not in runner.commands, runner.commands
    assert not dest.exists()


def test_more_directories_than_the_file_limit_are_refused_before_checkout(
    tmp_path: Path,
) -> None:
    """One file at the end of a chain of 60 directories: a few hundred bytes of trees that
    would make 60 directories, and millions when such chains are repeated."""
    files = {"/".join(["d"] * 60) + "/leaf.txt": b"deep\n"}
    cloner, runner = cloner_for(tmp_path, files, Limits(repo_max_files=50))
    dest = runner.dest
    with pytest.raises(LimitExceededError, match="more than 50 directories at HEAD"):
        cloner.clone(URL, dest)
    assert "read-tree" not in runner.commands, runner.commands
    assert not dest.exists()


def test_a_listing_longer_than_the_file_limit_allows_is_refused_unread(tmp_path: Path) -> None:
    """git's list of the tree is read only up to what the file limit allows (here 50 files
    and 50 directories of about 1 KiB each), however long the names in a hostile tree are."""
    files = {f"{n:02d}" + "n" * 3000: b"x\n" for n in range(40)}
    cloner, runner = cloner_for(tmp_path, files, Limits(repo_max_files=50))
    dest = runner.dest
    with pytest.raises(LimitExceededError, match="too large to list the files at HEAD"):
        cloner.clone(URL, dest)
    assert "read-tree" not in runner.commands, runner.commands
    assert not dest.exists()


def test_the_checkout_writes_exactly_the_bytes_that_were_measured(tmp_path: Path) -> None:
    """Attributes in the audited repository cannot grow files on checkout: no ident
    expansion (almost 10x for a file of $Id$ lines), no CRLF and no re-encoding (UTF-16
    doubles ASCII). The files are the committed bytes, which is also what the audit reads."""
    files = {
        ".gitattributes": b"* ident eol=crlf\nwide.txt working-tree-encoding=UTF-16\n",
        "id.txt": b"$Id$\n" * 20_000,
        "wide.txt": b"wide\n",
    }
    cloner, runner = cloner_for(tmp_path, files, Limits(clone_max_bytes=500_000))
    dest = runner.dest
    assert cloner.clone(URL, dest) == dest
    for name, content in files.items():
        assert (dest / name).read_bytes() == content, name
