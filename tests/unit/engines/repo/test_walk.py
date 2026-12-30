"""Safe repository walk: limits, symlinks, binaries, pruning and .gitignore semantics."""

from __future__ import annotations

import os
import random
import re
import sys
import time
from pathlib import Path

import pytest

from hulansiao.core.errors import AuditCancelledError, InputError
from hulansiao.core.limits import Limits
from hulansiao.engines.repo_forensics import tree
from hulansiao.engines.repo_forensics.tree import (
    IgnoreRule,
    SkipReason,
    is_ignored,
    parse_gitignore,
    read_regular,
    walk_repo,
)
from hulansiao_testkit.repos import write_files


def _paths(root: Path, limits: Limits | None = None) -> list[str]:
    return [f.path for f in walk_repo(root, limits or Limits()).files]


@pytest.mark.parametrize(
    ("pattern", "path", "is_dir", "ignored"),
    [
        ("*.log", "debug.log", False, True),
        ("*.log", "logs/deep/app.log", False, True),
        ("/root.txt", "root.txt", False, True),
        ("/root.txt", "sub/root.txt", False, False),
        ("build/", "build", True, True),
        ("build/", "build", False, False),
        ("doc/*.txt", "doc/notes.txt", False, True),
        ("doc/*.txt", "doc/server/arch.txt", False, False),
        ("**/cache", "a/b/cache", True, True),
        ("**/cache", "cache", True, True),
        ("logs/**", "logs/x/y.txt", False, True),
        ("a/**/b", "a/b", False, True),
        ("a/**/b", "a/x/y/b", False, True),
        ("file?.txt", "file1.txt", False, True),
        ("file?.txt", "file10.txt", False, False),
        ("[ab].py", "a.py", False, True),
        ("[!ab].py", "a.py", False, False),
        ("[!ab].py", "c.py", False, True),
        ("\\#hash", "#hash", False, True),
        ("trailing\\ ", "trailing ", False, True),
        ("# comment", "# comment", False, False),
    ],
)
def test_gitignore_patterns(pattern: str, path: str, is_dir: bool, ignored: bool) -> None:
    assert is_ignored(parse_gitignore(pattern), path, is_dir=is_dir) is ignored


def test_gitignore_last_match_wins_and_negation_reincludes() -> None:
    rules = parse_gitignore("*.txt\n!keep.txt\n")
    assert is_ignored(rules, "drop.txt", is_dir=False)
    assert not is_ignored(rules, "keep.txt", is_dir=False)
    rules = parse_gitignore("!keep.txt\n*.txt\n")
    assert is_ignored(rules, "keep.txt", is_dir=False)


def test_nested_gitignore_is_scoped_to_its_directory() -> None:
    rules = parse_gitignore("*.tmp\n/local.cfg\n", base="pkg")
    assert is_ignored(rules, "pkg/a.tmp", is_dir=False)
    assert is_ignored(rules, "pkg/local.cfg", is_dir=False)
    assert not is_ignored(rules, "pkg/sub/local.cfg", is_dir=False)
    assert not is_ignored(rules, "other/a.tmp", is_dir=False)


@pytest.mark.parametrize(
    ("pattern", "path", "ignored"),
    [
        ("a/**/b/**/c", "a/x/b/y/z/c", True),
        ("a/**/b/**/c", "a/b/b/c", True),
        ("a/**/b/**/c", "a/x/c", False),
        ("**/x/**/y", "p/x/q/x/y", True),
        ("**/x/**/y", "x/x", False),
        ("a**b", "axxb", True),
        ("a**/b", "ax/b", True),
        ("a**/b", "ax/y/b", False),
        ("**\\/b", "x/y/b", True),
        ("**\\/b", "b", False),
        ("[[:digit:]]*.log", "7.log", True),
        ("[[:digit:]]*.log", "x.log", False),
        ("[a-c]?", "b1", True),
        ("[a-c]?", "d1", False),
        ("[c-a]x", "cx", True),
        ("[c-a]x", "bx", False),
        ("[]x]", "]", True),
        ("[!]x]", "y", True),
        ("[!]x]", "x", False),
        ("doc[/]x", "doc/x", False),
        ("doc[!a]x", "doc/x", False),
        ("a\\*", "a*", True),
        ("a\\*", "ab", False),
        ("foo[", "foo[", False),
        ("[[:nope:]]", "n", False),
        ("back\\", "back\\", False),
    ],
)
def test_gitignore_follows_git_wildmatch(pattern: str, path: str, ignored: bool) -> None:
    # Star runs, `**` placement, bracket expressions and escapes read as git reads them: a
    # bracket never matches "/", and git never matches a pattern it cannot parse.
    assert is_ignored(parse_gitignore(pattern), path, is_dir=False) is ignored


def _match_cpu_time(rules: list[IgnoreRule], names: list[str]) -> float:
    """Least CPU time of three runs matching every name against rules."""
    runs = []
    for _ in range(3):
        started = time.process_time()
        for name in names:
            is_ignored(rules, name, is_dir=False)
        runs.append(time.process_time() - started)
    return min(runs)


def test_gitignore_wildcards_match_in_linear_time() -> None:
    # A .gitignore line with several `*` against a long file name. Plain regex backtracking
    # tries every way to place the stars, so one long name cost hundreds of times more than
    # many short names of the same total length; the wildcards must not multiply the work.
    rules = parse_gitignore("*a*a*a*b\n")
    assert is_ignored(rules, "a" * 3 + "b", is_dir=False)
    assert not is_ignored(rules, "a" * 16, is_dir=False)
    long_name = _match_cpu_time(rules, ["a" * 256])
    short_names = _match_cpu_time(rules, ["a" * 16] * 16)
    # Linear work gives a ratio near 1, the old backtracking a ratio above 1000.
    resolution = time.get_clock_info("process_time").resolution
    assert long_name < 8 * short_names + 10 * resolution


def test_walk_lists_a_repository_whose_gitignore_has_many_wildcards(tmp_path: Path) -> None:
    # Cloning a repository with this .gitignore and one long file name used to hold the audit
    # for many seconds of CPU per file, past any timeout.
    write_files(
        tmp_path,
        {".gitignore": "*a*a*a*a*a*a*a*a*a*b\n", "app.py": "x = 1\n", "a" * 36: "y = 2\n"},
    )
    started = time.process_time()
    tree = walk_repo(tmp_path, Limits())
    assert time.process_time() - started < 2.0
    assert [f.path for f in tree.files] == [".gitignore", "a" * 36, "app.py"]


_GLOB_PIECES = {
    "a": "a",
    "b": "b",
    "/": "/",
    "?": "[^/]",
    "[ab]": "[ab]",
    "[!a]": "[^a/]",
    "*": "[^/]*",
    "**/": "(?:.*/)?",
}


def _random_glob(rng: random.Random) -> tuple[list[str], str]:
    """Pieces of a random pattern and a plain backtracking regex with git's meaning for it."""
    pieces: list[str] = []
    for _ in range(rng.randint(1, 8)):
        choices = [
            piece
            for piece in _GLOB_PIECES
            if not (piece == "/" and not pieces)
            and not (piece == "**/" and pieces and not pieces[-1].endswith("/"))
            and not (piece == "*" and pieces[-1:] == ["*"])
        ]
        pieces.append(rng.choice(choices))
    if pieces[-1].endswith("/"):
        pieces.append("a")
    regex = "".join(_GLOB_PIECES[piece] for piece in pieces)
    if rng.random() < 0.2:
        pieces.append("/**")
        regex += "/.*"
    return pieces, regex


def _instance(rng: random.Random, pieces: list[str]) -> str:
    """A path the pattern is likely to match, with random choices for its wildcards."""
    out = []
    for piece in pieces:
        if piece in ("?", "[ab]"):
            out.append(rng.choice("ab"))
        elif piece == "[!a]":
            out.append("b")
        elif piece == "*":
            out.append("".join(rng.choice("ab/") for _ in range(rng.randint(0, 3))))
        elif piece == "**/":
            out.extend(rng.choice(("a/", "b/", "ab/")) for _ in range(rng.randint(0, 3)))
        elif piece == "/**":
            out.extend(rng.choice(("/a", "/b", "/ab")) for _ in range(rng.randint(1, 3)))
        else:
            out.append(piece)
    return "".join(out)


def test_gitignore_matches_like_plain_backtracking() -> None:
    # The committed matching gives the same answer as trying every placement of the
    # wildcards, for random patterns over a small alphabet against paths built to match them,
    # near misses and unrelated paths.
    rng = random.Random(20261230)  # noqa: S311 - seeded, so every run checks the same cases
    mismatches = []
    for _ in range(400):
        pieces, regex = _random_glob(rng)
        pattern = "".join(pieces)
        rules = parse_gitignore(pattern)
        for _ in range(12):
            path = _instance(rng, pieces)
            if rng.random() < 0.3 and path:
                spot = rng.randrange(len(path))
                path = path[:spot] + rng.choice("ab/") + path[spot + 1 :]
            target = path if "/" in pattern else path.rsplit("/", 1)[-1]
            expected = re.fullmatch(regex, target, re.DOTALL) is not None
            if is_ignored(rules, path, is_dir=False) is not expected:
                mismatches.append((pattern, path, expected))
    assert mismatches == []


class _StopAfter:
    """A checkpoint that counts its calls and cancels the audit after `allowed` of them."""

    def __init__(self, allowed: int) -> None:
        self.allowed = allowed
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1
        if self.calls > self.allowed:
            raise AuditCancelledError("audit cancelled: timeout")


def test_walk_runs_the_checkpoint_before_each_directory(tmp_path: Path) -> None:
    write_files(
        tmp_path,
        {
            "a.py": "x = 1\n",
            "pkg/b.py": "y = 2\n",
            "pkg/sub/c.py": "z = 3\n",
            "node_modules/left-pad/index.js": "module.exports = 1\n",
        },
    )
    checkpoint = _StopAfter(allowed=100)
    walk_repo(tmp_path, Limits(), checkpoint)
    # The root, pkg and pkg/sub; the pruned node_modules is never listed.
    assert checkpoint.calls == 3
    checkpoint = _StopAfter(allowed=1)
    with pytest.raises(AuditCancelledError):
        walk_repo(tmp_path, Limits(), checkpoint)
    assert checkpoint.calls == 2


def test_walk_applies_gitignore_and_default_pruning(tmp_path: Path) -> None:
    write_files(
        tmp_path,
        {
            ".gitignore": "*.log\nsecret/\n!keep.log\n",
            "app.py": "print('hi')\n",
            "run.log": "noise\n",
            "keep.log": "kept\n",
            "secret/key.txt": "x\n",
            "node_modules/left-pad/index.js": "module.exports = 1\n",
            "pkg/.gitignore": "generated.py\n",
            "pkg/generated.py": "x = 1\n",
            "pkg/real.py": "x = 2\n",
            "pkg/tool.egg-info/PKG-INFO": "Name: tool\n",
            "src/__pycache__/m.cpython-312.pyc": b"\x00\x01",
        },
    )
    tree = walk_repo(tmp_path, Limits())
    assert [f.path for f in tree.files] == [
        ".gitignore",
        "app.py",
        "keep.log",
        "pkg/.gitignore",
        "pkg/real.py",
    ]
    assert set(tree.pruned) == {"node_modules", "secret", "pkg/tool.egg-info", "src/__pycache__"}
    assert tree.top_level() == (
        ".gitignore",
        "app.py",
        "keep.log",
        "node_modules/",
        "pkg/",
        "secret/",
    )


def test_binaries_are_listed_but_not_read(tmp_path: Path) -> None:
    write_files(
        tmp_path,
        {
            "logo.png": b"\x89PNG\r\n\x1a\nrest",
            "blob.dat": b"abc\x00def",
            "utf16.txt": "hi".encode("utf-16"),
            "text.py": "x = 1\n",
        },
    )
    files = {f.path: f for f in walk_repo(tmp_path, Limits()).files}
    assert files["logo.png"].skipped is SkipReason.BINARY
    assert files["logo.png"].data is None
    assert files["blob.dat"].skipped is SkipReason.BINARY
    assert files["utf16.txt"].skipped is None
    assert files["text.py"].data == b"x = 1\n"


def test_per_file_limit_and_read_budget(tmp_path: Path) -> None:
    write_files(tmp_path, {"a.py": "a" * 50, "b.py": "b" * 50, "big.py": "c" * 500})
    tree = walk_repo(tmp_path, Limits(repo_max_file_bytes=100, max_input_bytes=60))
    files = {f.path: f for f in tree.files}
    assert files["big.py"].skipped is SkipReason.SIZE_LIMIT
    assert files["big.py"].size == 500
    assert files["a.py"].data is not None
    assert files["b.py"].skipped is SkipReason.READ_BUDGET


def test_file_count_limit_truncates(tmp_path: Path) -> None:
    write_files(tmp_path, {f"m{i:02}.py": "x = 1\n" for i in range(12)})
    tree = walk_repo(tmp_path, Limits(repo_max_files=5))
    assert tree.truncated
    assert len(tree.files) == 5


def test_symlinks_never_leave_the_root(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    write_files(outside, {"secret.txt": "do not read\n"})
    root = tmp_path / "repo"
    write_files(root, {"real.py": "x = 1\n", "pkg/mod.py": "y = 2\n"})
    (root / "escape.txt").symlink_to(outside / "secret.txt")
    (root / "escape_dir").symlink_to(outside, target_is_directory=True)
    (root / "alias.py").symlink_to(root / "real.py")
    (root / "pkg_link").symlink_to(root / "pkg", target_is_directory=True)
    (root / "dangling").symlink_to(root / "missing")
    (root / "loop").symlink_to(root / "loop")
    files = {f.path: f for f in walk_repo(root, Limits()).files}
    assert files["escape.txt"].skipped is SkipReason.SYMLINK_OUTSIDE
    assert files["escape.txt"].data is None
    assert files["escape_dir"].skipped is SkipReason.SYMLINK_OUTSIDE
    assert files["alias.py"].data == b"x = 1\n"
    assert files["alias.py"].symlink
    assert files["pkg_link"].skipped is SkipReason.SYMLINK_DIRECTORY
    assert files["dangling"].skipped is SkipReason.SYMLINK_OUTSIDE
    assert files["loop"].skipped is SkipReason.SYMLINK_OUTSIDE
    assert not any(path.startswith(("escape_dir/", "pkg_link/")) for path in files)


def test_fifo_is_not_opened(tmp_path: Path) -> None:
    write_files(tmp_path, {"a.py": "x = 1\n"})
    os.mkfifo(tmp_path / "pipe")
    files = {f.path: f for f in walk_repo(tmp_path, Limits()).files}
    assert files["pipe"].skipped is SkipReason.SPECIAL
    assert read_regular(tmp_path / "pipe", 10) is None


def test_read_regular_refuses_symlinks_and_oversize(tmp_path: Path) -> None:
    write_files(tmp_path, {"a.txt": "12345"})
    (tmp_path / "link.txt").symlink_to(tmp_path / "a.txt")
    assert read_regular(tmp_path / "a.txt", 5) == b"12345"
    assert read_regular(tmp_path / "a.txt", 4) is None
    assert read_regular(tmp_path / "link.txt", 5) is None
    assert read_regular(tmp_path / "missing.txt", 5) is None


def test_digest_tracks_content(tmp_path: Path) -> None:
    write_files(tmp_path, {"a.py": "x = 1\n"})
    first = walk_repo(tmp_path, Limits()).digest
    assert walk_repo(tmp_path, Limits()).digest == first
    write_files(tmp_path, {"a.py": "x = 2\n"})
    assert walk_repo(tmp_path, Limits()).digest != first


def test_lines_match_git_numbering(tmp_path: Path) -> None:
    write_files(tmp_path, {"crlf.py": b"a = 1\r\nb = 2\r\n", "ff.py": "a\x0cb\nc\n"})
    files = {f.path: f for f in walk_repo(tmp_path, Limits()).files}
    assert files["crlf.py"].lines == ("a = 1", "b = 2", "")
    assert files["ff.py"].lines == ("a\x0cb", "c", "")
    assert files["crlf.py"].suffix == ".py"
    assert files["crlf.py"].directory == ""


def test_walk_rejects_missing_and_file_roots(tmp_path: Path) -> None:
    with pytest.raises(InputError):
        walk_repo(tmp_path / "missing", Limits())
    write_files(tmp_path, {"file.py": "x\n"})
    with pytest.raises(InputError):
        walk_repo(tmp_path / "file.py", Limits())


@pytest.mark.skipif(sys.platform != "linux", reason="needs a file system that takes any name bytes")
def test_names_that_are_not_utf8_are_read_and_labelled_with_a_replacement_character(
    tmp_path: Path,
) -> None:
    folder = os.fsdecode(b"src\x9b")
    write_files(
        tmp_path,
        {
            f"{folder}/plan.py": "x = 1\n",
            f"{folder}/.gitignore": "*.log\n",
            f"{folder}/debug.log": "noise\n",
            os.fsdecode(b"run\xff.py"): "y = 2\n",
        },
    )
    tree = walk_repo(tmp_path, Limits())
    files = {f.path: f for f in tree.files}
    assert set(files) == {"run\ufffd.py", "src\ufffd/.gitignore", "src\ufffd/plan.py"}
    assert files["src\ufffd/plan.py"].text == "x = 1\n"
    assert files["run\ufffd.py"].text == "y = 2\n"
    assert len(tree.digest) == 64


def test_read_regular_works_without_the_posix_open_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows has no O_NOFOLLOW, O_NONBLOCK or O_CLOEXEC: naming them crashed every audit of a
    # folder there. Without O_NOFOLLOW a final link is refused before the open.
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC"):
        monkeypatch.delattr(os, name, raising=False)
    monkeypatch.setattr(tree, "_NOFOLLOW", 0)
    monkeypatch.setattr(tree, "_READ_FLAGS", os.O_RDONLY)
    (tmp_path / "a.txt").write_bytes(b"one\r\ntwo\x1a three")
    assert read_regular(tmp_path / "a.txt", 100) == b"one\r\ntwo\x1a three"
    (tmp_path / "link").symlink_to(tmp_path / "a.txt")
    assert read_regular(tmp_path / "link", 100) is None
