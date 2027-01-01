"""Lossless decoding for uploaded or local text, with strict browser control checks."""

from __future__ import annotations

import codecs
import re
from typing import Final

from hulansiao.core.errors import InputError

_CONTROL_CHARS: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_ENCODING_HINT: Final = "Save the text as UTF-8 or UTF-16 with a byte-order mark."


def decode_text(data: bytes, *, allow_console_logs: bool) -> tuple[str, tuple[str, ...]]:
    """Preserve exact line endings and offsets. Never insert replacement characters."""
    if data.startswith((codecs.BOM_UTF32_BE, codecs.BOM_UTF32_LE)):
        raise InputError("UTF-32 text is unsupported.", hint=_ENCODING_HINT)
    encoding = "utf-8"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    elif data.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        if encoding != "utf-8":
            raise InputError(f"Invalid {encoding} text.", hint=_ENCODING_HINT) from exc
        # Without a BOM, try a reversible Big5 interpretation containing Han text.
        try:
            text = data.decode("big5")
            if text.encode("big5") != data or not re.search(r"[\u3400-\u9fff]", text):
                raise InputError("Ambiguous text encoding.", hint=_ENCODING_HINT) from exc
        except UnicodeError as invalid:
            raise InputError("Cannot decode the text.", hint=_ENCODING_HINT) from invalid
        encoding = "big5"
    if not text.strip():
        raise InputError("The file contains no readable text.")
    # Native text files may be terminal transcripts. Keep the original characters
    # for exact quotes. The CLI independently escapes all controls before display.
    checked = text.replace("\x1b[", "[") if allow_console_logs else text
    if _CONTROL_CHARS.search(checked) or text.lstrip().startswith(("%PDF-", "GIF87a", "GIF89a")):
        raise InputError("This appears to be a binary file.", hint=_ENCODING_HINT)
    notice = (
        f"Plain text review ({encoding}). Markdown, CSV and TSV are read as written. "
        "No formatting, table structure or formulas are evaluated."
    )
    return text, (notice,)
