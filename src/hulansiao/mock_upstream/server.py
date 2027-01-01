"""Local Mock Upstream server: one Starlette app for every mocked third-party API.

Each entry of ROUTE_MODULES contributes routes under its own path prefixes (``/anthropic``,
``/openai``, ... for the LLM providers, ``/crossref``, ``/openalex``, ``/semantic_scholar``
and ``/arxiv`` for scholarly indexes, ``/cofacts``, ``/tfc``, ``/mygopen``, ``/google_factcheck``
and ``/vtaiwan`` for fact-check services, ``/news`` for synthetic article pages), so
``HULANSIAO_MOCK_UPSTREAM=<url>`` points every adapter at one server.
Route modules read shared settings from ``request.app.state``: ``data_dir`` (a directory of
fixture files, or None) and ``slow_s`` (how long mock-slow models wait).

``python -m hulansiao.mock_upstream [--host 127.0.0.1] [--port 0] [--data-dir DIR]`` serves it
and prints the URL it is bound to, so port 0 (any free port) is easy to use from scripts.
"""

from __future__ import annotations

import ipaddress
import socket
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from hulansiao import __version__
from hulansiao.core.errors import ConfigError
from hulansiao.mock_upstream import factcheck, llm, news, scholarly, vtaiwan

#: Every mocked API, composed here and nowhere else. Each entry returns its routes.
ROUTE_MODULES: Final[tuple[Callable[[], Sequence[BaseRoute]], ...]] = (
    llm.routes,
    scholarly.routes,
    factcheck.routes,
    vtaiwan.routes,
    news.routes,
)
DEFAULT_HOST: Final = "127.0.0.1"
#: Largest request body accepted; a deck's text with a few images stays far below it.
MAX_BODY_BYTES: Final = 32 * 1024 * 1024


async def health(request: Request) -> JSONResponse:
    del request
    return JSONResponse(
        {"status": "ok", "service": "hulansiao-mock-upstream", "version": __version__}
    )


def create_app(data_dir: Path | None = None, *, slow_s: float = llm.DEFAULT_SLOW_S) -> Starlette:
    """The mock upstream app: /health plus every route module's endpoints."""
    if data_dir is not None and not data_dir.is_dir():
        raise ConfigError(
            f"the mock upstream data directory {data_dir} does not exist",
            hint="Pass an existing directory with --data-dir, or leave the option out.",
        )
    if slow_s < 0:
        raise ConfigError(f"slow_s must be 0 or more seconds, not {slow_s}")
    routes: list[BaseRoute] = [Route("/health", health, methods=["GET"])]
    for module_routes in ROUTE_MODULES:
        routes.extend(module_routes())
    app = Starlette(routes=routes, max_body_size=MAX_BODY_BYTES)
    app.state.data_dir = data_dir
    app.state.slow_s = slow_s
    return app


def bind(host: str = DEFAULT_HOST, port: int = 0) -> socket.socket:
    """A listening TCP socket; port 0 lets the operating system pick a free port."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host, port), family=family)
    except (OSError, OverflowError) as error:
        raise ConfigError(
            f"the mock upstream cannot listen on {host} port {port}: {error}",
            hint="Choose another --port (0 picks a free one) or a local --host address.",
        ) from error


def bound_url(sock: socket.socket) -> str:
    """The http:// URL clients use to reach a bound socket."""
    host, port = sock.getsockname()[:2]
    address = ipaddress.ip_address(host)
    if address.is_unspecified:  # bound to every interface: dial it through loopback
        address = ipaddress.ip_address("::1" if address.version == 6 else "127.0.0.1")
    shown = f"[{address}]" if address.version == 6 else str(address)
    return f"http://{shown}:{port}"


def run(host: str = DEFAULT_HOST, port: int = 0, *, data_dir: Path | None = None) -> None:
    """Serve until interrupted; the first output line is the bound URL."""
    app = create_app(data_dir)
    sock = bind(host, port)
    url = bound_url(sock)
    sys.stdout.write(f"hulansiao mock upstream listening on {url}\n")
    sys.stdout.write(f"export HULANSIAO_MOCK_UPSTREAM={url}\n")
    sys.stdout.flush()
    if not ipaddress.ip_address(sock.getsockname()[0]).is_loopback:
        sys.stderr.write(
            "warning: the mock upstream accepts any API key and is reachable from other "
            "machines on this address\n"
        )
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
    try:
        server.run(sockets=[sock])
    finally:
        sock.close()
