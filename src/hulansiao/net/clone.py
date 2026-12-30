"""GitCloner: the RepoCloner adapter. Shallow https clones of public repositories, nothing else.

Every rule below is enforced before or around the git process:

* https only. file://, ssh://, git://, ext:: transports, scp-style ``host:path`` and local
  paths are rejected, and so are credentials, ports, query strings and odd path segments.
* Host allowlist: github.com, gitlab.com, bitbucket.org and codeberg.org, plus hosts the
  operator adds explicitly. ``www.`` is folded into the bare host because redirects are off.
* The host must resolve to public unicast addresses only (no private, loopback, link-local,
  CGNAT, multicast or IPv4-embedding IPv6 forms of those), and curl is pinned to exactly the
  checked addresses through ``http.curloptResolve``, so DNS cannot change between the check
  and the connection.
* git runs with every transport except https disabled, hooks pointed at /dev/null, symlinks
  checked out as plain files, no fsmonitor, no submodules, no redirects, no system or global
  config, no credential prompts, a scrubbed environment with an empty HOME (no ~/.netrc),
  and a wall-clock deadline.
* git never outlives the audit that started it. Each git command runs in a session of its
  own, and its whole process group (git-remote-https included) is killed when the deadline
  passes, within CANCEL_POLL_S of the audit's cancel (the user's, or the audit's time limit),
  on any exception, Ctrl+C and SystemExit included, and, for a command still running on
  another thread, when the interpreter exits.
* Blobs above the per-file limit are never downloaded: the clone is partial
  (``--filter=blob:limit=<n>``) and unchecked out, the missing blobs are excluded through a
  sparse-checkout file, and only then is the tree checked out with lazy fetching disabled.
* The clone size limit holds while git runs, not only at the end. git is stopped within
  CANCEL_POLL_S of the clone directory passing the limit, download included. Before the
  checkout, the files and the directories at HEAD are counted against the file limit, and
  what the checkout would write (each downloaded blob once for every path that uses it) is
  added to what the download wrote; the checkout then writes exactly those bytes, with no
  line-ending, ident, filter or encoding conversion. A clone that fails any check is removed.
"""

from __future__ import annotations

import atexit
import contextlib
import ipaddress
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Final, Protocol
from urllib.parse import urlsplit

from hulansiao.core.errors import (
    BlockedDestinationError,
    InputError,
    LimitExceededError,
    NetworkError,
    OptionalDependencyError,
)
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.ports import CancelToken
from hulansiao.net.deadline import CANCEL_POLL_S, Cancellable

DEFAULT_HOSTS: Final = frozenset({"github.com", "gitlab.com", "bitbucket.org", "codeberg.org"})

#: Hosts whose repository is always the first two path segments (the rest is web UI).
_TWO_SEGMENT_HOSTS: Final = frozenset({"github.com", "bitbucket.org", "codeberg.org"})
_SEGMENT: Final = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")
_LABEL: Final = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOSTNAME: Final = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})+$")
_MAX_URL: Final = 2048
_NAT64: Final = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL: Final = ipaddress.IPv6Network("64:ff9b:1::/48")

#: `-c` settings applied to every git invocation (clone and the local follow-up commands).
HARDENING: Final[tuple[str, ...]] = (
    "protocol.allow=never",
    "protocol.https.allow=always",
    "core.hooksPath=/dev/null",
    "core.symlinks=false",
    "core.fsmonitor=false",
    "submodule.recurse=false",
    "http.followRedirects=false",
    "transfer.fsckObjects=true",
    "credential.helper=",
    "core.askPass=/bin/false",
    "core.sshCommand=/bin/false",
)
#: Environment variables passed through to git (network setup only; everything else is dropped).
_PASSTHROUGH: Final = (
    "PATH",
    "TMPDIR",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTPS_PROXY",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
)
_AUTH_HINTS: Final = (
    "repository not found",
    "could not read username",
    "authentication failed",
    "terminal prompts disabled",
    "access denied",
    "not found",
)
#: The end of git's error output that is kept: git says last what failed, and a server must
#: not be able to fill memory with progress or "remote:" lines.
_STDERR_KEPT: Final = 64 * 1024
_READ_CHUNK: Final = 64 * 1024
#: Bytes allowed per entry, on average, when git lists the tree at HEAD (`ls-tree`) and the
#: downloaded objects (`cat-file`): with the file limit, they bound how much of a listing of a
#: hostile tree is read. A path takes up most of a tree entry; an object line is about 50.
_TREE_ENTRY_BYTES: Final = 1024
_OBJECT_LINE_BYTES: Final = 128
#: $GIT_DIR/info/attributes for the checkout. It outranks the repository's own .gitattributes,
#: so files are written as committed (and as measured): no line-ending, ident, filter or
#: working-tree-encoding conversion, each of which can make a file larger than its blob.
_AS_COMMITTED: Final = b"* -text -ident -filter -working-tree-encoding\n"
_SMALLER: Final = "Clone it yourself and audit a smaller directory."
#: Process groups of the git commands running now; see _kill_running.
_RUNNING: set[int] = set()
_RUNNING_LOCK: Final = threading.Lock()


class GitRunner(Protocol):
    """Runs one git command, as run_git does; tests substitute a runner that points git at a
    local bare repository."""

    def __call__(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        timeout: float,
        cwd: Path | None = None,
        cancel: Cancellable | None = None,
        max_output: int | None = None,
    ) -> subprocess.CompletedProcess[bytes]: ...


class OutputLimitError(subprocess.SubprocessError):
    """git wrote more than `limit` bytes to its standard output, and was stopped."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"git wrote more than {limit} bytes of output")
        self.limit = limit


Resolver = Callable[[str], Sequence[str]]


@dataclass(frozen=True)
class RepoUrl:
    """A validated clone URL: always ``https://<host>/<path>``."""

    url: str
    host: str
    path: str


def run_git(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    timeout: float,
    cwd: Path | None = None,
    cancel: Cancellable | None = None,
    max_output: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run git in a session of its own, so that stopping it stops git-remote-https too.

    Threads drain git's output while this thread waits for git in CANCEL_POLL_S slices. The
    whole process group is killed once `timeout` has passed (TimeoutExpired), once `cancel`
    raises (its error), once standard output passes `max_output` bytes (OutputLimitError),
    and on any other exception, KeyboardInterrupt and SystemExit included: the terminal's
    Ctrl+C never reaches a process in another session.
    """
    if cancel is not None:
        cancel.raise_if_cancelled()
    proc = subprocess.Popen(
        list(argv),
        cwd=cwd,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    with _RUNNING_LOCK:
        _RUNNING.add(proc.pid)
    try:
        out = _Drain(proc.stdout, limit=max_output)
        err = _Drain(proc.stderr, keep_last=_STDERR_KEPT)
        _wait(proc, (out, err), timeout=timeout, cancel=cancel)
    except BaseException:
        _kill_group(proc.pid)
        proc.wait()
        raise
    else:
        return subprocess.CompletedProcess(list(argv), proc.returncode, out.data(), err.data())
    finally:
        with _RUNNING_LOCK:
            _RUNNING.discard(proc.pid)


def _wait(
    proc: subprocess.Popen[bytes],
    pipes: Sequence[_Drain],
    *,
    timeout: float,
    cancel: Cancellable | None,
) -> None:
    """Return once git has exited and its output is read; check the output read so far,
    `cancel` and the time left before every slice."""
    end = time.monotonic() + timeout
    while True:
        for pipe in pipes:
            pipe.check()
        exited = proc.poll() is not None
        reading = [pipe for pipe in pipes if pipe.reading]
        if exited and not reading:
            return
        if cancel is not None:
            cancel.raise_if_cancelled()
        left = end - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        step = min(left, CANCEL_POLL_S)
        if exited:
            reading[0].join(step)
        else:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(step)


class _Drain:
    """Reads one of git's output pipes on a thread of its own, so git never stalls on a full
    pipe while run_git waits. keep_last: keep only about that many of the last bytes. limit:
    stop reading, and close the pipe, once more than that many bytes have arrived."""

    def __init__(
        self, stream: IO[bytes] | None, *, keep_last: int | None = None, limit: int | None = None
    ) -> None:
        self._keep_last = keep_last
        self._limit = limit
        self._passed: int | None = None  # the limit, once the output has passed it
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self._thread = threading.Thread(
            target=self._read, args=(stream,), name="hulansiao-git-output", daemon=True
        )
        self._thread.start()

    @property
    def reading(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)

    def check(self) -> None:
        """Raise OutputLimitError once the output has passed the limit."""
        if self._passed is not None:
            raise OutputLimitError(self._passed)

    def data(self) -> bytes:
        data = b"".join(self._chunks)
        return data if self._keep_last is None else data[-self._keep_last :]

    def _read(self, stream: IO[bytes] | None) -> None:
        if stream is None:  # no pipe: nothing to read
            return
        with stream:
            while chunk := os.read(stream.fileno(), _READ_CHUNK):
                self._chunks.append(chunk)
                self._size += len(chunk)
                if self._limit is not None and self._size > self._limit:
                    self._passed = self._limit
                    return
                keep = self._keep_last
                while keep is not None and self._size - len(self._chunks[0]) >= keep:
                    self._size -= len(self._chunks.popleft())


def _kill_running() -> None:
    """Kill the git commands still running when the interpreter exits. They run on threads
    that never get to stop them: the daemon worker threads of a server that is shutting down
    (MCP over stdio), for one."""
    with _RUNNING_LOCK:
        groups = sorted(_RUNNING)
    for group in groups:
        _kill_group(group)


atexit.register(_kill_running)
# A forked child must not kill its parent's git commands when it exits.
os.register_at_fork(after_in_child=_RUNNING.clear)


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return


def resolve_host(host: str) -> list[str]:
    """All addresses the system resolver returns for host:443."""
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def parse_repo_url(raw: str, allowed_hosts: Collection[str]) -> RepoUrl:
    """Validate a user-supplied repository URL against the clone policy."""
    value = raw.strip()
    if not value or len(value) > _MAX_URL:
        raise InputError("repository URL is empty or too long")
    if any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in value):
        raise InputError("repository URL contains spaces or control characters")
    lowered = value.lower()
    if not lowered.startswith("https://"):
        raise BlockedDestinationError(
            f"only https repository URLs are cloned, not {_scheme_of(value)}",
            hint="Use the https URL shown on the repository page, e.g. https://github.com/owner/repo.",
        )
    parts = urlsplit(value)
    if parts.username is not None or parts.password is not None:
        raise BlockedDestinationError(
            "repository URLs with credentials are not cloned",
            hint="Remove the user name and token; only public repositories are audited.",
        )
    try:
        port = parts.port
    except ValueError as exc:
        raise InputError(f"repository URL has an invalid port: {value}") from exc
    if port not in (None, 443):
        raise BlockedDestinationError(f"repository URL uses a non-standard port ({port})")
    host = (parts.hostname or "").rstrip(".").lower()
    if not _HOSTNAME.match(host):
        raise InputError(f"repository URL has no valid host name: {value}")
    allowed = {h.lower() for h in allowed_hosts}
    if host not in allowed and host.removeprefix("www.") in allowed:
        host = host.removeprefix("www.")
    if host not in allowed:
        raise BlockedDestinationError(
            f"{host} is not an allowed git host",
            hint=f"Allowed hosts: {', '.join(sorted(allowed))}. Add other hosts explicitly.",
        )
    segments = _repo_segments(host, parts.path)
    path = "/".join(segments)
    return RepoUrl(url=f"https://{host}/{path}", host=host, path=path)


def _scheme_of(value: str) -> str:
    head = value.split(":", 1)[0] if ":" in value else ""
    if not head or "/" in head or "@" in head or len(head) > 12:
        return "local paths or scp-style addresses"
    return f"{head}:"


def _repo_segments(host: str, raw_path: str) -> list[str]:
    segments = [s for s in raw_path.split("/") if s]
    if host in _TWO_SEGMENT_HOSTS:
        segments = segments[:2]
    elif "-" in segments:
        segments = segments[: segments.index("-")]
    if segments:
        last = segments[-1]
        segments[-1] = last[:-4] if last.lower().endswith(".git") else last
    if len(segments) < 2:
        raise InputError(
            f"repository URL must name an owner and a repository: https://{host}{raw_path}",
            hint="Example: https://github.com/owner/repo",
        )
    for segment in segments:
        if not _SEGMENT.match(segment) or segment in {".", ".."} or ".." in segment:
            raise InputError(f"repository URL has an unsupported path segment: {segment!r}")
    return segments


def is_public_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True only for globally routable unicast addresses, unwrapping IPv4-in-IPv6 forms."""
    if isinstance(ip, ipaddress.IPv6Address):
        embedded: list[ipaddress.IPv4Address] = []
        if ip.ipv4_mapped is not None:
            embedded.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            embedded.append(ip.sixtofour)
        if ip.teredo is not None:
            embedded.extend(ip.teredo)
        if ip in _NAT64 or ip in _NAT64_LOCAL:
            embedded.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if embedded:
            return all(is_public_address(inner) for inner in embedded)
    return bool(
        ip.is_global
        and not ip.is_multicast
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def resolve_public(host: str, resolver: Resolver) -> tuple[str, ...]:
    """Resolve host and require every answer to be a public address."""
    try:
        answers = list(resolver(host))
    except (OSError, UnicodeError) as exc:
        raise NetworkError(
            f"cannot resolve {host}", hint="Check the network connection and the URL."
        ) from exc
    if not answers:
        raise NetworkError(f"cannot resolve {host}: no addresses")
    addresses: list[str] = []
    for answer in answers:
        try:
            ip = ipaddress.ip_address(answer.split("%", 1)[0])
        except ValueError as exc:
            raise NetworkError(f"resolver returned an invalid address for {host}") from exc
        if not is_public_address(ip):
            raise BlockedDestinationError(
                f"{host} resolves to a non-public address ({ip})",
                hint="Repositories are only cloned from public internet hosts.",
            )
        addresses.append(str(ip))
    return tuple(sorted(set(addresses)))


def _pin(host: str, addresses: Iterable[str]) -> str:
    rendered = [f"[{a}]" if ":" in a else a for a in addresses]
    return f"http.curloptResolve={host}:443:{','.join(rendered)}"


def _sparse_pattern(path: str) -> str:
    """A gitignore-syntax pattern that matches exactly this repository path."""
    if "\n" in path or "\r" in path:
        raise LimitExceededError(
            "the repository has an oversized file whose name contains a line break",
            hint="Clone it yourself and pass the directory instead.",
        )
    escaped = re.sub(r"([\\*?\[\]!#])", r"\\\1", path)
    stripped = escaped.rstrip(" ")
    escaped = stripped + "\\ " * (len(escaped) - len(stripped))
    return f"!/{escaped}"


def _bytes_under(folder: Path, limit: int) -> int:
    """The bytes in the files under folder, counted until they pass limit. git moves its
    temporary files into place while they are counted: a file that has gone counts as empty,
    and a file under two names at once (linked, then unlinked) counts once."""
    total = 0
    linked: set[tuple[int, int]] = set()
    for parent, _dirs, names in os.walk(folder):
        for name in names:
            try:
                info = os.lstat(os.path.join(parent, name))
            except FileNotFoundError:
                continue
            if info.st_nlink > 1:
                if (info.st_dev, info.st_ino) in linked:
                    continue
                linked.add((info.st_dev, info.st_ino))
            total += info.st_size
            if total > limit:
                return total
    return total


def _too_large(limit: int) -> LimitExceededError:
    return LimitExceededError(f"the cloned repository is larger than {limit} bytes", hint=_SMALLER)


class _SizeWatch:
    """What run_git checks before every slice of a clone's git commands: the audit's cancel,
    then the bytes under the clone directory. git is stopped once they pass the clone size
    limit, rather than when a download or a checkout that keeps growing ends."""

    def __init__(self, cancel: Cancellable | None, folder: Path, limit: int) -> None:
        self._cancel = cancel
        self._folder = folder
        self._limit = limit

    def raise_if_cancelled(self) -> None:
        if self._cancel is not None:
            self._cancel.raise_if_cancelled()
        if _bytes_under(self._folder, self._limit) > self._limit:
            raise _too_large(self._limit)


class GitCloner:
    """RepoCloner implementation: hardened, shallow, size-bounded https clones."""

    def __init__(
        self,
        *,
        limits: Limits = DEFAULT_LIMITS,
        extra_hosts: Iterable[str] = (),
        resolver: Resolver = resolve_host,
        runner: GitRunner = run_git,
        git: str = "git",
    ) -> None:
        self.limits = limits
        self.hosts = DEFAULT_HOSTS | {
            h.strip().lower().rstrip(".") for h in extra_hosts if h.strip()
        }
        self._resolver = resolver
        self._runner = runner
        self._git = git

    def clone(self, url: str, dest: Path, *, cancel: CancelToken | None = None) -> Path:
        """Clone url into dest. Once `cancel` is cancelled, git is stopped and its error
        (AuditCancelledError) raised; dest is removed whenever the clone fails."""
        repo = parse_repo_url(url, self.hosts)
        addresses = resolve_public(repo.host, self._resolver)
        if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
            raise InputError(f"clone destination {dest} already exists and is not empty")
        deadline = time.monotonic() + self.limits.clone_timeout_s
        watch = _SizeWatch(cancel, dest, self.limits.clone_max_bytes)
        with tempfile.TemporaryDirectory(prefix="hulansiao-git-home-") as home:
            env = self._env(Path(home))
            try:
                self._git_run(
                    [
                        "-c",
                        _pin(repo.host, addresses),
                        "clone",
                        "--depth",
                        "1",
                        "--single-branch",
                        "--no-tags",
                        "--no-checkout",
                        f"--filter=blob:limit={self.limits.repo_max_file_bytes}",
                        "--template=",
                        "--",
                        repo.url,
                        str(dest),
                    ],
                    env=env,
                    deadline=deadline,
                    cancel=watch,
                    action=f"git clone {repo.url}",
                )
                self._checkout_small_blobs(dest, env=env, deadline=deadline, cancel=watch)
                self._enforce_size(dest)
            except BaseException:
                shutil.rmtree(dest, ignore_errors=True)
                raise
        return dest

    # ------------------------------------------------------------------ steps

    def _checkout_small_blobs(
        self, dest: Path, *, env: Mapping[str, str], deadline: float, cancel: Cancellable | None
    ) -> None:
        patterns = self._measure_checkout(dest, env=env, deadline=deadline, cancel=cancel)
        info = dest / ".git" / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "attributes").write_bytes(_AS_COMMITTED)
        if patterns:
            body = "\n".join(["/*", *sorted(patterns)]) + "\n"
            (info / "sparse-checkout").write_bytes(os.fsencode(body))
        self._git_run(
            [
                "-c",
                f"core.sparseCheckout={'true' if patterns else 'false'}",
                "-C",
                str(dest),
                "read-tree",
                "-mu",
                "HEAD",
            ],
            env=env,
            deadline=deadline,
            cancel=cancel,
            action="check out the repository",
        )

    def _measure_checkout(
        self, dest: Path, *, env: Mapping[str, str], deadline: float, cancel: Cancellable | None
    ) -> list[str]:
        """Refuse the clone when its checkout would pass the limits. Otherwise return the
        sparse-checkout patterns that leave out the blobs the filter did not download.

        The checkout would add each downloaded blob, once for every path that uses it, to
        what the download wrote; the files and directories at HEAD count against the file
        limit, which also bounds how much of git's listings is read."""
        limits = self.limits
        total = _bytes_under(dest, limits.clone_max_bytes)
        if total > limits.clone_max_bytes:
            raise _too_large(limits.clone_max_bytes)
        entries = 2 * limits.repo_max_files + 2  # files, directories, root tree and commit
        tree = self._git_run(
            ["-C", str(dest), "ls-tree", "-r", "-t", "-z", "HEAD"],
            env=env,
            deadline=deadline,
            cancel=cancel,
            action="list the files at HEAD",
            max_output=entries * _TREE_ENTRY_BYTES,
        )
        files = directories = 0
        blobs: list[tuple[bytes, bytes]] = []
        for record in tree.stdout.split(b"\0"):
            meta, _, raw_path = record.partition(b"\t")
            fields = meta.split()
            if len(fields) != 3:
                continue
            if fields[1] == b"tree":
                directories += 1
                continue
            files += 1  # blobs and submodule entries alike take an index entry
            if fields[1] == b"blob":
                blobs.append((fields[2], raw_path))
        for count, kind in ((files, "files"), (directories, "directories")):
            if count > limits.repo_max_files:
                raise LimitExceededError(
                    f"the repository has more than {limits.repo_max_files} {kind} at HEAD",
                    hint=_SMALLER,
                )
        objects = self._git_run(
            [
                "-C",
                str(dest),
                "cat-file",
                "--batch-all-objects",
                "--unordered",
                "--batch-check=%(objectname) %(objectsize)",
            ],
            env=env,
            deadline=deadline,
            cancel=cancel,
            action="list the downloaded objects",
            max_output=entries * _OBJECT_LINE_BYTES,
        )
        sizes: dict[bytes, int] = {}
        for line in objects.stdout.splitlines():
            oid, _, number = line.partition(b" ")
            if number.isdigit():
                sizes[oid] = int(number)
        patterns: list[str] = []
        for oid, raw_path in blobs:
            size = sizes.get(oid)
            if size is None:  # left out by the filter: above the per-file limit
                patterns.append(_sparse_pattern(os.fsdecode(raw_path)))
                continue
            total += size
            if total > limits.clone_max_bytes:
                raise _too_large(limits.clone_max_bytes)
        return patterns

    def _enforce_size(self, dest: Path) -> None:
        limit = self.limits.clone_max_bytes
        if _bytes_under(dest, limit) > limit:
            raise _too_large(limit)

    # ------------------------------------------------------------------ plumbing

    def _env(self, home: Path) -> dict[str, str]:
        env = {key: os.environ[key] for key in _PASSTHROUGH if key in os.environ}
        env.setdefault("PATH", os.defpath)
        env.update(
            {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(home),
                "LC_ALL": "C",
                "LANG": "C",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_ASKPASS": "/bin/false",
                "SSH_ASKPASS": "/bin/false",
                "GCM_INTERACTIVE": "never",
                "GIT_ALLOW_PROTOCOL": "https",
                "GIT_PROTOCOL_FROM_USER": "0",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_OPTIONAL_LOCKS": "0",
            }
        )
        return env

    def _git_run(
        self,
        args: Sequence[str],
        *,
        env: Mapping[str, str],
        deadline: float,
        cancel: Cancellable | None,
        action: str,
        max_output: int | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        if cancel is not None:
            cancel.raise_if_cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise NetworkError(
                f"{action} timed out after {self.limits.clone_timeout_s:.0f} s",
                hint="The repository may be very large; clone it yourself and pass the directory.",
            )
        argv = [self._git, "--no-pager"]
        for setting in HARDENING:
            argv += ["-c", setting]
        argv += list(args)
        try:
            result = self._runner(
                argv, env=env, timeout=remaining, cancel=cancel, max_output=max_output
            )
        except FileNotFoundError as exc:
            raise OptionalDependencyError(
                "git is not installed", hint="Install git to audit repositories by URL."
            ) from exc
        except OutputLimitError as exc:
            raise LimitExceededError(
                f"the repository is too large to {action}: the list is longer than "
                f"{exc.limit} bytes",
                hint=_SMALLER,
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise NetworkError(
                f"{action} timed out after {self.limits.clone_timeout_s:.0f} s",
                hint="The repository may be very large; clone it yourself and pass the directory.",
            ) from exc
        if result.returncode != 0:
            raise _clone_error(action, result.stderr)
        return result


def _clone_error(action: str, stderr: bytes) -> NetworkError:
    text = stderr.decode("utf-8", "replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    detail = re.sub(r"[\x00-\x1f\x7f]", " ", lines[-1] if lines else "no error output")[:300]
    lowered = text.lower()
    if "redirect" in lowered:
        return NetworkError(
            f"{action} failed: the server answered with a redirect",
            hint="The repository may have moved; use its current URL.",
        )
    if any(marker in lowered for marker in _AUTH_HINTS):
        return NetworkError(
            f"{action} failed: repository not found or not public",
            hint="Check the URL. Private repositories are not cloned; clone it yourself and "
            "pass the directory.",
        )
    return NetworkError(f"{action} failed: {detail}")
