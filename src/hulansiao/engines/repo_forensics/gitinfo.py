"""Read-only git metadata of an audited repository.

Only plumbing that never touches the index or the working tree runs (rev-parse, rev-list,
log without patches, ls-tree, for-each-ref), so clean/smudge filters, textconv and fsmonitor
hooks have no trigger; every configurable program is disabled again on the command line,
which overrides the repository's own config. The environment is rebuilt from scratch with a
temporary HOME, no system or global config, no pager, no prompts, no replace refs, no lazy
fetch and no transport (GIT_ALLOW_PROTOCOL, which the repository's config cannot widen, unlike
protocol.allow). The .git entry must be a directory inside the audited root, or a linked-worktree
gitfile whose back-pointer names this root; a symlink or a gitfile that points anywhere else
is not followed, so an audited folder cannot make the audit read another repository. The
same holds inside the git directory: git is told the one common directory to read objects and
refs from (GIT_COMMON_DIR), so a commondir file cannot name another one, and a git directory
that borrows objects through objects/info/alternates, or holds a symbolic link (or a folder
that cannot be listed) at HEAD, packed-refs or anywhere under objects/, refs/ or reftable/, is
not read at all.

Each git command runs in a process group of its own and is watched while it runs: the audit's
cancel token (which the audit's time limit cancels too), GIT_TIMEOUT_S and the output limit are
checked at least every POLL_S seconds, and when one of them, or anything else, ends the wait,
the whole group is killed, so nothing git started outlives it.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import selectors
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Final

from hulansiao.core.models import valid_unicode
from hulansiao.core.ports import CancelToken
from hulansiao.engines.repo_forensics.tree import read_regular

GIT_TIMEOUT_S: Final = 30.0
#: How often a running git command checks the cancel token and its time and output limits.
POLL_S: Final = 0.1
MAX_COMMITS: Final = 200
GITFILE_MAX_BYTES: Final = 4096
LS_TREE_MAX_BYTES: Final = 64 * 1024 * 1024
_READ_CHUNK: Final = 64 * 1024
HARDENING: Final = (
    "core.fsmonitor=false",
    "core.hooksPath=/dev/null",
    "core.pager=cat",
    "core.untrackedCache=false",
    "core.sshCommand=/bin/false",
    "core.askPass=/bin/false",
    "credential.helper=",
    "diff.external=",
    "gpg.program=/bin/false",
    "gpg.ssh.program=/bin/false",
    "gpg.x509.program=/bin/false",
    "log.showSignature=false",
    "i18n.logOutputEncoding=UTF-8",
    "protocol.allow=never",
)
_REGULAR_MODES: Final = frozenset({"100644", "100755"})
_FIELD = "\x1f"
#: Files that add another repository's objects to this one's.
_ALTERNATES: Final = ("objects/info/alternates", "objects/info/http-alternates")
#: Where git looks up HEAD, refs and objects; none of them may be or hold a symbolic link.
_LINK_FREE: Final = ("HEAD", "packed-refs", "objects", "refs", "reftable")
_OTHER_REPOSITORY: Final = (
    "the .git directory refers to another repository, so git history was not inspected"
)


@dataclass(frozen=True)
class Commit:
    sha: str
    at: datetime
    subject: str


@dataclass(frozen=True)
class GitInfo:
    """What git says about HEAD. `available` is False when no history could be read."""

    available: bool
    note: str = ""
    head: str | None = None
    object_format: str = "sha1"
    shallow: bool = False
    commit_count: int = 0
    commits: tuple[Commit, ...] = ()  # newest first, at most MAX_COMMITS
    first_commit_at: datetime | None = None
    tag_count: int = 0
    blobs: Mapping[str, str] = field(default_factory=dict)  # path -> blob id at HEAD

    def commit_for(self, path: str, data: bytes | None) -> str | None:
        """HEAD when the working-tree bytes are exactly the blob committed at HEAD."""
        if self.head is None or data is None:
            return None
        oid = self.blobs.get(path)
        if oid is None or blob_oid(data, self.object_format) != oid:
            return None
        return self.head


def blob_oid(data: bytes, object_format: str = "sha1") -> str:
    """The id git gives a blob with these bytes (sha1 or sha256 object format)."""
    hasher = hashlib.sha256() if object_format == "sha256" else hashlib.sha1(usedforsecurity=False)
    hasher.update(b"blob %d\0" % len(data))
    hasher.update(data)
    return hasher.hexdigest()


class GitMetadataError(Exception):
    """git could not answer; the message is a neutral, path-free note for the report."""


def locate_git_dir(root: Path) -> Path:
    """The git directory of root, or GitMetadataError when it is absent or not trustworthy."""
    entry = root / ".git"
    try:
        info = os.lstat(entry)
    except FileNotFoundError as exc:
        raise GitMetadataError("no .git directory, so git history was not inspected") from exc
    except OSError as exc:
        raise GitMetadataError(f"the .git entry cannot be read ({exc.strerror})") from exc
    if stat.S_ISLNK(info.st_mode):
        raise GitMetadataError("the .git entry is a symbolic link and was not followed")
    if stat.S_ISDIR(info.st_mode):
        return entry
    if not stat.S_ISREG(info.st_mode) or info.st_size > GITFILE_MAX_BYTES:
        raise GitMetadataError("the .git entry is neither a directory nor a gitfile")
    return _linked_git_dir(root, entry)


def _linked_git_dir(root: Path, gitfile: Path) -> Path:
    data = read_regular(gitfile, GITFILE_MAX_BYTES)
    text = data.decode("utf-8", "replace").strip() if data is not None else ""
    if not text.startswith("gitdir:"):
        raise GitMetadataError("the .git file is not a gitdir pointer")
    pointer = Path(text.removeprefix("gitdir:").strip())
    try:
        git_dir = (pointer if pointer.is_absolute() else root / pointer).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise GitMetadataError("the .git file points to a missing directory") from exc
    if git_dir.is_relative_to(root):
        return git_dir
    # A linked worktree: <common>/.git/worktrees/<name>/gitdir names this root's .git file.
    back = read_regular(git_dir / "gitdir", GITFILE_MAX_BYTES)
    if back is not None:
        named = Path(back.decode("utf-8", "replace").strip())
        target = named if named.is_absolute() else git_dir / named
        if os.path.normpath(target) == os.path.normpath(gitfile):
            return git_dir
    raise GitMetadataError(
        "the .git file points outside the audited directory and was not followed"
    )


def _common_dir(root: Path, git_dir: Path, cancel: CancelToken) -> Path:
    """The directory git reads objects and refs from for git_dir, or GitMetadataError.

    That is git_dir itself, or for a linked worktree (<common>/worktrees/<name>) the <common>
    its commondir file names; a git directory inside root must keep it inside root too. Objects
    borrowed through alternates, and symbolic links where git looks up HEAD, refs and objects,
    are refused, since either one would make git read another repository.
    """
    common = git_dir
    entry = git_dir / "commondir"
    if os.path.lexists(entry):
        data = read_regular(entry, GITFILE_MAX_BYTES)
        if data is None:
            raise GitMetadataError(_OTHER_REPOSITORY)
        pointer = Path(data.decode("utf-8", "replace").rstrip("\r\n"))
        try:
            common = (git_dir / pointer).resolve(strict=True)
        except (OSError, RuntimeError, ValueError) as exc:  # ValueError: a NUL byte
            raise GitMetadataError(_OTHER_REPOSITORY) from exc
        worktrees = git_dir.parent
        linked = worktrees.name == "worktrees" and common == worktrees.parent
        inside = common.is_relative_to(root) or not git_dir.is_relative_to(root)
        if common != git_dir and not (linked and inside):
            raise GitMetadataError(_OTHER_REPOSITORY)
    if any(os.path.lexists(common / name) for name in _ALTERNATES):
        raise GitMetadataError(
            "the .git directory borrows objects from another repository, so git history was "
            "not inspected"
        )
    folders = {git_dir, common}
    if any(_holds_link(folder / name, cancel) for folder in folders for name in _LINK_FREE):
        raise GitMetadataError(
            "the .git directory holds symbolic links or folders that cannot be listed, so git "
            "history was not inspected"
        )
    return common


def _holds_link(top: Path, cancel: CancelToken) -> bool:
    """Whether top, or anything in the directory tree under it, is a symbolic link. A folder
    that cannot be listed counts as one, since git may still open files in it by name."""
    if os.path.islink(top):
        return True
    pending = [os.fspath(top)] if os.path.isdir(top) else []
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    cancel.raise_if_cancelled()
                    if entry.is_symlink():
                        return True
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
        except OSError:
            return True
    return False


def read_git_info(
    root: Path,
    *,
    git: str = "git",
    timeout: float = GIT_TIMEOUT_S,
    cancel: CancelToken | None = None,
) -> GitInfo:
    """Collect HEAD, history depth, tags and blob ids; never raises for git problems.

    Each git command may run for `timeout` seconds. Once `cancel` is cancelled (the audit's
    token, which its time limit cancels too) the command in flight is killed and the token's
    AuditCancelledError raised.
    """
    token = cancel if cancel is not None else CancelToken()
    root = Path(os.path.realpath(root))
    try:
        git_dir = locate_git_dir(root)
        common_dir = _common_dir(root, git_dir, token)
    except GitMetadataError as exc:
        return GitInfo(available=False, note=str(exc))
    with tempfile.TemporaryDirectory(prefix="hulansiao-git-") as home:
        runner = _Runner(git, git_dir, common_dir, home, timeout, token)
        try:
            return _collect(runner)
        except GitMetadataError as exc:
            return GitInfo(available=False, note=str(exc))


def _collect(runner: _Runner) -> GitInfo:
    facts = runner.lines("rev-parse", "--show-object-format", "--is-shallow-repository")
    if len(facts) < 2:
        raise GitMetadataError("git did not report the repository format")
    object_format, shallow = facts[0], facts[1] == "true"
    head_lines = runner.lines("rev-parse", "--verify", "--quiet", "HEAD^{commit}", allow_fail=True)
    if not head_lines:
        note = "the repository has no commits yet"
        return GitInfo(available=True, note=note, object_format=object_format, shallow=shallow)
    head = head_lines[0]
    counted = runner.lines("rev-list", "--count", head)
    log = runner.lines(
        "log",
        f"--max-count={MAX_COMMITS}",
        "--no-color",
        "--no-decorate",
        "--no-mailmap",
        f"--format=%H{_FIELD}%cI{_FIELD}%s",
        head,
    )
    roots = runner.lines("log", "--max-parents=0", "--format=%cI", head)
    tags = runner.lines("for-each-ref", "--format=%(objectname)", "refs/tags")
    return GitInfo(
        available=True,
        head=head,
        object_format=object_format,
        shallow=shallow,
        commit_count=int(counted[0]) if counted and counted[0].isdigit() else len(log),
        commits=tuple(_parse_commit(line) for line in log),
        first_commit_at=min((_parse_date(r) for r in roots), default=None),
        tag_count=len(tags),
        blobs=_blobs(runner.run("ls-tree", "-r", "-z", "--full-tree", head)),
    )


def _parse_commit(line: str) -> Commit:
    sha, at, subject = [*line.split(_FIELD, 2), "", ""][:3]
    return Commit(sha=sha, at=_parse_date(at), subject=subject)


def _parse_date(text: str) -> datetime:
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise GitMetadataError("git log returned an unexpected date") from exc


def _blobs(listing: bytes) -> dict[str, str]:
    blobs: dict[str, str] = {}
    for record in listing.split(b"\0"):
        meta, sep, raw_path = record.partition(b"\t")
        if not sep:
            continue
        parts = meta.split(b" ")
        if len(parts) == 3 and parts[1] == b"blob" and parts[0].decode() in _REGULAR_MODES:
            # Keyed like RepoFile.path: a name that is not UTF-8 shows U+FFFD (see walk_repo).
            blobs[valid_unicode(raw_path.decode("utf-8", "surrogateescape"))] = parts[2].decode()
    return blobs


@dataclass(frozen=True)
class _Runner:
    git: str
    git_dir: Path
    common_dir: Path
    home: str
    timeout: float
    cancel: CancelToken

    def run(self, *args: str, allow_fail: bool = False) -> bytes:
        self.cancel.raise_if_cancelled()
        argv = [self.git, "--no-pager", "--no-replace-objects", f"--git-dir={self.git_dir}"]
        for option in HARDENING:
            argv += ["-c", option]
        try:
            proc = subprocess.Popen(
                [*argv, *args],
                env=_env(self.home, self.common_dir),
                cwd=self.home,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,  # a group of its own, killed as a whole below
            )
        except FileNotFoundError as exc:
            raise GitMetadataError(
                "git is not installed, so git history was not inspected"
            ) from exc
        except OSError as exc:
            raise GitMetadataError(f"git could not be started ({exc.strerror})") from exc
        with proc:
            try:
                stdout, stderr = self._output(proc)
            except BaseException:  # the cancel, a limit, KeyboardInterrupt or anything else
                _kill_group(proc.pid)
                raise
        if proc.returncode != 0:
            if allow_fail:
                return b""
            raise GitMetadataError(_failure(stderr))
        return stdout

    def _output(self, proc: subprocess.Popen[bytes]) -> tuple[bytes, bytes]:
        """stdout and stderr of proc, read until both close and proc exits, with the cancel
        token, the timeout and the output limit checked at least every POLL_S seconds."""
        deadline = time.monotonic() + self.timeout
        fds = [pipe.fileno() for pipe in (proc.stdout, proc.stderr) if pipe is not None]
        received: dict[int, list[bytes]] = {fd: [] for fd in fds}  # stdout's, then stderr's
        size = 0
        with selectors.DefaultSelector() as selector:
            for fd in fds:
                selector.register(fd, selectors.EVENT_READ)
            while selector.get_map() or proc.poll() is None:
                self.cancel.raise_if_cancelled()
                left = deadline - time.monotonic()
                if left <= 0:
                    raise GitMetadataError(f"git did not answer within {self.timeout:g} s")
                if not selector.get_map():  # both pipes closed; git is still exiting
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(min(POLL_S, left))
                    continue
                for key, _events in selector.select(min(POLL_S, left)):
                    data = os.read(key.fd, _READ_CHUNK)
                    if not data:
                        selector.unregister(key.fd)
                    received[key.fd].append(data)
                    size += len(data)
                if size > LS_TREE_MAX_BYTES:
                    raise GitMetadataError("git output exceeded the size limit")
        out, err = (b"".join(received[fd]) for fd in fds)
        return out, err

    def lines(self, *args: str, allow_fail: bool = False) -> list[str]:
        text = self.run(*args, allow_fail=allow_fail).decode("utf-8", "replace")
        return [line for line in text.splitlines() if line]


def _kill_group(pid: int) -> None:
    """SIGKILL the process group git leads (it was started in a session of its own)."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


def _failure(stderr: bytes) -> str:
    message = stderr.decode("utf-8", "replace").lower()
    if "dubious ownership" in message:
        return "git refused the repository because another user owns it; history not inspected"
    if "not a git repository" in message:
        return "the .git directory is not a valid repository; history not inspected"
    return "git could not read the repository history"


def _env(home: str, common_dir: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": home,
        "XDG_CONFIG_HOME": home,
        "LC_ALL": "C",
        "LANG": "C",
        "GIT_COMMON_DIR": str(common_dir),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "SSH_ASKPASS": "/bin/false",
        "GIT_PAGER": "cat",
        "PAGER": "cat",
        # No transport at all: unlike `-c protocol.allow=never`, this also overrides any
        # protocol.<name>.allow in the repository's config, so a promisor remote cannot run
        # even on a git that does not know GIT_NO_LAZY_FETCH (releases before May 2024).
        "GIT_ALLOW_PROTOCOL": "none",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_ADVICE": "0",
    }
