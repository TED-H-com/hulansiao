"""Run `python -m hulansiao serve` on a free loopback port for end-to-end tests."""

from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import httpx


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@dataclass(frozen=True)
class RunningServer:
    base_url: str
    port: int
    process: subprocess.Popen[bytes]
    log_path: Path


#: Variables that make typer or rich style output that is not going to a terminal: typer
#: forces a terminal under GitHub Actions, and the escape codes then split words in stderr.
TERMINAL_FORCING: Final = frozenset(
    {"GITHUB_ACTIONS", "FORCE_COLOR", "PY_COLORS", "TTY_COMPATIBLE", "TTY_INTERACTIVE"}
)


def isolated_env(workdir: Path, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The current environment minus the developer's own hulansiao config and history, and
    minus what would style the output, so a subprocess prints what a user's pipe receives."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("HULANSIAO_")
        and not key.endswith("_API_KEY")
        and key not in TERMINAL_FORCING
    }
    env.update(
        {
            "NO_COLOR": "1",
            "XDG_CONFIG_HOME": str(workdir / ".xdg-config"),
            "XDG_DATA_HOME": str(workdir / ".xdg-data"),
        }
    )
    env.update(extra or {})
    return env


#: How often a server is started on a new port when another process took the free one first.
PORT_ATTEMPTS = 3


@contextlib.contextmanager
def running_server(
    workdir: Path, *args: str, env: Mapping[str, str] | None = None, timeout_s: float = 60.0
) -> Iterator[RunningServer]:
    """Start the server, wait for /api/health, and stop it (SIGTERM, then SIGKILL) on exit.

    free_port() closes its socket before the server binds, so on a busy machine another process
    can take the port in between; the server is then started again on a new port.
    """
    server = _start(workdir, args, env, timeout_s)
    try:
        yield server
    finally:
        _stop(server.process)


def _start(
    workdir: Path, args: tuple[str, ...], env: Mapping[str, str] | None, timeout_s: float
) -> RunningServer:
    attempt = 1
    while True:
        port = free_port()
        log_path = workdir / f"serve-{port}.log"
        base_url = f"http://127.0.0.1:{port}"
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "hulansiao", "serve", "--port", str(port), *args],
                cwd=workdir,
                env=isolated_env(workdir, env),
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        try:
            _wait_healthy(process, base_url, log_path, timeout_s)
        except RuntimeError:
            _stop(process)
            taken = "address already in use" in log_path.read_text("utf-8", errors="replace")
            if taken and attempt < PORT_ATTEMPTS:
                attempt += 1
                continue
            raise
        except BaseException:
            _stop(process)
            raise
        return RunningServer(base_url, port, process, log_path)


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _wait_healthy(
    process: subprocess.Popen[bytes], base_url: str, log_path: Path, timeout_s: float
) -> None:
    deadline = time.monotonic() + timeout_s
    with httpx.Client(base_url=base_url, trust_env=False, timeout=2) as client:
        while True:
            if process.poll() is not None:
                log = log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(f"server exited with {process.returncode}:\n{log}")
            with contextlib.suppress(httpx.HTTPError):
                if client.get("/api/health").status_code == httpx.codes.OK:
                    return
            if time.monotonic() > deadline:
                raise TimeoutError(f"server did not become healthy within {timeout_s} s")
            time.sleep(0.1)
