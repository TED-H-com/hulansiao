"""Safe, deterministic inventory of a repository working tree.

The walk never follows a directory symlink, reads a symlinked file only when it resolves to a
regular file inside the root, opens files with O_NOFOLLOW | O_NONBLOCK so a swapped-in FIFO or
link cannot block or redirect the read (on Windows, which has neither flag nor FIFOs in the file
system, a link is refused before the open), and honours the safety limits: files above the
per-file limit and binaries are listed but not read, the total read is capped, and the walk
stops after the file-count limit. Dependency, build and cache directories are pruned by default,
and .gitignore files (root and nested) are applied with git's matching rules. A pattern is
matched in time linear in its length times the path's, however many wildcards it holds, and the
caller's checkpoint runs before each directory so a cancel stops the walk.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from enum import Enum, StrEnum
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
#: The [:name:] classes of git's wildmatch, over ASCII as git's own ctype is.
#: os.open flags for read_regular. O_NOFOLLOW, O_NONBLOCK and O_CLOEXEC are POSIX only (Windows
#: has no FIFOs in the file system and does not let children inherit descriptors); O_BINARY is
#: Windows only, where a descriptor opened without it turns CR LF into LF and stops at Ctrl+Z.
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_READ_FLAGS: Final[int] = (
    os.O_RDONLY
    | _NOFOLLOW
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)
)
_CHAR_CLASSES: Final = {
    "alnum": "0-9A-Za-z",
    "alpha": "A-Za-z",
    "blank": " \\t",
    "cntrl": "\\x00-\\x1f\\x7f",
    "digit": "0-9",
    "graph": "!-~",
    "lower": "a-z",
    "print": " -~",
    "punct": "!-/:-@\\[-`{-~",
    "space": " \\t\\n\\r",
    "upper": "A-Z",
    "xdigit": "0-9A-Fa-f",
}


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
    unreadable_dirs: int = 0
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
        source = _glob_to_regex(line.removeprefix("/"))
        if source is None:
            continue
        try:
            regex = re.compile(source, re.DOTALL)
        except re.error:
            continue
        rules.append(IgnoreRule(base, regex, negate, dir_only, anchored))
    return rules


def _strip_trailing_spaces(line: str) -> str:
    stripped = line.rstrip(" ")
    if stripped.endswith("\\") and len(stripped) < len(line):
        return stripped[:-1] + " "
    return stripped


class _Wild(Enum):
    """The wildcards of a pattern."""

    STAR = "*"  # any run of characters within one name
    DIRS = "**/"  # zero or more whole directories
    REST = "/**"  # everything below, at the end of a pattern


def _glob_to_regex(pattern: str) -> str | None:
    """Regex for one pattern, or None for a pattern git never matches.

    The text between two wildcards is fixed, so each piece can be committed at the first place
    it fits, as git's wildmatch does: `*` never crosses a "/" and `**/` skips whole directories
    only, so an earlier fit never loses a match that a later one would find. Atomic groups make
    the commitment, which keeps a match linear in the pattern's length times the path's; plain
    backtracking grows with the path's length to the power of the number of `*`.
    """
    tokens = _glob_tokens(pattern)
    if tokens is None:
        return None
    rest = bool(tokens) and tokens[-1] is _Wild.REST
    parts: list[list[str | _Wild]] = [[]]
    for token in tokens[:-1] if rest else tokens:
        if token is not _Wild.DIRS:
            parts[-1].append(token)
        elif parts[-1] or len(parts) == 1:  # `**/**/` skips no more than `**/`
            parts.append([])
    out: list[str] = []
    for index, part in enumerate(parts):
        final = index == len(parts) - 1 and not rest
        body = _part_regex(part, final=final)
        if index == 0:
            out.append(body)
        elif final:
            out.append(f"(?:.*/)?{body}")
        else:
            # Skip the fewest directories that let this part fit: the next `**/` takes the rest.
            out.append(f"(?>(?:.*?/)??{body})")
    if rest:
        out.append(".*")
    return "".join(out)


def _part_regex(part: Sequence[str | _Wild], *, final: bool) -> str:
    """Regex for the text between two `**/`: fixed pieces joined by `*`.

    A piece holding a "/" can only fit at one place, and one without it is best taken first,
    so every piece but the end of a final part commits to its first fit.
    """
    pieces = [""]
    for token in part:
        if isinstance(token, str):
            pieces[-1] += token
        else:
            pieces.append("")
    head, *tail = pieces
    if not tail:
        return head
    *middle, last = tail
    committed = "".join(f"(?>[^/]*?{piece})" for piece in middle)
    return head + committed + (f"[^/]*{last}" if final else f"(?>[^/]*?{last})")


def _glob_tokens(pattern: str) -> list[str | _Wild] | None:
    """Split a pattern into one-character regexes and wildcards; None if git never matches it."""
    tokens: list[str | _Wild] = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "*":
            run = i
            while i < len(pattern) and pattern[i] == "*":
                i += 1
            # Two or more stars are special only as a whole name: alone, at the start, or
            # after a "/", and followed by "/" or the end. Any other run is one `*`.
            double = i - run > 1 and (run == 0 or pattern[run - 1] == "/")
            if double and i == len(pattern):
                tokens.append(_Wild.REST)
            elif double and pattern.startswith("/", i):
                tokens.append(_Wild.DIRS)
                i += 1
            elif double and pattern.startswith("\\/", i):
                tokens += [_Wild.STAR, "/", _Wild.DIRS]  # one or more directories
                i += 2
            else:
                tokens.append(_Wild.STAR)
            continue
        if ch == "[":
            bracket = _bracket(pattern, i)
            if bracket is None:
                return None
            regex, i = bracket
            tokens.append(regex)
            continue
        if ch == "?":
            tokens.append("[^/]")
        elif ch == "\\":
            i += 1
            if i == len(pattern):
                return None
            tokens.append(re.escape(pattern[i]))
        else:
            tokens.append(re.escape(ch))
        i += 1
    return tokens


def _bracket(pattern: str, start: int) -> tuple[str, int] | None:
    """Regex for the bracket expression at pattern[start] and the index after it.

    Read as git reads it: "!" or "^" negates, a "]" right after the opening is a member,
    ranges run from the previous character, and [:name:] names a character class. None when
    git rejects the whole pattern: the bracket is not closed or names an unknown class. Like
    `*` and `?`, a bracket never matches "/".
    """
    i = start + 1
    negated = pattern.startswith(("!", "^"), i)
    i += negated
    first = i
    members: list[str] = []
    previous = ""  # the character a following "-" starts a range from
    while True:
        if i >= len(pattern):
            return None
        ch = pattern[i]
        if ch == "]" and i > first:
            break
        if ch == "\\":
            i += 1
            if i >= len(pattern):
                return None
            previous = pattern[i]
            members.append(re.escape(previous))
        elif ch == "-" and previous and i + 1 < len(pattern) and pattern[i + 1] != "]":
            i += 1
            if pattern[i] == "\\":
                i += 1
                if i >= len(pattern):
                    return None
            if previous <= pattern[i]:
                members.append(f"{re.escape(previous)}-{re.escape(pattern[i])}")
            previous = ""
        elif ch == "[" and pattern.startswith(":", i + 1):
            close = pattern.find("]", i + 2)
            if close == -1:
                return None
            if close > i + 2 and pattern[close - 1] == ":":
                members_of = _CHAR_CLASSES.get(pattern[i + 2 : close - 1])
                if members_of is None:
                    return None
                members.append(members_of)
                previous = ""
                i = close
            else:
                members.append(re.escape(ch))
                previous = ch
        else:
            members.append(re.escape(ch))
            previous = ch
        i += 1
    body = "".join(members)  # never empty: the first character is always a member
    return (f"[^/{body}]" if negated else f"(?!/)[{body}]"), i + 1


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


def walk_repo(root: Path, limits: Limits, checkpoint: Callable[[], None] | None = None) -> RepoTree:
    """Inventory every file under root (see module docstring for the safety rules).

    `checkpoint` runs before each directory is listed and raises to stop the walk.
    """
    try:
        base = root.resolve(strict=True)
    except OSError as exc:
        raise InputError(f"cannot open {root}: {exc.strerror or exc}") from exc
    if not base.is_dir():
        raise InputError(f"{root} is not a directory")
    walk = _Walk(base, limits, budget=limits.max_input_bytes)
    unreadable_dirs = 0
    stack: list[tuple[str, tuple[IgnoreRule, ...]]] = [("", ())]
    while stack and not walk.truncated:
        if checkpoint is not None:
            checkpoint()
        rel_dir, inherited = stack.pop()
        rules = inherited + tuple(_dir_rules(base, rel_dir))
        try:
            entries = sorted(os.scandir(base / rel_dir), key=lambda e: e.name)
        except OSError:
            unreadable_dirs += 1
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
        unreadable_dirs=unreadable_dirs,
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
        if not _NOFOLLOW and os.path.islink(path):
            return None
        fd = os.open(path, _READ_FLAGS)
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
