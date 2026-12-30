"""pptx_forensics engine: deterministic deck forensics before any LLM call."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Final

from hulansiao.core.models import EngineId, Finding, ReportLabel
from hulansiao.core.router import Target
from hulansiao.core.text import fold
from hulansiao.engines.base import (
    AuditDocument,
    AuditMaterial,
    EngineContext,
    EngineResult,
    dedupe,
    read_target_bytes,
)
from hulansiao.engines.pptx_forensics.deck import Deck, read_deck
from hulansiao.engines.pptx_forensics.pagination import hidden_slide_findings, pagination_findings

Detector = Callable[[Deck], list[Finding]]

DETECTORS: Final[tuple[tuple[str, Detector], ...]] = (
    ("pagination", pagination_findings),
    ("hidden slides", hidden_slide_findings),
)

FINANCIAL_TERMS: Final = tuple(
    fold(term)
    for term in (
        "營收",
        "營業額",
        "毛利",
        "淨利",
        "獲利",
        "虧損",
        "負債",
        "現金流",
        "估值",
        "融資",
        "損益",
        "營業利益",
        "revenue",
        "gmv",
        "ebitda",
        "gross margin",
        "net profit",
        "net income",
        "debt",
        "cash flow",
        "valuation",
        "funding round",
        "burn rate",
        "arr",
        "mrr",
        "p&l",
    )
)
_ASCII_TERM = re.compile(r"^[a-z&]+$")


class PptxEngine:
    engine_id = EngineId.PPTX

    def analyze(self, target: Target, ctx: EngineContext) -> EngineResult:
        ctx.step("pptx.load", f"loading {target.display_name}", 0.05)
        data = read_target_bytes(target, ctx)
        return self.analyze_bytes(data, target.display_name, ctx)

    def analyze_bytes(self, data: bytes, name: str, ctx: EngineContext) -> EngineResult:
        """Entry point shared by the CLI, the web app and the in-browser (Pyodide) build."""
        ctx.step("pptx.read", f"reading the slide XML of {name}", 0.1)
        deck = read_deck(data, limits=ctx.limits, name=name)
        findings: list[Finding] = []
        for position, (label, detector) in enumerate(DETECTORS, start=1):
            ctx.step(f"pptx.{label}", f"checking {label}", 0.1 + 0.8 * position / len(DETECTORS))
            findings.extend(detector(deck))
        labels = (ReportLabel.FINANCIAL_DECK,) if is_financial(deck) else ()
        return EngineResult(
            title=deck.title or name,
            findings=dedupe(findings),
            labels=labels,
            notices=(inventory(deck),),
            target_sha256=deck.sha256,
            target_size=deck.size,
            material=material(deck),
        )


def is_financial(deck: Deck) -> bool:
    """True when the deck talks money: at least two distinct financial terms appear."""
    corpus = fold("\n".join(f"{s.text}\n{s.notes_text}" for s in deck.slides))
    hits = set()
    for term in FINANCIAL_TERMS:
        if _ASCII_TERM.match(term):
            if re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", corpus):
                hits.add(term)
        elif term in corpus:
            hits.add(term)
    return len(hits) >= 2


def inventory(deck: Deck) -> str:
    hidden = sum(1 for s in deck.slides if s.hidden)
    notes = sum(1 for s in deck.slides if s.notes_text.strip())
    comments = sum(len(s.comments) for s in deck.slides) + len(deck.orphan_comments)
    charts = sum(len(s.charts) for s in deck.slides)
    crops = sum(1 for s in deck.slides for p in s.pictures if p.crop is not None)
    parts = [
        f"{len(deck.slides)} slides ({hidden} hidden)",
        f"{notes} with speaker notes",
        f"{comments} comments",
        f"{charts} charts",
        f"{len(deck.embeddings)} embedded files",
        f"{crops} cropped pictures",
    ]
    revision = deck.core.get("revision")
    if revision:
        parts.append(f"revision {revision}")
    return "Inspected " + ", ".join(parts) + "."


def material(deck: Deck) -> AuditMaterial:
    documents: list[AuditDocument] = []
    for slide in deck.slides:
        hidden = " (hidden)" if slide.hidden else ""
        if slide.text.strip():
            documents.append(
                AuditDocument(f"slide-{slide.index}", f"Slide {slide.index}{hidden}", slide.text)
            )
        if slide.notes_text.strip():
            documents.append(
                AuditDocument(
                    f"notes-{slide.index}", f"Speaker notes, slide {slide.index}", slide.notes_text
                )
            )
    comments = [
        f"[slide {c.slide_index or '?'}] {c.author or 'unknown'}: {c.text}"
        for s in deck.slides
        for c in s.comments
    ] + [f"[unattached] {c.author or 'unknown'}: {c.text}" for c in deck.orphan_comments]
    if comments:
        documents.append(AuditDocument("comments", "Reviewer comments", "\n".join(comments)))
    return AuditMaterial(
        persona="vc_due_diligence",
        documents=tuple(documents),
        focus=(
            "Compare what the slides claim with the speaker notes and comments; look for "
            "numbers that change between slides, short sampling windows and inflated benchmarks."
        ),
    )
