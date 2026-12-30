"""Hardened XML parsing for untrusted OOXML parts.

OOXML never needs a DTD or entity declarations, so any document that declares them is refused
outright (billion-laughs and XXE defence), and the parser itself never resolves entities,
loads DTDs or touches the network. declares_dtd finds a declaration in any encoding one of the
two XML parsers in play reads: in the bytes; with expat, the parser of the standard library and
of openpyxl's worksheet reader, in the document's own encoding (UTF-16 does not spell
`<!DOCTYPE` in ASCII); and, for a document expat cannot read (UTF-32), with lxml.
"""

from __future__ import annotations

import re
from typing import NoReturn
from xml.parsers import expat

from lxml import etree

from hulansiao.core.errors import LimitExceededError, UnsafeInputError
from hulansiao.core.limits import DEFAULT_LIMITS

_DOCTYPE = re.compile(rb"<!DOCTYPE|<!ENTITY", re.IGNORECASE)


class _DeclaredError(Exception):
    """The prolog declares a DTD or an entity."""


class _UndeclaredError(Exception):
    """The root element starts with no DTD before it."""


def _declared(*_args: object) -> NoReturn:
    raise _DeclaredError


def _undeclared(*_args: object) -> NoReturn:
    raise _UndeclaredError


def declares_dtd(data: bytes) -> bool:
    """True when the document declares a DTD or entities, in whatever encoding it is written.

    expat reads only the prolog, since a DTD must come before the root element. A document
    expat cannot get through, such as one in UTF-32, is parsed by lxml (entities unresolved)
    and checked for an internal DTD; one neither parser reads is not XML to either of them.
    """
    if _DOCTYPE.search(data):
        return True
    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _declared
    parser.EntityDeclHandler = _declared
    parser.StartElementHandler = _undeclared
    try:
        parser.Parse(data, True)
    except _DeclaredError:
        return True
    except _UndeclaredError:
        return False
    except (expat.ExpatError, ValueError, LookupError):
        return _lxml_declares_dtd(data)
    return False


def _lxml_declares_dtd(data: bytes) -> bool:
    try:
        root = etree.fromstring(data, parser=_parser())
    except (etree.LxmlError, ValueError, LookupError):
        return False
    return root.getroottree().docinfo.internalDTD is not None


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
    refused = UnsafeInputError(
        f"XML part {part} declares a DTD or entities, which OOXML never needs",
        hint="It may be crafted to exhaust memory or read local files; it was not parsed.",
    )
    if declares_dtd(data):
        raise refused
    try:
        root = etree.fromstring(data, parser=_parser())
    except etree.XMLSyntaxError as exc:
        raise UnsafeInputError(f"XML part {part} is not well-formed: {exc}") from exc
    # Defence in depth: whatever declares_dtd missed, a tree with a DTD is never returned.
    if root.getroottree().docinfo.internalDTD is not None:
        raise refused
    return root
