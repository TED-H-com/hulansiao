"""Untrusted text made inert for the terminal: the one place the CLI cleans what it prints.

Titles, findings and citations, notes, progress lines, history rows, registry details and
error messages can carry text from the audited content, a file name, a URL or a saved report.
Rich markup escaping stops `[bold]` in a slide title from styling the output, but it lets
terminal control sequences through: an ESC in a post's first line could clear the screen and
print a forged score line, OSC 8 could add a hidden link, OSC 52 could write the clipboard and
a bidi override could reorder what is shown. `shown()` puts U+FFFD in place of every C0 and C1
control, the bidi embedding, override and isolate characters and any lone surrogate (from a
file name that is not UTF-8) before it escapes the markup, so the attempt stays visible and
inert. Newlines and tabs become spaces: every field it cleans is printed on one line.

JSON printed to stdout stays exact data: `json_text()` writes the same characters as \\uXXXX
escapes, which a JSON parser reads back unchanged. The report files are not cleaned here: the
HTML report escapes what it shows and the JSON report is data.
"""

from __future__ import annotations

import json
import re
from typing import Final

from rich.markup import escape

#: Shown in place of a control, bidi formatting or lone surrogate character.
STAND_IN: Final = "\ufffd"
#: DEL, the C1 controls, bidi embeddings, overrides and isolates, and lone surrogates.
_ABOVE_C0: Final = "\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff"
_UNSAFE: Final = re.compile(f"[\x00-\x1f{_ABOVE_C0}]")
_LINE_BREAKS: Final = re.compile(r"\r\n|[\t\n]")
#: json.dumps escapes the C0 controls itself.
_UNSAFE_IN_JSON: Final = re.compile(f"[{_ABOVE_C0}]")


def shown(text: str) -> str:
    """`text` as Rich markup that prints it verbatim, inert and on one line."""
    return escape(_UNSAFE.sub(STAND_IN, _LINE_BREAKS.sub(" ", text)))


def json_text(data: object, *, ensure_ascii: bool = False) -> str:
    """`data` as indented JSON with no control or bidi formatting character left unescaped."""
    text = json.dumps(data, ensure_ascii=ensure_ascii, indent=2)
    return _UNSAFE_IN_JSON.sub(lambda match: f"\\u{ord(match.group()):04x}", text)
