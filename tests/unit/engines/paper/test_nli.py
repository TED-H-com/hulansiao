"""Lexical inference between a citing claim and a cited abstract."""

from __future__ import annotations

import pytest

from hulansiao.engines.paper_forensics.nli import (
    Relation,
    analyse,
    contradiction_cues,
    entity_terms,
    judge,
    premise_sentences,
    relevance,
    stem,
)

#: The abstract of arXiv:1706.03762 as arXiv publishes it (metadata under CC0 1.0), shortened.
TRANSFORMER_ABSTRACT = (
    "The dominant sequence transduction models are based on complex recurrent or "
    "convolutional neural networks that include an encoder and a decoder. The best performing "
    "models also connect the encoder and decoder through an attention mechanism. We propose a "
    "new simple network architecture, the Transformer, based solely on attention mechanisms, "
    "dispensing with recurrence and convolutions entirely. Experiments on two machine "
    "translation tasks show these models to be superior in quality while being more "
    "parallelizable and requiring significantly less time to train."
)
LAUNDERED_CLAIM = (
    "Transformer models rely on recurrence and convolutions to capture long-range dependencies"
)


@pytest.mark.parametrize(
    ("word", "stemmed"),
    [
        ("studies", "study"),
        ("Transformers", "transfo"),
        ("class", "class"),
        ("corpus", "corpus"),
        ("2017", "2017"),
        ("dependencies", "depende"),
    ],
)
def test_stem(word: str, stemmed: str) -> None:
    assert stem(word) == stemmed


def test_negation_reaches_the_following_terms() -> None:
    analysis = analyse("dispensing with recurrence and convolutions entirely, but fast")
    negated = {token.surface: token.negated for token in analysis.tokens if token.content}
    assert negated == {"recurrence": True, "convolutions": True, "entirely": True, "fast": False}


def test_contractions_are_negations() -> None:
    analysis = analyse("Gated units don't converge")
    assert any(t.surface == "converge" and t.negated for t in analysis.tokens)


def test_entity_terms() -> None:
    found = entity_terms("We evaluate SparseGate on WMT14 and report BLEU.")
    assert {"sparseg", "wmt14", "bleu"} <= found
    assert "we" not in found


def test_relevance_weights_entities() -> None:
    claim = analyse("SparseGate improves translation", frozenset({"sparseg"}))
    with_entity = analyse("SparseGate is evaluated", frozenset({"sparseg"}))
    without = analyse("Translation is evaluated", frozenset({"sparseg"}))
    assert relevance(claim, with_entity)[0] > relevance(claim, without)[0]
    assert relevance(claim, with_entity)[1] == ("SparseGate",)


def test_premise_sentences_skip_fragments() -> None:
    assert premise_sentences("Short. This sentence is long enough. Ok!") == [
        "This sentence is long enough."
    ]


def test_laundered_claim_contradicts_the_transformer_abstract() -> None:
    judgement = judge(LAUNDERED_CLAIM, TRANSFORMER_ABSTRACT)
    assert judgement.relation is Relation.CONTRADICTS
    assert judgement.premise == (
        "We propose a new simple network architecture, the Transformer, based solely on "
        "attention mechanisms, dispensing with recurrence and convolutions entirely."
    )
    assert judgement.cues == (
        'the abstract negates "recurrence" ("dispensing"); the claim asserts it',
        'the abstract negates "convolutions" ("dispensing"); the claim asserts it',
    )
    assert judgement.entity_shared
    assert not judgement.mixed


def test_faithful_claim_is_supported() -> None:
    judgement = judge(
        "The Transformer is based solely on attention mechanisms", TRANSFORMER_ABSTRACT
    )
    assert judgement.relation is Relation.SUPPORTS
    assert judgement.cues == ()
    assert judgement.premise is not None
    assert "based solely on attention mechanisms" in judgement.premise


def test_unrelated_claim_is_irrelevant() -> None:
    judgement = judge(
        "Tidal harbours produce steady energy output during winter storms", TRANSFORMER_ABSTRACT
    )
    assert judgement.relation is Relation.IRRELEVANT
    assert judgement.relevance < 0.3


def test_empty_abstract_is_irrelevant() -> None:
    judgement = judge(LAUNDERED_CLAIM, "")
    assert judgement.relation is Relation.IRRELEVANT
    assert judgement.premise is None


def test_opposite_words_around_a_shared_term() -> None:
    abstract = "On small corpora, gated units train slower than attention models."
    judgement = judge("Gated units train faster than attention models on small corpora", abstract)
    assert judgement.relation is Relation.CONTRADICTS
    assert judgement.cues == ('the claim says "faster" where the abstract says "slower"',)


def test_swapped_comparison_is_not_a_contradiction() -> None:
    abstract = "On small corpora, gated units train faster than attention models."
    judgement = judge("Attention models train slower than gated units on small corpora", abstract)
    assert judgement.relation is Relation.SUPPORTS


def test_same_word_with_the_compared_items_reversed() -> None:
    abstract = "On small corpora, gated units train faster than attention models."
    judgement = judge("Attention models train faster than gated units on small corpora", abstract)
    assert judgement.relation is Relation.CONTRADICTS
    assert judgement.cues == (
        (
            'the claim says "faster" where the abstract says "faster" about the compared items in '
            "reverse order"
        ),
    )


def test_different_numbers_for_the_same_unit() -> None:
    abstract = "SparseGate reaches 28.4 BLEU on the fictional test set in 2021."
    judgement = judge("SparseGate reaches 31.2 BLEU on the fictional test set in 2019", abstract)
    assert judgement.relation is Relation.CONTRADICTS
    assert judgement.cues == ('the claim gives 31.2 where the abstract gives 28.4 for "BLEU"',)


def test_claim_side_negation() -> None:
    claim = analyse("Attention models never need positional encodings")
    premise = analyse("Attention models need positional encodings to order tokens")
    assert contradiction_cues(claim, premise) == [
        'the claim negates "need" ("never"); the abstract asserts it',
        'the claim negates "positional" ("never"); the abstract asserts it',
        'the claim negates "encodings" ("never"); the abstract asserts it',
    ]
