"""Child processes that stop as a whole: the POSIX path for real, the Windows path by its calls."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from hulansiao.core import processes
from hulansiao.core.processes import Drain, kill_group, release, start_group, wait


def test_modules_import_where_fork_hooks_do_not_exist() -> None:
    # os.fork and os.register_at_fork are POSIX only; the cloner registered a fork hook at
    # import time, so on Windows every audit failed before it started.
    code = (
        "import os; del os.fork, os.register_at_fork\n"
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
