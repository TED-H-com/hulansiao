"""Child processes that can be stopped as a whole, on POSIX and on Windows.

git is the one program hulansiao runs: the cloner (net.clone) fetches repositories with it and
the repository engine reads their history with it. start_group starts each git command as
the leader of a group of its own, so the terminal's Ctrl+C never reaches it, and kill_group
stops it together with everything it started:

* POSIX: a session of its own; kill_group sends SIGKILL to its process group.
* Windows: a process group of its own (CREATE_NEW_PROCESS_GROUP); kill_group ends its process
  tree with ``taskkill /F /T`` and the process itself with TerminateProcess.

Drain reads one of the process's output pipes on a thread of its own (select() cannot wait on
a pipe on Windows), so the process never stalls on a full pipe while wait() checks the
caller's cancel, the time left and the output limit in short slices. Groups still running when
the interpreter exits, started on daemon threads of a server that is shutting down, are
killed then.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Final

WINDOWS: Final = os.name == "nt"
READ_CHUNK: Final = 64 * 1024
#: winbase.h CREATE_NEW_PROCESS_GROUP; subprocess defines it on Windows only.
_NEW_PROCESS_GROUP: Final[int] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
_TASKKILL_TIMEOUT_S: Final = 10.0
#: Groups started by start_group and not yet released; see _kill_running.
_RUNNING: set[int] = set()
_RUNNING_LOCK: Final = threading.Lock()


class OutputLimitError(subprocess.SubprocessError):
    """The process wrote more than `limit` bytes to its standard output, and was stopped."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"git wrote more than {limit} bytes of output")
        self.limit = limit


def start_group(
    argv: Sequence[str], *, env: Mapping[str, str], cwd: str | Path | None = None
) -> subprocess.Popen[bytes]:
    """Start argv as the leader of a group of its own, stdin closed, stdout and stderr piped.

    The group is killed at interpreter exit until release(proc.pid) is called, which the
    caller does once the process has exited or been killed.
    """
    if WINDOWS:
        proc = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_NEW_PROCESS_GROUP,
        )
    else:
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
    return proc


def release(pid: int) -> None:
    """Forget a group start_group started: it has exited or been killed."""
    with _RUNNING_LOCK:
        _RUNNING.discard(pid)


def kill_group(pid: int) -> None:
    """Kill the group that pid leads (start_group's process and whatever it started).

    Never raises for a group that is already gone.
    """
    if WINDOWS:
        _kill_tree(pid)
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


def _kill_tree(pid: int) -> None:
    """Windows: end pid's process tree with taskkill, then pid itself with TerminateProcess
    (os.kill), which still works when taskkill cannot run."""
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            [os.path.join(root, "System32", "taskkill.exe"), "/F", "/T", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_TASKKILL_TIMEOUT_S,
            check=False,
        )
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)


def wait(
    proc: subprocess.Popen[bytes],
    pipes: Sequence[Drain],
    *,
    timeout: float,
    poll_s: float,
    check: Callable[[], None] | None = None,
) -> None:
    """Return once proc has exited and its pipes are read to the end.

    Before every slice of at most poll_s seconds, the pipes' output limits are checked
    (OutputLimitError), then `check` (the caller's cancel, which raises its own error), then
    the time left (subprocess.TimeoutExpired). The caller kills the group when this raises.
    """
    end = time.monotonic() + timeout
    while True:
        for pipe in pipes:
            pipe.check()
        exited = proc.poll() is not None
        reading = [pipe for pipe in pipes if pipe.reading]
        if exited and not reading:
            return
        if check is not None:
            check()
        left = end - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        step = min(left, poll_s)
        if exited:
            reading[0].join(step)
        else:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(step)


class Drain:
    """Reads one output pipe on a thread of its own, so the process never stalls on a full
    pipe while wait() waits. keep_last: keep only about that many of the last bytes. limit:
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
            while chunk := os.read(stream.fileno(), READ_CHUNK):
                self._chunks.append(chunk)
                self._size += len(chunk)
                if self._limit is not None and self._size > self._limit:
                    self._passed = self._limit
                    return
                keep = self._keep_last
                while keep is not None and self._size - len(self._chunks[0]) >= keep:
                    self._size -= len(self._chunks.popleft())


def _kill_running() -> None:
    """Kill the groups still running when the interpreter exits. They run on threads that
    never get to stop them: the daemon worker threads of a server that is shutting down (MCP
    over stdio), for one."""
    with _RUNNING_LOCK:
        groups = sorted(_RUNNING)
    for group in groups:
        kill_group(group)


atexit.register(_kill_running)
# A forked child must not kill its parent's groups when it exits (POSIX only: no fork elsewhere).
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_RUNNING.clear)
