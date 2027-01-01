"""Lexical checks on the post text: engagement bait and AI-workforce claims without artifacts.

Both are pattern matches over wording, so they are reported as probabilistic and never feed
a veto floor. The workforce claim itself ("13 AI employees, zero humans") is the post's core
thesis; with nothing a reader could open to check it, it stays an unverified boast.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.core.numbers import QuantityUnit, parse_quantities
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.social_guru.lexicon import ENGAGEMENT_BAIT
from hulansiao.engines.social_guru.view import PostView, TextHit

BAIT_DETECTOR: Final = "social.engagement_bait"
ZERO_ARTIFACT_DETECTOR: Final = "social.zero_artifact"
_MAX_ANCHORS: Final = 5


def engagement_bait_findings(view: PostView) -> list[Finding]:
    found = [(label, hit) for label, pattern in ENGAGEMENT_BAIT for hit in view.find(pattern)]
    if not found:
        return []
    found.sort(key=lambda item: (item[1].doc.name != "post", item[1].doc.name, item[1].start))
    hits = _merged(hit for _, hit in found)
    kinds = sorted({label for label, _ in found})
    first = hits[0]
    evidence: list[EvidenceAnchor] = [
        view.span(hit.doc, hit.start, hit.end) for hit in hits[:_MAX_ANCHORS]
    ]
    return [
        make_finding(
            engine=EngineId.SOCIAL,
            detector=BAIT_DETECTOR,
            title="Replies or shares requested in exchange for a resource",
            claim_text=truncate(first.sentence.text, 300),
            impact=ImpactTier.BACKGROUND_TRIVIA,
            verdict=Verdict.UNVERIFIED_BOAST,
            basis=Basis.PROBABILISTIC,
            confidence=0.8 if len(kinds) >= 2 else 0.75,
            explanation=(
                f"The post asks readers to engage ({', '.join(kinds)}) to receive something. "
                "Such calls raise a post's reach regardless of whether its claims hold; they "
                "add no evidence for them. Flag for human review."
            ),
            evidence=evidence,
            claim_anchors=[view.sentence_span(first.doc, first.sentence)],
            tags=[FindingTag.ENGAGEMENT_BAIT],
            trace={
                "patterns": [*kinds],
                "matches": [hit.doc.text[hit.start : hit.end] for hit in hits],
            },
            key="|".join(kinds),
        )
    ]


def _merged(hits: Iterable[TextHit]) -> list[TextHit]:
    """Overlapping matches in one text (sorted by start) become one span."""
    merged: list[TextHit] = []
    for hit in hits:
        last = merged[-1] if merged else None
        if last is not None and last.doc == hit.doc and hit.start < last.end:
            merged[-1] = TextHit(last.doc, last.sentence, last.start, max(last.end, hit.end))
        else:
            merged.append(hit)
    return merged


def zero_artifact_findings(view: PostView) -> list[Finding]:
    if not view.workforce or view.artifacts:
        return []
    sentences: list[TextHit] = []
    for hit in view.workforce:
        if all(hit.sentence != s.sentence or hit.doc != s.doc for s in sentences):
            sentences.append(hit)
            if len(sentences) == 3:
                break
    anchors: list[EvidenceAnchor] = [view.sentence_span(hit.doc, hit.sentence) for hit in sentences]
    first = sentences[0]
    claim_words = [hit.doc.text[hit.start : hit.end] for hit in view.workforce]
    figures = [
        q.raw
        for doc in view.docs
        for q in parse_quantities(doc.text)
        if q.unit in (QuantityUnit.CURRENCY, QuantityUnit.PERCENT)
    ]
    figure_note = (
        f" The figures it gives ({', '.join(dict.fromkeys(figures))}) carry no source."
        if figures
        else ""
    )
    return [
        make_finding(
            engine=EngineId.SOCIAL,
            detector=ZERO_ARTIFACT_DETECTOR,
            title="AI-workforce claim with nothing to check it against",
            claim_text=truncate(first.sentence.text, 300),
            impact=ImpactTier.CORE_THESIS,
            verdict=Verdict.UNVERIFIED_BOAST,
            basis=Basis.PROBABILISTIC,
            confidence=0.8,
            explanation=(
                f"The post claims {', '.join(f'“{w}”' for w in dict.fromkeys(claim_words))}. It "
                "links no repository, demo, invoice, sourced metric or other output that a "
                f"reader could open to check the work.{figure_note} Not corroborated as of "
                f"{view.audit_date.isoformat()}; flag for human review."
            ),
            evidence=anchors,
            claim_anchors=anchors,
            tags=[FindingTag.ZERO_ARTIFACT],
            trace={"claims": list(dict.fromkeys(claim_words)), "figures": [*figures]},
            key=first.sentence.text,
        )
    ]
