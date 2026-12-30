"""Stable identifiers and offset-preserving mixed-language text handling."""

import re
import time
from datetime import UTC, datetime, timedelta

import pytest

from hulansiao.core.ids import finding_id, report_id, sha256_hex
from hulansiao.core.ports import FixedClock
from hulansiao.core.text import fold, page_codec, split_sentences, truncate

CLOCK = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))


def test_report_ids_use_crockford_base32_and_sort_by_time() -> None:
    ids = [report_id(CLOCK.now() + timedelta(milliseconds=i)) for i in range(10)]
    assert all(re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", value) for value in ids)
    assert ids == sorted(ids)


def test_report_ids_are_unique_within_a_millisecond() -> None:
    assert len({report_id(CLOCK.now()) for _ in range(100)}) == 100


def test_finding_id_is_stable_and_detector_specific() -> None:
    fid = finding_id("sales", "營收", "2025")
    assert fid.startswith("sales:")
    assert fid == finding_id("sales", "營收", "2025")
    assert fid != finding_id("sales", "營收", "2026")
    assert fid != finding_id("growth", "營收", "2025")


def test_sha256_known_digest() -> None:
    assert sha256_hex(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("ＡＢＣ　１", "abc1"), ("  Straße\t\n２ ", "strasse2"), ("A\n B\u00a0C", "abc")],
)
def test_fold(text: str, expected: str) -> None:
    assert fold(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("  盈利。真的！ 多少？兩億；完  ", ["盈利。", "真的！", "多少？", "兩億；", "完"]),
        ("Sales rose. Profits fell. no change", ["Sales rose.", "Profits fell. no change"]),
        ("First\nline\n\n  Next block\n\n\nLast", ["First\nline", "Next block", "Last"]),
        ("List\n  - one\n* two\n • 三", ["List", "- one", "* two", "• 三"]),
        ("List\n \n\t- one\n\r\n• two\n　\n・三", ["List", "- one", "• two", "・三"]),
        ("  Same. Same.  ", ["Same.", "Same."]),
        (" \n\n\t ", []),
    ],
)
def test_sentence_boundaries_and_source_offsets(text: str, expected: list[str]) -> None:
    sentences = split_sentences(text)
    assert [sentence.text for sentence in sentences] == expected
    previous_end = 0
    for sentence in sentences:
        assert previous_end <= sentence.start < sentence.end <= len(text)
        assert text[sentence.start : sentence.end] == sentence.text
        previous_end = sentence.end


def _split_cpu_time(text: str, calls: int) -> float:
    """Least CPU time of three runs of `calls` splits of `text`."""
    runs = []
    for _ in range(3):
        started = time.process_time()
        for _ in range(calls):
            split_sentences(text)
        runs.append(time.process_time() - started)
    return min(runs)


@pytest.mark.parametrize("gap", ["\n ", "\r\n", "\n\t", "\n　"])
def test_blank_line_runs_split_in_linear_time(gap: str) -> None:
    # Pasted post text with thousands of whitespace-only lines and no bullet after them: one
    # long text costs about as much as many short texts of the same total length.
    def post(lines: int) -> str:
        return "Example Bakery" + gap * lines + "join the course today"

    assert [s.text for s in split_sentences(post(3))] == [post(3).strip()]
    long_text = _split_cpu_time(post(8_000), calls=1)
    short_texts = _split_cpu_time(post(125), calls=64)
    # Linear work gives a ratio near 1, quadratic work a ratio near 64.
    resolution = time.get_clock_info("process_time").resolution
    assert long_text < 8 * short_texts + 10 * resolution


@pytest.mark.parametrize(
    ("text", "expected"),
    [(" abc ", "abc"), ("abcd", "abcd"), ("abcde", "abc…"), ("ab cd", "ab…")],
)
def test_truncate_only_when_needed(text: str, expected: str) -> None:
    assert truncate(text, limit=4) == expected


@pytest.mark.parametrize(
    ("charset", "codec"),
    [
        ("UTF-8", "utf-8"),
        (' "big5" ', "big5"),
        ("Shift_JIS", "shift_jis"),
        ("latin1", "iso8859-1"),
        (None, None),
        ("", None),
        ("nonsense", None),
        ("base64", None),
        ("zlib", None),
        ("rot13", None),
        ("idna", None),
        ("undefined", None),
        ("punycode", None),
        ("utf-7", None),
        ("unicode_escape", None),
        ("raw_unicode_escape", None),
    ],
)
def test_page_codec_accepts_only_charsets_pages_are_written_in(
    charset: str | None, codec: str | None
) -> None:
    assert page_codec(charset) == codec
