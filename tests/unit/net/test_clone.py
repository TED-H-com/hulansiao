"""GitCloner: URL policy, public-address check, hardened git invocation and size limits.

Clones run against a local bare repository. The https URL is validated by the real policy
first; only then does the test runner below hand git a file:// URL. That override exists in
this test module only and is never reachable from user input.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from hulansiao.core.errors import (
    AuditCancelledError,
    BlockedDestinationError,
    InputError,
    LimitExceededError,
    NetworkError,
    OptionalDependencyError,
)
from hulansiao.core.limits import Limits
from hulansiao.core.ports import CancelToken
from hulansiao.core.processes import OutputLimitError
from hulansiao.net.clone import (
    DEFAULT_HOSTS,
    HARDENING,
    GitCloner,
    _SizeWatch,
    is_public_address,
    parse_repo_url,
    resolve_public,
    run_git,
)
from hulansiao.net.deadline import Cancellable
from hulansiao_testkit.git_hosts import wait_until
from hulansiao_testkit.repos import bare_clone, git_available, make_repo

URL = "https://github.com/brambleford/ozzlewick"
PUBLIC = "8.8.8.8"
needs_git = pytest.mark.skipif(not git_available(), reason="git is not installed")


def public_resolver(host: str) -> list[str]:
    assert host == "github.com"
    return [PUBLIC]


class LocalRemote:
    """Test-only runner: serve the validated https URL from a local bare repository."""

    def __init__(self, url: str, bare: Path) -> None:
        self.url = url
        self.bare = bare
        self.calls: list[tuple[list[str], dict[str, str]]] = []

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
        self.calls.append((list(argv), dict(env)))
        local = [
            self.bare.as_uri()
            if arg == self.url
            else "protocol.file.allow=always"
            if arg == "protocol.https.allow=always"
            else arg
            for arg in argv
        ]
        return run_git(
            local,
            env={**env, "GIT_ALLOW_PROTOCOL": "file"},
            timeout=timeout,
            cwd=cwd,
            cancel=cancel,
            max_output=max_output,
        )


class Scripted:
    """Runner that answers every git call with one canned result (or raises)."""

    def __init__(self, returncode: int = 0, stderr: bytes = b"", error: Exception | None = None):
        self.returncode = returncode
        self.stderr = stderr
        self.error = error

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
        del env, timeout, cwd, cancel, max_output
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(list(argv), self.returncode, b"", self.stderr)


# --------------------------------------------------------------------------- URL policy


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (URL, URL),
        (URL + ".git", URL),
        (URL + "/", URL),
        ("https://www.github.com/brambleford/ozzlewick/tree/main/src?tab=1#top", URL),
        ("https://github.com:443/brambleford/ozzlewick", URL),
        ("HTTPS://Codeberg.org/someone/thing.git", "https://codeberg.org/someone/thing"),
        (
            "https://gitlab.com/group/subgroup/project/-/tree/main",
            "https://gitlab.com/group/subgroup/project",
        ),
        ("https://bitbucket.org/team/repo/src/main/", "https://bitbucket.org/team/repo"),
    ],
)
def test_policy_accepts_and_normalises_https_urls(raw: str, expected: str) -> None:
    assert parse_repo_url(raw, DEFAULT_HOSTS).url == expected


@pytest.mark.parametrize(
    ("raw", "error", "fragment"),
    [
        ("http://github.com/a/b", BlockedDestinationError, "only https"),
        ("git://github.com/a/b", BlockedDestinationError, "git:"),
        ("ssh://git@github.com/a/b", BlockedDestinationError, "ssh:"),
        ("git@github.com:a/b.git", BlockedDestinationError, "scp-style"),
        ("file:///srv/repo.git", BlockedDestinationError, "file:"),
        ("ext::sh", BlockedDestinationError, "ext:"),
        ("/srv/repos/thing", BlockedDestinationError, "local paths"),
        ("https://token@github.com/a/b", BlockedDestinationError, "credentials"),
        ("https://user:pw@github.com/a/b", BlockedDestinationError, "credentials"),
        ("https://github.com:8443/a/b", BlockedDestinationError, "non-standard port"),
        ("https://git.evil.example/a/b", BlockedDestinationError, "not an allowed git host"),
        ("https://github.com.evil.example/a/b", BlockedDestinationError, "not an allowed"),
        ("https://127.0.0.1/a/b", BlockedDestinationError, "not an allowed"),
        ("https://github.com/onlyowner", InputError, "owner and a repository"),
        ("https://github.com/a/..", InputError, "unsupported path segment"),
        ("https://github.com/-upload-pack/x", InputError, "unsupported path segment"),
        ("https://github.com/a/b c", InputError, "control characters"),
        ("https://github.com/a/b\nx", InputError, "control characters"),
        ("", InputError, "empty"),
        ("https://" + "a" * 3000, InputError, "too long"),
    ],
)
def test_policy_rejects(raw: str, error: type[Exception], fragment: str) -> None:
    with pytest.raises(error, match=fragment):
        parse_repo_url(raw, DEFAULT_HOSTS)


def test_other_hosts_are_refused_with_a_way_that_works() -> None:
    # The hint said to add other hosts explicitly, which no setting allowed.
    assert GitCloner().hosts == DEFAULT_HOSTS
    with pytest.raises(BlockedDestinationError) as caught:
        parse_repo_url("https://git.example.org/team/app", GitCloner().hosts)
    hint = caught.value.hint or ""
    assert "codeberg.org, github.com, gitlab.com" in hint
    assert "clone it yourself and audit the folder" in hint
    assert "explicitly" not in hint


# --------------------------------------------------------------------------- addresses


def _v4(*octets: int) -> ipaddress.IPv4Address:
    """Build an address from octets (keeps private literals out of the source)."""
    return ipaddress.IPv4Address(bytes(octets))


@pytest.mark.parametrize(
    "address",
    [
        ipaddress.ip_address("127.0.0.1"),
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("100.64.0.1"),
        ipaddress.IPv4Address(0),
        ipaddress.ip_address("255.255.255.255"),
        ipaddress.ip_address("224.0.0.1"),
        _v4(10, 1, 2, 3),
        _v4(172, 16, 0, 9),
        _v4(192, 168, 1, 1),
        ipaddress.ip_address("::1"),
        ipaddress.ip_address("fe80::1"),
        ipaddress.ip_address("fd00::1"),
        ipaddress.ip_address("::ffff:127.0.0.1"),
        ipaddress.ip_address("2002:7f00:1::"),
        ipaddress.ip_address("64:ff9b::7f00:1"),
        ipaddress.ip_address("ff02::1"),
    ],
)
def test_non_public_addresses_are_refused(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> None:
    assert not is_public_address(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "2606:4700:4700::1111", "64:ff9b::808:808"])
def test_public_addresses_pass(address: str) -> None:
    assert is_public_address(ipaddress.ip_address(address))


def test_resolution_must_be_public_everywhere() -> None:
    assert resolve_public("github.com", lambda _h: ["8.8.4.4", PUBLIC, PUBLIC]) == (
        "8.8.4.4",
        PUBLIC,
    )
    with pytest.raises(BlockedDestinationError, match="non-public address"):
        resolve_public("github.com", lambda _h: [PUBLIC, "127.0.0.1"])
    with pytest.raises(NetworkError, match="no addresses"):
        resolve_public("github.com", lambda _h: [])
    with pytest.raises(NetworkError, match="invalid address"):
        resolve_public("github.com", lambda _h: ["not-an-ip"])

    def failing(_host: str) -> list[str]:
        raise socket.gaierror("no such host")

    with pytest.raises(NetworkError, match="cannot resolve"):
        resolve_public("github.com", failing)


def test_blocked_host_never_reaches_git(tmp_path: Path) -> None:
    runner = Scripted(error=AssertionError("git must not run"))
    cloner = GitCloner(resolver=lambda _h: ["127.0.0.1"], runner=runner)
    with pytest.raises(BlockedDestinationError):
        cloner.clone(URL, tmp_path / "dest")
    assert not (tmp_path / "dest").exists()


# --------------------------------------------------------------------------- real clones


@needs_git
def test_clone_skips_oversized_blobs_and_neutralises_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    os.symlink("/etc/passwd", source / "escape")
    make_repo(
        source,
        {
            "README.md": "# Ozzlewick\n",
            "src/app.py": "print('hi')\n",
            "data/weights [v1]*.bin": b"\x00" * 5000,
            "data/big ": b"x" * 5000,
        },
    )
    bare = bare_clone(source, tmp_path / "bare.git")
    runner = LocalRemote(URL, bare)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    cloner = GitCloner(
        limits=Limits(repo_max_file_bytes=1024), resolver=public_resolver, runner=runner
    )

    dest = cloner.clone(URL + ".git", tmp_path / "work" / "repo")

    assert dest == tmp_path / "work" / "repo"
    assert (dest / "README.md").read_text() == "# Ozzlewick\n"
    assert (dest / "src" / "app.py").is_file()
    assert not (dest / "data" / "weights [v1]*.bin").exists()
    assert not (dest / "data" / "big ").exists()
    escape = dest / "escape"
    assert escape.is_file()
    assert not escape.is_symlink()
    assert escape.read_text() == "/etc/passwd"
    assert (dest / ".git" / "shallow").is_file()

    clone_argv, clone_env = runner.calls[0]
    for setting in HARDENING:
        assert setting in clone_argv
    assert f"http.curloptResolve=github.com:443:{PUBLIC}" in clone_argv
    tail = clone_argv[clone_argv.index("clone") :]
    assert tail[:-3] == [
        "clone",
        "--depth",
        "1",
        "--single-branch",
        "--no-tags",
        "--no-checkout",
        "--filter=blob:limit=1024",
        "--template=",
    ]
    assert tail[-3:] == ["--", URL, str(dest)]
    assert clone_env["GIT_TERMINAL_PROMPT"] == "0"
    assert clone_env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert clone_env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert clone_env["GIT_ASKPASS"] == "/bin/false"
    assert clone_env["GIT_ALLOW_PROTOCOL"] == "https"
    assert "GIT_DIR" not in clone_env
    assert clone_env["HOME"] != os.environ.get("HOME")
    assert not Path(clone_env["HOME"]).exists()
    sparse = (dest / ".git" / "info" / "sparse-checkout").read_text()
    assert "!/data/weights \\[v1\\]\\*.bin" in sparse
    assert "!/data/big\\ " in sparse


@needs_git
def test_oversized_clone_is_removed(tmp_path: Path) -> None:
    source = tmp_path / "source"
    make_repo(source, {"README.md": "# Big\n", "notes.txt": "n" * 4000})
    runner = LocalRemote(URL, bare_clone(source, tmp_path / "bare.git"))
    cloner = GitCloner(limits=Limits(clone_max_bytes=2000), resolver=public_resolver, runner=runner)
    with pytest.raises(LimitExceededError, match="larger than 2000 bytes"):
        cloner.clone(URL, tmp_path / "dest")
    assert not (tmp_path / "dest").exists()


def test_destination_must_be_empty(tmp_path: Path) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "keep.txt").write_text("x")
    cloner = GitCloner(resolver=public_resolver, runner=Scripted())
    with pytest.raises(InputError, match="not empty"):
        cloner.clone(URL, dest)
    assert (dest / "keep.txt").exists()


@pytest.mark.parametrize(
    ("stderr", "fragment", "hint"),
    [
        (b"remote: Repository not found.\nfatal: not found", "not found or not public", "Private"),
        (b"fatal: could not read Username for 'https://github.com'", "not public", "Private"),
        (b"error: RPC failed; got a redirect\n", "redirect", "moved"),
        (b"fatal: unable to access: Failed to connect\x1b[0m", "Failed to connect", ""),
    ],
)
def test_git_failures_map_to_network_errors(
    tmp_path: Path, stderr: bytes, fragment: str, hint: str
) -> None:
    cloner = GitCloner(resolver=public_resolver, runner=Scripted(returncode=128, stderr=stderr))
    with pytest.raises(NetworkError, match=fragment) as caught:
        cloner.clone(URL, tmp_path / "dest")
    assert hint in caught.value.hint
    assert "\x1b" not in caught.value.message


def test_missing_git_and_timeouts(tmp_path: Path) -> None:
    missing = GitCloner(resolver=public_resolver, runner=Scripted(error=FileNotFoundError("git")))
    with pytest.raises(OptionalDependencyError, match="git is not installed"):
        missing.clone(URL, tmp_path / "a")
    slow = GitCloner(
        resolver=public_resolver,
        runner=Scripted(error=subprocess.TimeoutExpired(["git"], 1.0)),
    )
    with pytest.raises(NetworkError, match="timed out"):
        slow.clone(URL, tmp_path / "b")
    expired = GitCloner(limits=Limits(clone_timeout_s=0.0), resolver=public_resolver)
    with pytest.raises(NetworkError, match="timed out"):
        expired.clone(URL, tmp_path / "c")


def test_runner_kills_the_whole_process_group_on_timeout() -> None:
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_git(["sh", "-c", "sleep 30 & sleep 30"], env=dict(os.environ), timeout=0.3)
    assert time.monotonic() - started < 10


def _group_gone(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    return False


class StopOnceStarted:
    """A cancel that raises `error` once the shell under test has written its process group."""

    def __init__(self, ready: Path, error: BaseException) -> None:
        self.ready = ready
        self.error = error

    def raise_if_cancelled(self) -> None:
        if self.ready.exists():
            raise self.error


@pytest.mark.parametrize(
    "error",
    [AuditCancelledError("audit cancelled: cancelled by user"), KeyboardInterrupt(), SystemExit(2)],
    ids=["cancel", "ctrl-c", "exit"],
)
def test_runner_kills_the_whole_process_group_when_stopped(
    tmp_path: Path, error: BaseException
) -> None:
    """git and the helpers it started (here a shell and its two sleeps) never outlive a
    cancel, an interrupt or an exit in the thread that waits for them."""
    ready = tmp_path / "group"
    script = f'echo $$ > "{ready}.tmp" && mv "{ready}.tmp" "{ready}"; sleep 60 & exec sleep 60'
    started = time.monotonic()
    with pytest.raises(type(error)):
        run_git(
            ["sh", "-c", script],
            env=dict(os.environ),
            timeout=120,
            cancel=StopOnceStarted(ready, error),
        )
    group = int(ready.read_text())
    assert wait_until(lambda: _group_gone(group), 10), f"process group {group} is still running"
    assert time.monotonic() - started < 30


def test_runner_starts_nothing_once_cancelled(tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel("cancelled by user")
    started = tmp_path / "started"
    with pytest.raises(AuditCancelledError, match="cancelled by user"):
        run_git(["sh", "-c", f'touch "{started}"'], env=dict(os.environ), timeout=120, cancel=token)
    time.sleep(0.5)
    assert not started.exists()


def test_runner_keeps_only_the_end_of_a_flood_of_error_output() -> None:
    """A server that floods git's error output cannot fill memory, and the message still
    says what failed (git writes that last)."""
    script = (
        "head -c 1000000 /dev/zero | tr '\\0' x >&2; printf '\\nfatal: the last word\\n' >&2; "
        "printf ok; exit 3"
    )
    result = run_git(["sh", "-c", script], env=dict(os.environ), timeout=60)
    assert result.returncode == 3
    assert result.stdout == b"ok"
    assert result.stderr.endswith(b"x\nfatal: the last word\n")
    assert len(result.stderr) <= 64 * 1024


def test_runner_stops_git_once_its_output_passes_the_cap(tmp_path: Path) -> None:
    """A listing from a hostile tree is read only up to the cap: git and its helpers are
    stopped there instead of filling memory."""
    ready = tmp_path / "group"
    script = f'echo $$ > "{ready}.tmp" && mv "{ready}.tmp" "{ready}"; sleep 60 & exec yes'
    started = time.monotonic()
    with pytest.raises(OutputLimitError, match="more than 100000 bytes"):
        run_git(["sh", "-c", script], env=dict(os.environ), timeout=120, max_output=100_000)
    assert time.monotonic() - started < 30
    group = int(ready.read_text())
    assert wait_until(lambda: _group_gone(group), 10), f"process group {group} is still running"


class GrowingDownload:
    """A GitRunner whose `git clone` writes `size` bytes into the new repository and then
    waits, like a download still in progress (the shell stands in for git)."""

    def __init__(self, ready: Path, size: int) -> None:
        self.ready = ready
        self.size = size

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
        assert "clone" in argv
        del env
        script = (
            'mkdir -p "$1/.git/objects/pack" && echo $$ > "$2.tmp" && mv "$2.tmp" "$2" && '
            'head -c "$3" /dev/zero > "$1/.git/objects/pack/tmp_pack_1" && exec sleep 120'
        )
        return run_git(
            ["sh", "-c", script, "sh", argv[-1], str(self.ready), str(self.size)],
            env=dict(os.environ),
            timeout=timeout,
            cwd=cwd,
            cancel=cancel,
            max_output=max_output,
        )


def test_a_download_past_the_size_limit_is_stopped_while_it_runs(tmp_path: Path) -> None:
    """A clone that has written more than the size limit is stopped then, not when the
    download ends or the clone's time limit passes."""
    limit = 1024 * 1024
    ready = tmp_path / "group"
    cloner = GitCloner(
        limits=Limits(clone_max_bytes=limit, clone_timeout_s=30.0),
        resolver=public_resolver,
        runner=GrowingDownload(ready, 4 * limit),
    )
    started = time.monotonic()
    with pytest.raises(LimitExceededError, match=f"larger than {limit} bytes"):
        cloner.clone(URL, tmp_path / "dest")
    assert time.monotonic() - started < 20
    assert not (tmp_path / "dest").exists()
    group = int(ready.read_text())
    assert wait_until(lambda: _group_gone(group), 10), f"process group {group} is still running"


def test_a_pack_under_two_names_while_it_is_moved_into_place_counts_once(
    tmp_path: Path,
) -> None:
    """git links a downloaded pack to its final name before it removes the temporary name;
    a size check in between must not count it twice and refuse a clone under the limit."""
    pack = tmp_path / "repo" / ".git" / "objects" / "pack"
    pack.mkdir(parents=True)
    (pack / "tmp_pack_1").write_bytes(b"p" * 600)
    os.link(pack / "tmp_pack_1", pack / "pack-1.pack")
    _SizeWatch(None, tmp_path / "repo", 1000).raise_if_cancelled()
    (pack / "pack-1.idx").write_bytes(b"i" * 401)
    with pytest.raises(LimitExceededError, match="larger than 1000 bytes"):
        _SizeWatch(None, tmp_path / "repo", 1000).raise_if_cancelled()
