"""Child processes that can be stopped as a whole, on POSIX and on Windows.

The cloner fetches repositories with git and the repository engine reads their history
with it. run_group runs each git command as the
leader of a group of its own, so the terminal's Ctrl+C never reaches it, and stops it together
with everything it started when anything ends the wait early:

* POSIX: a session of its own; kill_group sends SIGKILL to its process group.
* Windows: a process group of its own (CREATE_NEW_PROCESS_GROUP); kill_group ends its process
  tree with ``taskkill /F /T`` and the process itself with TerminateProcess.

Drain reads one of the process's output pipes on a thread of its own (select() cannot wait on
a pipe on Windows), so the process never stalls on a full pipe while wait() checks the
caller's cancel, the time left and the output limit in short slices. Groups still running when
the interpreter exits, started on daemon threads of a server that is shutting down, are
killed then, and no group starts after that.

On the main thread, run_group defers Python's Ctrl+C handler while a group starts and while
it is stopped. Between wait slices, KeyboardInterrupt ends the wait like any other error.
The exit clean-up waits up to five seconds for a daemon thread to finish starting a group.

Other signals are not deferred. A handler that raises on another signal during startup can
leave git running. A signal that terminates Python without clean-up can also leave git running.
Examples include SIGTERM and SIGHUP by default, a custom handler that calls os._exit, and
SIGINT with SIG_DFL while git runs on a worker thread.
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
from types import FrameType
from typing import IO, Any, Final

WINDOWS: Final = os.name == "nt"
READ_CHUNK: Final = 64 * 1024
#: winbase.h CREATE_NEW_PROCESS_GROUP; subprocess defines it on Windows only.
_NEW_PROCESS_GROUP: Final[int] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
_TASKKILL_TIMEOUT_S: Final = 10.0
#: How long a killed group is waited for before a Ctrl+C held meanwhile ends the wait. The
#: system ends a killed process within milliseconds, even on a busy machine, unless it cannot
#: end it yet (it waits on a network drive that does not answer, say).
_REAP_GRACE_S: Final = 2.0
#: How long the exit clean-up waits for a group that is starting. A start takes milliseconds,
#: unless git's program sits on a network drive that does not answer.
_EXIT_WAIT_S: Final = 5.0

#: A SIGINT handler as signal.getsignal() returns it: a callable, SIG_DFL, SIG_IGN, or None for
#: one that was not set from Python.
type _Handler = Callable[[int, FrameType | None], Any] | int | None


class _Groups:
    """The groups start_group started and release has not yet forgotten; see _kill_running."""

    def __init__(self) -> None:
        #: Held while a group starts and is recorded, and while _kill_running reads `running`.
        self.lock = threading.Lock()
        #: By pid. Holding on to the process object keeps subprocess from reaping the process
        #: behind our back if the wait for a killed process was interrupted. This reserves
        #: its pid until we reap it.
        self.running: dict[int, subprocess.Popen[bytes]] = {}
        #: Set by _kill_running at interpreter exit: no group starts after that.
        self.exiting = False


_GROUPS: Final = _Groups()


class OutputLimitError(subprocess.SubprocessError):
    """The process wrote more than `limit` bytes to its standard output, and was stopped."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"git wrote more than {limit} bytes of output")
        self.limit = limit


class ExitingError(RuntimeError):
    """The interpreter is exiting and has killed its groups, so no new one is started."""


def run_group(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    timeout: float,
    poll_s: float,
    cwd: str | Path | None = None,
    check: Callable[[], None] | None = None,
    max_output: int | None = None,
    keep_stderr: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run argv as the leader of a group of its own and return once it has exited and both
    output pipes are read to the end (standard output complete, or capped by max_output with
    OutputLimitError; the last keep_stderr bytes of standard error).

    The group is killed, and waited for, when anything ends the wait early: the time limit
    (subprocess.TimeoutExpired), `check` (the caller's cancel, which raises its own error), the
    output limit, and any other exception, KeyboardInterrupt and SystemExit included.

    The main thread defers Ctrl+C during startup and clean-up. Each wait slice gives the
    program's handler a chance to interrupt the command. If a killed process takes longer than
    _REAP_GRACE_S to exit, Ctrl+C can interrupt that wait too. The process stays registered
    for the exit clean-up until it has been reaped.
    """
    with _HeldInterrupts() as interrupts:
        proc = start_group(argv, env=env, cwd=cwd)

        def checks() -> None:
            interrupts.deliver(check)

        out = err = None
        try:
            out = Drain(proc.stdout, limit=max_output)
            err = Drain(proc.stderr, keep_last=keep_stderr)
            wait(proc, (out, err), timeout=timeout, poll_s=poll_s, check=checks)
        except BaseException:
            try:
                # A second Ctrl+C may have interrupted the return from the program's handler
                # before we could resume holding interrupts.
                interrupts.resume()
            finally:
                kill_group(proc.pid)
                _reap(proc, interrupts, poll_s)
                release(proc.pid)
                # A reader that failed to start never took ownership of its pipe.
                if out is None and proc.stdout is not None:
                    proc.stdout.close()
                if err is None and proc.stderr is not None:
                    proc.stderr.close()
            raise
        release(proc.pid)
    return subprocess.CompletedProcess(list(argv), proc.returncode, out.data(), err.data())


class _HeldInterrupts:
    """Holds back Ctrl+C (SIGINT) for the length of a with block.

    Each Ctrl+C held back is handed, in order, to the program's handler when deliver() is
    called and as the block ends, with that handler installed while it runs, as it is for a
    Ctrl+C that is not held back. Python's default handler raises KeyboardInterrupt. When the
    handler installs another one, the next Ctrl+C goes to that one, which stays installed after
    the block; when it ignores Ctrl+C from then on (SIG_IGN), nothing more is held back. When
    Ctrl+C is left to the system (SIG_DFL), which ends the program, deliver() raises
    KeyboardInterrupt instead, so that the caller stops what it is waiting for, and the program
    ends with SIGINT as the block ends. A Ctrl+C that Python only simulates
    (_thread.interrupt_main) is held back like any other, so under SIG_DFL it ends the program
    too, where it would do nothing were it not held back.

    Python runs signal handlers in the main thread of the main interpreter only, so on any other
    thread, in a sub-interpreter, or when SIGINT is ignored or has a handler that was not set
    from Python, nothing is held back.
    """

    def __init__(self) -> None:
        #: The program's handler (a callable or SIG_DFL) while Ctrl+C is held back, else None.
        #: It is set whenever _hold is installed, so a child forked meanwhile can restore it.
        self._handler: _Handler = None
        self._held: deque[tuple[int, FrameType | None]] = deque()

    def __enter__(self) -> _HeldInterrupts:
        handler = signal.getsignal(signal.SIGINT)
        if threading.current_thread() is threading.main_thread() and _holdable(handler):
            self._handler = handler
            try:
                handler = signal.signal(signal.SIGINT, self._hold)
            except BaseException as error:
                if signal.getsignal(signal.SIGINT) == self._hold:
                    # Held back, and then the handler of a signal that arrived meanwhile raised
                    # as signal.signal() returned.
                    self.__exit__()
                    raise
                self._handler = None  # signal.signal() installed nothing
                if not (isinstance(error, ValueError) and "main thread" in str(error)):
                    raise  # it first ran the handler of a signal that had arrived, which raised
                return self  # no Python handler runs in this thread
            # The handler that signal.signal() replaced: a Ctrl+C that had arrived just before
            # may have had the program's handler install another, or ignore Ctrl+C from now on.
            if _holdable(handler):
                self._handler = handler
            else:
                self._handler = None
                _install(handler)
        return self

    def __exit__(self, *_exc_info: object) -> None:
        handler = self._handler
        if handler is not None:
            try:
                _install(handler)
            finally:
                self._handler = None
                self._replay()

    def deliver(self, check: Callable[[], None] | None = None) -> None:
        """Deliver pending interrupts and let Ctrl+C interrupt slow cancellation checks too.
        SIG_DFL must stay deferred until the group is stopped."""
        if not self._held and check is None:
            return
        handler = self._handler
        if not callable(handler):
            if handler == signal.SIG_DFL and self._held:
                raise KeyboardInterrupt
            if check is not None:
                check()
            return
        try:
            signal.signal(signal.SIGINT, handler)
            while self._held:
                current = signal.getsignal(signal.SIGINT)
                if current == signal.SIG_DFL:
                    raise KeyboardInterrupt
                signum, frame = self._held.popleft()
                if callable(current):
                    current(signum, frame)
            if check is not None:
                if signal.getsignal(signal.SIGINT) == signal.SIG_DFL:
                    self.resume()
                check()
        finally:
            self.resume()

    def resume(self) -> None:
        """Follow the handler left by the program and protect the next critical section."""
        if self._handler is None or signal.getsignal(signal.SIGINT) == self._hold:
            return
        installed = signal.signal(signal.SIGINT, self._hold)
        if installed == signal.SIG_IGN:
            try:
                _install(installed)
            finally:
                self._handler = None
                self._held.clear()
        else:
            self._handler = installed

    def forget(self) -> None:
        """In a child forked during the block: drop the Ctrl+C held for the parent and hand
        Ctrl+C back to the program's handler, through every hold of the parent's that this one
        held it back from (a run_group in the caller's check of another)."""
        handler = self._handler
        self._held.clear()
        self.__exit__()
        outer = getattr(handler, "__self__", None)
        if isinstance(outer, _HeldInterrupts):
            outer.forget()

    def _hold(self, signum: int, frame: FrameType | None) -> None:
        self._held.append((signum, frame))

    def _replay(self) -> None:
        """Deliver every queued interrupt, even when one handler raises or installs another."""
        error: BaseException | None = None
        while self._held:
            signum, frame = self._held.popleft()
            handler = signal.getsignal(signal.SIGINT)
            try:
                if callable(handler):
                    handler(signum, frame)
                elif handler == signal.SIG_DFL:
                    signal.raise_signal(signum)
            except BaseException as exc:  # noqa: BLE001 - propagate after draining the queue
                error = exc
        if error is not None:
            raise error


def _holdable(handler: _Handler) -> bool:
    """Whether Ctrl+C can be held back from this handler and handed to it later: one set from
    Python, or SIG_DFL (SIG_IGN ignores Ctrl+C, and None was not set from Python)."""
    return callable(handler) or handler == signal.SIG_DFL


def _install(handler: _Handler) -> None:
    """Install handler for SIGINT. signal.signal() first runs the handlers of signals that
    have arrived meanwhile, and one may raise: handler is installed all the same before that
    error goes on."""
    try:
        signal.signal(signal.SIGINT, handler)
    except BaseException:
        signal.signal(signal.SIGINT, handler)
        raise


def _reap(proc: subprocess.Popen[bytes], interrupts: _HeldInterrupts, poll_s: float) -> None:
    """Wait for a process that has been killed, holding back Ctrl+C for up to _REAP_GRACE_S.
    If the system cannot end it by then, a held Ctrl+C ends the wait, at most poll_s late, and
    the group stays recorded for the exit clean-up."""
    timeout = max(poll_s, _REAP_GRACE_S)
    while True:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout)
            return
        interrupts.deliver()
        timeout = poll_s


def start_group(
    argv: Sequence[str], *, env: Mapping[str, str], cwd: str | Path | None = None
) -> subprocess.Popen[bytes]:
    """Start argv as the leader of a group of its own, stdin closed, stdout and stderr piped.

    The group is killed at interpreter exit until release(proc.pid) is called, which the
    caller does once the process has exited or been killed. It is started and recorded under
    the lock that the exit clean-up takes; once that clean-up has run, ExitingError is raised
    instead. Use run_group, which also holds back Ctrl+C until the group is gone.
    """
    with _GROUPS.lock:
        if _GROUPS.exiting:
            raise ExitingError("the interpreter is exiting, so git was not started")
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
        _GROUPS.running[proc.pid] = proc
    return proc


def release(pid: int) -> None:
    """Forget a group start_group started: it has exited or been killed."""
    with _GROUPS.lock:
        _GROUPS.running.pop(pid, None)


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
    (os.kill), which still works when taskkill cannot run. taskkill runs in a process group of
    its own, as git does, so a Ctrl+C at the console cannot end it before it has ended the tree.
    """
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            [os.path.join(root, "System32", "taskkill.exe"), "/F", "/T", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_NEW_PROCESS_GROUP,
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
    over stdio), for one. A group such a thread is starting right now is recorded before the
    lock is free, so it is killed too, and none starts afterwards; a start that takes longer
    than _EXIT_WAIT_S is not waited for. A Ctrl+C meanwhile is held back until the groups are
    killed."""
    with _HeldInterrupts():
        locked = _GROUPS.lock.acquire(timeout=_EXIT_WAIT_S)
        try:
            _GROUPS.exiting = True
            groups = sorted(_GROUPS.running)
        finally:
            if locked:
                _GROUPS.lock.release()
        for group in groups:
            kill_group(group)


def _forget_in_child() -> None:
    """A forked child must not kill its parent's groups when it exits, must not wait for a lock
    that another thread of the parent held at the fork, and must not go on holding back Ctrl+C
    for a run of the parent's main thread."""
    _GROUPS.lock = threading.Lock()  # the inherited one may be held by a thread that is gone
    _GROUPS.running.clear()
    holder = getattr(signal.getsignal(signal.SIGINT), "__self__", None)
    if isinstance(holder, _HeldInterrupts):
        holder.forget()


atexit.register(_kill_running)
# POSIX only: there is no fork elsewhere.
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_in_child)
