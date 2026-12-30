"""Read-only git metadata: history facts, blob identity, and no code execution from config."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from hulansiao.engines.repo_forensics.gitinfo import (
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
