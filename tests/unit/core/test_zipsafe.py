"""Read-only ZIP access and ingestion limits using tiny in-memory archives."""

from io import BytesIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import pytest

from hulansiao.core.errors import InputError, LimitExceededError, UnsafeInputError
from hulansiao.core.limits import Limits
from hulansiao.core.zipsafe import SafeZip, ZipMember


def _archive(entries: dict[str, bytes], *, compression: int = ZIP_STORED) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        for name, body in entries.items():
            archive.writestr(ZipInfo(name), body, compress_type=compression)
    return data.getvalue()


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


def test_input_size_limit() -> None:
    data = _archive({"a": b"1"})
    with pytest.raises(LimitExceededError):
        SafeZip(data, limits=Limits(max_input_bytes=len(data) - 1))
