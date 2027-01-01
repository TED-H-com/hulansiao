"""HttpFetcher over httpx.MockTransport: pinning, redirects, caps, retries, cache and offline mode.

The fake resolver stands in for DNS and the mock transport for the wire, so every request the
fetcher would put on the network is visible: the IP it connects to, the Host header and the TLS
server name it would verify.
"""

from __future__ import annotations

import gzip
import logging
import ssl
import zlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from ipaddress import IPv4Address, IPv6Address

import httpx
import pytest

from hulansiao.core.errors import (
    AuditCancelledError,
    BlockedDestinationError,
    ConfigError,
    HulansiaoError,
    InputError,
    LimitExceededError,
    NetworkError,
    UpstreamError,
)
from hulansiao.core.limits import Limits
from hulansiao.core.ports import CancelToken, Clock, Fetcher, FetchResult, FixedClock
from hulansiao.net import http as http_module
from hulansiao.net.guard import DestinationGuard, IPAddress
from hulansiao.net.http import HttpFetcher, ResponseCache, RetryPolicy, redact_url

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
AGENT = "hulansiao-test/1.0 (+https://example.org/hulansiao)"
NEWS_IP = IPv4Address("93.184.216.34")
CDN_IP = IPv4Address("151.101.1.69")
SPARE_IP = IPv4Address("151.101.65.69")
V6_IP = IPv6Address("2606:4700:4700::1111")


def ip4(a: int, b: int, c: int, d: int) -> IPv4Address:
    """Private ranges are built from octets so test data never looks like a real LAN host."""
    return IPv4Address(bytes((a, b, c, d)))


LOOPBACK = ip4(127, 0, 0, 1)


# --------------------------------------------------------------------------- fakes


class FakeResolver:
    """DNS from a table; a host may list successive answers (the last one repeats)."""

    def __init__(self, answers: Mapping[str, list[list[IPAddress]]]) -> None:
        self.answers = {host: list(queue) for host, queue in answers.items()}
        self.calls: list[tuple[str, int]] = []

    def resolve(self, host: str, port: int) -> Sequence[IPAddress]:
        self.calls.append((host, port))
        queue = self.answers[host]
        return queue.pop(0) if len(queue) > 1 else queue[0]


def default_resolver() -> FakeResolver:
    return FakeResolver(
        {
            "news.example.org": [[NEWS_IP]],
            "cdn.example.net": [[CDN_IP]],
            "v6.example.org": [[V6_IP]],
        }
    )


@dataclass(frozen=True)
class Reply:
    """One scripted answer; streamed like a real transport unless `preread`."""

    status: int = 200
    body: bytes | httpx.SyncByteStream = b""
    headers: Mapping[str, str] | Sequence[tuple[str, str]] = ()
    preread: bool = False

    def build(self) -> httpx.Response:
        if isinstance(self.body, httpx.SyncByteStream):
            return httpx.Response(self.status, headers=self.headers, stream=self.body)
        if self.preread:
            return httpx.Response(self.status, headers=self.headers, content=self.body)
        return httpx.Response(self.status, headers=self.headers, stream=httpx.ByteStream(self.body))


type Handler = Callable[[httpx.Request], httpx.Response]
type Step = Reply | Exception


def _play(step: Step) -> httpx.Response:
    if isinstance(step, Exception):
        raise step
    return step.build()


def script(*steps: Step) -> Handler:
    """Answer successive requests with successive steps; the last step repeats."""
    queue = list(steps)

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return _play(queue.pop(0) if len(queue) > 1 else queue[0])

    return handler


def seen_url(request: httpx.Request) -> str:
    """The URL the client meant: the Host header names the site, the URL holds the pinned IP."""
    path = request.url.raw_path.decode("ascii")
    return f"{request.url.scheme}://{request.headers['host']}{path}"


def routes(table: Mapping[str, Step]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        return _play(table.get(seen_url(request), Reply(404, b"no route")))

    return handler


class Upstream:
    """The mock wire: records every request before answering it."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        return self.handler(request)

    @property
    def hosts(self) -> list[str]:
        return [request.url.host for request in self.requests]


@dataclass
class MovingClock:
    at: datetime

    def now(self) -> datetime:
        return self.at

    def today(self) -> date:
        return self.at.date()


@dataclass
class MemoryCache:
    """ResponseCache in a dict; can be told to fail like a locked database."""

    entries: dict[str, tuple[FetchResult, int]] = field(default_factory=dict)
    fail: bool = False

    def get(self, key: str) -> FetchResult | None:
        if self.fail:
            raise HulansiaoError("the cache database is busy")
        entry = self.entries.get(key)
        return None if entry is None else entry[0]

    def put(self, key: str, result: FetchResult, ttl_s: int) -> None:
        if self.fail:
            raise HulansiaoError("the cache database is busy")
        self.entries[key] = (result, ttl_s)


class ChunkStream(httpx.SyncByteStream):
    def __init__(self, chunks: Sequence[bytes], on_chunk: Callable[[int], None] | None = None):
        self.chunks = chunks
        self.on_chunk = on_chunk

    def __iter__(self) -> Iterator[bytes]:
        for index, chunk in enumerate(self.chunks):
            if self.on_chunk is not None:
                self.on_chunk(index)
            yield chunk


class Untouchable(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        raise AssertionError("the body must not be read")


@dataclass
class Rig:
    fetcher: HttpFetcher
    upstream: Upstream
    resolver: FakeResolver
    sleeps: list[float]


def make(
    handler: Handler,
    *,
    resolver: FakeResolver | None = None,
    limits: Limits | None = None,
    retry: RetryPolicy | None = None,
    cache: ResponseCache | None = None,
    clock: Clock | None = None,
    allowed_ports: frozenset[int] = frozenset({80, 443}),
    offline: bool = False,
    trusted_origins: Sequence[str] | None = None,
    sleep: Callable[[float], None] | None = None,
    uniform: Callable[[float, float], float] | None = None,
) -> Rig:
    upstream = Upstream(handler)
    resolver = resolver or default_resolver()
    sleeps: list[float] = []
    fetcher = HttpFetcher(
        user_agent=AGENT,
        limits=limits or Limits(),
        offline=offline,
        cache=cache,
        trusted_origins=trusted_origins,
        clock=clock or FixedClock(NOW),
        guard=DestinationGuard(resolver=resolver, allowed_ports=allowed_ports),
        retry=retry or RetryPolicy(jitter_s=0.0),
        transport=httpx.MockTransport(upstream),
        sleep=sleep or sleeps.append,
        uniform=uniform,
    )
    return Rig(fetcher, upstream, resolver, sleeps)


def tls_failure() -> httpx.ConnectError:
    error = httpx.ConnectError("certificate verify failed")
    error.__cause__ = ssl.SSLCertVerificationError(1, "Hostname mismatch")
    return error


# --------------------------------------------------------------------------- pinning


def test_untrusted_request_connects_to_the_vetted_address() -> None:
    rig = make(script(Reply(200, b"<p>story</p>", {"content-type": "text/html"})))
    result = rig.fetcher.get("https://News.Example.org/story?id=7#comments")

    (request,) = rig.upstream.requests
    assert request.url.host == str(NEWS_IP)
    assert request.url.scheme == "https"
    assert request.url.raw_path == b"/story?id=7"
    assert request.headers["host"] == "news.example.org"
    assert request.extensions["sni_hostname"] == "news.example.org"
    assert rig.resolver.calls == [("news.example.org", 443)]
    assert result == FetchResult(
        url="https://news.example.org/story?id=7",
        status=200,
        headers={"content-type": "text/html"},
        body=b"<p>story</p>",
        retrieved_at=NOW,
    )
    assert isinstance(rig.fetcher, Fetcher)


def test_plain_http_keeps_a_non_default_port_in_the_host_header() -> None:
    rig = make(script(Reply(200, b"ok")), allowed_ports=frozenset({80, 443, 8080}))
    rig.fetcher.get("http://news.example.org:8080/feed")
    (request,) = rig.upstream.requests
    assert (request.url.host, request.url.port) == (str(NEWS_IP), 8080)
    assert request.headers["host"] == "news.example.org:8080"
    assert "sni_hostname" not in request.extensions


def test_ipv6_addresses_are_pinned_in_brackets() -> None:
    rig = make(script(Reply(200, b"ok")))
    rig.fetcher.get("https://v6.example.org/")
    (request,) = rig.upstream.requests
    assert request.url.host == str(V6_IP)
    assert str(request.url).startswith(f"https://[{V6_IP}]/")
    assert request.headers["host"] == "v6.example.org"


def test_an_ipv6_literal_url_keeps_brackets_in_the_host_header() -> None:
    rig = make(script(Reply(200, b"ok")), allowed_ports=frozenset({443, 8443}))
    rig.fetcher.get(f"https://[{V6_IP}]:8443/")
    (request,) = rig.upstream.requests
    assert request.headers["host"] == f"[{V6_IP}]:8443"
    assert "sni_hostname" not in request.extensions
    assert rig.resolver.calls == []


def test_dns_rebinding_cannot_move_a_pinned_request() -> None:
    resolver = FakeResolver({"news.example.org": [[NEWS_IP], [LOOPBACK]]})
    rig = make(script(Reply(503), Reply(200, b"public answer")), resolver=resolver)

    result = rig.fetcher.get("https://news.example.org/story")

    assert result.body == b"public answer"
    assert rig.upstream.hosts == [str(NEWS_IP), str(NEWS_IP)]
    assert resolver.calls == [("news.example.org", 443)]
    # The next fetch resolves again, sees the loopback answer and refuses it.
    with pytest.raises(BlockedDestinationError, match=r"resolves to 127\.0\.0\.1 \(loopback"):
        rig.fetcher.get("https://news.example.org/story")
    assert len(rig.upstream.requests) == 2


def test_only_the_first_three_addresses_are_tried() -> None:
    addresses: list[IPAddress] = [IPv4Address(f"151.101.{n}.69") for n in (1, 65, 129, 193)]
    resolver = FakeResolver({"news.example.org": [addresses]})
    rig = make(
        script(httpx.ConnectError("connection refused")),
        resolver=resolver,
        retry=RetryPolicy(max_attempts=1),
    )
    with pytest.raises(NetworkError, match="failed after 1 attempt: connection failed"):
        rig.fetcher.get("https://news.example.org/")
    assert rig.upstream.hosts == [str(address) for address in addresses[:3]]


def test_a_refused_address_falls_through_to_the_next_without_waiting() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == str(NEWS_IP):
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, content=b"from the spare")

    resolver = FakeResolver({"news.example.org": [[NEWS_IP, SPARE_IP]]})
    rig = make(handler, resolver=resolver)
    assert rig.fetcher.get("https://news.example.org/").body == b"from the spare"
    assert rig.upstream.hosts == [str(NEWS_IP), str(SPARE_IP)]
    assert rig.sleeps == []


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://127.0.0.1/", "loopback"),
        ("http://[::1]/", "loopback"),
        ("http://169.254.169.254/latest/meta-data/", "link-local"),
        (f"http://{ip4(10, 1, 2, 3)}/", "private network"),
        (f"https://{ip4(192, 168, 1, 1)}/admin", "private network"),
        (f"http://{ip4(172, 16, 5, 4)}/", "private network"),
        (f"http://{ip4(100, 64, 1, 1)}/", "carrier-grade NAT"),
        ("http://[::ffff:7f00:1]/", "IPv4-mapped form of 127.0.0.1"),
        ("http://[fd00::1]/", "unique local"),
        ("http://localhost/", "localhost"),
        ("http://LOCALHOST./", "localhost"),
        ("http://0x7f.1/", "numeric form of 127.0.0.1"),
        ("http://2130706433/", "numeric form of 127.0.0.1"),
        ("http://intranet/", "single-label"),
        ("http://printer.local/", ".local"),
        ("http://news.example.org:22/", "port 22"),
        ("https://news.example.org:8443/", "port 8443"),
        ("ftp://news.example.org/file", "only http and https"),
        ("file:///etc/passwd", "only http and https"),
        ("gopher://news.example.org/", "only http and https"),
        ("https://user:pw@news.example.org/", "embedded credentials"),
    ],
)
def test_blocked_destinations_never_reach_the_transport(url: str, message: str) -> None:
    rig = make(script(Reply(200)))
    with pytest.raises(BlockedDestinationError, match=message) as info:
        rig.fetcher.get(url)
    assert info.value.http_status == 403
    assert info.value.hint
    assert rig.upstream.requests == []


def test_a_name_with_one_private_record_is_blocked() -> None:
    resolver = FakeResolver({"mixed.example.org": [[NEWS_IP, ip4(10, 0, 0, 7)]]})
    rig = make(script(Reply(200)), resolver=resolver)
    with pytest.raises(BlockedDestinationError, match="private network"):
        rig.fetcher.get("https://mixed.example.org/")
    assert rig.upstream.requests == []


@pytest.mark.parametrize(
    ("url", "error", "message"),
    [
        ("https:///path", InputError, "no host name"),
        ("http://[::1", InputError, "not a valid URL"),
        ("http://exa mple.org/", InputError, "not a valid host name"),
        ("news.example.org/story", BlockedDestinationError, "not relative URLs"),
        ("https://news.example.org/" + "a" * 9000, LimitExceededError, "longer than 8192"),
    ],
)
def test_malformed_urls(url: str, error: type[HulansiaoError], message: str) -> None:
    rig = make(script(Reply(200)))
    with pytest.raises(error, match=message):
        rig.fetcher.get(url)
    assert rig.upstream.requests == []


#: Punycode names that pass DNS syntax but that the IDNA 2008 rules (the idna package) refuse.
PUNYCODE_HOSTS = (
    "xn--53h.example.org",  # a coffee-cup emoji: browsers accept it, IDNA 2008 does not
    "xn--a.example.org",  # decodes to the control character U+0080
    "xn--news-.example.org",  # an A-label that ends with a hyphen
)


@pytest.mark.parametrize("host", PUNYCODE_HOSTS)
def test_a_punycode_name_is_vetted_and_fetched_by_its_ascii_form(host: str) -> None:
    resolver = FakeResolver({host: [[NEWS_IP]]})
    rig = make(script(Reply(200, b"<p>story</p>")), resolver=resolver)

    result = rig.fetcher.get(f"https://{host.upper()}/2026/12/story")

    assert (result.status, result.url) == (200, f"https://{host}/2026/12/story")
    (request,) = rig.upstream.requests
    assert request.url.host == str(NEWS_IP)
    assert request.headers["host"] == host
    assert request.extensions["sni_hostname"] == host
    assert resolver.calls == [(host, 443)]
    offline = make(script(Reply(200)), offline=True)
    with pytest.raises(NetworkError, match="offline mode"):
        offline.fetcher.get(f"http://{host}/2026/12/story")


@pytest.mark.parametrize(
    ("url", "params"),
    [
        # A byte that is not UTF-8 on a command line reaches Python as a lone surrogate.
        ("https://news.example.org/2026/12/st\udcffory", None),
        ("https://news.example.org/search", {"q": "headline \ud800"}),
    ],
)
def test_a_lone_surrogate_in_a_url_is_an_input_error(
    url: str, params: Mapping[str, str] | None
) -> None:
    rig = make(script(Reply(200)))
    with pytest.raises(InputError, match="not a valid URL"):
        rig.fetcher.get(url, params=params)
    assert rig.upstream.requests == []
    assert rig.resolver.calls == []


# --------------------------------------------------------------------------- trust


def test_trusted_skips_only_the_address_check() -> None:
    rig = make(script(Reply(200, b"mock upstream")))
    result = rig.fetcher.get("http://127.0.0.1:8787/v1/models", trusted=True)
    assert result.body == b"mock upstream"
    (request,) = rig.upstream.requests
    assert (request.url.host, request.url.port) == ("127.0.0.1", 8787)
    assert request.headers["host"] == "127.0.0.1:8787"
    assert rig.resolver.calls == []
    with pytest.raises(BlockedDestinationError, match="only http and https"):
        rig.fetcher.get("file:///etc/passwd", trusted=True)
    with pytest.raises(BlockedDestinationError, match="embedded credentials"):
        rig.fetcher.get("http://user:pw@127.0.0.1:8787/", trusted=True)


def test_trusted_flag_only_applies_to_configured_origins(caplog: pytest.LogCaptureFixture) -> None:
    rig = make(script(Reply(200, b"mock")), trusted_origins=["http://127.0.0.1:8787/v1"])
    assert rig.fetcher.get("http://127.0.0.1:8787/v1/chat", trusted=True).body == b"mock"
    with pytest.raises(BlockedDestinationError, match="not a public address"):
        rig.fetcher.get("http://127.0.0.1/admin", trusted=True)
    assert "not a configured service" in caplog.text
    assert len(rig.upstream.requests) == 1


def test_unusable_trusted_origin_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="trusted service URL is not usable"):
        HttpFetcher(user_agent=AGENT, trusted_origins=["ftp://files.example.org/"])


def test_trusted_origin_redirecting_elsewhere_is_vetted() -> None:
    table: dict[str, Step] = {
        "http://127.0.0.1:8787/start": Reply(302, headers={"location": "http://127.0.0.1:9000/"}),
        "http://127.0.0.1:8787/meta": Reply(
            307, headers={"location": "http://169.254.169.254/latest/"}
        ),
    }
    rig = make(routes(table))
    with pytest.raises(BlockedDestinationError, match="port 9000"):
        rig.fetcher.get("http://127.0.0.1:8787/start", trusted=True)
    with pytest.raises(BlockedDestinationError, match="link-local"):
        rig.fetcher.get("http://127.0.0.1:8787/meta", trusted=True)
    assert len(rig.upstream.requests) == 2


# --------------------------------------------------------------------------- redirects


def test_redirects_are_followed_and_every_hop_is_vetted() -> None:
    table: dict[str, Step] = {
        "https://news.example.org/a": Reply(301, headers={"location": "/b?x=1"}),
        "https://news.example.org/b?x=1": Reply(
            302, headers={"location": "https://cdn.example.net/c"}
        ),
        "https://cdn.example.net/c": Reply(200, b"final"),
    }
    rig = make(routes(table))
    result = rig.fetcher.get("https://news.example.org/a")
    assert (result.url, result.status, result.body) == ("https://cdn.example.net/c", 200, b"final")
    assert rig.upstream.hosts == [str(NEWS_IP), str(NEWS_IP), str(CDN_IP)]
    assert rig.resolver.calls == [
        ("news.example.org", 443),
        ("news.example.org", 443),
        ("cdn.example.net", 443),
    ]


@pytest.mark.parametrize(
    ("location", "message"),
    [
        ("http://127.0.0.1/admin", "loopback"),
        ("http://[::1]:80/", "loopback"),
        ("http://inside.example.org/", "private network"),
        ("http://localhost/", "localhost"),
        ("file:///etc/passwd", "only http and https"),
        ("https://news.example.org:2375/", "port 2375"),
    ],
)
def test_redirect_to_a_forbidden_destination_is_blocked(location: str, message: str) -> None:
    resolver = default_resolver()
    resolver.answers["inside.example.org"] = [[ip4(10, 20, 30, 40)]]
    rig = make(script(Reply(302, headers={"location": location})), resolver=resolver)
    with pytest.raises(BlockedDestinationError, match=message):
        rig.fetcher.get("https://news.example.org/out")
    assert len(rig.upstream.requests) == 1


@pytest.mark.parametrize("host", PUNYCODE_HOSTS)
def test_a_redirect_to_a_punycode_name_is_vetted_like_any_other(host: str) -> None:
    resolver = default_resolver()
    resolver.answers[host] = [[CDN_IP]]
    table: dict[str, Step] = {
        "https://news.example.org/out": Reply(302, headers={"location": f"http://{host}/story"}),
        f"http://{host}/story": Reply(200, b"moved here"),
        "https://news.example.org/inside": Reply(302, headers={"location": f"//{host}/admin"}),
    }
    rig = make(routes(table), resolver=resolver)

    result = rig.fetcher.get("https://news.example.org/out")

    assert (result.url, result.body) == (f"http://{host}/story", b"moved here")
    assert rig.upstream.hosts == [str(NEWS_IP), str(CDN_IP)]
    assert resolver.calls[-1] == (host, 80)
    resolver.answers[host] = [[ip4(10, 20, 30, 40)]]
    with pytest.raises(BlockedDestinationError, match="private network"):
        rig.fetcher.get("https://news.example.org/inside")
    assert resolver.calls[-1] == (host, 443)
    assert len(rig.upstream.requests) == 3


def test_a_same_host_redirect_is_resolved_again() -> None:
    resolver = FakeResolver({"news.example.org": [[NEWS_IP], [LOOPBACK]]})
    rig = make(script(Reply(302, headers={"location": "/next"})), resolver=resolver)
    with pytest.raises(BlockedDestinationError, match="loopback"):
        rig.fetcher.get("https://news.example.org/")
    assert rig.upstream.hosts == [str(NEWS_IP)]


def test_too_many_redirects() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        hop = int(request.url.path.strip("/") or "0")
        return httpx.Response(302, headers={"location": f"/{hop + 1}"})

    rig = make(handler)
    with pytest.raises(UpstreamError, match="redirected more than 5 times"):
        rig.fetcher.get("https://news.example.org/0?token=hidden")
    assert len(rig.upstream.requests) == 6


def test_a_redirect_without_location_is_the_answer() -> None:
    rig = make(script(Reply(302, b"moved, somewhere")))
    result = rig.fetcher.get("https://news.example.org/")
    assert (result.status, result.body) == (302, b"moved, somewhere")


def test_an_unparsable_redirect_target_is_an_upstream_error() -> None:
    rig = make(script(Reply(302, headers={"location": "http://[::1"})))
    with pytest.raises(UpstreamError, match="redirected to an invalid URL"):
        rig.fetcher.get("https://news.example.org/?key=fictional-secret")


@pytest.mark.parametrize(
    ("status", "method", "body"),
    [
        (301, "GET", b""),
        (302, "GET", b""),
        (303, "GET", b""),
        (307, "POST", b'{"q":"deck"}'),
        (308, "POST", b'{"q":"deck"}'),
    ],
)
def test_post_redirect_semantics(status: int, method: str, body: bytes) -> None:
    table: dict[str, Step] = {
        "https://news.example.org/submit": Reply(status, headers={"location": "/result"}),
        "https://news.example.org/result": Reply(200, b"done"),
    }
    rig = make(routes(table))
    rig.fetcher.post("https://news.example.org/submit", json_body={"q": "deck"})
    first, second = rig.upstream.requests
    assert first.method == "POST"
    assert second.method == method
    assert second.content == body
    assert ("content-type" in second.headers) == (method == "POST")


def test_cross_origin_redirect_drops_credentials_for_good() -> None:
    table: dict[str, Step] = {
        "https://news.example.org/start": Reply(302, headers={"location": "/same"}),
        "https://news.example.org/same": Reply(
            302, headers={"location": "https://cdn.example.net/other"}
        ),
        "https://cdn.example.net/other": Reply(
            302, headers={"location": "https://news.example.org/back"}
        ),
        "https://news.example.org/back": Reply(200, b"done"),
    }
    rig = make(routes(table))
    rig.fetcher.get(
        "https://news.example.org/start",
        headers={
            "Authorization": "Bearer test-credential",
            "Cookie": "session=1",
            "X-Api-Key": "fictional",
            "X-Trace": "keep-me",
        },
    )
    start, same, other, back = rig.upstream.requests
    for request in (start, same):
        assert request.headers["authorization"] == "Bearer test-credential"
        assert request.headers["cookie"] == "session=1"
        assert request.headers["x-api-key"] == "fictional"
    for request in (other, back):
        for name in ("authorization", "cookie", "x-api-key"):
            assert name not in request.headers
    for request in (start, same, other, back):
        assert request.headers["x-trace"] == "keep-me"
        assert request.headers["user-agent"] == AGENT


def test_a_scheme_downgrade_is_a_different_origin() -> None:
    table: dict[str, Step] = {
        "https://news.example.org/": Reply(301, headers={"location": "http://news.example.org/"}),
        "http://news.example.org/": Reply(200, b"plain"),
    }
    rig = make(routes(table))
    rig.fetcher.get("https://news.example.org/", headers={"Authorization": "Bearer test"})
    first, second = rig.upstream.requests
    assert "authorization" in first.headers
    assert "authorization" not in second.headers


# --------------------------------------------------------------------------- headers


def test_request_headers_are_managed() -> None:
    rig = make(script(Reply(200)))
    rig.fetcher.get(
        "https://news.example.org/",
        headers={
            "Host": "other.example.org",
            "Accept-Encoding": "br",
            "Transfer-Encoding": "chunked",
            "Proxy-Authorization": "Basic Zm9vOmJhcg==",
            "Accept": "application/json",
            "Accept-Language": "zh-TW",
        },
    )
    (request,) = rig.upstream.requests
    assert request.headers["host"] == "news.example.org"
    assert request.headers["accept-encoding"] == "gzip, deflate"
    assert request.headers["accept"] == "application/json"
    assert request.headers["accept-language"] == "zh-TW"
    assert request.headers["user-agent"] == AGENT
    assert "transfer-encoding" not in request.headers
    assert "proxy-authorization" not in request.headers


def test_default_accept_header() -> None:
    rig = make(script(Reply(200)))
    rig.fetcher.get("https://news.example.org/")
    assert rig.upstream.requests[0].headers["accept"] == "*/*"


def test_response_headers_drop_cookies_and_connection_details() -> None:
    headers = [
        ("Set-Cookie", "tracking=1"),
        ("Connection", "keep-alive"),
        ("Keep-Alive", "timeout=5"),
        ("Link", "</a.css>; rel=preload"),
        ("Link", "</b.css>; rel=preload"),
        ("Content-Type", "text/plain; charset=big5"),
    ]
    rig = make(script(Reply(200, "台灣".encode("big5"), headers)))
    result = rig.fetcher.get("https://news.example.org/")
    assert result.headers == {
        "link": "</a.css>; rel=preload, </b.css>; rel=preload",
        "content-type": "text/plain; charset=big5",
    }
    assert result.text() == "台灣"


@pytest.mark.parametrize("agent", ["", "   ", "two\r\nlines", "nul\0byte"])
def test_user_agent_must_be_one_line(agent: str) -> None:
    with pytest.raises(ConfigError, match="User-Agent"):
        HttpFetcher(user_agent=agent)


def test_query_params_are_merged() -> None:
    rig = make(script(Reply(200)))
    rig.fetcher.get("https://news.example.org/search?q=deck", params={"page": "2", "q2": "雲"})
    assert rig.upstream.requests[0].url.raw_path == b"/search?q=deck&page=2&q2=%E9%9B%B2"


def test_post_sends_compact_utf8_json() -> None:
    rig = make(script(Reply(200, b"{}")))
    rig.fetcher.post("https://news.example.org/api", json_body={"q": "數據", "n": 1})
    rig.fetcher.post(
        "https://news.example.org/api",
        json_body=[1],
        headers={"Content-Type": "application/vnd.api+json"},
    )
    first, second = rig.upstream.requests
    assert first.content == '{"q":"數據","n":1}'.encode()
    assert first.headers["content-type"] == "application/json"
    assert second.headers["content-type"] == "application/vnd.api+json"


def test_secret_query_values_are_masked_but_still_sent(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="hulansiao.net.http")
    rig = make(script(Reply(503), Reply(200, b"ok")))
    url = "https://news.example.org/v1?api_key=fictional-secret&q=deck&mailto=desk%40example.org"
    result = rig.fetcher.get(url)
    assert result.url == ("https://news.example.org/v1?api_key=REDACTED&q=deck&mailto=REDACTED")
    assert b"fictional-secret" in rig.upstream.requests[0].url.raw_path
    assert "fictional-secret" not in caplog.text
    assert "desk%40example.org" not in caplog.text
    assert "retrying GET https://news.example.org/v1?api_key=REDACTED" in caplog.text


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://a.example.org/x?b=1#top", "https://a.example.org/x?b=1"),
        (
            "https://a.example.org/x?token=t&access_token=a&client_secret=c&x_api_key=k&page=2",
            (
                "https://a.example.org/x?token=REDACTED&access_token=REDACTED"
                "&client_secret=REDACTED&x_api_key=REDACTED&page=2"
            ),
        ),
        (
            "https://a.example.org/x?Signature=s&id=9",
            "https://a.example.org/x?Signature=REDACTED&id=9",
        ),
    ],
)
def test_redact_url(url: str, expected: str) -> None:
    assert redact_url(httpx.URL(url)) == expected


# --------------------------------------------------------------------------- bodies


SMALL = Limits(http_max_bytes=1000)


def test_declared_length_over_the_cap_is_refused_before_reading() -> None:
    rig = make(script(Reply(200, Untouchable(), {"content-length": "5000"})), limits=SMALL)
    with pytest.raises(LimitExceededError, match="larger than the 1,000-byte download limit"):
        rig.fetcher.get("https://news.example.org/big.pdf")


def test_streamed_body_over_the_cap() -> None:
    seen: list[int] = []
    stream = ChunkStream([b"x" * 200] * 10, on_chunk=seen.append)
    rig = make(script(Reply(200, stream)), limits=SMALL)
    with pytest.raises(LimitExceededError) as info:
        rig.fetcher.get("https://news.example.org/big.bin")
    assert info.value.http_status == 413
    assert seen == [0, 1, 2, 3, 4, 5]


def test_body_exactly_at_the_cap_is_accepted() -> None:
    rig = make(script(Reply(200, b"x" * 1000)), limits=SMALL)
    assert len(rig.fetcher.get("https://news.example.org/").body) == 1000


def test_preread_bodies_are_capped_too() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        response = httpx.Response(200, content=b"y" * 1001)
        del response.headers["content-length"]
        return response

    rig = make(handler, limits=SMALL)
    with pytest.raises(LimitExceededError):
        rig.fetcher.get("https://news.example.org/")
    rig = make(script(Reply(200, b"y" * 1000, preread=True)), limits=SMALL)
    assert rig.fetcher.get("https://news.example.org/").body == b"y" * 1000


def test_gzip_is_inflated_and_the_encoding_headers_dropped() -> None:
    text = "audited text, " * 50
    headers = {"content-encoding": "gzip", "content-length": "999", "content-type": "text/plain"}
    rig = make(script(Reply(200, gzip.compress(text.encode()), headers)))
    result = rig.fetcher.get("https://news.example.org/")
    assert result.text() == text
    assert result.headers == {"content-type": "text/plain"}


def test_gzip_bomb_stops_at_the_cap() -> None:
    bomb = gzip.compress(b"\0" * 4_000_000)
    assert len(bomb) < 10_000
    rig = make(
        script(Reply(200, bomb, {"content-encoding": "gzip"})), limits=Limits(http_max_bytes=65_536)
    )
    with pytest.raises(LimitExceededError, match="65,536-byte"):
        rig.fetcher.get("https://news.example.org/bomb")


def test_gzip_members_and_trailing_bytes_in_any_chunking() -> None:
    body = gzip.compress(b"part one, ") + gzip.compress(b"part two") + b"\0\x1f\x8b\0"
    for size in range(1, len(body) + 1):
        chunks = [body[i : i + size] for i in range(0, len(body), size)]
        rig = make(script(Reply(200, ChunkStream(chunks), {"content-encoding": "x-gzip"})))
        assert rig.fetcher.get("https://news.example.org/").body == b"part one, part two", size


@pytest.mark.parametrize("wbits", [zlib.MAX_WBITS, -zlib.MAX_WBITS])
def test_deflate_with_and_without_the_zlib_wrapper(wbits: int) -> None:
    packer = zlib.compressobj(wbits=wbits)
    body = packer.compress(b"deflated " * 40) + packer.flush()
    rig = make(script(Reply(200, body, {"content-encoding": "deflate"})))
    assert rig.fetcher.get("https://news.example.org/").body == b"deflated " * 40


@pytest.mark.parametrize(
    ("encoding", "body", "message"),
    [
        ("br", b"\x0b\x02\x80hello\x03", "unsupported content-encoding 'br'"),
        (
            "gzip, gzip",
            gzip.compress(gzip.compress(b"x", mtime=0), mtime=0),
            "unsupported content-encoding",
        ),
        ("gzip", b"\x1f\x8b" + b"garbage" * 4, "corrupt gzip body"),
        ("gzip", gzip.compress(b"x" * 500, mtime=0)[:-8], "truncated gzip body"),
    ],
    ids=["brotli", "double-gzip", "corrupt-gzip", "truncated-gzip"],
)
def test_unusable_encodings(encoding: str, body: bytes, message: str) -> None:
    rig = make(script(Reply(200, body, {"content-encoding": encoding})))
    with pytest.raises(UpstreamError, match=message):
        rig.fetcher.get("https://news.example.org/")


def test_identity_encoding_is_plain() -> None:
    rig = make(script(Reply(200, b"plain", {"content-encoding": "identity"})))
    assert rig.fetcher.get("https://news.example.org/").body == b"plain"


def test_bytes_after_a_deflate_stream_are_ignored() -> None:
    body = zlib.compress(b"deflated") + b"\x1f\x8b trailing"
    chunks = [body[: len(body) - 4], body[len(body) - 4 :]]
    rig = make(script(Reply(200, ChunkStream(chunks), {"content-encoding": "deflate"})))
    assert rig.fetcher.get("https://news.example.org/").body == b"deflated"


def test_a_connection_dropped_mid_body_is_retried() -> None:
    def broken() -> Iterator[bytes]:
        yield b"partial "
        raise httpx.RemoteProtocolError("peer closed connection without sending complete body")

    class BrokenStream(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            return broken()

    rig = make(script(Reply(200, BrokenStream()), Reply(200, b"complete body")))
    assert rig.fetcher.get("https://news.example.org/").body == b"complete body"
    assert rig.sleeps == [0.5]


def test_slow_body_hits_the_total_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    class SteppingTime:
        """Each reading of the clock is 20 s later than the last."""

        def __init__(self) -> None:
            self.now = 0.0

        def monotonic(self) -> float:
            self.now += 20.0
            return self.now

    monkeypatch.setattr(http_module, "time", SteppingTime())
    rig = make(script(Reply(200, ChunkStream([b"a", b"b", b"c"]))))
    with pytest.raises(NetworkError, match="did not finish sending within 30 s"):
        rig.fetcher.get("https://news.example.org/")


# --------------------------------------------------------------------------- retries


def test_503_is_retried_with_exponential_backoff() -> None:
    rig = make(script(Reply(503), Reply(503), Reply(200, b"ok")))
    assert rig.fetcher.get("https://news.example.org/").body == b"ok"
    assert rig.sleeps == [0.5, 1.0]
    assert rig.resolver.calls == [("news.example.org", 443)]


@pytest.mark.parametrize(
    ("retry_after", "expected"),
    [
        ("7", 7.0),
        ("0", 0.0),
        ("3600", 30.0),
        ("Wed, 30 Dec 2026 12:00:12 GMT", 12.0),
        ("Wed, 30 Dec 2026 11:00:00 GMT", 0.0),
        ("soon", 0.5),
    ],
)
def test_retry_after_is_honoured_and_capped(retry_after: str, expected: float) -> None:
    rig = make(script(Reply(429, headers={"retry-after": retry_after}), Reply(200)))
    assert rig.fetcher.get("https://news.example.org/").status == 200
    assert rig.sleeps == ([expected] if expected > 0 else [])


def test_exhausted_retries_return_the_last_answer() -> None:
    rig = make(script(Reply(503, b"maintenance")))
    result = rig.fetcher.get("https://news.example.org/")
    assert (result.status, result.body, result.ok) == (503, b"maintenance", False)
    assert rig.sleeps == [0.5, 1.0, 2.0]
    assert len(rig.upstream.requests) == 4


@pytest.mark.parametrize("status", [400, 403, 404, 500, 501])
def test_other_errors_are_not_retried(status: int) -> None:
    rig = make(script(Reply(status)))
    assert rig.fetcher.get("https://news.example.org/").status == status
    assert len(rig.upstream.requests) == 1


def test_backoff_is_capped_and_jittered() -> None:
    policy = RetryPolicy(max_attempts=6, base_delay_s=0.5, max_delay_s=2.0, jitter_s=0.25)
    rig = make(script(Reply(502)), retry=policy, uniform=lambda low, high: high)
    rig.fetcher.get("https://news.example.org/")
    assert rig.sleeps == [0.75, 1.25, 2.25, 2.25, 2.25]


def test_connect_failures_are_retried_then_reported() -> None:
    rig = make(script(httpx.ConnectTimeout("timed out")))
    with pytest.raises(NetworkError, match="failed after 4 attempts: connecting timed out") as info:
        rig.fetcher.get("https://news.example.org/")
    assert "HULANSIAO_OFFLINE" in info.value.hint
    assert rig.sleeps == [0.5, 1.0, 2.0]


def test_a_dropped_connection_is_retried_for_get_but_not_post() -> None:
    dropped = httpx.RemoteProtocolError("Server disconnected without sending a response.")
    rig = make(script(dropped, Reply(200, b"ok")))
    assert rig.fetcher.get("https://news.example.org/").body == b"ok"
    rig = make(script(dropped, Reply(200, b"ok")))
    with pytest.raises(NetworkError, match="failed after 1 attempt: the server closed"):
        rig.fetcher.post("https://news.example.org/api", json_body={})
    assert len(rig.upstream.requests) == 1


def test_post_is_repeated_only_when_it_cannot_have_been_processed() -> None:
    rig = make(script(Reply(502), Reply(200)))
    assert rig.fetcher.post("https://news.example.org/api", json_body={}).status == 502
    rig = make(script(Reply(503), Reply(200)))
    assert rig.fetcher.post("https://news.example.org/api", json_body={}).status == 200
    rig = make(script(httpx.ConnectError("refused"), Reply(200)))
    assert rig.fetcher.post("https://news.example.org/api", json_body={}).status == 200


def test_tls_failures_are_final() -> None:
    rig = make(script(tls_failure()))
    with pytest.raises(NetworkError, match=r"TLS verification with news\.example\.org failed"):
        rig.fetcher.get("https://news.example.org/")
    assert len(rig.upstream.requests) == 1


def test_read_timeouts_are_final() -> None:
    rig = make(script(httpx.ReadTimeout("read timed out")))
    with pytest.raises(NetworkError, match="did not answer within 30 s"):
        rig.fetcher.get("https://news.example.org/")
    assert len(rig.upstream.requests) == 1


def test_other_transport_errors_are_reported() -> None:
    rig = make(script(httpx.ProxyError("unexpected proxy")))
    with pytest.raises(NetworkError, match="ProxyError"):
        rig.fetcher.get("https://news.example.org/")


# --------------------------------------------------------------------------- cancellation


def test_cancel_during_backoff() -> None:
    token = CancelToken()
    naps: list[float] = []

    def sleep(seconds: float) -> None:
        naps.append(seconds)
        token.cancel("stopped by the user")

    rig = make(script(Reply(503), Reply(200)), sleep=sleep)
    view = rig.fetcher.with_cancel(token)
    with pytest.raises(AuditCancelledError, match="stopped by the user"):
        view.get("https://news.example.org/")
    assert naps == [0.25]
    assert len(rig.upstream.requests) == 1


def test_backoff_sleeps_in_slices_when_cancellable() -> None:
    rig = make(script(Reply(503), Reply(200)))
    view = rig.fetcher.with_cancel(CancelToken())
    assert view.get("https://news.example.org/").status == 200
    assert rig.sleeps == [0.25, 0.25]


def test_cancelled_token_stops_before_any_request() -> None:
    token = CancelToken()
    token.cancel()
    rig = make(script(Reply(200)))
    with pytest.raises(AuditCancelledError):
        rig.fetcher.with_cancel(token).get("https://news.example.org/")
    assert rig.upstream.requests == []
    assert rig.resolver.calls == []


def test_single_attempt_view_never_retries_another_address_or_saves_a_response() -> None:
    rig = make(
        script(httpx.ConnectError("refused"), Reply(200), Reply(503), Reply(200)),
        cache=MemoryCache(),
        resolver=FakeResolver({"news.example.org": [[NEWS_IP, SPARE_IP]]}),
    )
    url = "https://news.example.org/check"
    view = rig.fetcher.single_attempt()
    with pytest.raises(NetworkError, match="after 1 attempt"):
        view.get(url)
    assert rig.upstream.hosts == [str(NEWS_IP)]
    assert view.get(url, cache_ttl_s=3600).status == 200
    # The parent retains its ordinary retry policy and sees no cached response.
    assert rig.fetcher.get(url, cache_ttl_s=3600).status == 200
    assert len(rig.upstream.requests) == 4
    assert rig.sleeps == [0.5]


def test_single_attempt_view_honours_parent_cancellation() -> None:
    token = CancelToken()
    rig = make(script(Reply(200)))
    view = rig.fetcher.with_cancel(token).single_attempt()
    token.cancel()
    with pytest.raises(AuditCancelledError):
        view.post("https://news.example.org/check", json_body={})
    assert not rig.upstream.requests


def test_cancel_while_the_body_streams() -> None:
    token = CancelToken()

    def on_chunk(index: int) -> None:
        if index == 1:
            token.cancel("audit closed")

    rig = make(script(Reply(200, ChunkStream([b"one", b"two", b"three"], on_chunk))))
    with pytest.raises(AuditCancelledError, match="audit closed"):
        rig.fetcher.with_cancel(token).get("https://news.example.org/")


def test_views_share_connections_that_only_the_parent_closes() -> None:
    class CountingTransport(httpx.MockTransport):
        closes = 0

        def close(self) -> None:
            self.closes += 1

    transport = CountingTransport(script(Reply(200, b"shared")))
    guard = DestinationGuard(resolver=default_resolver())
    with HttpFetcher(user_agent=AGENT, transport=transport, guard=guard) as parent:
        view = parent.with_cancel(CancelToken())
        assert view.get("https://news.example.org/").body == b"shared"
        view.close()
        assert transport.closes == 0
    assert transport.closes == 1


# --------------------------------------------------------------------------- offline


def test_offline_mode_refuses_every_fetch() -> None:
    rig = make(script(Reply(200)), offline=True, cache=MemoryCache())
    with pytest.raises(NetworkError, match="offline mode") as info:
        rig.fetcher.get("https://news.example.org/?key=fictional-secret", cache_ttl_s=60)
    assert "fictional-secret" not in info.value.message
    assert "HULANSIAO_OFFLINE" in info.value.hint
    with pytest.raises(NetworkError, match="offline mode"):
        rig.fetcher.post("http://127.0.0.1:8787/v1", json_body={}, trusted=True)
    assert rig.upstream.requests == []
    assert rig.resolver.calls == []


# --------------------------------------------------------------------------- cache


def test_cache_miss_hit_and_expiry() -> None:
    clock = MovingClock(NOW)
    cache = MemoryCache()
    rig = make(script(Reply(200, b"v1"), Reply(200, b"v2")), cache=cache, clock=clock)

    first = rig.fetcher.get("https://news.example.org/feed", cache_ttl_s=600)
    assert (first.body, first.from_cache) == (b"v1", False)
    ((stored, ttl),) = cache.entries.values()
    assert (stored, ttl) == (first, 600)

    clock.at = NOW + timedelta(seconds=600)
    second = rig.fetcher.get("https://news.example.org/feed", cache_ttl_s=600)
    assert (second.body, second.from_cache, second.retrieved_at) == (b"v1", True, NOW)

    clock.at = NOW + timedelta(seconds=601)
    third = rig.fetcher.get("https://news.example.org/feed", cache_ttl_s=600)
    assert (third.body, third.from_cache) == (b"v2", False)
    assert len(rig.upstream.requests) == 2


def test_a_shorter_ttl_ignores_an_older_entry() -> None:
    clock = MovingClock(NOW)
    rig = make(script(Reply(200, b"v1"), Reply(200, b"v2")), cache=MemoryCache(), clock=clock)
    rig.fetcher.get("https://news.example.org/feed", cache_ttl_s=3600)
    clock.at = NOW + timedelta(seconds=120)
    assert rig.fetcher.get("https://news.example.org/feed", cache_ttl_s=60).body == b"v2"


@pytest.mark.parametrize("ttl", [None, 0, -5])
def test_no_ttl_means_no_cache(ttl: int | None) -> None:
    cache = MemoryCache()
    rig = make(script(Reply(200, b"fresh")), cache=cache)
    rig.fetcher.get("https://news.example.org/", cache_ttl_s=ttl)
    rig.fetcher.get("https://news.example.org/", cache_ttl_s=ttl)
    assert cache.entries == {}
    assert len(rig.upstream.requests) == 2


@pytest.mark.parametrize(
    ("status", "cached"),
    [
        (200, True),
        (204, True),
        (404, True),
        (410, True),
        (400, False),
        (429, False),
        (500, False),
        (503, False),
    ],
)
def test_which_answers_are_cached(status: int, cached: bool) -> None:
    cache = MemoryCache()
    rig = make(script(Reply(status)), cache=cache, retry=RetryPolicy(max_attempts=1))
    rig.fetcher.get("https://news.example.org/", cache_ttl_s=60)
    assert bool(cache.entries) is cached


def test_the_final_url_of_a_redirect_chain_is_cached_under_the_first_url() -> None:
    table: dict[str, Step] = {
        "https://news.example.org/old?token=fictional": Reply(
            301, headers={"location": "https://cdn.example.net/new?token=fictional"}
        ),
        "https://cdn.example.net/new?token=fictional": Reply(200, b"moved"),
    }
    cache = MemoryCache()
    rig = make(routes(table), cache=cache)
    rig.fetcher.get("https://news.example.org/old?token=fictional", cache_ttl_s=60)
    hit = rig.fetcher.get("https://news.example.org/old?token=fictional", cache_ttl_s=60)
    assert hit.from_cache
    assert hit.url == "https://cdn.example.net/new?token=REDACTED"
    assert len(rig.upstream.requests) == 2


def test_cache_keys_separate_method_body_headers_and_trust() -> None:
    cache = MemoryCache()
    rig = make(script(Reply(200, b"{}")), cache=cache)
    url = "https://news.example.org/api"
    rig.fetcher.get(url, cache_ttl_s=60)
    rig.fetcher.get(url, cache_ttl_s=60, headers={"Accept": "application/json"})
    rig.fetcher.get(url, cache_ttl_s=60, trusted=True)
    rig.fetcher.post(url, json_body={"q": 1}, cache_ttl_s=60)
    rig.fetcher.post(url, json_body={"q": 2}, cache_ttl_s=60)
    assert len(cache.entries) == 5
    assert len(rig.upstream.requests) == 5
    rig.fetcher.post(url, json_body={"q": 2}, cache_ttl_s=60)
    rig.fetcher.get(url, cache_ttl_s=60, headers={"X-Trace": "ignored by the key"})
    assert len(rig.upstream.requests) == 5


def test_a_failing_cache_never_fails_the_fetch(caplog: pytest.LogCaptureFixture) -> None:
    cache = MemoryCache(fail=True)
    rig = make(script(Reply(200, b"live")), cache=cache)
    result = rig.fetcher.get("https://news.example.org/", cache_ttl_s=60)
    assert (result.body, result.from_cache) == (b"live", False)
    assert "response cache unavailable, fetching instead" in caplog.text
    assert "response cache unavailable, result not stored" in caplog.text
