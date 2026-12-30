"""Every string the browser UI shows exists in English and in Traditional Chinese."""

from __future__ import annotations

import re
from pathlib import Path

import hulansiao.web

STATIC = Path(hulansiao.web.__file__).parent / "static"
#: A key at the start of a line, or after the previous entry's string on the same line.
KEY = re.compile(r'(?:^\s+|", )([a-z_]+): ', re.MULTILINE)


def languages() -> dict[str, set[str]]:
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    table = script[script.index("const I18N = {") : script.index("\n};\n")]
    english, chinese = table.split("\n  zh: {")
    english = english.split("\n  en: {")[1]
    return {"en": set(KEY.findall(english)), "zh": set(KEY.findall(chinese))}


def test_both_languages_have_the_same_strings() -> None:
    found = languages()
    assert len(found["en"]) > 50
    assert found["en"] == found["zh"]


def test_every_string_the_page_asks_for_is_translated() -> None:
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    asked = set(re.findall(r'data-i18n(?:-placeholder)?="([a-z_]+)"', page))
    asked |= set(re.findall(r'\bt\("([a-z_]+)"\)', script))
    assert {"interrogate", "answer_label", "key_button", "no_llm"} <= asked
    assert asked <= languages()["en"]
