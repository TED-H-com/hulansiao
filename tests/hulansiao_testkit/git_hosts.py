"""A stalled git host on loopback, and a runner that clones from loopback or local remotes.

StalledGitHost accepts connections on 127.0.0.1 and never answers, like a git host that has
stopped responding: git and git-remote-http wait on it until something stops them.
LoopbackRunner hands git the host's http URL, or the file:// URL of a local bare repository,
in place of the https URL the clone policy validated. That substitution exists in tests only
and is never reachable from user input.
"""

from __future__ import annotations

import contextlib
import os
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import TracebackType

from hulansiao.net.clone import run_git
from hulansiao.net.deadline import Cancellable


class StalledGitHost:
    """Accepts TCP connections on 127.0.0.1 and never sends a byte."""

    def __init__(self) -> None:
        self._server = socket.socket()
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(16)
        self.port: int = self._server.getsockname()[1]
        #: Set once a client (git-remote-http) has connected.
        self.connected = threading.Event()
        self._held: list[socket.socket] = []
        threading.Thread(target=self._accept, name="stalled-git-host", daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}/{path}"

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            self._held.append(conn)
            self.connected.set()

    def processes(self) -> list[str]:
        """`pid command line` of every running process that talks to this host: git clone,
        git remote-http and git-remote-http."""
        listing = subprocess.run(
            ["ps", "-eo", "pid=,args="],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
        marker = f"127.0.0.1:{self.port}/"
        return [line.strip() for line in listing.splitlines() if marker in line]

    def gone(self, within_s: float) -> bool:
        """True once no process talks to this host any more, polled for up to within_s."""
        return wait_until(lambda: not self.processes(), within_s)

    def kill_leftovers(self) -> None:
        """Kill the process groups of processes still talking to this host (test clean-up)."""
        own = os.getpgrp()
        for line in self.processes():
            with contextlib.suppress(ProcessLookupError, PermissionError, ValueError):
                group = os.getpgid(int(line.split()[0]))
                if group != own:
                    os.killpg(group, signal.SIGKILL)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._server.shutdown(socket.SHUT_RDWR)  # wakes the accept() above
        self._server.close()
        for conn in self._held:
            conn.close()

    def __enter__(self) -> StalledGitHost:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.kill_leftovers()
        self.close()


class LoopbackRunner:
    """A GitRunner that has git fetch `url` from `local`, a plain http URL on loopback or the
    file:// URL of a local repository, with no proxy; every other argument and the hardening
    settings stay as GitCloner made them."""

    def __init__(self, url: str, local: str) -> None:
        self.url = url
        self.local = local
        self.scheme = local.split(":", 1)[0]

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
        args = [
            self.local
            if arg == self.url
            else f"protocol.{self.scheme}.allow=always"
            if arg == "protocol.https.allow=always"
            else arg
            for arg in argv
        ]
        direct = {key: value for key, value in env.items() if "proxy" not in key.lower()}
        return run_git(
            args,
            env={**direct, "GIT_ALLOW_PROTOCOL": self.scheme},
            timeout=timeout,
            cwd=cwd,
            cancel=cancel,
            max_output=max_output,
        )


def wait_until(condition: Callable[[], bool], within_s: float) -> bool:
    """Poll condition until it holds (True) or within_s seconds have passed (False)."""
    end = time.monotonic() + within_s
    while True:
        if condition():
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)
