"""Identifier helpers: time-sortable report ids and stable finding ids."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def report_id(at: datetime) -> str:
    """26-character ULID-style id: 48-bit millisecond time + 80 random bits, Crockford base32."""
    millis = int(at.timestamp() * 1000) & ((1 << 48) - 1)
    value = (millis << 80) | secrets.randbits(80)
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def finding_id(detector: str, *parts: str) -> str:
    """Stable id from the detector name and the identifying parts of a finding."""
    digest = hashlib.sha256("\x1f".join((detector, *parts)).encode("utf-8")).hexdigest()
    return f"{detector}:{digest[:12]}"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
