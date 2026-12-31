"""A clone never outlives the audit or the process that started it.

git clones from a loopback host that accepts connections and never answers (a stalled git
host), through the real GitCloner and run_git. The user's cancel, the audit's time limit,
Ctrl+C and the end of the process each stop git and the helpers it started, promptly, where
before git went on until the clone's own 180 s limit, or for ever once orphaned.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.core.errors import AuditCancelledError, AuditTimeoutError
from hulansiao.core.limits import Limits
from hulansiao.core.ports import CancelToken, FixedClock
from hulansiao.net.clone import GitCloner
from hulansiao.service.audit import Adapters, AuditService
from hulansiao_testkit.git_hosts import LoopbackRunner, StalledGitHost
from hulansiao_testkit.repos import git_available

URL = "https://github.com/quillmoor/lintwick"
REPO_PATH = "quillmoor/lintwick"
CLOCK = FixedClock(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
#: Generous bound for a cancel, a limit or an interrupt to take effect on a loaded machine.
PROMPT_S = 10.0
#: The clone's own time limit here is far longer than PROMPT_S: only the cancel, the audit's
#: limit or the interrupt under test can stop git in time.
LIMITS = Limits(clone_timeout_s=120.0)
#: How long git may take to start and reach the loopback host on a loaded machine.
CONNECT_S = 60.0
TESTS_DIR = Path(__file__).resolve().parents[2]

pytestmark = [
    pytest.mark.skipif(not git_available(), reason="git is not installed"),
    pytest.mark.sockets,
]


def cloner_for(host: StalledGitHost) -> GitCloner:
    runner = LoopbackRunner(URL, host.url(REPO_PATH))
    return GitCloner(limits=LIMITS, resolver=lambda _host: ["8.8.8.8"], runner=runner)


def cancel_once_connected(host: StalledGitHost, token: CancelToken) -> list[float]:
    """Cancel token, as the user would, once git waits on host; the list gets the moment."""
    moments: list[float] = []

    def cancel() -> None:
        host.connected.wait(CONNECT_S)
        moments.append(time.monotonic())
        token.cancel("cancelled by user")

    threading.Thread(target=cancel, daemon=True).start()
    return moments


def test_a_cancel_stops_git_and_its_helpers(tmp_path: Path) -> None:
    with StalledGitHost() as host:
        token = CancelToken()
        cancelled = cancel_once_connected(host, token)
        with pytest.raises(AuditCancelledError, match="cancelled by user"):
            cloner_for(host).clone(URL, tmp_path / "repo", cancel=token)
        assert time.monotonic() - cancelled[0] < PROMPT_S
        assert not (tmp_path / "repo").exists()
        assert host.gone(PROMPT_S), host.processes()


def test_a_user_cancel_ends_the_audit_during_the_clone() -> None:
    with StalledGitHost() as host:
        service = AuditService(
            clock=CLOCK, limits=LIMITS, adapters=Adapters(cloner=cloner_for(host))
        )
        token = CancelToken()
        cancelled = cancel_once_connected(host, token)
        with pytest.raises(AuditCancelledError, match="cancelled by user"):
            service.audit(URL, cancel=token)
        assert time.monotonic() - cancelled[0] < PROMPT_S
        assert host.gone(PROMPT_S), host.processes()


def test_the_audit_time_limit_stops_a_stalled_clone() -> None:
    with StalledGitHost() as host:
        service = AuditService(
            clock=CLOCK,
            limits=LIMITS,
            adapters=Adapters(cloner=cloner_for(host)),
            timeout_s=2.0,
        )
        started = time.monotonic()
        with pytest.raises(AuditTimeoutError, match="stopped after 2 s"):
            service.audit(URL)
        assert time.monotonic() - started < 2.0 + PROMPT_S
        assert host.gone(PROMPT_S), host.processes()


# --------------------------------------------------------------------------- the process ends

#: A CLI-like process that clones from the stalled host; {start} starts the clone.
CHILD = """\
import sys
import threading
from pathlib import Path

from hulansiao.core.limits import Limits
from hulansiao.net.clone import GitCloner
from hulansiao_testkit.git_hosts import LoopbackRunner

url, local, dest = sys.argv[1:]
cloner = GitCloner(
    limits=Limits(clone_timeout_s=120.0),
    resolver=lambda _host: ["8.8.8.8"],
    runner=LoopbackRunner(url, local),
)
{start}
"""


def start_child(tmp_path: Path, host: StalledGitHost, start: str) -> subprocess.Popen[bytes]:
    """The child runs in a session of its own, like a command started from a terminal."""
    paths = [str(TESTS_DIR), *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep))]
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            CHILD.format(start=start),
            URL,
            host.url(REPO_PATH),
            str(tmp_path / "repo"),
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(paths)},
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def stop(child: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(child.pid, signal.SIGKILL)
    child.wait()
    if child.stdin is not None:
        child.stdin.close()


@pytest.mark.usefixtures("terminal_sigint")
def test_ctrl_c_stops_git_and_its_helpers(tmp_path: Path) -> None:
    with StalledGitHost() as host:
        child = start_child(tmp_path, host, "cloner.clone(url, Path(dest))")
        try:
            assert host.connected.wait(CONNECT_S), "git never reached the stalled host"
            os.killpg(child.pid, signal.SIGINT)  # what a terminal's Ctrl+C does
            child.wait(timeout=PROMPT_S)
            assert host.gone(PROMPT_S), host.processes()
            assert not (tmp_path / "repo").exists()
        finally:
            stop(child)


def test_git_stops_when_the_process_exits_during_a_clone_on_a_daemon_thread(
    tmp_path: Path,
) -> None:
    """A server's worker threads (MCP over stdio) are daemon threads: when the server exits,
    they never get to stop the git they started."""
    start = (
        "threading.Thread(target=cloner.clone, args=(url, Path(dest)), daemon=True).start()\n"
        "sys.stdin.readline()"
    )
    with StalledGitHost() as host:
        child = start_child(tmp_path, host, start)
        try:
            assert host.connected.wait(CONNECT_S), "git never reached the stalled host"
            child.communicate(b"exit\n", timeout=PROMPT_S)
            assert host.gone(PROMPT_S), host.processes()
        finally:
            stop(child)
