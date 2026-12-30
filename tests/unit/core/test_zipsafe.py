"""Read-only ZIP access and ingestion limits using tiny in-memory archives."""

import re
import struct
from collections.abc import Callable
from io import BytesIO
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZIP_LZMA, ZIP_STORED, ZipFile, ZipInfo

import pytest

from hulansiao.core.errors import InputError, LimitExceededError, UnsafeInputError
from hulansiao.core.limits import Limits
from hulansiao.core.zipsafe import SafeZip, ZipMember

_PART = "ppt/presentation.xml"
_BODY = b"<p:presentation>" + b"Quillmere Bakery seed deck " * 40 + b"</p:presentation>"
# Offsets of fields in a local file header and in a central directory entry (APPNOTE 4.3.7/12).
_LOCAL_FLAGS, _LOCAL_NAME = 6, 30
_CENTRAL_VERSION, _CENTRAL_FLAGS, _CENTRAL_METHOD, _CENTRAL_NAME = 6, 8, 10, 46
_ENCRYPTED, _UTF8_NAME = 0x1, 0x800


def _archive(entries: dict[str, bytes], *, compression: int = ZIP_STORED) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        for name, body in entries.items():
            archive.writestr(ZipInfo(name), body, compress_type=compression)
    return data.getvalue()


def _damaged(compression: int, damage: Callable[[bytearray, int], None]) -> bytes:
    """A one-member archive of `_PART` with `damage(data, central_entry_offset)` applied."""
    data = bytearray(_archive({_PART: _BODY}, compression=compression))
    damage(data, data.rindex(b"PK\x01\x02"))
    return bytes(data)


def _set(data: bytearray, offset: int, value: int) -> None:
    data[offset : offset + 2] = struct.pack("<H", value)


def _flag(data: bytearray, offset: int, bit: int) -> None:
    _set(data, offset, struct.unpack_from("<H", data, offset)[0] | bit)


def _stream_start(data: bytearray) -> int:
    """Offset of the member data: the single member's local header starts at 0."""
    name_length, extra_length = struct.unpack_from("<HH", data, 26)
    return _LOCAL_NAME + int(name_length) + int(extra_length)


def _corrupt_deflate(data: bytearray, central: int) -> None:
    data[_stream_start(data)] = 0xFF  # a final block of the reserved block type 3


def _deflate64(data: bytearray, central: int) -> None:
    _set(data, central + _CENTRAL_METHOD, 9)


def _encrypted(data: bytearray, central: int) -> None:
    _flag(data, central + _CENTRAL_FLAGS, _ENCRYPTED)


def _corrupt_lzma(data: bytearray, central: int) -> None:
    data[_stream_start(data) + 4] = 0xFF  # LZMA properties byte with lc, lp and pb out of range


def _corrupt_bzip2(data: bytearray, central: int) -> None:
    data[_stream_start(data)] = 0x00  # not the "BZh" stream signature


def _local_name_not_utf8(data: bytearray, central: int) -> None:
    _flag(data, _LOCAL_FLAGS, _UTF8_NAME)
    data[_LOCAL_NAME + 3] = 0xFF


def _central_name_not_utf8(data: bytearray, central: int) -> None:
    _flag(data, central + _CENTRAL_FLAGS, _UTF8_NAME)
    data[central + _CENTRAL_NAME + 3] = 0xFF


def _future_version(data: bytearray, central: int) -> None:
    _set(data, central + _CENTRAL_VERSION, 64)  # "version needed to extract" 6.4


DAMAGED_MEMBERS = [
    pytest.param(ZIP_DEFLATED, _corrupt_deflate, id="corrupt-deflate-stream"),
    pytest.param(ZIP_DEFLATED, _deflate64, id="deflate64-method"),
    pytest.param(ZIP_DEFLATED, _encrypted, id="encrypted-member"),
    pytest.param(ZIP_LZMA, _corrupt_lzma, id="corrupt-lzma-stream"),
    pytest.param(ZIP_BZIP2, _corrupt_bzip2, id="corrupt-bzip2-stream"),
    pytest.param(ZIP_DEFLATED, _local_name_not_utf8, id="local-name-not-utf8"),
]
DAMAGED_DIRECTORIES = [
    pytest.param(ZIP_DEFLATED, _central_name_not_utf8, id="directory-name-not-utf8"),
    pytest.param(ZIP_DEFLATED, _future_version, id="unknown-zip-version"),
]


def test_read_and_inspect_at_exact_limits() -> None:
    data = _archive({"ppt/slide.xml": b"<s/>", "empty": b""})
    limits = Limits(
        max_input_bytes=len(data),
        zip_max_entries=2,
        zip_max_member_bytes=4,
        zip_max_total_bytes=4,
        zip_max_ratio=1,
    )
    with SafeZip(data, limits=limits) as archive:
        assert archive.names == ["ppt/slide.xml", "empty"]
        assert archive.has("ppt/slide.xml")
        assert archive.member("ppt/slide.xml") == ZipMember("ppt/slide.xml", 4, 4)
        assert archive.read("ppt/slide.xml") == b"<s/>"
        assert archive.read("empty") == b""


def test_missing_member() -> None:
    with SafeZip(_archive({"present": b"ok"})) as archive:
        assert not archive.has("absent")
        assert archive.member("absent") is None
        with pytest.raises(InputError, match="absent"):
            archive.read("absent")


@pytest.mark.parametrize(
    "limits",
    [
        pytest.param(Limits(zip_max_total_bytes=7), id="total-size"),
        pytest.param(Limits(zip_max_member_bytes=3), id="member-size"),
        pytest.param(Limits(zip_max_entries=1), id="entry-count"),
    ],
)
def test_archive_limits_before_read(limits: Limits) -> None:
    data = _archive({"a": b"1234", "b": b"5678"})
    with pytest.raises(LimitExceededError):
        SafeZip(data, limits=limits)


def test_read_volume_includes_repeated_reads() -> None:
    data = _archive({"a": b"1234"})
    with SafeZip(data, limits=Limits(zip_max_total_bytes=4)) as archive:
        assert archive.read("a") == b"1234"
        with pytest.raises(LimitExceededError):
            archive.read("a")


def test_compression_ratio_limit() -> None:
    body = b"A" * 1024
    data = _archive({"slide": body}, compression=ZIP_DEFLATED)
    with SafeZip(data, limits=Limits(zip_max_ratio=1024)) as archive:
        assert archive.read("slide") == body
    with pytest.raises(LimitExceededError):
        SafeZip(data, limits=Limits(zip_max_ratio=2))


@pytest.mark.parametrize("name", ["../x", "/abs", "a/../../b"])
def test_escaping_paths_rejected(name: str) -> None:
    data = _archive({name: b"x"})
    with pytest.raises(UnsafeInputError):
        SafeZip(data)


def test_invalid_zip_is_an_input_error() -> None:
    with pytest.raises(InputError):
        SafeZip(b"not a zip file")


@pytest.mark.parametrize(("compression", "damage"), DAMAGED_MEMBERS)
def test_damaged_member_is_an_input_error(
    compression: int, damage: Callable[[bytearray, int], None]
) -> None:
    """A damaged download must end in InputError, which deck readers record or report."""
    with SafeZip(_damaged(compression, damage), label="deck.pptx") as archive:
        assert archive.has(_PART)
        with pytest.raises(InputError, match=re.escape(f"deck.pptx member {_PART} cannot be read")):
            archive.read(_PART)


@pytest.mark.parametrize(("compression", "damage"), DAMAGED_DIRECTORIES)
def test_damaged_directory_is_an_input_error(
    compression: int, damage: Callable[[bytearray, int], None]
) -> None:
    with pytest.raises(InputError, match=re.escape("deck.pptx is not a valid ZIP container")):
        SafeZip(_damaged(compression, damage), label="deck.pptx")


@pytest.mark.parametrize("compression", [ZIP_DEFLATED, ZIP_LZMA, ZIP_BZIP2])
def test_undamaged_compressed_members_still_read(compression: int) -> None:
    with SafeZip(_archive({_PART: _BODY}, compression=compression)) as archive:
        assert archive.read(_PART) == _BODY


def test_input_size_limit() -> None:
    data = _archive({"a": b"1"})
    with pytest.raises(LimitExceededError):
        SafeZip(data, limits=Limits(max_input_bytes=len(data) - 1))
