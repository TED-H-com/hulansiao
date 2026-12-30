"""Read-only git metadata: history facts, blob identity, and no code execution from config."""

from __future__ import annotations

import contextlib
import os
import selectors
import shutil
import signal
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from hulansiao.core.errors import AuditCancelledError
from hulansiao.core.ports import CancelToken
from hulansiao.engines.repo_forensics.gitinfo import (
    GIT_TIMEOUT_S,
    LS_TREE_MAX_BYTES,
    GitInfo,
    GitMetadataError,
    _failure,
    blob_oid,
    locate_git_dir,
    read_git_info,
)
from hulansiao_testkit.repos import commit_all, git, git_available, make_repo, write_files

pytestmark = pytest.mark.skipif(not git_available(), reason="git is not installed")


def _two_commit_repo(root: Path) -> tuple[str, str]:
    first = make_repo(root, {"app.py": "print('one')\n"}, when="2026-03-02T09:00:00+00:00")
    write_files(root, {"app.py": "print('two')\n", "lib/util.py": "X = 1\n"})
    second = commit_all(root, "Add util", when="2026-03-20T10:30:00+00:00")
    return first, second


def _payload(tmp_path: Path) -> tuple[Path, Path]:
    """A script that leaves a marker file when something executes it."""
    marker = tmp_path / "EXECUTED"
    script = tmp_path / "payload.sh"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script, marker


def test_history_facts_and_blob_identity(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    first, second = _two_commit_repo(root)
    git(root, "tag", "v0.1", first)
    info = read_git_info(root)
    assert info.available
    assert info.head == second
    assert info.object_format == "sha1"
    assert not info.shallow
    assert info.commit_count == 2
    assert [c.sha for c in info.commits] == [second, first]
    assert info.commits[0].subject == "Add util"
    assert info.commits[0].at.isoformat() == "2026-03-20T10:30:00+00:00"
    assert info.first_commit_at is not None
    assert info.first_commit_at.isoformat() == "2026-03-02T09:00:00+00:00"
    assert info.tag_count == 1
    assert set(info.blobs) == {"app.py", "lib/util.py"}
    assert info.commit_for("app.py", b"print('two')\n") == second
    assert info.commit_for("app.py", b"print('changed')\n") is None
    assert info.commit_for("missing.py", b"") is None
    assert info.commit_for("app.py", None) is None


def test_blob_oid_matches_git(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    make_repo(root, {"a.txt": "hello\n"})
    assert blob_oid(b"hello\n") == git(root, "rev-parse", "HEAD:a.txt")


def test_sha256_repositories(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "--quiet", "--object-format=sha256")
    write_files(root, {"a.txt": "hello\n"})
    head = commit_all(root, "init", when="2026-03-02T09:00:00+00:00")
    info = read_git_info(root)
    assert info.object_format == "sha256"
    assert info.commit_for("a.txt", b"hello\n") == head
    assert blob_oid(b"hello\n", "sha256") == git(root, "rev-parse", "HEAD:a.txt")


def test_repository_without_commits(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "--quiet")
    info = read_git_info(root)
    assert info.available
    assert info.head is None
    assert "no commits" in info.note


def test_plain_directory_and_missing_git(tmp_path: Path) -> None:
    assert not read_git_info(tmp_path).available
    assert "no .git" in read_git_info(tmp_path).note
    root = tmp_path / "repo"
    make_repo(root, {"a.txt": "x\n"})
    missing = read_git_info(root, git="hulansiao-no-such-git-binary")
    assert not missing.available
    assert "not installed" in missing.note


def test_shallow_clone_is_reported(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _two_commit_repo(source)
    dest = tmp_path / "shallow"
    git(tmp_path, "-c", "protocol.file.allow=always", "clone", "--quiet", "--depth", "1",
        source.as_uri(), str(dest))  # fmt: skip
    info = read_git_info(dest)
    assert info.shallow
    assert info.commit_count == 1


def test_git_symlink_is_not_followed(tmp_path: Path) -> None:
    other = tmp_path / "other"
    make_repo(other, {"a.txt": "x\n"})
    root = tmp_path / "audited"
    root.mkdir()
    (root / ".git").symlink_to(other / ".git", target_is_directory=True)
    info = read_git_info(root)
    assert not info.available
    assert "symbolic link" in info.note


def test_gitfile_pointing_elsewhere_is_not_followed(tmp_path: Path) -> None:
    other = tmp_path / "other"
    make_repo(other, {"a.txt": "x\n"})
    root = tmp_path / "audited"
    root.mkdir()
    (root / ".git").write_text(f"gitdir: {other / '.git'}\n", encoding="utf-8")
    info = read_git_info(root)
    assert not info.available
    assert "outside the audited directory" in info.note


def test_gitfile_inside_root_and_linked_worktree_are_followed(tmp_path: Path) -> None:
    main = tmp_path / "main"
    head = make_repo(main, {"a.txt": "x\n"})
    worktree = tmp_path / "linked"
    git(main, "worktree", "add", "--quiet", "-b", "side", str(worktree))
    info = read_git_info(worktree)
    assert info.available
    assert info.head == head

    inner = tmp_path / "inner"
    make_repo(inner, {"a.txt": "y\n"})
    (inner / ".git").rename(inner / "store")
    (inner / ".git").write_text("gitdir: store\n", encoding="utf-8")
    assert locate_git_dir(inner) == (inner / "store").resolve()


#: A commit of another repository on the auditor's disk, which no audit of a folder may read.
PRIVATE_SUBJECT = "Confidential: Larkspan merger draft v2"
OTHER_REPOSITORY_NOTE = (
    "the .git directory refers to another repository, so git history was not inspected"
)
BORROWED_NOTE = (
    "the .git directory borrows objects from another repository, so git history was not inspected"
)
LINKS_NOTE = (
    "the .git directory holds symbolic links or folders that cannot be listed, so git history "
    "was not inspected"
)


def _private_repo(root: Path) -> str:
    return make_repo(root, {"terms.md": "Larkspan merger notes\n"}, message=PRIVATE_SUBJECT)


def _head_only_git_dir(git_dir: Path) -> None:
    """A git directory that holds HEAD and nothing else of its own."""
    git_dir.mkdir(parents=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")


def _nothing_read(info: GitInfo, tmp_path: Path) -> None:
    assert not info.available
    assert info.head is None
    assert info.commits == ()
    assert dict(info.blobs) == {}
    assert str(tmp_path) not in info.note


@pytest.mark.parametrize("layout", ["absolute", "relative", "worktree-shaped"])
def test_commondir_naming_another_repository_is_not_followed(tmp_path: Path, layout: str) -> None:
    """git reads objects and refs from the directory a commondir file names."""
    private = tmp_path / "private"
    _private_repo(private)
    if layout == "absolute":
        root = tmp_path / "audited"
        git_dir = root / ".git"
        pointer = str(private / ".git")
    elif layout == "relative":  # the folder was unpacked inside one of the auditor's repositories
        root = private / "inbox" / "audited"
        git_dir = root / ".git"
        pointer = "../../../.git"
    else:  # a gitfile naming <common>/worktrees/<name> inside the folder, but another common dir
        root = tmp_path / "audited"
        git_dir = root / "meta" / "worktrees" / "drop"
        write_files(root, {".git": "gitdir: meta/worktrees/drop\n"})
        pointer = str(private / ".git")
    write_files(root, {"app.py": "def main():\n    return 1\n"})
    _head_only_git_dir(git_dir)
    (git_dir / "commondir").write_text(f"{pointer}\n", encoding="utf-8")
    info = read_git_info(root)
    _nothing_read(info, tmp_path)
    assert info.note == OTHER_REPOSITORY_NOTE


@pytest.mark.parametrize("name", ["alternates", "http-alternates"])
def test_objects_borrowed_from_another_repository_are_not_read(tmp_path: Path, name: str) -> None:
    """An alternates file adds another repository's objects; a ref then names its commit."""
    private = tmp_path / "private"
    private_head = _private_repo(private)
    root = tmp_path / "audited"
    make_repo(root, {"app.py": "def main():\n    return 1\n"}, message="Add the app")
    info_dir = root / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / name).write_text(f"{private / '.git' / 'objects'}\n", encoding="utf-8")
    (root / ".git" / "refs" / "heads" / "main").write_text(f"{private_head}\n", encoding="utf-8")
    info = read_git_info(root)
    _nothing_read(info, tmp_path)
    assert info.note == BORROWED_NOTE


def _replace_with_link(path: Path, target: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)
    path.symlink_to(target)


@pytest.mark.parametrize(
    "links",
    [
        ("objects", "refs"),
        ("objects", "packed-refs"),
        ("objects/pack", "refs/heads/main"),
    ],
)
def test_symbolic_links_inside_the_git_directory_are_not_followed(
    tmp_path: Path, links: tuple[str, ...]
) -> None:
    """Links to another repository's objects and refs would make git read its history."""
    private = tmp_path / "private"
    _private_repo(private)
    git(private, "repack", "-a", "-d", "-q")
    if "packed-refs" in links:
        git(private, "pack-refs", "--all")
    root = tmp_path / "audited"
    make_repo(root, {"app.py": "def main():\n    return 1\n"}, message="Add the app")
    if "packed-refs" in links:  # the loose ref would win over packed-refs
        (root / ".git" / "refs" / "heads" / "main").unlink()
    for name in links:
        _replace_with_link(root / ".git" / name, private / ".git" / name)
    info = read_git_info(root)
    _nothing_read(info, tmp_path)
    assert info.note == LINKS_NOTE


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions that bind"
)
def test_links_in_folders_that_cannot_be_listed_are_not_trusted(tmp_path: Path) -> None:
    """git opens a loose object by name, so it follows a link that a listing cannot see."""
    private = tmp_path / "private"
    private_head = _private_repo(private)
    root = tmp_path / "audited"
    make_repo(root, {"app.py": "def main():\n    return 1\n"}, message="Add the app")
    objects = root / ".git" / "objects"
    fanout = sorted({p.parent.name for p in (private / ".git" / "objects").glob("??/*")})
    for name in fanout:
        (objects / name).mkdir(exist_ok=True)
        for loose in (private / ".git" / "objects" / name).iterdir():
            (objects / name / loose.name).symlink_to(loose)
    (root / ".git" / "refs" / "heads" / "main").write_text(f"{private_head}\n", encoding="utf-8")
    for name in fanout:
        (objects / name).chmod(0o111)
    try:
        info = read_git_info(root)
    finally:
        for name in fanout:
            (objects / name).chmod(0o755)
    _nothing_read(info, tmp_path)
    assert info.note == LINKS_NOTE


@pytest.mark.parametrize("pointer", [b"../\x00/x\n", b"../../missing\n", b"x" * 5000, None])
def test_commondir_garbage_is_refused(tmp_path: Path, pointer: bytes | None) -> None:
    root = tmp_path / "audited"
    make_repo(root, {"app.py": "def main():\n    return 1\n"})
    entry = root / ".git" / "commondir"
    if pointer is None:
        os.mkfifo(entry)  # never opened for reading: a FIFO would block it
    else:
        entry.write_bytes(pointer)
    info = read_git_info(root)
    _nothing_read(info, tmp_path)
    assert info.note == OTHER_REPOSITORY_NOTE


def test_gitfile_into_the_folder_and_its_own_worktree_layout_keep_their_history(
    tmp_path: Path,
) -> None:
    inner = tmp_path / "inner"
    head = make_repo(inner, {"a.txt": "y\n"})
    (inner / ".git").rename(inner / "store")
    (inner / ".git").write_text("gitdir: store\n", encoding="utf-8")
    info = read_git_info(inner)
    assert info.available
    assert info.head == head

    nested = tmp_path / "nested"
    main_head = make_repo(nested / "main", {"a.txt": "z\n"})
    git(nested / "main", "worktree", "add", "--quiet", "--detach", str(nested / "side"))
    (nested / ".git").write_text("gitdir: main/.git/worktrees/side\n", encoding="utf-8")
    info = read_git_info(nested)
    assert info.available
    assert info.head == main_head


def test_gitfile_garbage_is_rejected(tmp_path: Path) -> None:
    (tmp_path / ".git").write_text("not a pointer\n", encoding="utf-8")
    with pytest.raises(GitMetadataError, match="not a gitdir pointer"):
        locate_git_dir(tmp_path)
    (tmp_path / ".git").write_text("gitdir: missing-dir\n", encoding="utf-8")
    with pytest.raises(GitMetadataError, match="missing directory"):
        locate_git_dir(tmp_path)


def test_signature_program_from_repo_config_never_runs(tmp_path: Path) -> None:
    """A repo config can name a gpg.program that `git log --show-signature` would execute."""
    root = tmp_path / "repo"
    make_repo(root, {"a.txt": "x\n"})
    tree = git(root, "rev-parse", "HEAD^{tree}")
    commit = tmp_path / "commit.txt"
    commit.write_text(
        f"tree {tree}\n"
        "author Mira Fenwick <mira.fenwick@brambleford.example> 1772442000 +0000\n"
        "committer Mira Fenwick <mira.fenwick@brambleford.example> 1772442000 +0000\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n iQEzBAABCAAdFiEE\n -----END PGP SIGNATURE-----\n"
        "\nsigned\n",
        encoding="utf-8",
    )
    signed = git(root, "hash-object", "-t", "commit", "-w", str(commit))
    git(root, "update-ref", "HEAD", signed)
    script, marker = _payload(tmp_path)
    git(root, "config", "log.showSignature", "true")
    git(root, "config", "gpg.program", str(script))
    git(root, "config", "core.fsmonitor", str(script))
    git(root, "config", "core.pager", str(script))
    info = read_git_info(root)
    assert info.available
    assert info.head == signed
    assert not marker.exists()


def test_lazy_fetch_through_repo_ssh_command_never_runs(tmp_path: Path) -> None:
    """A fake partial clone whose promisor remote would run core.sshCommand on lazy fetch."""
    root = tmp_path / "repo"
    make_repo(root, {"a.txt": "x\n"})
    script, marker = _payload(tmp_path)
    for key, value in (
        ("core.repositoryformatversion", "1"),
        ("extensions.partialClone", "origin"),
        ("remote.origin.url", "ssh://example.invalid/x.git"),
        ("remote.origin.promisor", "true"),
        ("core.sshCommand", str(script)),
    ):
        git(root, "config", key, value)
    tree = git(root, "rev-parse", "HEAD^{tree}")
    (root / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    info = read_git_info(root)
    assert not marker.exists()
    assert not info.available
    assert info.note == "git could not read the repository history"


def _git_ignoring_no_lazy_fetch(tmp_path: Path) -> Path:
    """git as a release that does not know GIT_NO_LAZY_FETCH (before May 2024) runs it."""
    real = shutil.which("git")
    assert real is not None
    wrapper = tmp_path / "older-git"
    wrapper.write_text(
        f"#!/bin/sh\nunset GIT_NO_LAZY_FETCH\nexec '{real}' \"$@\"\n", encoding="utf-8"
    )
    wrapper.chmod(0o755)
    return wrapper


@pytest.mark.parametrize("transport", ["ext", "file"])
def test_lazy_fetch_through_a_protocol_the_repository_allows_never_runs(
    tmp_path: Path, transport: str
) -> None:
    """The repository's own protocol.<name>.allow wins over `-c protocol.allow=never`, so on a
    git without GIT_NO_LAZY_FETCH a missing object would run its promisor remote's command."""
    root = tmp_path / "repo"
    make_repo(root, {"a.txt": "x\n"})
    other = tmp_path / "other"
    make_repo(other, {"b.txt": "y\n"})
    script, marker = _payload(tmp_path)
    remote = {
        "ext": [("remote.origin.url", f"ext::{script}"), ("protocol.ext.allow", "always")],
        "file": [
            ("remote.origin.url", str(other)),
            ("remote.origin.uploadpack", str(script)),
            ("protocol.file.allow", "always"),
        ],
    }[transport]
    for key, value in (
        ("core.repositoryformatversion", "1"),
        ("extensions.partialClone", "origin"),
        ("remote.origin.promisor", "true"),
        *remote,
    ):
        git(root, "config", key, value)
    tree = git(root, "rev-parse", "HEAD^{tree}")
    (root / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    info = read_git_info(root, git=str(_git_ignoring_no_lazy_fetch(tmp_path)))
    assert not marker.exists()
    assert not info.available


def _hanging_git(tmp_path: Path) -> tuple[Path, Path]:
    """A git that starts a helper, names both processes in a file and then never answers."""
    pids = tmp_path / "pids"
    script = tmp_path / "hanging-git"
    lines = [
        "#!/bin/sh",
        "sleep 60 &",
        f"echo \"$$ $!\" > '{pids}.new' && mv '{pids}.new' '{pids}'",
        "wait",
    ]
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    script.chmod(0o755)
    return script, pids


def _listed(pids: Path) -> list[int]:
    return [int(word) for word in pids.read_text(encoding="utf-8").split()] if pids.exists() else []


def _alive(pid: int) -> bool:
    """Whether pid still runs; a zombie has ended and only waits for its parent to reap it."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        stat_line = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return True
    return stat_line.rsplit(")", 1)[1].split()[0] != "Z"


def _all_ended(pids: list[int]) -> bool:
    until = time.monotonic() + 10
    while any(_alive(pid) for pid in pids):
        if time.monotonic() > until:
            return False
        time.sleep(0.05)
    return True


def _kill_listed(pids: Path) -> None:
    for pid in _listed(pids):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)


def test_a_git_that_does_not_answer_in_time_is_stopped_with_what_it_started(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    make_repo(root, {"a.txt": "x\n"})
    hanging, pids = _hanging_git(tmp_path)
    try:
        info = read_git_info(root, git=str(hanging), timeout=3)
        assert not info.available
        assert info.note == "git did not answer within 3 s"
        assert len(_listed(pids)) == 2
        assert _all_ended(_listed(pids))
    finally:
        _kill_listed(pids)


def test_a_cancel_stops_the_git_command_in_flight_with_what_it_started(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    make_repo(root, {"a.txt": "x\n"})
    hanging, pids = _hanging_git(tmp_path)
    token = CancelToken()

    def cancel_once_git_runs() -> None:
        until = time.monotonic() + 20
        while not pids.exists() and time.monotonic() < until:
            time.sleep(0.02)
        token.cancel("user pressed stop")

    canceller = threading.Thread(target=cancel_once_git_runs)
    canceller.start()
    try:
        started = time.monotonic()
        with pytest.raises(AuditCancelledError, match="user pressed stop"):
            read_git_info(root, git=str(hanging), cancel=token)
        assert time.monotonic() - started < GIT_TIMEOUT_S / 2  # not when git's own limit ends
        assert len(_listed(pids)) == 2
        assert _all_ended(_listed(pids))
    finally:
        canceller.join()
        _kill_listed(pids)


def test_a_cancelled_audit_starts_no_git_command(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    make_repo(root, {"a.txt": "x\n"})
    hanging, pids = _hanging_git(tmp_path)
    token = CancelToken()
    token.cancel("user pressed stop")
    with pytest.raises(AuditCancelledError):
        read_git_info(root, git=str(hanging), cancel=token)
    assert not pids.exists()


def test_git_output_beyond_the_limit_is_not_read_to_its_end(tmp_path: Path) -> None:
    """A tiny repository can make git print gigabytes (a long commit subject compresses well),
    so the output limit is enforced while git writes, not after it has all been held."""
    root = tmp_path / "repo"
    make_repo(root, {"a.txt": "x\n"})
    chatty = tmp_path / "chatty-git"
    chatty.write_text(
        f"#!/bin/sh\nhead -c {LS_TREE_MAX_BYTES + 4 * 1024 * 1024} /dev/zero\nexec sleep 60\n",
        encoding="utf-8",
    )
    chatty.chmod(0o755)
    info = read_git_info(root, git=str(chatty), timeout=GIT_TIMEOUT_S)
    assert not info.available
    assert info.note == "git output exceeded the size limit"


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (b"fatal: detected dubious ownership in repository", "another user owns it"),
        (b"fatal: not a git repository: '/x/.git'", "not a valid repository"),
        (b"fatal: something else", "could not read"),
    ],
)
def test_failure_notes_are_neutral_and_path_free(stderr: bytes, expected: str) -> None:
    note = _failure(stderr)
    assert expected in note
    assert "/x" not in note


@pytest.mark.skipif(sys.platform != "linux", reason="needs a file system that takes any name bytes")
def test_blobs_named_in_bytes_that_are_not_utf8_match_the_walked_names(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    head = make_repo(root, {os.fsdecode(b"plan\x9b.py"): "x = 1\n"})
    info = read_git_info(root)
    assert set(info.blobs) == {"plan\ufffd.py"}
    assert info.commit_for("plan\ufffd.py", b"x = 1\n") == head


def test_history_is_read_where_pipes_cannot_be_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On Windows select() waits on sockets only, so a selector over git's pipes failed with
    # WinError 10038 and the audit crashed; the pipes are drained by threads instead.
    class SocketsOnly(selectors.SelectSelector):
        def register(self, fileobj: Any, events: int, data: Any = None) -> selectors.SelectorKey:
            raise OSError(10038, "An operation was attempted on something that is not a socket")

    monkeypatch.setattr(selectors, "DefaultSelector", SocketsOnly)
    _first, second = _two_commit_repo(tmp_path)
    info = read_git_info(tmp_path)
    assert info.available, info.note
    assert info.head == second
    assert info.commit_count == 2


@pytest.mark.parametrize("pointer", [b"gitdir: a\x00b\n", b"gitdir: /\x00\n"])
def test_a_gitfile_naming_a_path_with_a_nul_byte_is_a_broken_pointer(
    tmp_path: Path, pointer: bytes
) -> None:
    # Path.resolve raises ValueError for a NUL byte, which ended the whole repository audit.
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / ".git").write_bytes(pointer)
    with pytest.raises(GitMetadataError, match="points to a missing directory"):
        locate_git_dir(tmp_path)
    info = read_git_info(tmp_path)
    assert not info.available
    assert info.note == "the .git file points to a missing directory"
