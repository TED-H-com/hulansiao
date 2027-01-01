"""Validate the frozen synthetic reference without importing or running detectors."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

GENERATOR = Path(__file__).resolve().parents[2] / "scripts/generate_challenge.py"
DIGEST = "bc8869c63ffbf8a6c500a1580af1bc1424b62633da376706a8f3f793dea7c50a"


@pytest.fixture(scope="module")
def challenge(tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    root = tmp_path_factory.mktemp("challenge")
    out = root / "frozen" / "challenge.jsonl"
    # Isolated interpreter with no site packages, run outside the checkout.
    command = [sys.executable, "-I", "-S", str(GENERATOR), "--out", str(out)]
    subprocess.run(command, check=True, cwd=root)
    frozen = out.read_bytes()
    assert frozen.endswith(b"\n")
    assert b"\r" not in frozen
    assert hashlib.sha256(frozen).hexdigest() == DIGEST
    subprocess.run(command, check=True, cwd=root)
    assert out.read_bytes() == frozen
    return [json.loads(line) for line in frozen.decode("utf-8").splitlines()]


def test_synthetic_challenge_has_bilingual_distinct_anchored_documents(
    challenge: list[dict[str, Any]],
) -> None:
    labels = {
        "arithmetic": "discrepancy",
        "cross_page": "discrepancy",
        "clean": "arithmetic_match",
        "incomplete": "unresolved",
    }
    assert len(challenge) == len({doc["id"] for doc in challenge}) == 200
    assert len({doc["pages"][0].split(" · ")[0] for doc in challenge}) == 200
    assert len({doc["expected"][0]["quote"] for doc in challenge}) == 200
    counts: Counter[tuple[str, bool]] = Counter()
    for doc in challenge:
        assert set(doc) == {"id", "pages", "category", "provenance", "expected"}
        assert doc["provenance"] == "synthetic"
        pages = doc["pages"]
        assert 3 <= len(pages) <= 5
        assert all(page.strip() for page in pages)
        (ref,) = doc["expected"]
        category = doc["category"]
        assert ref["outcome"] == labels[category]
        assert ("other_page" in ref) == (category == "cross_page")
        assert 1 <= ref["page"] <= len(pages)
        quote = ref["quote"]
        assert quote in pages[ref["page"] - 1].splitlines()
        assert sum(page.count(quote) for page in pages) == 1
        counts[category, bool(re.search("[一-鿿]", quote))] += 1
    assert counts == {(cat, zh): 25 for cat in labels for zh in (True, False)}


def test_arithmetic_labels_from_visible_operands(challenge: list[dict[str, Any]]) -> None:
    for category in ("arithmetic", "clean"):
        examples = [doc["expected"][0] for doc in challenge if doc["category"] == category]
        for i, example in enumerate(examples):
            a, b, reported = map(int, re.findall(r"[0-9]+", example["quote"]))
            # Successive groups of ten exercise shares, increases, sums, products, means.
            truth = (
                Fraction(100 * a, b),
                Fraction(100 * (b - a), a),
                a + b,
                a * b,
                Fraction(a + b, 2),
            )[i // 10]
            assert truth.denominator == 1
            assert (truth == reported) == (example["outcome"] == "arithmetic_match")
            if truth != reported:
                assert abs(truth.numerator - reported) >= 4


def test_secondary_anchors_and_incomplete_control_integrity(
    challenge: list[dict[str, Any]],
) -> None:
    for doc in challenge:
        ref = doc["expected"][0]
        quote = ref["quote"]
        if doc["category"] == "cross_page":
            assert 1 <= ref["other_page"] <= ref["page"] - 2
            prior = doc["pages"][ref["other_page"] - 1].splitlines()[-1]
            assert prior != quote
            # Amounts differ but the year, unit and population are identical.
            assert re.sub(r"\b\d{2,3}\b", "#", prior) == re.sub(r"\b\d{2,3}\b", "#", quote)
        if doc["category"] == "incomplete":
            # The fragment supplies a single quantity, without operands elsewhere.
            figures = re.findall(r"\b[0-9]{1,3}\b", "\n".join(doc["pages"]))
            assert len(figures) == 1
            assert figures[0] in quote
