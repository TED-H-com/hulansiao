"""`hulansiao mock-upstream`: the Local Mock Upstream started through the product's CLI."""

from __future__ import annotations

import re
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest

from hulansiao_testkit.server import isolated_env

BANNER = "hulansiao mock upstream listening on "
#: Exit status after Ctrl+C, as shells report a SIGINT.
INTERRUPTED = 130


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "hulansiao", "mock-upstream", *args],
        cwd=cwd,
        env=isolated_env(cwd, {"COLUMNS": "200"}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.sockets
@pytest.mark.usefixtures("terminal_sigint")
def test_it_prints_the_url_serves_the_mocks_and_stops_on_ctrl_c(tmp_path: Path) -> None:
    (tmp_path / "llm").mkdir()
    (tmp_path / "llm" / "scripted.txt").write_text("scripted answer", encoding="utf-8")
    command = [sys.executable, "-m", "hulansiao", "mock-upstream", "--port", "0"]
    with subprocess.Popen(
        [*command, "--data-dir", str(tmp_path)],
        cwd=tmp_path,
        env=isolated_env(tmp_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        watchdog = threading.Timer(60, process.kill)
        watchdog.start()
        try:
            assert process.stdout is not None
            first = process.stdout.readline()
            exported = process.stdout.readline()
            assert first.startswith(BANNER), first
            url = first.removeprefix(BANNER).strip()
            assert re.fullmatch(r"http://127\.0\.0\.1:\d+", url), first
            assert exported == f"export HULANSIAO_MOCK_UPSTREAM={url}\n"
            with httpx.Client(base_url=url, trust_env=False, timeout=30) as http:
                assert http.get("/health").json()["status"] == "ok"
                body = {
                    "model": "scripted",
                    "stream": False,
                    "messages": [{"role": "user", "content": "hello"}],
                }
                answer = http.post("/ollama/api/chat", json=body).json()
                assert answer["message"]["content"] == "scripted answer"
        finally:
            process.send_signal(signal.SIGINT)
            process.wait(timeout=30)
            watchdog.cancel()
        assert process.stdout.read() == ""  # the two banner lines and nothing else
        assert process.stderr is not None
        assert "Traceback" not in process.stderr.read()
    assert process.returncode == INTERRUPTED


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.10", "mock.example"])
def test_a_non_loopback_host_is_refused_before_anything_listens(tmp_path: Path, host: str) -> None:
    result = _run("--host", host, "--port", "0", cwd=tmp_path)
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert (
        f"error (input_error): the mock upstream listens only on a loopback address, not {host}"
        in result.stderr
    )
    assert "hint: It accepts any API key, so it stays on this machine" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.sockets
def test_a_busy_port_is_a_configuration_error_with_a_hint(tmp_path: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as busy:
        port = busy.getsockname()[1]
        result = _run("--port", str(port), cwd=tmp_path)
    assert result.returncode == 3, result.stderr
    assert result.stdout == ""
    assert f"the mock upstream cannot listen on 127.0.0.1 port {port}" in result.stderr
    assert "hint: Choose another --port (0 picks a free one)" in result.stderr
    assert "Traceback" not in result.stderr
