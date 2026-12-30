"""Parsing limits and rejection of DTDs in untrusted document parts."""

from __future__ import annotations

import pytest
from lxml import etree

from hulansiao.core.errors import LimitExceededError, UnsafeInputError
from hulansiao.core.xmlsafe import parse_xml


def test_parse_xml_at_exact_byte_limit() -> None:
    data = '<slide id="1"><text>營收 &amp; 利潤</text></slide>'.encode()
    root = parse_xml(data, max_bytes=len(data))
    assert root.tag == "slide"
    assert root.get("id") == "1"
    assert root.findtext("text") == "營收 & 利潤"


def test_xml_over_byte_limit() -> None:
    data = "<text>營收</text>".encode()
    with pytest.raises(LimitExceededError, match=r"slide\.xml"):
        parse_xml(data, part="slide.xml", max_bytes=len(data) - 1)


def test_malformed_xml() -> None:
    with pytest.raises(UnsafeInputError, match=r"slide\.xml"):
        parse_xml(b"<slide><text></slide>", part="slide.xml")


def _billion_laughs() -> bytes:
    declarations = ['<!ENTITY lol0 "lol">']
    for i in range(1, 10):
        references = f"&lol{i - 1};" * 10
        declarations.append(f'<!ENTITY lol{i} "{references}">')
    return ("<!DOCTYPE root [" + "".join(declarations) + "]><root>&lol9;</root>").encode()


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"<!DOCTYPE root><root/>", id="doctype"),
        pytest.param(b'<!ENTITY greeting "hi"><root/>', id="entity"),
        pytest.param(_billion_laughs(), id="billion-laughs"),
    ],
)
def test_declarations_rejected(data: bytes) -> None:
    with pytest.raises(UnsafeInputError, match="DTD or entities"):
        parse_xml(data)


class _RejectExternalReads(etree.Resolver):
    def resolve(self, url: str | None, public_id: str | None, context: object) -> None:
        pytest.fail(f"Attempted to load external XML resource {url}")


def test_external_entity_rejected_without_file_access(monkeypatch: pytest.MonkeyPatch) -> None:
    # Intercept resolution in libxml2, which can read files without using Python's open().
    parse = etree.fromstring

    def guarded_parse(data: bytes, parser: etree.XMLParser[etree._Element]) -> etree._Element:
        parser.resolvers.add(_RejectExternalReads())
        return parse(data, parser=parser)

    monkeypatch.setattr(etree, "fromstring", guarded_parse)
    data = b'<!DOCTYPE root [<!ENTITY secret SYSTEM "file:///etc/passwd">]><root>&secret;</root>'
    with pytest.raises(UnsafeInputError, match="DTD or entities"):
        parse_xml(data)
