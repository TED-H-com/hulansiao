"""Parsing limits and rejection of DTDs in untrusted document parts."""

from __future__ import annotations

import pytest
from lxml import etree

from hulansiao.core.errors import LimitExceededError, UnsafeInputError
from hulansiao.core.xmlsafe import declares_dtd, parse_xml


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


_DECLARED = '<?xml version="1.0" encoding="{0}"?><!DOCTYPE r [<!ENTITY e "x">]><r>&e;</r>'
_PLAIN = '<?xml version="1.0" encoding="{0}"?><r a="1">霧港</r>'


@pytest.mark.parametrize(
    ("name", "codec"),
    [
        ("UTF-16", "utf-16"),
        ("UTF-16BE", "utf-16-be"),
        ("UTF-16LE", "utf-16-le"),
        ("UTF-32", "utf-32"),
    ],
)
def test_declarations_rejected_in_encodings_that_do_not_spell_them_in_ascii(
    name: str, codec: str
) -> None:
    with pytest.raises(UnsafeInputError, match="DTD or entities"):
        parse_xml(_DECLARED.format(name).encode(codec))
    assert parse_xml(_PLAIN.format(name).encode(codec)).text == "霧港"


@pytest.mark.parametrize(
    ("name", "codec"),
    [
        ("UTF-16", "utf-16"),
        ("UTF-16BE", "utf-16-be"),
        ("UTF-32", "utf-32"),
        ("UTF-32BE", "utf-32-be"),
    ],
)
def test_declares_dtd_reads_the_prolog_in_its_encoding(name: str, codec: str) -> None:
    assert b"<!" not in _DECLARED.format(name).encode(codec)
    assert declares_dtd(_DECLARED.format(name).encode(codec))
    assert not declares_dtd(_PLAIN.format(name).encode(codec))
    assert not declares_dtd(b"<r><unclosed></r>")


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


@pytest.mark.parametrize(
    "data",
    [b"", b"\x89PNG\r\n\x1a\n" + bytes(range(256)), bytes.fromhex("d0cf11e0a1b11ae1") + bytes(64)],
)
def test_bytes_that_are_not_xml_declare_nothing(data: bytes) -> None:
    assert not declares_dtd(data)
