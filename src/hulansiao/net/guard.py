"""SSRF guard: may an untrusted URL be fetched, and which addresses may the request connect to?

Every address a host name resolves to is checked against the IANA special-purpose address
registries (private, loopback, link-local, shared CGNAT space, benchmarking, documentation,
multicast, reserved, ...), including IPv4 addresses embedded in IPv6 (IPv4-mapped,
IPv4-compatible, NAT64, 6to4, Teredo). A single blocked record blocks the destination, so a
mixed public/private DNS answer cannot slip through. Callers connect to the vetted addresses
themselves and never resolve the name a second time, which defeats DNS rebinding.

Standard library only, so every network adapter can apply the same rules.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from typing import Final, Protocol

from hulansiao.core.errors import BlockedDestinationError, InputError, NetworkError

type IPAddress = IPv4Address | IPv6Address

#: Ports an untrusted URL may use unless the guard is configured with more.
DEFAULT_PORTS: Final = frozenset({80, 443})

_HINT: Final = (
    "Audited links are fetched only from public internet addresses on the allowed web ports; "
    "private, loopback and other special-purpose destinations are refused."
)
_DNS_HINT: Final = "Check the address and the network connection."


def _v4(a: int, b: int, c: int, d: int, *, prefix: int) -> IPv4Network:
    return IPv4Network((IPv4Address(bytes((a, b, c, d))), prefix))


#: IANA IPv4 special-purpose ranges that are not reachable public unicast destinations.
_IPV4_BLOCKS: Final[tuple[tuple[IPv4Network, str], ...]] = (
    (_v4(0, 0, 0, 0, prefix=8), "'this network' range, RFC 791"),
    (_v4(10, 0, 0, 0, prefix=8), "private network, RFC 1918"),
    (_v4(100, 64, 0, 0, prefix=10), "shared carrier-grade NAT space, RFC 6598"),
    (_v4(127, 0, 0, 0, prefix=8), "loopback, RFC 1122"),
    (_v4(169, 254, 0, 0, prefix=16), "link-local, RFC 3927"),
    (_v4(172, 16, 0, 0, prefix=12), "private network, RFC 1918"),
    (_v4(192, 0, 0, 0, prefix=24), "IETF protocol assignment, RFC 6890"),
    (_v4(192, 0, 2, 0, prefix=24), "documentation range TEST-NET-1, RFC 5737"),
    (_v4(192, 88, 99, 0, prefix=24), "deprecated 6to4 relay anycast, RFC 7526"),
    (_v4(192, 168, 0, 0, prefix=16), "private network, RFC 1918"),
    (_v4(198, 18, 0, 0, prefix=15), "benchmarking range, RFC 2544"),
    (_v4(198, 51, 100, 0, prefix=24), "documentation range TEST-NET-2, RFC 5737"),
    (_v4(203, 0, 113, 0, prefix=24), "documentation range TEST-NET-3, RFC 5737"),
    (_v4(224, 0, 0, 0, prefix=4), "multicast, RFC 5771"),
    (_v4(240, 0, 0, 0, prefix=4), "reserved or broadcast range, RFC 1112"),
)

#: IANA IPv6 special-purpose ranges; more specific entries come first.
_IPV6_BLOCKS: Final[tuple[tuple[IPv6Network, str], ...]] = tuple(
    (IPv6Network(network), reason)
    for network, reason in (
        ("::/128", "unspecified address, RFC 4291"),
        ("::1/128", "loopback, RFC 4291"),
        ("::ffff:0:0/96", "IPv4-mapped address, RFC 4291"),
        ("::/96", "deprecated IPv4-compatible address, RFC 4291"),
        ("64:ff9b:1::/48", "local-use IPv4/IPv6 translation, RFC 8215"),
        ("100::/64", "discard-only prefix, RFC 6666"),
        ("2001::/23", "IETF protocol assignment incl. Teredo, RFC 2928"),
        ("2001:db8::/32", "documentation range, RFC 3849"),
        ("2002::/16", "deprecated 6to4 prefix, RFC 7526"),
        ("3fff::/20", "documentation range, RFC 9637"),
        ("5f00::/16", "segment-routing SID block, RFC 9602"),
        ("fc00::/7", "unique local address, RFC 4193"),
        ("fe80::/10", "link-local, RFC 4291"),
        ("fec0::/10", "deprecated site-local, RFC 3879"),
        ("ff00::/8", "multicast, RFC 4291"),
    )
)

_NAT64: Final = IPv6Network("64:ff9b::/96")
_IPV4_COMPATIBLE: Final = IPv6Network("::/96")
_LOW_32_BITS: Final = 0xFFFF_FFFF
_NOT_GLOBAL: Final = "special-purpose address that is not globally reachable"

#: Special-use domain names that never resolve to a public internet host.
_SPECIAL_USE_DOMAINS: Final[dict[str, str]] = {
    "localhost": "special-use name .localhost, RFC 6761",
    "local": "multicast DNS name .local, RFC 6762",
    "internal": "private-use name .internal, reserved by ICANN in 2024",
    "home.arpa": "home network name .home.arpa, RFC 8375",
    "onion": "Tor onion service name, RFC 7686",
    "alt": "special-use name .alt, RFC 9476",
    "invalid": "special-use name .invalid, RFC 6761",
    "test": "special-use name .test, RFC 6761",
    "example": "special-use name .example, RFC 6761",
}

#: inet_aton() also accepts 1 to 4 decimal, octal (0...) or hex (0x...) parts: 127.1, 0x7f.1.
_NUMERIC_PART: Final = re.compile(r"0x[0-9a-f]+|0[0-7]*|[1-9][0-9]*", re.IGNORECASE)


def blocked_reason(address: IPAddress) -> str | None:
    """Why `address` must not be fetched for untrusted content, or None for public unicast."""
    if isinstance(address, IPv6Address):
        return _ipv6_reason(address)
    return _ipv4_reason(address)


def _ipv4_reason(address: IPv4Address) -> str | None:
    for network, reason in _IPV4_BLOCKS:
        if address in network:
            return reason
    return None if address.is_global else _NOT_GLOBAL


def _ipv6_reason(address: IPv6Address) -> str | None:
    for label, embedded in _embedded_ipv4(address):
        reason = _ipv4_reason(embedded)
        if reason is not None:
            return f"{label} form of {embedded}: {reason}"
    for network, reason in _IPV6_BLOCKS:
        if address in network:
            return reason
    return None if address.is_global else _NOT_GLOBAL


def _embedded_ipv4(address: IPv6Address) -> list[tuple[str, IPv4Address]]:
    """IPv4 addresses carried inside an IPv6 address, labelled by the embedding scheme."""
    low = IPv4Address(int(address) & _LOW_32_BITS)
    found: list[tuple[str, IPv4Address]] = []
    if address.ipv4_mapped is not None:
        found.append(("IPv4-mapped", address.ipv4_mapped))
    if address in _IPV4_COMPATIBLE and int(address) > 1:
        found.append(("IPv4-compatible", low))
    if address in _NAT64:
        found.append(("NAT64", low))
    if address.sixtofour is not None:
        found.append(("6to4", address.sixtofour))
    if address.teredo is not None:
        server, client = address.teredo
        found.extend((("Teredo server", server), ("Teredo client", client)))
    return found


def ip_literal(host: str) -> IPAddress | None:
    """The address when `host` is a canonical IPv4 or (optionally bracketed) IPv6 literal."""
    text = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def legacy_ipv4(host: str) -> IPv4Address | None:
    """The IPv4 address an inet_aton()-style numeric host (127.1, 0x7f.0.0.1) stands for."""
    parts = host.rstrip(".").split(".")
    if not 1 <= len(parts) <= 4 or not all(_NUMERIC_PART.fullmatch(part) for part in parts):
        return None
    *head, last = [_numeric_value(part) for part in parts]
    if any(value > 0xFF for value in head) or last >= 1 << (8 * (5 - len(parts))):
        return None
    total = last
    for index, value in enumerate(head):
        total |= value << (8 * (3 - index))
    return IPv4Address(total)


def _numeric_value(part: str) -> int:
    if part.lower().startswith("0x"):
        return int(part, 16)
    if len(part) > 1 and part.startswith("0"):
        return int(part, 8)
    return int(part)


def host_reason(host: str) -> str | None:
    """Why a host name is refused before any DNS lookup, or None (IP literals return None)."""
    name = host.rstrip(".").lower()
    if not name:
        return "empty host name"
    if ip_literal(name) is not None:
        return None
    numeric = legacy_ipv4(name)
    if numeric is not None:
        return f"non-canonical numeric form of {numeric}"
    for suffix, reason in _SPECIAL_USE_DOMAINS.items():
        if name == suffix or name.endswith(f".{suffix}"):
            return reason
    if "." not in name:
        return "single-label name that only resolves on a local network"
    return None


class Resolver(Protocol):
    def resolve(self, host: str, port: int) -> Sequence[IPAddress]: ...


@dataclass(frozen=True)
class SystemResolver:
    """getaddrinfo() over TCP, every A and AAAA record, in the order the system returns them."""

    def resolve(self, host: str, port: int) -> tuple[IPAddress, ...]:
        try:
            records = socket.getaddrinfo(
                host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
            )
        except socket.gaierror as exc:
            raise NetworkError(
                f"could not resolve {host} ({exc.strerror})", hint=_DNS_HINT
            ) from exc
        except UnicodeError as exc:
            raise InputError(f"{host!r} is not a valid host name") from exc
        addresses = [
            ipaddress.ip_address(sockaddr[0].split("%", 1)[0])
            for *_, sockaddr in records
            if isinstance(sockaddr[0], str)
        ]
        return tuple(dict.fromkeys(addresses))


@dataclass(frozen=True)
class Destination:
    """A vetted host and port plus the addresses a request may connect to, in order."""

    host: str
    port: int
    addresses: tuple[IPAddress, ...]


@dataclass(frozen=True)
class DestinationGuard:
    """Destination policy for untrusted URLs.

    `address_policy` returns a refusal reason for an address (None allows it); tests swap it to
    reach a loopback server through the complete untrusted code path.
    """

    resolver: Resolver = field(default_factory=SystemResolver)
    allowed_ports: frozenset[int] = DEFAULT_PORTS
    address_policy: Callable[[IPAddress], str | None] = blocked_reason

    def vet(self, host: str, port: int) -> Destination:
        """Resolve `host` once and return the addresses to pin, or raise BlockedDestinationError."""
        name = host.strip().rstrip(".").lower()
        if port not in self.allowed_ports:
            allowed = ", ".join(str(p) for p in sorted(self.allowed_ports))
            raise BlockedDestinationError(
                f"blocked: port {port} is not allowed for audited links (allowed: {allowed})",
                hint=_HINT,
            )
        literal = ip_literal(name)
        if literal is not None:
            reason = self.address_policy(literal)
            if reason is not None:
                raise BlockedDestinationError(
                    f"blocked: {literal} is not a public address ({reason})", hint=_HINT
                )
            return Destination(host=name, port=port, addresses=(literal,))
        reason = host_reason(name)
        if reason is not None:
            raise BlockedDestinationError(f"blocked: {name} ({reason})", hint=_HINT)
        addresses = tuple(dict.fromkeys(self.resolver.resolve(name, port)))
        if not addresses:
            raise NetworkError(f"{name} did not resolve to any address", hint=_DNS_HINT)
        for address in addresses:
            reason = self.address_policy(address)
            if reason is not None:
                raise BlockedDestinationError(
                    f"blocked: {name} resolves to {address} ({reason})", hint=_HINT
                )
        return Destination(host=name, port=port, addresses=addresses)
