"""The evaluation must reject unverifiable labels, duplicated data and false confidence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from hulansiao_testkit.scripts import load_script

if TYPE_CHECKING:
    from scripts import evaluate_claims
else:
    evaluate_claims = load_script("evaluate_claims")


def _row(quote: str = "12 of 50 participants (60%)", **fields: object) -> bytes:
    return json.dumps(
        {
            "id": "one",
            "provenance": "synthetic",
            "category": "arithmetic",
            "pages": [quote],
            "expected": [{"page": 1, "quote": quote, "outcome": "discrepancy"}],
            **fields,
        }
    ).encode()


def test_scores_require_an_exact_anchored_decision(tmp_path: Path) -> None:
    raw = _row()
    result = evaluate_claims.evaluate(raw, tmp_path)
    assert result["requires_human_validation"]
    assert not result["thresholds_met"]
    metrics = result["metrics"]
    assert isinstance(metrics, dict)
    assert metrics["arithmetic"] == 1
    assert metrics["traceable"] == 1
    assert metrics["precision"] == 1
    assert metrics["cross_page"] is None
    missed = evaluate_claims.evaluate(_row("12 of 50 participants (24%)"), tmp_path)
    assert missed["misses"]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        _row() + b"\n" + _row(id="two"),
        _row(pages=["not the source"]),
        _row(category="cross_page"),
        _row(provenance="unlabelled"),
        _row() + b"\n" + _row("Two separate examples", id="two", provenance="human"),
    ],
)
def test_invalid_datasets_fail_closed(data: bytes, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"dataset|duplicate|validation error"):
        evaluate_claims.evaluate(data, tmp_path)


def test_frozen_development_challenge_retains_links_and_negative_controls(tmp_path: Path) -> None:
    if TYPE_CHECKING:
        from scripts import generate_challenge
    else:
        generate_challenge = load_script("generate_challenge")
    data = b"\n".join(json.dumps(doc).encode() for doc in generate_challenge.documents())
    result = evaluate_claims.evaluate(data, tmp_path)
    assert result["requires_human_validation"]
    assert result["misses"] == []
    assert result["thresholds_met"]
    counts = result["counts"]
    assert isinstance(counts, dict)
    assert counts["flags"] == counts["confirmed"] == 100
    assert counts["control_flags"] == 0
    assert counts["grounded"] == counts["decisions"] == 150
