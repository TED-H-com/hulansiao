"""Stable identifiers and offset-preserving mixed-language text handling."""

import re
from datetime import UTC, datetime, timedelta

import pytest

from hulansiao.core.ids import finding_id, report_id, sha256_hex
from hulansiao.core.ports import FixedClock
from hulansiao.core.text import clean_whitespace, find_all, fold, split_sentences, truncate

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


def test_clean_whitespace_preserves_line_breaks() -> None:
    text = "  First\t  line \r\n  第二　　行 \n\n Third\u00a0 line  "
    assert clean_whitespace(text) == "First line\n第二 行\n\nThird line"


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


@pytest.mark.parametrize(
    ("text", "needle", "offsets"),
    [("aaaaa", "aa", [0, 2]), ("營收與營收", "營收", [0, 3]), ("abc", "d", []), ("abc", "", [])],
)
def test_find_all_non_overlapping(text: str, needle: str, offsets: list[int]) -> None:
    assert find_all(text, needle) == offsets


@pytest.mark.parametrize(
    ("text", "expected"),
    [(" abc ", "abc"), ("abcd", "abcd"), ("abcde", "abc…"), ("ab cd", "ab…")],
)
def test_truncate_only_when_needed(text: str, expected: str) -> None:
    assert truncate(text, limit=4) == expected
