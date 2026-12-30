"""HttpFetcher against a real loopback HTTP server, through the real httpx transports."""

from __future__ import annotations

import gzip
import threading
from collections.abc import Iterator, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address

import pytest

from hulansiao.core.errors import BlockedDestinationError
from hulansiao.net.guard import DestinationGuard, IPAddress
from hulansiao.net.http import HttpFetcher

pytestmark = pytest.mark.sockets

AGENT = "hulansiao-test/1.0 (+https://example.org/hulansiao)"
TARGET = "audit-target.example.org"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        host = self.headers.get("Host", "")
        if self.path == "/hello":
            self._reply(200, b"hello from loopback")
        elif self.path == "/host":
            self._reply(200, host.encode("ascii"))
        elif self.path == "/gzip":
            body = gzip.compress(b"inflated " * 1000)
            self._reply(200, body, [("Content-Encoding", "gzip")])
        elif self.path == "/elsewhere":
            port = host.rpartition(":")[2]
            self._reply(302, b"", [("Location", f"http://localhost:{port}/hello")])
        else:
            self._reply(404, b"not found")

    def _reply(self, status: int, body: bytes, headers: Sequence[tuple[str, str]] = ()) -> None:
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args  # keep test output quiet


@pytest.fixture
def loopback() -> Iterator[tuple[str, int]]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class _StaticResolver:
    def resolve(self, host: str, port: int) -> Sequence[IPAddress]:
        assert host == TARGET, (host, port)
        return [IPv4Address("127.0.0.1")]


def test_trusted_reaches_the_loopback_server_and_untrusted_is_refused(
    loopback: tuple[str, int],
) -> None:
    base, port = loopback
    url = f"{base}/hello"
    guard = DestinationGuard(allowed_ports=frozenset({80, 443, port}))
    with HttpFetcher(user_agent=AGENT, guard=guard) as fetcher:
        result = fetcher.get(url, trusted=True)
        assert (result.status, result.body, result.url) == (200, b"hello from loopback", url)
        with pytest.raises(BlockedDestinationError, match=r"127\.0\.0\.1 is not a public address"):
            fetcher.get(url)
        with pytest.raises(BlockedDestinationError, match="loopback"):
            fetcher.get(url, trusted=False)


def test_a_trusted_origin_cannot_redirect_to_another_loopback_name(
    loopback: tuple[str, int],
) -> None:
    base, port = loopback
    guard = DestinationGuard(allowed_ports=frozenset({80, 443, port}))
    with (
        HttpFetcher(user_agent=AGENT, guard=guard) as fetcher,
        pytest.raises(BlockedDestinationError, match=r"localhost \(special-use name"),
    ):
        fetcher.get(f"{base}/elsewhere", trusted=True)


def test_pinned_connection_sends_the_original_host_and_inflates(
    loopback: tuple[str, int],
) -> None:
    _, port = loopback
    guard = DestinationGuard(
        resolver=_StaticResolver(),
        allowed_ports=frozenset({port}),
        address_policy=lambda address: None,
    )
    with HttpFetcher(user_agent=AGENT, guard=guard) as fetcher:
        echoed = fetcher.get(f"http://{TARGET}:{port}/host")
        assert echoed.body == f"{TARGET}:{port}".encode("ascii")
        inflated = fetcher.get(f"http://{TARGET}:{port}/gzip")
        assert inflated.body == b"inflated " * 1000
        assert "content-encoding" not in inflated.headers
