"""Read-only access to untrusted ZIP containers (.pptx, .xlsx) with zip-bomb limits.

Nothing is ever extracted to disk. Declared sizes are checked up front and actual reads are
capped, so a member that lies about its size is still stopped.
"""

from __future__ import annotations

import importlib
import io
import zipfile
import zlib
from dataclasses import dataclass
from typing import Final

from hulansiao.core.errors import InputError, LimitExceededError, UnsafeInputError
from hulansiao.core.limits import DEFAULT_LIMITS, Limits

_CHUNK = 1024 * 1024


def _codec_error(module: str, name: str) -> tuple[type[Exception], ...]:
    """The error type of an optional decompressor, if this Python has it (zipfile uses it then).

    lzma is a separate package in some Pyodide builds, and zstd members arrived in Python 3.14.
    """
    try:
        return (getattr(importlib.import_module(module), name),)
    except ImportError:
        return ()


#: What zipfile raises for damaged bytes besides BadZipFile: a name that is not the UTF-8 it
#: claims (UnicodeDecodeError, a ValueError), a ZIP version, compression method or encryption
#: it cannot read (NotImplementedError, RuntimeError), and a corrupt or truncated stream.
_DAMAGED: Final[tuple[type[Exception], ...]] = (
    zipfile.BadZipFile,
    ValueError,
    RuntimeError,
    OSError,
    EOFError,
    zlib.error,
    *_codec_error("lzma", "LZMAError"),
    *_codec_error("compression.zstd", "ZstdError"),
)


@dataclass(frozen=True)
class ZipMember:
    name: str
    size: int
    compressed_size: int


class SafeZip:
    """A validated, in-memory ZIP archive."""

    def __init__(
        self, data: bytes, *, limits: Limits = DEFAULT_LIMITS, label: str = "archive"
    ) -> None:
        if len(data) > limits.max_input_bytes:
            raise LimitExceededError(
                f"{label} is {len(data)} bytes, limit is {limits.max_input_bytes}"
            )
        try:
            self._zip = zipfile.ZipFile(io.BytesIO(data))
        except _DAMAGED as exc:
            raise InputError(f"{label} is not a valid ZIP container: {exc}") from exc
        self._limits = limits
        self._label = label
        infos = self._zip.infolist()
        if len(infos) > limits.zip_max_entries:
            raise LimitExceededError(
                f"{label} has {len(infos)} entries, limit is {limits.zip_max_entries}"
            )
        total = 0
        members: dict[str, ZipMember] = {}
        for info in infos:
            name = info.filename
            if name.startswith(("/", "\\")) or ".." in name.split("/"):
                raise UnsafeInputError(f"{label} contains an escaping path {name!r}")
            if info.file_size > limits.zip_max_member_bytes:
                raise LimitExceededError(
                    f"{label} member {name} declares {info.file_size} bytes, "
                    f"limit is {limits.zip_max_member_bytes}"
                )
            if (
                info.compress_size > 0
                and info.file_size / info.compress_size > limits.zip_max_ratio
            ):
                raise LimitExceededError(
                    f"{label} member {name} expands {info.file_size / info.compress_size:.0f}x, "
                    f"limit is {limits.zip_max_ratio:.0f}x (possible zip bomb)"
                )
            total += info.file_size
            members[name] = ZipMember(name, info.file_size, info.compress_size)
        if total > limits.zip_max_total_bytes:
            raise LimitExceededError(
                f"{label} expands to {total} bytes, limit is {limits.zip_max_total_bytes}"
            )
        self._members = members
        self._read_total = 0

    @property
    def names(self) -> list[str]:
        return list(self._members)

    def has(self, name: str) -> bool:
        return name in self._members

    def member(self, name: str) -> ZipMember | None:
        return self._members.get(name)

    def read(self, name: str) -> bytes:
        info = self._members.get(name)
        if info is None:
            raise InputError(f"{self._label} has no member {name!r}")
        cap = min(info.size, self._limits.zip_max_member_bytes)
        out = bytearray()
        try:
            with self._zip.open(name) as handle:
                while True:
                    chunk = handle.read(_CHUNK)
                    if not chunk:
                        break
                    out.extend(chunk)
                    if len(out) > cap:
                        raise LimitExceededError(
                            f"{self._label} member {name} is larger than it declares"
                        )
        except _DAMAGED as exc:
            raise InputError(f"{self._label} member {name} cannot be read: {exc}") from exc
        self._read_total += len(out)
        if self._read_total > self._limits.zip_max_total_bytes:
            raise LimitExceededError(f"{self._label} read volume exceeds the total limit")
        return bytes(out)

    def close(self) -> None:
        self._zip.close()

    def __enter__(self) -> SafeZip:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
