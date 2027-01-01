"""Measure candidate recall and evidence-linked decisions on labelled page text.

Run offline. Each JSONL row contains a unique id, pages of extracted text, category,
provenance and exact expected quotes. This measures the detector after text extraction.
Scores on synthetic documents cannot establish performance on real submissions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from collections import Counter
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hulansiao.core.models import Finding, TextSpanAnchor
from hulansiao.engines.base import EngineContext
from hulansiao.engines.claim_queries import inventory
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    page: int = Field(ge=1)
    other_page: int | None = Field(default=None, ge=1)
    quote: str = Field(min_length=1)
    outcome: Literal["arithmetic_match", "discrepancy", "unresolved"]


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=128)
    pages: list[str] = Field(min_length=1, max_length=400)
    category: Literal["arithmetic", "cross_page", "clean", "incomplete"]
    provenance: Literal["synthetic", "human"]
    expected: list[Expected] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def valid(self) -> Self:
        if sum(map(len, self.pages)) > 1_000_000:
            raise ValueError("page text exceeds the evaluation budget")
        for item in self.expected:
            if item.page > len(self.pages) or self.pages[item.page - 1].count(item.quote) != 1:
                raise ValueError("label requires a unique quote on the specified page")
            if item.other_page is not None and (
                item.other_page == item.page or item.other_page > len(self.pages)
            ):
                raise ValueError("comparison needs a distinct second page")
            if (
                self.category == "cross_page"
                and item.outcome == "discrepancy"
                and item.other_page is None
            ):
                raise ValueError("cross-page labels must give both pages")
        required = {"clean": "arithmetic_match", "incomplete": "unresolved"}.get(
            self.category, "discrepancy"
        )
        outcomes = {item.outcome for item in self.expected}
        if required not in outcomes or (required != "discrepancy" and len(outcomes) > 1):
            raise ValueError("label outcomes must agree with the main category")
        if len({(x.page, x.quote) for x in self.expected}) != len(self.expected):
            raise ValueError("duplicate label")
        return self


def _grounded(finding: Finding, pages: list[str]) -> bool:
    return bool(finding.evidence) and all(
        isinstance(a, TextSpanAnchor)
        and a.page is not None
        and a.page <= len(pages)
        and pages[a.page - 1][a.start : a.end] == a.quote
        for a in finding.evidence
    )


def _ratio(hits: int, total: int) -> float | None:
    return round(hits / total, 5) if total else None


def evaluate(data: bytes, workdir: Path) -> dict[str, object]:
    ids: set[str] = set()
    hashes: set[str] = set()
    counts: Counter[str] = Counter()
    misses: list[dict[str, object]] = []
    provenance: set[str] = set()
    engine = PptxEngine()
    for line in data.splitlines():
        doc = Document.model_validate_json(line)
        encoded = json.dumps(doc.pages, ensure_ascii=False).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        if doc.id in ids or digest in hashes:
            raise ValueError("duplicate id or document")
        ids.add(doc.id)
        hashes.add(digest)
        provenance.add(doc.provenance)
        pages = PdfPages(
            "evaluation.pdf",
            digest,
            len(encoded),
            tuple(tuple(p.split("\n")) for p in doc.pages),
            len(doc.pages),
        )
        result = engine.analyze_pdf(pages, EngineContext(workdir=workdir))
        leads = inventory(result, result.findings)
        decisions = {f.id: f for f in (*result.findings, *result.verifications)}
        grounded = {k for k, f in decisions.items() if _grounded(f, doc.pages)}
        counts["decisions"] += len(decisions)
        counts["grounded"] += len(grounded)
        matched: set[str] = set()
        for label in doc.expected:
            counts["labels"] += 1
            group = {"arithmetic_match": "clean", "unresolved": "incomplete"}.get(
                label.outcome, doc.category
            )
            counts[group] += 1
            candidates = [
                c
                for c in leads.entries
                if c.passage.page == label.page
                and label.quote.strip("。.!！？ ") in c.passage.quote
            ]
            counts["located"] += int(bool(candidates))
            ok = False
            for c in candidates:
                if c.status != label.outcome:
                    continue
                if label.outcome == "unresolved":
                    ok = not c.finding_ids and (doc.category != "incomplete" or not decisions)
                    break
                for key in c.finding_ids:
                    if key not in grounded or key in matched:
                        continue
                    f = decisions[key]
                    if (label.outcome == "discrepancy") != (f in result.findings):
                        continue
                    if label.other_page is not None and not any(
                        isinstance(a, TextSpanAnchor) and a.page == label.other_page
                        for a in f.evidence
                    ):
                        continue
                    matched.add(key)
                    ok = True
                    break
                if ok:
                    break
            counts[group + "_ok"] += int(ok)
            if not ok:
                misses.append(
                    {"id": doc.id, "page": label.page, "observed": [c.status for c in candidates]}
                )
        counts["confirmed"] += sum(f.id in matched for f in result.findings)
        counts["flags"] += len(result.findings)
        counts["control_flags"] += int(
            bool(result.findings) and doc.category in ("clean", "incomplete")
        )
    if not ids or len(provenance) != 1:
        raise ValueError("supply one nonempty, consistently sourced dataset")
    metrics = {
        "claim_recall": _ratio(counts["located"], counts["labels"]),
        "precision": _ratio(counts["confirmed"], counts["flags"]),
        "traceable": _ratio(counts["grounded"], counts["decisions"]),
        **{
            name: _ratio(counts[name + "_ok"], counts[name])
            for name in ("arithmetic", "cross_page", "clean", "incomplete")
        },
    }
    thresholds = {
        "claim_recall": 0.85,
        "arithmetic": 0.95,
        "cross_page": 0.85,
        "precision": 0.95,
        "traceable": 1.0,
    }
    passed = all(metrics[k] is not None and (metrics[k] or 0) >= v for k, v in thresholds.items())
    return {
        "thresholds_met": passed,
        "requires_human_validation": provenance != {"human"} or len(ids) < 200,
        "sha256": hashlib.sha256(data).hexdigest(),
        "provenance": next(iter(provenance)),
        "documents": len(ids),
        "counts": dict(counts),
        "metrics": metrics,
        "misses": misses,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        result = evaluate(args.dataset.read_bytes(), Path(tmp))
    if args.out:
        args.out.write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    print(json.dumps({k: v for k, v in result.items() if k != "misses"}, indent=2))


if __name__ == "__main__":
    main()
