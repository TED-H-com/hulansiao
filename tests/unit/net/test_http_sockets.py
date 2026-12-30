"""HttpFetcher against a real loopback HTTP server, through the real httpx transports."""

from __future__ import annotations

import gzip
import socket
import ssl
import threading
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path
from typing import Final, Literal

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from hulansiao.core.errors import AuditCancelledError, BlockedDestinationError, NetworkError
from hulansiao.core.limits import Limits
from hulansiao.core.ports import CancelToken
from hulansiao.net.deadline import DeadlineTransport
from hulansiao.net.guard import DestinationGuard, IPAddress
from hulansiao.net.http import HttpFetcher

pytestmark = pytest.mark.sockets

AGENT = "hulansiao-test/1.0 (+https://example.org/hulansiao)"
TARGET = "audit-target.example.org"
STORY = "/2026/12/fictional-story"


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


# --------------------------------------------------------------------------- slow answers

type SlowKind = Literal["dribbled headers", "endless 100 Continue", "stalled body", "dribbled body"]


class _SlowAnswer:
    """A raw loopback server that answers one request as slowly as a hostile host can.

    Each pause is a short read on the connection, so the server notices at once when the client
    hangs up. It records whether it got to send its whole answer before that happened.
    """

    STEP_S: Final = 0.05
    STEPS: Final = 100  # five seconds in all: ten times the patience the tests give the fetcher

    def __init__(self, kind: SlowKind) -> None:
        self.kind = kind
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._listener.settimeout(10.0)
        self.port: int = self._listener.getsockname()[1]
        self.answering = threading.Event()
        self.finished = threading.Event()
        self.hung_up = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> _SlowAnswer:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._thread.join(timeout=30)
        self._listener.close()

    def _serve(self) -> None:
        try:
            conn, _ = self._listener.accept()
        except OSError:
            return  # no client came
        with conn:
            conn.settimeout(10.0)
            head = b""
            try:
                while b"\r\n\r\n" not in head:
                    data = conn.recv(4096)
                    if not data:
                        return
                    head += data
                self._answer(conn)
            except OSError:
                self.hung_up.set()
            else:
                self.finished.set()

    def _answer(self, conn: socket.socket) -> None:
        if self.kind == "dribbled headers":
            conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
            self.answering.set()
            for _ in range(self.STEPS):
                self._pause(conn)
                conn.sendall(b"a")
            conn.sendall(b"\r\nContent-Length: 2\r\n\r\nok")
        elif self.kind == "endless 100 Continue":
            self.answering.set()
            for _ in range(self.STEPS):
                conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
                self._pause(conn)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        elif self.kind == "stalled body":
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n")
            self.answering.set()
            for _ in range(self.STEPS):
                self._pause(conn)
            conn.sendall(b"ok")
        else:
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % self.STEPS)
            self.answering.set()
            for _ in range(self.STEPS):
                self._pause(conn)
                conn.sendall(b"a")

    def _pause(self, conn: socket.socket) -> None:
        conn.settimeout(self.STEP_S)
        try:
            if not conn.recv(1):
                raise ConnectionAbortedError("the client hung up")
        except TimeoutError:
            return
        finally:
            conn.settimeout(10.0)


def _fetcher_for(port: int, limits: Limits | None = None) -> HttpFetcher:
    """The production fetcher, with only the address policy relaxed to reach loopback."""
    guard = DestinationGuard(
        resolver=_StaticResolver(),
        allowed_ports=frozenset({port}),
        address_policy=lambda address: None,
    )
    return HttpFetcher(user_agent=AGENT, limits=limits or Limits(), guard=guard)


@pytest.mark.parametrize(
    ("kind", "trusted", "message"),
    [
        ("dribbled headers", False, "did not answer within 0.5 s"),
        ("dribbled headers", True, "did not answer within 0.5 s"),
        ("endless 100 Continue", False, "did not answer within 0.5 s"),
        ("stalled body", False, "did not finish sending within 0.5 s"),
        ("dribbled body", False, "did not finish sending within 0.5 s"),
    ],
)
def test_a_slow_answer_ends_at_the_attempt_deadline(
    kind: SlowKind, trusted: bool, message: str
) -> None:
    with _SlowAnswer(kind) as server, _fetcher_for(server.port, Limits(http_timeout_s=0.5)) as f:
        host = "127.0.0.1" if trusted else TARGET
        with pytest.raises(NetworkError) as info:
            f.get(f"http://{host}:{server.port}{STORY}", trusted=trusted)
    # The fetcher hung up long before the server would have finished, and says why.
    assert server.hung_up.is_set()
    assert not server.finished.is_set()
    assert info.match(message)


@pytest.mark.parametrize("kind", ["dribbled headers", "endless 100 Continue", "stalled body"])
def test_a_cancel_stops_a_slow_answer_at_once(kind: SlowKind) -> None:
    token = CancelToken()
    with _SlowAnswer(kind) as server, _fetcher_for(server.port) as fetcher:

        def cancel_once_answering() -> None:
            if server.answering.wait(timeout=10):
                token.cancel("stopped by the user")

        canceller = threading.Thread(target=cancel_once_answering, daemon=True)
        canceller.start()
        with pytest.raises(AuditCancelledError, match="stopped by the user"):
            fetcher.with_cancel(token).get(f"http://{TARGET}:{server.port}{STORY}")
        canceller.join(timeout=10)
    # The default 30 s limit was not what stopped it: the server never got to finish.
    assert server.hung_up.is_set()
    assert not server.finished.is_set()


# --------------------------------------------------------------------------- TLS


def _certificates(directory: Path) -> tuple[Path, Path]:
    """A throwaway CA (PEM) and a certificate for TARGET it signed, with its key (one PEM)."""
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "hulansiao test CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    server = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, TARGET)]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(TARGET)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    ca_file = directory / "ca.pem"
    ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    chain_file = directory / "server.pem"
    chain_file.write_bytes(
        server.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca_file, chain_file


class _LateHello(BaseHTTPRequestHandler):
    PAUSE_S: Final = 0.6  # longer than two of the fetcher's 0.25 s waits for data

    def do_GET(self) -> None:
        time.sleep(self.PAUSE_S)
        body = b"hello over TLS"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args  # keep test output quiet


class _LoopbackResolver:
    def resolve(self, host: str, port: int) -> Sequence[IPAddress]:
        del host, port
        return [IPv4Address("127.0.0.1")]


def test_pinned_tls_names_the_host_and_reads_on_after_idle_waits(tmp_path: Path) -> None:
    ca_file, chain_file = _certificates(tmp_path)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(chain_file)
    names: list[str | None] = []

    def record_name(
        sock: ssl.SSLObject | ssl.SSLSocket, name: str | None, context: ssl.SSLContext
    ) -> None:
        del sock, context
        names.append(name)

    server_context.sni_callback = record_name
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LateHello)
    server.socket = server_context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    port = server.server_port
    guard = DestinationGuard(
        resolver=_LoopbackResolver(),
        allowed_ports=frozenset({port}),
        address_policy=lambda address: None,
    )
    # The production transport, trusting the test CA instead of the public ones.
    transport = DeadlineTransport(
        ssl.create_default_context(cafile=ca_file),
        httpx.Limits(max_connections=4, max_keepalive_connections=0),
    )
    try:
        with HttpFetcher(user_agent=AGENT, guard=guard, transport=transport) as fetcher:
            # With a cancel token every wait for data is cut into short slices; the answer
            # comes after several of them and must still be read intact.
            view = fetcher.with_cancel(CancelToken())
            result = view.get(f"https://{TARGET}:{port}/hello")
            assert (result.status, result.body) == (200, b"hello over TLS")
            assert names == [TARGET]
            with pytest.raises(NetworkError, match=r"TLS verification with elsewhere\.example"):
                view.get(f"https://elsewhere.example.org:{port}/hello")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
