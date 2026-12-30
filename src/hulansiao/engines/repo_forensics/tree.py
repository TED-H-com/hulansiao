"""Safe, deterministic inventory of a repository working tree.

The walk never follows a directory symlink, reads a symlinked file only when it resolves to
a regular file inside the root, opens files with O_NOFOLLOW | O_NONBLOCK so a swapped-in
FIFO or link cannot block or redirect the read, and honours the safety limits: files above
the per-file limit and binaries are listed but not read, the total read is capped, and the
walk stops after the file-count limit. Dependency, build and cache directories are pruned by
default, and .gitignore files (root and nested) are applied with git's matching rules.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cached_property
from pathlib import Path
from typing import Final

from hulansiao.core.errors import InputError
from hulansiao.core.limits import Limits
from hulansiao.core.models import valid_unicode

DEFAULT_IGNORED_DIRS: Final = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "bower_components",
        "jspm_packages",
        ".venv",
        "venv",
        "virtualenv",
        "site-packages",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".hypothesis",
        ".tox",
        ".nox",
        ".eggs",
        "dist",
        "build",
        "vendor",
        "third_party",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".turbo",
        ".parcel-cache",
        ".cache",
        "coverage",
        "htmlcov",
        ".gradle",
        "target",
        ".idea",
    }
)
BINARY_SUFFIXES: Final = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".icns", ".tif", ".tiff",
        ".psd", ".pdf", ".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".jar", ".war",
        ".whl", ".egg", ".so", ".dll", ".dylib", ".exe", ".bin", ".o", ".a", ".lib", ".pyc",
        ".pyo", ".class", ".wasm", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4",
        ".mov", ".avi", ".webm", ".wav", ".flac", ".ogg", ".mkv", ".sqlite", ".sqlite3",
        ".db", ".pkl", ".pickle", ".npy", ".npz", ".pt", ".pth", ".onnx", ".h5", ".parquet",
        ".safetensors", ".ckpt", ".pb", ".tflite", ".xlsx", ".xls", ".docx", ".pptx", ".key",
    }
)  # fmt: skip
SNIFF_BYTES: Final = 8192
GITIGNORE_MAX_BYTES: Final = 256 * 1024


class SkipReason(StrEnum):
    BINARY = "binary"
    SIZE_LIMIT = "size-limit"
    READ_BUDGET = "read-budget"
    SYMLINK_OUTSIDE = "symlink-outside-root"
    SYMLINK_DIRECTORY = "symlink-to-directory"
    SPECIAL = "not-a-regular-file"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class RepoFile:
    """One file of the inventory. `data` is None when the file was listed but not read."""

    path: str
    size: int
    data: bytes | None = None
    skipped: SkipReason | None = None
    symlink: bool = False

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def suffix(self) -> str:
        name = self.name
        dot = name.rfind(".")
        return name[dot:].lower() if dot > 0 else ""

    @property
    def directory(self) -> str:
        return self.path.rsplit("/", 1)[0] if "/" in self.path else ""

    @cached_property
    def text(self) -> str:
        return "" if self.data is None else self.data.decode("utf-8", errors="replace")

    @cached_property
    def lines(self) -> tuple[str, ...]:
        """Lines split on "\\n" only, so numbering matches git and tree-sitter rows."""
        return tuple(line.removesuffix("\r") for line in self.text.split("\n"))

    @property
    def line_count(self) -> int:
        """Lines a reader sees: the empty string after a final newline is not a line."""
        lines = self.lines
        if len(lines) > 1 and not lines[-1]:
            return len(lines) - 1
        return len(lines)


@dataclass(frozen=True)
class RepoTree:
    root: Path
    files: tuple[RepoFile, ...]
    pruned: tuple[str, ...] = ()
    truncated: bool = False
    digest: str = ""
    total_bytes: int = 0
    _index: dict[str, RepoFile] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._index.update({f.path: f for f in self.files})

    def get(self, path: str) -> RepoFile | None:
        return self._index.get(path)

    def readable(self) -> Iterator[RepoFile]:
        return (f for f in self.files if f.data is not None)

    def top_level(self) -> tuple[str, ...]:
        """Root entries: files, then directories with a trailing slash (pruned ones included)."""
        names = {f.path for f in self.files if "/" not in f.path}
        dirs = {f.path.split("/", 1)[0] + "/" for f in self.files if "/" in f.path}
        dirs |= {p + "/" for p in self.pruned if "/" not in p}
        return tuple(sorted(names | dirs, key=str.lower))

    @property
    def skipped(self) -> tuple[RepoFile, ...]:
        return tuple(f for f in self.files if f.skipped is not None)


# --------------------------------------------------------------------------- .gitignore


@dataclass(frozen=True)
class IgnoreRule:
    base: str
    regex: re.Pattern[str]
    negate: bool
    dir_only: bool
    anchored: bool


def parse_gitignore(text: str, base: str = "") -> list[IgnoreRule]:
    """Compile .gitignore lines (git's pattern format) scoped to the directory `base`."""
    rules: list[IgnoreRule] = []
    for raw in text.splitlines():
        line = _strip_trailing_spaces(raw)
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        if negate or line.startswith(("\\!", "\\#")):
            line = line[1:]
        dir_only = line.endswith("/")
        line = line.rstrip("/")
        if not line:
            continue
        anchored = "/" in line
        line = line.removeprefix("/")
        try:
            regex = re.compile(_glob_to_regex(line), re.DOTALL)
        except re.error:
            continue
        rules.append(IgnoreRule(base, regex, negate, dir_only, anchored))
    return rules


def _strip_trailing_spaces(line: str) -> str:
    stripped = line.rstrip(" ")
    if stripped.endswith("\\") and len(stripped) < len(line):
        return stripped[:-1] + " "
    return stripped


def _glob_to_regex(pattern: str) -> str:
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        if pattern.startswith("**/", i) and (i == 0 or pattern[i - 1] == "/"):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i) and i + 2 == n and (i == 0 or pattern[i - 1] == "/"):
            out.append(".*")
            i += 2
            continue
        ch = pattern[i]
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "\\" and i + 1 < n:
            i += 1
            out.append(re.escape(pattern[i]))
        elif ch == "[":
            end = pattern.find("]", i + 2 if pattern[i + 1 : i + 2] in ("!", "^") else i + 1)
            if end == -1:
                out.append(re.escape(ch))
            else:
                body = pattern[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = end
        else:
            out.append(re.escape(ch))
        i += 1
    return "".join(out)


def is_ignored(rules: Sequence[IgnoreRule], path: str, *, is_dir: bool) -> bool:
    """Git semantics: the last matching rule wins; negation re-includes."""
    ignored = False
    for rule in rules:
        if rule.dir_only and not is_dir:
            continue
        if rule.base:
            if not path.startswith(rule.base + "/"):
                continue
            sub = path[len(rule.base) + 1 :]
        else:
            sub = path
        target = sub if rule.anchored else sub.rsplit("/", 1)[-1]
        if rule.regex.fullmatch(target):
            ignored = not rule.negate
    return ignored


# --------------------------------------------------------------------------- walk


@dataclass
class _Walk:
    root: Path
    limits: Limits
    files: list[RepoFile] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    budget: int = 0
    truncated: bool = False


def walk_repo(root: Path, limits: Limits) -> RepoTree:
    """Inventory every file under root (see module docstring for the safety rules)."""
    try:
        base = root.resolve(strict=True)
    except OSError as exc:
        raise InputError(f"cannot open {root}: {exc.strerror or exc}") from exc
    if not base.is_dir():
        raise InputError(f"{root} is not a directory")
    walk = _Walk(base, limits, budget=limits.max_input_bytes)
    stack: list[tuple[str, tuple[IgnoreRule, ...]]] = [("", ())]
    while stack and not walk.truncated:
        rel_dir, inherited = stack.pop()
        rules = inherited + tuple(_dir_rules(base, rel_dir))
        try:
            entries = sorted(os.scandir(base / rel_dir), key=lambda e: e.name)
        except OSError:
            continue
        subdirs: list[str] = []
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            # `rel` opens the file; `label` names it in reports. A name that is not UTF-8 holds
            # lone surrogates, which no report can encode, so the label shows U+FFFD instead.
            label = valid_unicode(rel)
            if entry.is_dir(follow_symlinks=False):
                if (
                    entry.name in DEFAULT_IGNORED_DIRS
                    or entry.name.endswith(".egg-info")
                    or is_ignored(rules, label, is_dir=True)
                ):
                    walk.pruned.append(label)
                else:
                    subdirs.append(rel)
                continue
            if entry.name == ".git" or is_ignored(rules, label, is_dir=False):
                continue
            if len(walk.files) >= limits.repo_max_files:
                walk.truncated = True
                break
            walk.files.append(_inventory(walk, entry, label))
        stack.extend((sub, rules) for sub in reversed(subdirs))
    files = tuple(sorted(walk.files, key=lambda f: f.path))
    return RepoTree(
        root=base,
        files=files,
        pruned=tuple(sorted(walk.pruned)),
        truncated=walk.truncated,
        digest=_digest(files),
        total_bytes=sum(f.size for f in files),
    )


def _dir_rules(base: Path, rel_dir: str) -> list[IgnoreRule]:
    path = base / rel_dir / ".gitignore"
    try:
        info = os.lstat(path)
    except OSError:
        return []
    if not stat.S_ISREG(info.st_mode) or info.st_size > GITIGNORE_MAX_BYTES:
        return []
    data = read_regular(path, GITIGNORE_MAX_BYTES)
    if data is None:
        return []
    return parse_gitignore(data.decode("utf-8", "replace"), valid_unicode(rel_dir))


def _inventory(walk: _Walk, entry: os.DirEntry[str], rel: str) -> RepoFile:
    path = Path(entry.path)
    if entry.is_symlink():
        try:
            real = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return RepoFile(rel, 0, skipped=SkipReason.SYMLINK_OUTSIDE, symlink=True)
        if not real.is_relative_to(walk.root):
            return RepoFile(rel, 0, skipped=SkipReason.SYMLINK_OUTSIDE, symlink=True)
        if real.is_dir():
            return RepoFile(rel, 0, skipped=SkipReason.SYMLINK_DIRECTORY, symlink=True)
        return _read_file(walk, real, rel, symlink=True)
    return _read_file(walk, path, rel, symlink=False)


def _read_file(walk: _Walk, path: Path, rel: str, *, symlink: bool) -> RepoFile:
    try:
        info = os.lstat(path)
    except OSError:
        return RepoFile(rel, 0, skipped=SkipReason.UNREADABLE, symlink=symlink)
    if not stat.S_ISREG(info.st_mode):
        return RepoFile(rel, 0, skipped=SkipReason.SPECIAL, symlink=symlink)
    size = info.st_size
    suffix = path.suffix.lower()
    if suffix in BINARY_SUFFIXES:
        return RepoFile(rel, size, skipped=SkipReason.BINARY, symlink=symlink)
    if size > walk.limits.repo_max_file_bytes:
        return RepoFile(rel, size, skipped=SkipReason.SIZE_LIMIT, symlink=symlink)
    if size > walk.budget:
        return RepoFile(rel, size, skipped=SkipReason.READ_BUDGET, symlink=symlink)
    data = read_regular(path, walk.limits.repo_max_file_bytes)
    if data is None:
        return RepoFile(rel, size, skipped=SkipReason.UNREADABLE, symlink=symlink)
    walk.budget -= len(data)
    if b"\0" in data[:SNIFF_BYTES] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return RepoFile(rel, len(data), skipped=SkipReason.BINARY, symlink=symlink)
    return RepoFile(rel, len(data), data=data, symlink=symlink)


def read_regular(path: Path, limit: int) -> bytes | None:
    """Read a regular file without following a final symlink or blocking on a FIFO."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        return None if len(data) > limit else data
    except OSError:
        return None
    finally:
        os.close(fd)


def _digest(files: Sequence[RepoFile]) -> str:
    """Content fingerprint of the inventory: path, size and content hash of every file."""
    hasher = hashlib.sha256()
    for item in files:
        content = hashlib.sha256(item.data).hexdigest() if item.data is not None else "-"
        reason = item.skipped.value if item.skipped is not None else ""
        hasher.update(f"{item.path}\0{item.size}\0{content}\0{reason}\n".encode())
    return hasher.hexdigest()
