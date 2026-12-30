"""Run the web app under uvicorn: loopback by default, quick and clean shutdown.

On SIGINT / SIGTERM the job manager is closed first (queued and running audits are
cancelled), so open SSE and WebSocket streams receive a terminal event and the server can
drain its connections instead of waiting for audits to finish.
"""

from __future__ import annotations

import ipaddress
import threading
from collections.abc import Callable, Sequence
from types import FrameType
from typing import Final

import uvicorn

from hulansiao.core.errors import ConfigError
from hulansiao.web.app import DEFAULT_ALLOWED_HOSTS, WebConfig, create_app
from hulansiao.web.jobs import JobManager

DEFAULT_PORT: Final = 8790
GRACEFUL_SHUTDOWN_S: Final = 10


WILDCARD_HOSTS: Final = frozenset({"0.0.0.0", "::"})  # noqa: S104 - named to be refused


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def check_bind(host: str, *, allow_remote: bool) -> None:
    """Refuse a non-loopback listen address unless the operator explicitly allowed it."""
    if not is_loopback(host) and not allow_remote:
        raise ConfigError(
            f"refusing to listen on {host}: the web app has no login",
            hint="Use the default 127.0.0.1, or pass --allow-remote behind your own "
            "authenticating proxy (and --allow-host with its host name).",
        )


def allowed_hosts_for(host: str, extra: Sequence[str] = ()) -> tuple[str, ...]:
    """Host header names to accept: loopback names, the bound address, and `extra`."""
    names = [*DEFAULT_ALLOWED_HOSTS, *(name.strip().lower().strip("[]") for name in extra)]
    if host not in WILDCARD_HOSTS:
        names.append(host.lower())
    return tuple(dict.fromkeys(name for name in names if name))


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, on_exit: Callable[[], None]) -> None:
        super().__init__(config)
        self._on_exit = on_exit
        self._exit_started = False

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        # Runs inside a signal handler on the event-loop thread, which may hold the job
        # locks at this instant, so the cancellation work happens on its own thread.
        if not self._exit_started:
            self._exit_started = True
            threading.Thread(target=self._on_exit, name="hulansiao-close", daemon=True).start()
        super().handle_exit(sig, frame)


def serve(
    config: WebConfig,
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    allow_remote: bool = False,
    log_level: str = "info",
) -> None:
    """Serve until interrupted. Non-loopback addresses need allow_remote=True."""
    check_bind(host, allow_remote=allow_remote)
    app = create_app(config)
    jobs: JobManager = app.state.jobs
    server = _Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level=log_level,
            proxy_headers=False,
            server_header=False,
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
        ),
        on_exit=jobs.close,
    )
    server.run()
