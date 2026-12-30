"""The closed vocabulary: longest match first, word boundaries for English, negation."""

from __future__ import annotations

from hulansiao.engines.pptx_forensics.lexicon import (
    ASSERTIONS,
    CUES,
    METRICS,
    Cue,
    Metric,
    Vocabulary,
    has_cue,
    negated,
)


def test_longest_term_wins() -> None:
    hits = METRICS.find("2025 同店營收 YoY")
    assert [(h.label, h.term) for h in hits] == [(Metric.SAME_STORE_SALES.value, "同店營收")]


def test_english_terms_need_word_boundaries() -> None:
    assert not has_cue("our planet is green", Cue.TARGET)
    assert has_cue("the 2026 plan", Cue.TARGET)
    assert [h.label for h in METRICS.find("Revenue grew; revenues rose")] == [
        Metric.REVENUE.value,
        Metric.REVENUE.value,
    ]


def test_full_width_text_and_offsets() -> None:
    text = "ＧＭＶ 成長"
    hits = METRICS.find(text)
    assert hits
    assert text[hits[0].start : hits[0].end] == "ＧＭＶ"


def test_negation_is_read_just_before_the_term() -> None:
    text = "目前沒有關店計畫"
    hit = next(h for h in CUES.find(text) if h.label == Cue.CLOSING.value)
    assert negated(text, hit.start)
    assert not negated("河灣店預計關閉", 5)


def test_assertions_and_custom_vocabularies() -> None:
    assert [h.term for h in ASSERTIONS.find("零負債經營")] == ["零負債"]
    vocabulary = Vocabulary({"x": ("ab", "abc"), "y": ("b c",)})
    assert [(h.label, h.term) for h in vocabulary.find("abc b-c")] == [("x", "abc"), ("y", "b-c")]
