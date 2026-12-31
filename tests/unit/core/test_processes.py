"""Child processes that stop as a whole: the POSIX path for real, the Windows path by its calls."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hulansiao.core import processes
from hulansiao.core.processes import (
    Drain,
    ExitingError,
    kill_group,
    release,
    run_group,
    start_group,
    wait,
)

#: How long a killed group may take to be gone on a loaded machine.
GONE_S = 10.0


def test_modules_import_where_fork_hooks_do_not_exist() -> None:
    # os.fork and os.register_at_fork are POSIX only; the cloner registered a fork hook at
    # import time, so on Windows every audit failed before it started.
    code = (
        "import os\n"
        "for name in ('fork', 'register_at_fork'): vars(os).pop(name, None)\n"
        "import hulansiao.core.processes, hulansiao.net.clone\n"
        "import hulansiao.engines.repo_forensics.gitinfo\n"
        "import hulansiao.service.adapters\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert result.returncode == 0, result.stderr


def test_windows_kill_ends_the_tree_then_the_process(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, Any]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(("run", argv))
        assert kwargs["timeout"] > 0
        assert kwargs["creationflags"] == 0x200  # the console's Ctrl+C cannot end taskkill
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(processes, "WINDOWS", True)
    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(os, "kill", lambda pid, sig: calls.append(("kill", (pid, sig))))
    kill_group(4242)
    assert calls[0][0] == "run"
    assert calls[0][1][0].endswith("taskkill.exe")
    assert calls[0][1][0].startswith(r"D:\Win")
    assert calls[0][1][1:] == ["/F", "/T", "/PID", "4242"]
    assert calls[1] == ("kill", (4242, signal.SIGTERM))


def test_windows_kill_still_ends_the_process_when_taskkill_cannot_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    killed: list[int] = []

    def missing(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        raise FileNotFoundError("taskkill.exe")

    def gone(pid: int, _sig: int) -> None:
        killed.append(pid)
        raise OSError("the process has exited")

    monkeypatch.setattr(processes, "WINDOWS", True)
    monkeypatch.setattr(subprocess, "run", missing)
    monkeypatch.setattr(os, "kill", gone)
    kill_group(77)  # neither failure escapes
    assert killed == [77]


def test_windows_start_uses_a_process_group_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class FakePopen:
        pid = 9191

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            seen["argv"] = argv
            seen.update(kwargs)

    monkeypatch.setattr(processes, "WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    start_group(("git", "--version"), env={"PATH": "x"}, cwd="C:/tmp")
    release(FakePopen.pid)
    assert seen["argv"] == ["git", "--version"]
    assert seen["creationflags"] == 0x200
    assert "start_new_session" not in seen
    assert seen["stdin"] is subprocess.DEVNULL


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_kill_group_stops_what_the_leader_started(tmp_path: Path) -> None:
    marker = tmp_path / "late"
    script = f'(sleep 1; touch "{marker}") & sleep 30'
    proc = start_group(["sh", "-c", script], env=dict(os.environ))
    try:
        out, err = Drain(proc.stdout), Drain(proc.stderr)
        with pytest.raises(subprocess.TimeoutExpired):
            wait(proc, (out, err), timeout=0.3, poll_s=0.05)
    finally:
        kill_group(proc.pid)
        proc.wait()
        release(proc.pid)
    time.sleep(1.5)
    assert not marker.exists()  # the background child died with the group


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell")
def test_wait_checks_the_callers_cancel_between_slices() -> None:
    class CancelledError(Exception):
        pass

    calls = 0

    def check() -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise CancelledError

    proc = start_group(["sh", "-c", "sleep 30"], env=dict(os.environ))
    try:
        pipes = (Drain(proc.stdout), Drain(proc.stderr))
        with pytest.raises(CancelledError):
            wait(proc, pipes, timeout=60, poll_s=0.05, check=check)
    finally:
        kill_group(proc.pid)
        proc.wait()
        release(proc.pid)
    assert proc.returncode == -signal.SIGKILL


# ------------------------------------------------- no moment at which a started group is lost


def _gone(pid: int, within: float) -> bool:
    """Whether pid is gone, waiting up to `within` seconds for it."""
    end = time.monotonic() + within
    while _alive(pid):
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def _alive(pid: int) -> bool:
    """A zombie (killed, not yet reaped) is not alive: where nothing reaps orphans, a
    container's first process that is not an init for one, it stays a zombie."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):  # PermissionError: the pid was reused
        return False
    return _state(pid) != "Z"


def _state(pid: int) -> str | None:
    """The state /proc shows for pid ("Z": a zombie, killed and not yet reaped); None when
    there is no /proc (macOS) or the process has been reaped."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    return stat.rpartition(")")[2].split()[0]


class StandIn:
    """A stand-in for git (`git` sleeps for a minute whatever it is asked), a repository for
    it (`repo`) and the file a child program writes the stand-in's pid to (`pid_file`)."""

    def __init__(self, work: Path) -> None:
        self.git = work / "git"
        self.repo = work / "repo"
        self.pid_file = work / "pid"

    def leader(self, result: subprocess.CompletedProcess[str]) -> int:
        """The pid the child program wrote; its standard error when it wrote none."""
        assert self.pid_file.exists(), result.stderr
        return int(self.pid_file.read_text(encoding="ascii"))


@pytest.fixture
def stand_in(tmp_path: Path) -> Iterator[StandIn]:
    sleep = shutil.which("sleep")
    assert sleep is not None
    stand_in = StandIn(tmp_path)
    stand_in.git.write_text(f'#!/bin/sh\nexec "{sleep}" 60\n', encoding="utf-8")
    stand_in.git.chmod(0o755)
    (stand_in.repo / ".git").mkdir(parents=True)
    yield stand_in
    # Whatever the test did, the stand-in does not outlive it.
    with contextlib.suppress(OSError, ValueError):
        os.killpg(int(stand_in.pid_file.read_text(encoding="ascii")), signal.SIGKILL)


@pytest.fixture
def quick_git(tmp_path: Path) -> Path:
    """A stand-in for git that exits at once, with return code 3."""
    git = tmp_path / "quick-git"
    git.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    git.chmod(0o755)
    return git


def _run(script: str, *args: str | Path) -> subprocess.CompletedProcess[str]:
    """Run a child program: Python code with args as sys.argv[1:]."""
    return subprocess.run(
        [sys.executable, "-c", script, *map(str, args)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _printed(result: subprocess.CompletedProcess[str]) -> Any:
    """What the child program printed as JSON; its standard error when it failed."""
    assert result.returncode == 0, result.stderr
    assert result.stdout, result.stderr
    return json.loads(result.stdout)


#: Ctrl+C arrives once the process runs but before Popen has returned: on a loaded machine git
#: can be well under way by then. sys.argv: the pid file, the entry point, the stand-in for git
#: and its repository. Prints git's return code as the interrupt left the entry point, before
#: the exit clean-up could kill it.
_CTRL_C_DURING_START = """\
import json, os, signal, subprocess, sys
from pathlib import Path

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
pid_file, entry, git, repo = Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4])
started = []


class InterruptedStart(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        started.append(self)
        pid_file.write_text(str(self.pid), encoding="ascii")
        os.kill(os.getpid(), signal.SIGINT)  # what a terminal's Ctrl+C does


subprocess.Popen = InterruptedStart
try:
    if entry == "run_group":
        from hulansiao.core.processes import run_group
        run_group([git], env=dict(os.environ), timeout=120, poll_s=0.05)
    elif entry == "run_git":
        from hulansiao.net.clone import run_git
        run_git([git], env=dict(os.environ), timeout=120)
    else:
        from hulansiao.engines.repo_forensics.gitinfo import read_git_info
        read_git_info(repo, git=git, timeout=120)
except KeyboardInterrupt:
    print(json.dumps([process.returncode for process in started]))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
@pytest.mark.parametrize("entry", ["run_group", "run_git", "read_git_info"])
def test_ctrl_c_while_git_starts_still_stops_it(stand_in: StandIn, entry: str) -> None:
    # KeyboardInterrupt was raised inside Popen, before the caller had the process to stop,
    # and git went on after the program had exited.
    result = _run(_CTRL_C_DURING_START, stand_in.pid_file, entry, stand_in.git, stand_in.repo)
    leader = stand_in.leader(result)
    # Killed and waited for before the interrupt left the entry point.
    assert _printed(result) == [-signal.SIGKILL]
    assert _gone(leader, GONE_S), f"git's stand-in {leader} outlived the program"


#: Ctrl+C is handled at each line of core.processes in turn, during a run that the caller's
#: cancel ends at its second check, so the interrupt also falls between that error and the
#: kill. Each run must end with KeyboardInterrupt, its group killed and waited for, nothing left
#: recorded, the registry's lock free and Python's handler back. sys.argv: the stand-in for
#: git. Prints how many lines passed, and the first run that broke a rule, or else the run past
#: the last line.
_CTRL_C_AT_EACH_LINE = """\
import json, os, signal, subprocess, sys

from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
git, started = sys.argv[1], []


class Recorded(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        started.append(self)


class Cancelled(Exception):
    pass


def run(at):
    lines = checks = 0
    where = None

    def line(frame, event, arg):
        nonlocal lines, where
        if event == "line":
            lines += 1
            if lines == at:  # what a Ctrl+C that Python handles at this line does
                where = f"{frame.f_code.co_name}:{frame.f_lineno}"
                signal.getsignal(signal.SIGINT)(signal.SIGINT, frame)
        return line

    def calls(frame, event, arg):
        return line if frame.f_code.co_filename == processes.__file__ else None

    def cancel():
        nonlocal checks
        checks += 1
        if checks == 2:
            raise Cancelled

    started.clear()
    sys.settrace(calls)
    try:
        processes.run_group([git], env=dict(os.environ), timeout=60, poll_s=0.01, check=cancel)
        ended = "returned"
    except BaseException as error:
        ended = type(error).__name__
    finally:
        sys.settrace(None)
    report = {
        "where": where,
        "ended": ended,
        "returncodes": [process.returncode for process in started],
        "recorded": sorted(processes._GROUPS.running),
        "lock_free": not processes._GROUPS.lock.locked(),
        "handler_back": signal.getsignal(signal.SIGINT) is signal.default_int_handler,
    }
    for process in started:
        if process.returncode is None:  # left running: stop it here, the report has it
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    return report


def kept_the_rules(report):
    return (
        report["ended"] == "KeyboardInterrupt"
        and all(code == -signal.SIGKILL for code in report["returncodes"])
        and not report["recorded"]
        and report["lock_free"]
        and report["handler_back"]
    )


subprocess.Popen = Recorded
at = 1
while (report := run(at))["where"] is not None and kept_the_rules(report):
    at += 1
print(json.dumps({"lines": at - 1, "last": report}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_a_ctrl_c_at_any_line_leaves_no_group_running(stand_in: StandIn) -> None:
    # A Ctrl+C just after the cancel (or the time limit) had ended the wait, before the kill
    # had begun, left git running, and the group was forgotten all the same.
    printed = _printed(_run(_CTRL_C_AT_EACH_LINE, stand_in.git))
    # Every line passed: the sweep ran past the last one, where the cancel ends the run.
    assert printed["last"] == {
        "where": None,
        "ended": "Cancelled",
        "returncodes": [-signal.SIGKILL],
        "recorded": [],
        "lock_free": True,
        "handler_back": True,
    }
    assert printed["lines"] >= 40  # starting, waiting, the cancel, the kill and the release


#: Ctrl+C arrives just as the group is being killed after a first Ctrl+C or a timeout.
#: sys.argv: the pid file, the stand-in for git, the first error. Prints the first error
#: and git's return code as the interrupt left run_group.
_CTRL_C_DURING_KILL = """\
import json, os, signal, subprocess, sys
from pathlib import Path

from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
pid_file, kill_group, started = Path(sys.argv[1]), processes.kill_group, []


class Recorded(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        started.append(self)
        if sys.argv[3] == "KeyboardInterrupt":
            os.kill(os.getpid(), signal.SIGINT)


def interrupted_kill(pid):
    pid_file.write_text(str(pid), encoding="ascii")
    os.kill(os.getpid(), signal.SIGINT)
    kill_group(pid)


subprocess.Popen, processes.kill_group = Recorded, interrupted_kill
try:
    processes.run_group([sys.argv[2]], env=dict(os.environ), timeout=0.5, poll_s=0.05)
except KeyboardInterrupt as interrupt:
    print(json.dumps({
        "first_error": type(interrupt.__context__).__name__,
        "returncodes": [process.returncode for process in started],
    }))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
@pytest.mark.parametrize("first_error", ["TimeoutExpired", "KeyboardInterrupt"])
def test_a_second_ctrl_c_does_not_stop_the_kill(stand_in: StandIn, first_error: str) -> None:
    result = _run(_CTRL_C_DURING_KILL, stand_in.pid_file, stand_in.git, first_error)
    leader = stand_in.leader(result)
    assert _printed(result) == {"first_error": first_error, "returncodes": [-signal.SIGKILL]}
    assert _gone(leader, GONE_S), f"git's stand-in {leader} outlived the program"


@pytest.fixture
def recorded_groups(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[subprocess.Popen[bytes]]]:
    """Keep each process available for inspection, even after its group is forgotten."""
    popen = subprocess.Popen
    started: list[subprocess.Popen[bytes]] = []

    def recorded(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        process = popen(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(processes, "_GROUPS", processes._Groups())
    monkeypatch.setattr(subprocess, "Popen", recorded)
    try:
        yield started
    finally:
        for process in started:
            kill_group(process.pid)
            process.wait(GONE_S)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_a_group_is_forgotten_only_once_it_is_gone(
    stand_in: StandIn,
    recorded_groups: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The group was forgotten when the kill had not happened, so the exit clean-up passed it by.
    def failed_kill(_pid: int) -> None:
        raise OSError("the kill failed")

    with monkeypatch.context() as patch:
        patch.setattr(processes, "kill_group", failed_kill)
        with pytest.raises(OSError, match="the kill failed"):
            run_group([str(stand_in.git)], env=dict(os.environ), timeout=0.2, poll_s=0.05)
    (process,) = recorded_groups
    assert list(processes._GROUPS.running) == [process.pid]
    processes._kill_running()  # what the interpreter runs as it exits
    assert process.wait(GONE_S) == -signal.SIGKILL


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_git_is_stopped_if_the_second_reader_cannot_start(
    stand_in: StandIn,
    recorded_groups: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = threading.Thread.start
    started = 0

    def start_once(thread: threading.Thread) -> None:
        nonlocal started
        started += 1
        if started == 2:
            raise RuntimeError("cannot start the second reader")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", start_once)
    with pytest.raises(RuntimeError, match="cannot start the second reader"):
        run_group([str(stand_in.git)], env=dict(os.environ), timeout=10, poll_s=0.05)
    (process,) = recorded_groups
    assert process.stderr is not None
    assert process.stderr.closed
    assert process.returncode == -signal.SIGKILL
    assert not processes._GROUPS.running


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_cancel_stops_a_helper_still_holding_the_pipes_after_git_exits(
    tmp_path: Path, recorded_groups: list[subprocess.Popen[bytes]]
) -> None:
    class CancelledError(Exception):
        pass

    def cancel_after_exit() -> None:
        (process,) = recorded_groups
        if process.poll() == 0:
            raise CancelledError

    helper = tmp_path / "helper"
    with pytest.raises(CancelledError):
        run_group(
            ["sh", "-c", 'sleep 60 & echo $! > "$1"', "git", str(helper)],
            env=dict(os.environ),
            timeout=20,
            poll_s=0.05,
            check=cancel_after_exit,
        )
    assert _gone(int(helper.read_text(encoding="ascii")), GONE_S)
    assert not processes._GROUPS.running


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="Linux /proc")
def test_a_recorded_group_keeps_its_pid_until_it_is_forgotten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Once the caller let go of a killed process that a Ctrl+C had stopped it waiting for,
    # subprocess reaped it as the next process started, its pid was free for another program,
    # and the exit clean-up would have killed that program's group.
    monkeypatch.setattr(processes, "_GROUPS", processes._Groups())
    proc = start_group(["sleep", "60"], env=dict(os.environ))
    pid = proc.pid
    kill_group(pid)
    del proc  # what the caller does once a Ctrl+C has ended the wait for it
    end = time.monotonic() + GONE_S
    while _state(pid) != "Z" and time.monotonic() < end:
        time.sleep(0.01)
    subprocess.run(["true"], check=True)  # subprocess reaps processes let go of as one starts
    assert _state(pid) == "Z"  # killed, not reaped: the pid is still this group's
    with processes._GROUPS.running.pop(pid) as proc:
        assert proc.wait(GONE_S) == -signal.SIGKILL


#: The system cannot end a killed process yet (it waits on a network drive that does not
#: answer, say) and Ctrl+C has been held back meanwhile. Prints how the wait ended and how often
#: it had polled the process by then.
_CTRL_C_WHILE_A_KILLED_PROCESS_HANGS = """\
import json, os, signal, subprocess

from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C


class Unending:
    def __init__(self):
        self.timeouts = []

    def wait(self, timeout):
        self.timeouts.append(timeout)
        if len(self.timeouts) == 3:  # the system has ended it at last
            return -signal.SIGKILL
        raise subprocess.TimeoutExpired(["git"], timeout)


proc = Unending()
try:
    with processes._HeldInterrupts() as interrupts:
        os.kill(os.getpid(), signal.SIGINT)
        processes._reap(proc, interrupts, 0.01)
    ended = "reaped"
except KeyboardInterrupt:
    ended = "KeyboardInterrupt"
quiet = Unending()
with processes._HeldInterrupts() as interrupts:
    processes._reap(quiet, interrupts, 0.01)
print(json.dumps({"ended": ended, "timeouts": proc.timeouts, "quiet": quiet.timeouts}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_ctrl_c_still_ends_the_wait_for_a_killed_process_that_does_not_end() -> None:
    # Held for the grace period, in which a killed process ends even on a busy machine, then
    # handed over at once.
    assert _printed(_run(_CTRL_C_WHILE_A_KILLED_PROCESS_HANGS)) == {
        "ended": "KeyboardInterrupt",
        "timeouts": [processes._REAP_GRACE_S],
        "quiet": [processes._REAP_GRACE_S, 0.01, 0.01],
    }


#: The system cannot end the killed git yet (here the kill does not take), and Ctrl+C arrives
#: as it is killed after the caller's cancel. sys.argv: the stand-in for git, the pid file.
#: Prints how run_group ended, whether Ctrl+C was held back for the grace period and no longer,
#: and whether git was still running and recorded for the exit clean-up.
_CTRL_C_WHILE_KILLED_GIT_HANGS = """\
import json, os, signal, subprocess, sys, time
from pathlib import Path

from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
processes._REAP_GRACE_S = 0.5
started, pressed = [], []


class Recorded(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        started.append(self)
        Path(sys.argv[2]).write_text(str(self.pid), encoding="ascii")


class Cancelled(Exception):
    pass


def cancel():
    raise Cancelled


def unending_kill(pid):  # git waits on a network drive that does not answer
    pressed.append(time.monotonic())
    os.kill(os.getpid(), signal.SIGINT)  # what a terminal's Ctrl+C does


kill_group, processes.kill_group, subprocess.Popen = processes.kill_group, unending_kill, Recorded
try:
    processes.run_group([sys.argv[1]], env=dict(os.environ), timeout=60, poll_s=0.01, check=cancel)
    ended = "returned"
except BaseException as error:
    ended = f"{type(error).__name__} after {type(error.__context__).__name__}"
waited = time.monotonic() - pressed[0]
(process,) = started
report = {
    "ended": ended,
    "held_for_the_grace": 0.5 <= waited < 5.0,
    "running": process.poll() is None,
    "recorded": list(processes._GROUPS.running) == [process.pid],
}
kill_group(process.pid)
process.wait()
processes.release(process.pid)
print(json.dumps(report))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_ctrl_c_ends_run_group_while_killed_git_does_not_end(stand_in: StandIn) -> None:
    result = _run(_CTRL_C_WHILE_KILLED_GIT_HANGS, stand_in.git, stand_in.pid_file)
    assert _printed(result) == {
        "ended": "KeyboardInterrupt after Cancelled",
        "held_for_the_grace": True,
        "running": True,
        "recorded": True,  # so the exit clean-up kills it again
    }


#: git exits by itself and Ctrl+C arrives just after the wait for it has returned. sys.argv: the
#: stand-in for git that exits at once. Prints how run_group ended, git's return code and the
#: groups still recorded.
_CTRL_C_AFTER_GIT_EXITS = """\
import json, os, signal, subprocess, sys

from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
started, wait = [], processes.wait


class Recorded(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        started.append(self)


def interrupted_wait(*args, **kwargs):
    wait(*args, **kwargs)
    os.kill(os.getpid(), signal.SIGINT)  # what a terminal's Ctrl+C does


subprocess.Popen, processes.wait = Recorded, interrupted_wait
try:
    processes.run_group([sys.argv[1]], env=dict(os.environ), timeout=60, poll_s=0.01)
    ended = "returned"
except BaseException as error:
    ended = type(error).__name__
print(json.dumps({
    "ended": ended,
    "returncodes": [process.returncode for process in started],
    "recorded": sorted(processes._GROUPS.running),
}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_ctrl_c_after_git_has_exited_leaves_nothing_recorded(quick_git: Path) -> None:
    assert _printed(_run(_CTRL_C_AFTER_GIT_EXITS, quick_git)) == {
        "ended": "KeyboardInterrupt",
        "returncodes": [3],
        "recorded": [],
    }


#: Ctrl+C arrives while the exit clean-up waits for the registry's lock, which another thread
#: holds as it starts git. sys.argv: the stand-in for git, the pid file. Prints how the clean-up
#: ended and the stand-in's return code after it.
_CTRL_C_WHILE_THE_EXIT_CLEAN_UP_WAITS = """\
import inspect, json, os, signal, subprocess, sys, threading, time
from pathlib import Path

from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
proc = processes.start_group([sys.argv[1]], env=dict(os.environ))
Path(sys.argv[2]).write_text(str(proc.pid), encoding="ascii")
source, first = inspect.getsourcelines(processes._kill_running)
lock_line = first + next(i for i, text in enumerate(source) if "_GROUPS.lock.acquire" in text)
main, holding = threading.main_thread(), threading.Event()


def waits_for_the_lock():
    frame = sys._current_frames().get(main.ident)
    code = processes._kill_running.__code__
    return frame is not None and frame.f_code is code and frame.f_lineno == lock_line


def start_another():
    with processes._GROUPS.lock:
        holding.set()
        end = time.monotonic() + 60
        while not waits_for_the_lock() and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.2)  # well inside the lock's acquire
        signal.pthread_kill(main.ident, signal.SIGINT)  # what a terminal's Ctrl+C does
        time.sleep(0.2)


threading.Thread(target=start_another, daemon=True).start()
holding.wait(60)
try:
    processes._kill_running()  # what the interpreter runs as it exits
    ended = "returned"
except KeyboardInterrupt:
    ended = "KeyboardInterrupt"
try:
    returncode = proc.wait(10)
except subprocess.TimeoutExpired:
    returncode = None
print(json.dumps({"ended": ended, "returncode": returncode}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_ctrl_c_while_the_exit_clean_up_waits_does_not_stop_it(stand_in: StandIn) -> None:
    # KeyboardInterrupt ended the wait for the lock, and nothing was killed.
    result = _run(_CTRL_C_WHILE_THE_EXIT_CLEAN_UP_WAITS, stand_in.git, stand_in.pid_file)
    assert _printed(result) == {"ended": "KeyboardInterrupt", "returncode": -signal.SIGKILL}


#: Another thread has been starting git for longer than the exit clean-up waits (git's program
#: on a network drive that does not answer). sys.argv: the stand-in for git, the pid file.
#: Prints whether the clean-up returned in time, whether it stopped new starts, and git's return
#: code after it.
_EXIT_WHILE_A_START_HANGS = """\
import json, os, subprocess, sys, threading, time
from pathlib import Path

from hulansiao.core import processes

processes._EXIT_WAIT_S = 0.2
proc = processes.start_group([sys.argv[1]], env=dict(os.environ))
Path(sys.argv[2]).write_text(str(proc.pid), encoding="ascii")
holding, done = threading.Event(), threading.Event()


def hanging_start():
    with processes._GROUPS.lock:
        holding.set()
        done.wait(60)


threading.Thread(target=hanging_start, daemon=True).start()
holding.wait(60)
began = time.monotonic()
processes._kill_running()  # what the interpreter runs as it exits
took = time.monotonic() - began
done.set()
try:
    returncode = proc.wait(10)
except subprocess.TimeoutExpired:
    returncode = None
print(json.dumps({
    "returned_in_time": took < 5.0,
    "exiting": processes._GROUPS.exiting,
    "returncode": returncode,
}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_the_exit_clean_up_does_not_wait_for_a_start_that_hangs(stand_in: StandIn) -> None:
    result = _run(_EXIT_WHILE_A_START_HANGS, stand_in.git, stand_in.pid_file)
    assert _printed(result) == {
        "returned_in_time": True,
        "exiting": True,
        "returncode": -signal.SIGKILL,
    }


#: The program has a SIGINT handler of its own (asyncio.run installs one) and Ctrl+C arrives
#: while git starts. sys.argv: the stand-in for git that exits at once.
_OWN_HANDLER = """\
import json, os, signal, subprocess, sys

from hulansiao.core.processes import run_group

calls = []


def handler(signum, frame):
    calls.append(signum)


class InterruptedStart(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGINT)
        calls.append("started")


signal.signal(signal.SIGINT, handler)
subprocess.Popen = InterruptedStart
result = run_group([sys.argv[1]], env=dict(os.environ), timeout=60, poll_s=0.05)
print(json.dumps({
    "calls": calls,
    "returncode": result.returncode,
    "handler_back": signal.getsignal(signal.SIGINT) is handler,
}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_a_held_ctrl_c_reaches_the_programs_own_handler_once_git_has_started(
    quick_git: Path,
) -> None:
    assert _printed(_run(_OWN_HANDLER, quick_git)) == {
        "calls": ["started", signal.SIGINT],
        "returncode": 3,
        "handler_back": True,
    }


#: The program's own handler asks the program to stop on a first Ctrl+C and installs one that
#: forces it to on the next; two arrive while git starts. sys.argv: the stand-in for git.
_GRACEFUL_THEN_FORCED = """\
import json, os, signal, subprocess, sys

from hulansiao.core import processes

calls, started = [], []


class Forced(Exception):
    pass


def force(signum, frame):
    calls.append("force")
    raise Forced


def graceful(signum, frame):
    calls.append("graceful")
    signal.signal(signal.SIGINT, force)


class InterruptedStart(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        started.append(self)
        os.kill(os.getpid(), signal.SIGINT)  # what a terminal's Ctrl+C does, twice
        os.kill(os.getpid(), signal.SIGINT)


signal.signal(signal.SIGINT, graceful)
subprocess.Popen = InterruptedStart
try:
    processes.run_group([sys.argv[1]], env=dict(os.environ), timeout=60, poll_s=0.01)
    ended = "returned"
except BaseException as error:
    ended = type(error).__name__
print(json.dumps({
    "calls": calls,
    "ended": ended,
    "returncodes": [process.returncode for process in started],
    "recorded": sorted(processes._GROUPS.running),
    "handler": signal.getsignal(signal.SIGINT).__name__,
}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_a_handler_that_installs_another_gets_its_way(stand_in: StandIn) -> None:
    # The second Ctrl+C went to the first handler again, git ran on, and the first handler was
    # put back afterwards.
    assert _printed(_run(_GRACEFUL_THEN_FORCED, stand_in.git)) == {
        "calls": ["graceful", "force"],
        "ended": "Forced",
        "returncodes": [-signal.SIGKILL],
        "recorded": [],
        "handler": "force",
    }


#: unittest's catch-break option (-c) installs a handler that stops the test run gently on a
#: first Ctrl+C, but only while it is the handler installed. sys.argv: the stand-in for git that
#: exits at once.
_UNITTEST_CATCH_BREAK = """\
import json, os, signal, subprocess, sys, unittest

from hulansiao.core import processes


class InterruptedStart(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGINT)  # what a terminal's Ctrl+C does


signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
unittest.installHandler()
result = unittest.TestResult()
unittest.registerResult(result)
handler = signal.getsignal(signal.SIGINT)
subprocess.Popen = InterruptedStart
completed = processes.run_group([sys.argv[1]], env=dict(os.environ), timeout=60, poll_s=0.01)
print(json.dumps({
    "returncode": completed.returncode,
    "should_stop": result.shouldStop,
    "handler_back": signal.getsignal(signal.SIGINT) is handler,
}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_a_handler_that_checks_it_is_installed_still_handles_ctrl_c(quick_git: Path) -> None:
    # unittest's handler found another one installed and raised KeyboardInterrupt instead.
    assert _printed(_run(_UNITTEST_CATCH_BREAK, quick_git)) == {
        "returncode": 3,
        "should_stop": True,
        "handler_back": True,
    }


#: The program ignores Ctrl+C (SIG_IGN) from the start or after one interrupt. Two arrive
#: while git starts, and the caller's cancel ends the run at its second check.
#: sys.argv: the stand-in for git, "start" or "handler".
_HANDLER_THEN_IGNORED = """\
import json, os, signal, subprocess, sys

from hulansiao.core import processes

calls, started, checks = [], [], []


def handler(signum, frame):
    calls.append(signum)
    signal.signal(signal.SIGINT, signal.SIG_IGN)


class InterruptedStart(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        started.append(self)
        if sys.argv[2] == "start":
            assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN
        os.kill(os.getpid(), signal.SIGINT)  # what a terminal's Ctrl+C does, twice
        os.kill(os.getpid(), signal.SIGINT)


class Cancelled(Exception):
    pass


def cancel():
    checks.append(1)
    if len(checks) == 2:
        raise Cancelled


signal.signal(signal.SIGINT, signal.SIG_IGN if sys.argv[2] == "start" else handler)
subprocess.Popen = InterruptedStart
try:
    processes.run_group([sys.argv[1]], env=dict(os.environ), timeout=60, poll_s=0.01, check=cancel)
    ended = "returned"
except BaseException as error:
    ended = type(error).__name__
print(json.dumps({
    "calls": calls,
    "ended": ended,
    "returncodes": [process.returncode for process in started],
    "ignored": signal.getsignal(signal.SIGINT) == signal.SIG_IGN,
}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
@pytest.mark.parametrize("since", ["start", "handler"])
def test_ignored_ctrl_c_stays_ignored(stand_in: StandIn, since: str) -> None:
    assert _printed(_run(_HANDLER_THEN_IGNORED, stand_in.git, since)) == {
        "calls": [] if since == "start" else [signal.SIGINT],
        "ended": "Cancelled",
        "returncodes": [-signal.SIGKILL],
        "ignored": True,
    }


#: Ctrl+C is left to the system (SIG_DFL), which ends the program at once: from the start, or
#: from a first Ctrl+C on, which the program's own handler gets. Ctrl+C arrives while git
#: starts. sys.argv: the pid file, the stand-in for git, "start" or "handler".
_LEFT_TO_THE_SYSTEM = """\
import os, signal, subprocess, sys
from pathlib import Path

from hulansiao.core import processes

pid_file, git, since = Path(sys.argv[1]), sys.argv[2], sys.argv[3]


def handler(signum, frame):
    print("handler", flush=True)
    signal.signal(signal.SIGINT, signal.SIG_DFL)


class InterruptedStart(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        pid_file.write_text(str(self.pid), encoding="ascii")
        for _ in range(1 if since == "start" else 2):
            os.kill(os.getpid(), signal.SIGINT)  # what a terminal's Ctrl+C does


def still_waiting():
    print("still waiting", flush=True)
    raise AssertionError("Ctrl+C should have ended the wait before the first cancel check")


signal.signal(signal.SIGINT, signal.SIG_DFL if since == "start" else handler)
subprocess.Popen = InterruptedStart
try:
    processes.run_group([git], env=dict(os.environ), timeout=60, poll_s=0.01, check=still_waiting)
    print("returned", flush=True)
except KeyboardInterrupt:  # under SIG_DFL, Ctrl+C ends the program instead
    print("caught", flush=True)
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
@pytest.mark.parametrize(("since", "printed"), [("start", ""), ("handler", "handler\n")])
def test_ctrl_c_left_to_the_system_ends_the_program_once_git_is_gone(
    stand_in: StandIn, since: str, printed: str
) -> None:
    # The program ended inside Popen, and git went on; or it got KeyboardInterrupt instead.
    result = _run(_LEFT_TO_THE_SYSTEM, stand_in.pid_file, stand_in.git, since)
    leader = stand_in.leader(result)
    assert result.returncode == -signal.SIGINT, result.stderr
    assert result.stdout == printed
    assert _gone(leader, GONE_S), f"git's stand-in {leader} outlived the program"


#: The handler of another signal raises just as Ctrl+C is held back (signal.signal() runs such
#: handlers as it returns) or handed back (it runs them before it installs the handler).
#: Prints, for each, how the block ended and whether Python's handler was in place after it.
_ANOTHER_SIGNAL_MEANWHILE = """\
import json, signal

from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
install, report = signal.signal, {}


class Terminated(Exception):
    pass


def raising_once(when):
    raised = []

    def patched(signum, handler):
        holds = isinstance(getattr(handler, "__self__", None), processes._HeldInterrupts)
        if not raised and holds == (when == "as Ctrl+C is held back"):
            raised.append(when)
            if holds:
                install(signum, handler)
            raise Terminated
        return install(signum, handler)

    return patched


for when in ("as Ctrl+C is held back", "as it is handed back"):
    signal.signal = raising_once(when)
    try:
        with processes._HeldInterrupts():
            pass
        ended = "returned"
    except Terminated:
        ended = "Terminated"
    finally:
        signal.signal = install
    back = signal.getsignal(signal.SIGINT) is signal.default_int_handler
    report[when] = {"ended": ended, "handler_back": back}
print(json.dumps(report))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_another_signals_handler_cannot_leave_ctrl_c_held_back() -> None:
    # Ctrl+C was held back for good: no later one reached the program.
    expected = {"ended": "Terminated", "handler_back": True}
    assert _printed(_run(_ANOTHER_SIGNAL_MEANWHILE)) == {
        "as Ctrl+C is held back": expected,
        "as it is handed back": expected,
    }


#: A second Ctrl+C arrives just as the program's handler is done with the first, and the
#: handler raises for it: signal.signal() runs the handler for it before it holds Ctrl+C back
#: again. A third arrives as git is killed. sys.argv: the stand-in for git.
_CTRL_C_AS_THE_HOLD_RESUMES = """\
import json, os, signal, subprocess, sys

from hulansiao.core import processes

install, calls, started, kill_group = signal.signal, [], [], processes.kill_group


def handler(signum, frame):  # stops gently on the first Ctrl+C, raises on the next ones
    calls.append(signum)
    if len(calls) > 1:
        raise KeyboardInterrupt


def arriving(signum, new):  # the second Ctrl+C, as the hold is installed again
    if new != handler and signal.getsignal(signum) is handler and len(calls) == 1:
        handler(signum, None)
    return install(signum, new)


class InterruptedStart(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        started.append(self)
        os.kill(os.getpid(), signal.SIGINT)  # what a terminal's Ctrl+C does


def interrupted_kill(pid):
    os.kill(os.getpid(), signal.SIGINT)  # the third one
    kill_group(pid)


install(signal.SIGINT, handler)
signal.signal, subprocess.Popen, processes.kill_group = arriving, InterruptedStart, interrupted_kill
try:
    processes.run_group([sys.argv[1]], env=dict(os.environ), timeout=60, poll_s=0.01)
    ended = "returned"
except BaseException as error:
    ended = type(error).__name__
signal.signal = install
print(json.dumps({
    "calls": len(calls),
    "ended": ended,
    "returncodes": [process.returncode for process in started],
    "recorded": sorted(processes._GROUPS.running),
    "handler_back": signal.getsignal(signal.SIGINT) is handler,
}))
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_ctrl_c_as_the_hold_resumes_still_leaves_it_in_place(stand_in: StandIn) -> None:
    # The handler stayed installed, so the third Ctrl+C cut the kill short and git ran on.
    assert _printed(_run(_CTRL_C_AS_THE_HOLD_RESUMES, stand_in.git)) == {
        "calls": 3,
        "ended": "KeyboardInterrupt",
        "returncodes": [-signal.SIGKILL],
        "recorded": [],
        "handler_back": True,
    }


#: The program exits while a daemon thread (a server's worker) is starting git, and Popen
#: returns late, as on a loaded machine. sys.argv: the pid file, the stand-in for git.
_EXIT_DURING_START = """\
import os, signal, subprocess, sys, threading, time
from pathlib import Path

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
pid_file, git = Path(sys.argv[1]), sys.argv[2]
started = threading.Event()


class SlowStart(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        pid_file.write_text(str(self.pid), encoding="ascii")
        started.set()
        time.sleep(2.0)


class SlowRecord(dict):
    def __setitem__(self, pid, proc):
        time.sleep(1.0)
        super().__setitem__(pid, proc)


subprocess.Popen = SlowStart
from hulansiao.core import processes
from hulansiao.net.clone import run_git

processes._GROUPS.running = SlowRecord()

worker = threading.Thread(
    target=run_git, args=([git],), kwargs={"env": dict(os.environ), "timeout": 120}, daemon=True
)
worker.start()
started.wait(60)
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_a_group_still_starting_when_the_program_exits_is_killed(stand_in: StandIn) -> None:
    # The exit clean-up ran before the group was recorded and killed nothing.
    result = _run(_EXIT_DURING_START, stand_in.pid_file, stand_in.git)
    leader = stand_in.leader(result)
    assert result.returncode == 0, result.stderr
    assert _gone(leader, GONE_S), f"git's stand-in {leader} outlived the program"


def test_no_group_starts_after_the_exit_clean_up(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[Any] = []
    monkeypatch.setattr(processes, "_GROUPS", processes._Groups())
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **_kwargs: started.append(args))
    processes._kill_running()  # what the interpreter runs as it exits
    with pytest.raises(ExitingError, match="exiting"):
        run_group(["git", "--version"], env={}, timeout=5, poll_s=0.05)
    assert started == []


#: Another thread holds the registry's lock (it is starting git) when this one forks; the child
#: then runs the exit clean-up. sys.argv: the stand-in for git.
_FORK_WHILE_STARTING = """\
import json, os, sys, threading, time, warnings

warnings.simplefilter("ignore", DeprecationWarning)  # fork() in a process with threads
from hulansiao.core import processes

proc = processes.start_group([sys.argv[1]], env=dict(os.environ))
holding, done = threading.Event(), threading.Event()


def hold():
    with processes._GROUPS.lock:
        holding.set()
        done.wait(60)


threading.Thread(target=hold, daemon=True).start()
holding.wait(60)
child = os.fork()
if child == 0:
    if processes._GROUPS.lock.locked() or processes._GROUPS.running:
        os._exit(1)
    processes._kill_running()
    os._exit(0)
done.set()
end = time.monotonic() + 10
while not (status := os.waitpid(child, os.WNOHANG))[0] and time.monotonic() < end:
    time.sleep(0.05)
finished = status == (child, 0)
if not status[0]:
    os.kill(child, 9)
    os.waitpid(child, 0)
alive = proc.poll() is None
processes.kill_group(proc.pid)
proc.wait()
processes.release(proc.pid)
print(json.dumps({"child_finished": finished, "parent_group_alive": alive}))
"""


#: Another thread forks while run_group holds back Ctrl+C in the main thread; the child sends
#: itself Ctrl+C. sys.argv: the stand-in for git. Prints whether the child got KeyboardInterrupt.
_FORK_WHILE_HOLDING = """\
import json, os, signal, sys, threading, time, warnings

warnings.simplefilter("ignore", DeprecationWarning)  # fork() in a process with threads
from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores Ctrl+C
forked = {}


def holding():
    held = getattr(signal.getsignal(signal.SIGINT), "__self__", None)
    return isinstance(held, processes._HeldInterrupts)


def fork_while_holding():
    end = time.monotonic() + 60
    while not holding() and time.monotonic() < end:
        time.sleep(0.01)
    child = os.fork()
    if child == 0:
        try:
            os.kill(os.getpid(), signal.SIGINT)  # what a terminal's Ctrl+C does
        except KeyboardInterrupt:
            os._exit(0)
        os._exit(1)
    forked["interrupted"] = os.waitpid(child, 0)[1] == 0


class Cancelled(Exception):
    pass


def cancel():
    if forked:
        raise Cancelled


forker = threading.Thread(target=fork_while_holding)
forker.start()
try:
    processes.run_group([sys.argv[1]], env=dict(os.environ), timeout=60, poll_s=0.01, check=cancel)
except Cancelled:
    pass
forker.join()
print(json.dumps(forked))
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork")
def test_a_child_forked_while_ctrl_c_is_held_back_gets_it(stand_in: StandIn) -> None:
    # The child inherited the hold and swallowed every Ctrl+C.
    assert _printed(_run(_FORK_WHILE_HOLDING, stand_in.git)) == {"interrupted": True}


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork")
def test_a_forked_child_neither_waits_for_the_lock_nor_kills_the_parents_groups(
    stand_in: StandIn,
) -> None:
    assert _printed(_run(_FORK_WHILE_STARTING, stand_in.git)) == {
        "child_finished": True,
        "parent_group_alive": True,
    }


def test_exit_cleanup_still_runs_when_the_interpreter_refuses_signal_handlers() -> None:
    # A sub-interpreter can have a main thread but cannot install signal handlers. Repeated
    # attempts to restore a handler that never changed used to exhaust the Python stack.
    script = """\
import json, os, signal, sys
from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)
attempts = []

def refuse(*args):
    attempts.append(1)
    raise ValueError("signal only works in main thread of the main interpreter")

signal.signal = refuse
command = [sys.executable, "-c", "raise SystemExit(3)"]
result = processes.run_group(command, env=dict(os.environ), timeout=30, poll_s=0.05)
processes._kill_running()
print(json.dumps([result.returncode, processes._GROUPS.exiting, len(attempts)]))
"""
    assert _printed(_run(script)) == [3, True, 2]


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_cleanup_replays_the_next_interrupt_even_if_the_first_handler_raises() -> None:
    script = """\
import json, signal
from hulansiao.core import processes

calls = []

def force(*args):
    calls.append("force")
    raise SystemExit(2)

def graceful(*args):
    calls.append("graceful")
    signal.signal(signal.SIGINT, force)
    raise KeyboardInterrupt

signal.signal(signal.SIGINT, graceful)
try:
    with processes._HeldInterrupts():
        signal.raise_signal(signal.SIGINT)
        signal.raise_signal(signal.SIGINT)
        calls.append("cleanup finished")
except SystemExit as exc:
    calls.append(exc.code)
print(json.dumps(calls))
"""
    assert _printed(_run(script)) == ["cleanup finished", "graceful", "force", 2]


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_ctrl_c_interrupts_the_callers_check_before_it_returns(stand_in: StandIn) -> None:
    # A clone size check walks a whole directory and may take longer than a wait slice.
    script = """\
import json, os, signal, sys
from hulansiao.core import processes

signal.signal(signal.SIGINT, signal.default_int_handler)
calls = []

def check():
    calls.append("checking")
    signal.raise_signal(signal.SIGINT)
    calls.append("continued")

try:
    processes.run_group([sys.argv[1]], env=dict(os.environ), check=check, timeout=5, poll_s=0.01)
except KeyboardInterrupt:
    print(json.dumps([calls, list(processes._GROUPS.running)]))
"""
    assert _printed(_run(script, stand_in.git)) == [["checking"], []]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork")
def test_a_forked_child_drops_all_nested_holds_and_the_parents_pending_interrupts() -> None:
    script = """\
import json, os, signal
from hulansiao.core import processes

calls = []
def handler(*args):
    calls.append(os.getpid())

signal.signal(signal.SIGINT, handler)
with processes._HeldInterrupts(), processes._HeldInterrupts():
    signal.raise_signal(signal.SIGINT)
    child = os.fork()
    if child == 0:
        signal.raise_signal(signal.SIGINT)
        os._exit(0 if calls == [os.getpid()] else 1)
    status = os.waitpid(child, 0)[1]
print(json.dumps([status, calls == [os.getpid()]]))
"""
    assert _printed(_run(script)) == [0, True]
