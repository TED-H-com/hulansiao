"""Server launch policy: loopback default, explicit remote opt-in, Host names, exit hook."""

from __future__ import annotations

import signal
import threading

import pytest
import uvicorn

from hulansiao.core.errors import ConfigError
from hulansiao.service.config import load_settings
from hulansiao.web import server
from hulansiao.web.app import DEFAULT_ALLOWED_HOSTS, WebConfig


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("127.0.0.2", True),
        ("::1", True),
        ("[::1]", True),
        ("localhost", True),
        ("LOCALHOST", True),
        ("0.0.0.0", False),
        ("::", False),
        ("192.0.2.10", False),
        ("example.com", False),
    ],
)
def test_is_loopback(host: str, loopback: bool) -> None:
    assert server.is_loopback(host) is loopback


def test_remote_bind_needs_explicit_opt_in() -> None:
    server.check_bind("127.0.0.1", allow_remote=False)
    server.check_bind("0.0.0.0", allow_remote=True)
    with pytest.raises(ConfigError, match=r"refusing to listen on 0\.0\.0\.0") as refused:
        server.check_bind("0.0.0.0", allow_remote=False)
    assert "--allow-remote" in refused.value.hint
    config = WebConfig(settings=load_settings(env={}))
    with pytest.raises(ConfigError):
        server.serve(config, host="192.0.2.10", port=8790)


def test_allowed_host_names() -> None:
    assert server.allowed_hosts_for("127.0.0.1") == DEFAULT_ALLOWED_HOSTS
    assert server.allowed_hosts_for("0.0.0.0", ["Audit.Example.", "[::1]"]) == (
        *DEFAULT_ALLOWED_HOSTS,
        "audit.example.",
    )
    assert server.allowed_hosts_for("192.0.2.10")[-1] == "192.0.2.10"
    assert "::" not in server.allowed_hosts_for("::")


def test_exit_signal_closes_jobs_once_off_the_signal_thread() -> None:
    calls: list[str] = []
    done = threading.Event()

    def on_exit() -> None:
        calls.append(threading.current_thread().name)
        done.set()

    async def app(scope: object, receive: object, send: object) -> None:
        raise AssertionError("not served")

    instance = server._Server(uvicorn.Config(app), on_exit=on_exit)
    instance.handle_exit(signal.SIGTERM, None)
    instance.handle_exit(signal.SIGTERM, None)
    assert done.wait(5)
    assert calls == ["hulansiao-close"]
    assert instance.should_exit
