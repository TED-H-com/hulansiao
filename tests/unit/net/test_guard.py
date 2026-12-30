"""SSRF guard: every blocked range, IPv4-in-IPv6 embeddings, special names, ports, DNS answers."""

from __future__ import annotations

import re
import socket
from collections.abc import Sequence
from ipaddress import IPv4Address, IPv6Address, ip_address

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hulansiao.core.errors import BlockedDestinationError, InputError, NetworkError
from hulansiao.net.guard import (
    DestinationGuard,
    IPAddress,
    SystemResolver,
    blocked_reason,
    host_reason,
    ip_literal,
    legacy_ipv4,
)


def ip4(a: int, b: int, c: int, d: int) -> IPv4Address:
    """Private ranges are built from octets so test data never looks like a real LAN host."""
    return IPv4Address(bytes((a, b, c, d)))


class FakeResolver:
    """Answers from a table; each name may have a list of successive answers."""

    def __init__(self, answers: dict[str, list[Sequence[IPAddress]]]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, int]] = []

    def resolve(self, host: str, port: int) -> Sequence[IPAddress]:
        self.calls.append((host, port))
        queue = self.answers[host]
        return queue.pop(0) if len(queue) > 1 else queue[0]


PUBLIC_V4 = IPv4Address("93.184.216.34")
PUBLIC_V6 = IPv6Address("2606:4700:4700::1111")


@pytest.mark.parametrize(
    ("address", "reason"),
    [
        pytest.param(ip4(0, 0, 0, 0), "'this network'", id="this-network-zero"),
        pytest.param(ip4(0, 1, 2, 3), "'this network'", id="this-network"),
        pytest.param(ip4(10, 0, 0, 1), "private network, RFC 1918", id="rfc1918-10-low"),
        pytest.param(ip4(10, 255, 255, 254), "private network", id="rfc1918-10-high"),
        pytest.param(ip4(100, 64, 0, 1), "carrier-grade NAT", id="cgnat-low"),
        pytest.param(ip4(100, 127, 255, 254), "carrier-grade NAT", id="cgnat-high"),
        pytest.param(ip4(127, 0, 0, 1), "loopback", id="loopback"),
        pytest.param(ip4(127, 255, 255, 254), "loopback", id="loopback-high"),
        pytest.param(ip4(169, 254, 169, 254), "link-local", id="cloud-metadata"),
        pytest.param(ip4(172, 16, 0, 1), "private network", id="rfc1918-172-low"),
        pytest.param(ip4(172, 31, 255, 254), "private network", id="rfc1918-172-high"),
        pytest.param(ip4(192, 0, 0, 8), "IETF protocol assignment", id="ietf-assignment"),
        pytest.param(ip4(192, 0, 2, 1), "TEST-NET-1", id="test-net-1"),
        pytest.param(ip4(192, 88, 99, 1), "6to4 relay anycast", id="6to4-relay"),
        pytest.param(ip4(192, 168, 0, 1), "private network", id="rfc1918-192-low"),
        pytest.param(ip4(192, 168, 255, 254), "private network", id="rfc1918-192-high"),
        pytest.param(ip4(198, 18, 0, 1), "benchmarking", id="benchmark-low"),
        pytest.param(ip4(198, 19, 255, 254), "benchmarking", id="benchmark-high"),
        pytest.param(ip4(198, 51, 100, 7), "TEST-NET-2", id="test-net-2"),
        pytest.param(ip4(203, 0, 113, 9), "TEST-NET-3", id="test-net-3"),
        pytest.param(ip4(224, 0, 0, 1), "multicast", id="multicast-low"),
        pytest.param(ip4(239, 255, 255, 250), "multicast", id="multicast-ssdp"),
        pytest.param(ip4(240, 0, 0, 1), "reserved", id="reserved"),
        pytest.param(ip4(255, 255, 255, 255), "broadcast", id="broadcast"),
        pytest.param(IPv6Address("::"), "unspecified", id="v6-unspecified"),
        pytest.param(IPv6Address("::1"), "loopback", id="v6-loopback"),
        pytest.param(
            IPv6Address("::ffff:7f00:1"), "IPv4-mapped form of .*loopback", id="mapped-lo"
        ),
        pytest.param(
            IPv6Address("::ffff:a00:1"), "IPv4-mapped form of .*private network", id="mapped-10"
        ),
        pytest.param(IPv6Address("::ffff:5db8:d822"), "IPv4-mapped address", id="mapped-public"),
        pytest.param(IPv6Address("::7f00:1"), "IPv4-compatible form of .*loopback", id="compat-lo"),
        pytest.param(IPv6Address("::5db8:d822"), "deprecated IPv4-compatible", id="compat-public"),
        pytest.param(IPv6Address("64:ff9b::7f00:1"), "NAT64 form of .*loopback", id="nat64-lo"),
        pytest.param(
            IPv6Address("64:ff9b::a9fe:a9fe"), "NAT64 form of .*link-local", id="nat64-metadata"
        ),
        pytest.param(IPv6Address("64:ff9b:1::5db8:d822"), "local-use", id="nat64-local-use"),
        pytest.param(IPv6Address("100::1"), "discard-only", id="discard"),
        pytest.param(IPv6Address("2001:2::1"), "IETF protocol assignment", id="v6-benchmark"),
        pytest.param(
            IPv6Address("2001:0:4136:e378:8000:63bf:f5ff:fffe"),
            "Teredo client form of .*private network",
            id="teredo-private-client",
        ),
        pytest.param(
            IPv6Address("2001:0:4136:e378:8000:63bf:a247:27dd"),
            "incl. Teredo",
            id="teredo-public",
        ),
        pytest.param(IPv6Address("2001:db8::1"), "documentation range, RFC 3849", id="v6-doc"),
        pytest.param(IPv6Address("2002:7f00:1::1"), "6to4 form of .*loopback", id="6to4-lo"),
        pytest.param(IPv6Address("2002:5db8:d822::1"), "deprecated 6to4 prefix", id="6to4-public"),
        pytest.param(IPv6Address("3fff::1"), "RFC 9637", id="v6-doc-2024"),
        pytest.param(IPv6Address("5f00::1"), "segment-routing", id="srv6"),
        pytest.param(IPv6Address("fc00::1"), "unique local", id="ula-fc"),
        pytest.param(IPv6Address("fd12:3456:789a::1"), "unique local", id="ula-fd"),
        pytest.param(IPv6Address("fe80::1"), "link-local", id="v6-link-local"),
        pytest.param(IPv6Address("fe80::1%eth0"), "link-local", id="v6-link-local-scoped"),
        pytest.param(IPv6Address("fec0::1"), "site-local", id="v6-site-local"),
        pytest.param(IPv6Address("ff02::1"), "multicast", id="v6-multicast-link"),
        pytest.param(IPv6Address("ff0e::1"), "multicast", id="v6-multicast-global"),
    ],
)
def test_blocked_ranges(address: IPAddress, reason: str) -> None:
    found = blocked_reason(address)
    assert found is not None
    assert re.search(reason, found), found


@pytest.mark.parametrize(
    "address",
    [
        "93.184.216.34",
        "1.1.1.1",
        "8.8.8.8",
        "100.63.255.255",
        "100.128.0.1",
        "172.15.255.255",
        "172.32.0.1",
        "198.17.255.255",
        "198.20.0.1",
        "223.255.255.254",
        "2606:4700:4700::1111",
        "2001:4860:4860::8888",
        "64:ff9b::5db8:d822",
    ],
)
def test_public_addresses_pass(address: str) -> None:
    assert blocked_reason(ip_address(address)) is None


@given(st.ip_addresses(v=4))
def test_nat64_inherits_the_verdict_of_the_embedded_ipv4(address: IPv4Address) -> None:
    nat64 = IPv6Address(int(IPv6Address("64:ff9b::")) | int(address))
    assert (blocked_reason(nat64) is None) == (blocked_reason(address) is None)


@given(st.ip_addresses(v=4))
def test_mapped_compatible_and_6to4_forms_are_always_blocked(address: IPv4Address) -> None:
    mapped = IPv6Address(int(IPv6Address("::ffff:0:0")) | int(address))
    compatible = IPv6Address(int(address))
    sixtofour = IPv6Address((0x2002 << 112) | (int(address) << 80) | 1)
    for form in (mapped, compatible, sixtofour):
        assert blocked_reason(form) is not None


@pytest.mark.parametrize(
    ("host", "reason"),
    [
        ("localhost", ".localhost"),
        ("LOCALHOST.", ".localhost"),
        ("api.localhost", ".localhost"),
        ("printer.local", ".local"),
        ("db.internal", ".internal"),
        ("nas.home.arpa", ".home.arpa"),
        ("abcdefgh.onion", "onion"),
        ("x.alt", ".alt"),
        ("a.invalid", ".invalid"),
        ("api.test", ".test"),
        ("www.example", ".example"),
        ("intranet", "single-label"),
        ("metadata", "single-label"),
        ("", "empty"),
        ("0x7f.1", "non-canonical numeric form of 127.0.0.1"),
        ("127.1", "non-canonical numeric form of 127.0.0.1"),
        ("0177.0.0.1", "non-canonical numeric form of 127.0.0.1"),
        ("2130706433", "non-canonical numeric form of 127.0.0.1"),
        ("0x7f000001", "non-canonical numeric form of 127.0.0.1"),
        ("1572395042", "non-canonical numeric form of 93.184.216.34"),
    ],
)
def test_host_names_refused_before_dns(host: str, reason: str) -> None:
    found = host_reason(host)
    assert found is not None
    assert reason in found


@pytest.mark.parametrize(
    "host", ["example.org", "news.example.com", "xn--bcher-kva.example.org", "93.184.216.34"]
)
def test_host_names_allowed(host: str) -> None:
    assert host_reason(host) is None


@pytest.mark.parametrize("host", ["256.1.1.1", "1.2.3.4.5", "08", "0x", "1.16777216", "a.1"])
def test_legacy_ipv4_rejects_non_numeric_forms(host: str) -> None:
    assert legacy_ipv4(host) is None


def test_ip_literal_accepts_brackets() -> None:
    assert ip_literal("[::1]") == IPv6Address("::1")
    assert ip_literal("93.184.216.34") == PUBLIC_V4
    assert ip_literal("example.org") is None


def test_vet_returns_every_public_address_in_order() -> None:
    resolver = FakeResolver({"example.org": [[PUBLIC_V6, PUBLIC_V4, PUBLIC_V4]]})
    destination = DestinationGuard(resolver=resolver).vet("Example.ORG.", 443)
    assert destination.host == "example.org"
    assert destination.port == 443
    assert destination.addresses == (PUBLIC_V6, PUBLIC_V4)
    assert resolver.calls == [("example.org", 443)]


def test_one_private_record_blocks_the_whole_answer() -> None:
    resolver = FakeResolver({"mixed.example.org": [[PUBLIC_V4, ip4(10, 9, 8, 7)]]})
    with pytest.raises(BlockedDestinationError, match=r"resolves to \S+ \(private network") as info:
        DestinationGuard(resolver=resolver).vet("mixed.example.org", 80)
    assert info.value.code == "blocked_destination"
    assert info.value.http_status == 403
    assert "public internet addresses" in info.value.hint


def test_ip_literals_skip_dns() -> None:
    resolver = FakeResolver({})
    guard = DestinationGuard(resolver=resolver)
    assert guard.vet("93.184.216.34", 80).addresses == (PUBLIC_V4,)
    with pytest.raises(BlockedDestinationError, match=r"not a public address .*loopback"):
        guard.vet("[::1]", 443)
    with pytest.raises(BlockedDestinationError, match="link-local"):
        guard.vet("169.254.169.254", 80)
    assert resolver.calls == []


def test_special_names_are_refused_without_dns() -> None:
    resolver = FakeResolver({})
    with pytest.raises(BlockedDestinationError, match="localhost"):
        DestinationGuard(resolver=resolver).vet("localhost", 80)
    with pytest.raises(BlockedDestinationError, match="numeric form"):
        DestinationGuard(resolver=resolver).vet("0x7f.1", 80)
    assert resolver.calls == []


def test_ports_are_limited_unless_allowed() -> None:
    resolver = FakeResolver({"example.org": [[PUBLIC_V4]]})
    with pytest.raises(BlockedDestinationError, match=r"port 8080 .*allowed: 80, 443"):
        DestinationGuard(resolver=resolver).vet("example.org", 8080)
    guard = DestinationGuard(resolver=resolver, allowed_ports=frozenset({80, 443, 8080}))
    assert guard.vet("example.org", 8080).addresses == (PUBLIC_V4,)


def test_empty_answer_is_a_network_error() -> None:
    guard = DestinationGuard(resolver=FakeResolver({"void.example.org": [[]]}))
    with pytest.raises(NetworkError, match="did not resolve") as info:
        guard.vet("void.example.org", 443)
    assert type(info.value) is NetworkError


def test_address_policy_can_be_replaced() -> None:
    resolver = FakeResolver({"lab.example.org": [[ip4(127, 0, 0, 1)]]})
    guard = DestinationGuard(resolver=resolver, address_policy=lambda address: None)
    assert guard.vet("lab.example.org", 80).addresses == (ip4(127, 0, 0, 1),)


def test_system_resolver_numeric_host_needs_no_dns() -> None:
    assert SystemResolver().resolve("127.0.0.1", 80) == (ip4(127, 0, 0, 1),)


def test_system_resolver_keeps_every_record_and_strips_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake(host: str, port: int, **_: object) -> list[tuple[object, ...]]:
        assert host == "dual.example.org"
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1%2", port, 0, 2)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_UNIX, socket.SOCK_STREAM, 0, "", (1, b"x")),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert SystemResolver().resolve("dual.example.org", 443) == (
        IPv6Address("fe80::1"),
        PUBLIC_V4,
    )


def test_system_resolver_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(host: str, port: int, **_: object) -> list[tuple[object, ...]]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(NetworkError, match=r"could not resolve nowhere\.example\.org") as info:
        SystemResolver().resolve("nowhere.example.org", 443)
    assert info.value.hint

    def bad_name(host: str, port: int, **_: object) -> list[tuple[object, ...]]:
        raise UnicodeError("label too long")

    monkeypatch.setattr(socket, "getaddrinfo", bad_name)
    with pytest.raises(InputError, match="not a valid host name"):
        SystemResolver().resolve("x" * 70 + ".example.org", 443)
