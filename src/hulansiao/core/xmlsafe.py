"""Hardened XML parsing for untrusted OOXML parts.

OOXML never needs a DTD or entity declarations, so any document that declares them is refused
outright (billion-laughs and XXE defence), and the parser itself never resolves entities,
loads DTDs or touches the network.
"""

from __future__ import annotations

import re

from lxml import etree

from hulansiao.core.errors import LimitExceededError, UnsafeInputError
from hulansiao.core.limits import DEFAULT_LIMITS

_DOCTYPE = re.compile(rb"<!DOCTYPE|<!ENTITY", re.IGNORECASE)


def _parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_blank_text=False,
        recover=False,
    )


def parse_xml(data: bytes, *, part: str = "<xml>", max_bytes: int | None = None) -> etree._Element:
    limit = DEFAULT_LIMITS.xml_max_bytes if max_bytes is None else max_bytes
    if len(data) > limit:
        raise LimitExceededError(f"XML part {part} is {len(data)} bytes, limit is {limit}")
    if _DOCTYPE.search(data):
        raise UnsafeInputError(
            f"XML part {part} declares a DTD or entities, which OOXML never needs",
            hint="It may be crafted to exhaust memory or read local files; it was not parsed.",
        )
    try:
        return etree.fromstring(data, parser=_parser())
    except etree.XMLSyntaxError as exc:
        raise UnsafeInputError(f"XML part {part} is not well-formed: {exc}") from exc
