"""Local Mock Upstream server: composition, settings, binding and the module entry point."""

from __future__ import annotations

import asyncio
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest
from starlette.routing import BaseRoute, Mount, Route

from hulansiao import __version__
from hulansiao.core.errors import ConfigError
from hulansiao.mock_upstream.__main__ import INTERRUPTED, main
from hulansiao.mock_upstream.server import ROUTE_MODULES, bind, bound_url, create_app


def _get(app_path: str, tmp_dir: Path | None = None) -> httpx.Response:
    app = create_app(tmp_dir)

    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://mock.test") as http:
            return await http.get(app_path)

    return asyncio.run(send())


def test_health_reports_the_service_and_version() -> None:
    response = _get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "hulansiao-mock-upstream",
        "version": __version__,
    }


def _prefixes(routes: list[BaseRoute]) -> set[str]:
    return {r.path.split("/")[1] for r in routes if isinstance(r, Route | Mount)}


def test_every_route_module_is_mounted_under_its_own_prefixes() -> None:
    app = create_app()
    assert "/health" in {route.path for route in app.routes if isinstance(route, Route)}
    served = _prefixes(app.routes)
    owned: list[set[str]] = [_prefixes(list(module_routes())) for module_routes in ROUTE_MODULES]
    for prefixes in owned:
        assert prefixes <= served
    assert sum(len(prefixes) for prefixes in owned) == len(set().union(*owned))  # no overlap
    assert {"anthropic", "openai", "openrouter", "gemini", "ollama"} <= served
    assert {"crossref", "openalex", "semantic_scholar", "arxiv"} <= served
    assert {"cofacts", "tfc", "mygopen", "news"} <= served


def test_settings_reach_the_app_state(tmp_path: Path) -> None:
    app = create_app(tmp_path, slow_s=0.5)
    assert (app.state.data_dir, app.state.slow_s) == (tmp_path, 0.5)


def test_a_missing_data_directory_or_negative_delay_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        create_app(tmp_path / "missing")
    with pytest.raises(ConfigError, match="slow_s"):
        create_app(slow_s=-1.0)


def test_main_reports_configuration_errors_with_a_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--data-dir", str(tmp_path / "missing")]) == ConfigError.exit_code
    err = capsys.readouterr().err
    assert err.startswith("error: the mock upstream data directory")
    assert "hint: Pass an existing directory" in err


@pytest.mark.sockets
def test_bind_picks_a_free_loopback_port_and_reports_a_busy_one() -> None:
    sock = bind("127.0.0.1", 0)
    try:
        url = bound_url(sock)
        match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)", url)
        assert match is not None
        assert int(match.group(1)) > 0
        with pytest.raises(ConfigError, match="cannot listen"):
            bind("127.0.0.1", int(match.group(1))).close()
    finally:
        sock.close()


@pytest.mark.sockets
@pytest.mark.usefixtures("terminal_sigint")
def test_the_module_entry_point_serves_over_tcp_on_a_free_port(tmp_path: Path) -> None:
    (tmp_path / "llm").mkdir()
    (tmp_path / "llm" / "scripted.txt").write_text("scripted answer", encoding="utf-8")
    command = [sys.executable, "-m", "hulansiao.mock_upstream", "--data-dir", str(tmp_path)]
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ) as process:
        watchdog = threading.Timer(60, process.kill)
        watchdog.start()
        try:
            assert process.stdout is not None
            first = process.stdout.readline()
            exported = process.stdout.readline()
            url = first.rsplit(" ", 1)[-1].strip()
            assert re.fullmatch(r"http://127\.0\.0\.1:\d+", url), first
            assert exported.strip() == f"export HULANSIAO_MOCK_UPSTREAM={url}"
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
        assert process.stderr is not None
        assert "Traceback" not in process.stderr.read()
    assert process.returncode == INTERRUPTED
