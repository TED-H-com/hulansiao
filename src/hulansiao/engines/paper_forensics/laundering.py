"""Citation laundering: a sentence cites a work for something its abstract does not say.

Every citing sentence whose reference was found is compared with the abstract of the cited
work (fetched from another index when the matched record has none). The lexical check in
`nli` decides SUPPORTS, CONTRADICTS or IRRELEVANT. A contradiction becomes a probabilistic
CONTRADICTED_BY_SOURCE finding anchored on the citing sentence and the quoted abstract
sentence; an unrelated abstract becomes a low-confidence UNVERIFIED_BOAST, because the claim
may rest on parts of the cited work beyond its abstract.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    ExternalSourceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.core.text import truncate
from hulansiao.engines.base import AuditDocument, make_finding
from hulansiao.engines.paper_forensics.citations import Citation
from hulansiao.engines.paper_forensics.existence import Check, Status, work_phrase
from hulansiao.engines.paper_forensics.lookup import (
    Lookup,
    Outcome,
    ScholarlyClient,
    Service,
    Work,
)
from hulansiao.engines.paper_forensics.nli import Judgement, Relation, judge
from hulansiao.engines.paper_forensics.pdftext import PaperText

DETECTOR: Final = "paper.citation_laundering"
MAX_CONFIDENCE: Final = 0.8
CONTRAST_CAP: Final = 0.45
IRRELEVANT_CONFIDENCE: Final = 0.3
SUPPORT_CONFIDENCE: Final = 0.5
MAX_IRRELEVANT: Final = 8
MAX_PAIRS: Final = 200
MAX_DOCUMENTS: Final = 20
MAX_SUPPORT_ANCHORS: Final = 10

#: Sentences that describe the paper's own work compare with a citation, not report it.
_OWN_WORK = re.compile(r"\b(?:we|our|ours|us|this (?:paper|work|study|article))\b", re.IGNORECASE)
_CONTRAST = re.compile(
    r"\b(?:unlike|in contrast|contrary to|as opposed to|whereas|instead of|rather than|"
    r"differs? from|different from|compared (?:to|with)|while)\b",
    re.IGNORECASE,
)
_HEDGE = re.compile(
    r"\b(?:may|might|could|possibly|perhaps|suggests?|appears? to)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Source:
    """An abstract and where it was read."""

    work: Work
    abstract: str
    lookup: Lookup

    @property
    def url(self) -> str:
        """Where a reader sees the abstract (landing page), else the record that was read."""
        return self.work.page_url or self.lookup.url

    def anchor(self, quote: str | None) -> ExternalSourceAnchor:
        """The record as retrieved: its URL, HTTP status and time, quoting the abstract."""
        return ExternalSourceAnchor(
            url=self.lookup.url,
            source=self.lookup.service.value,
            retrieved_at=self.lookup.retrieved_at,
            status=self.lookup.status,
            quote=quote,
        )


@dataclass(frozen=True)
class Pair:
    citation: Citation
    source: Source
    judgement: Judgement


def abstract_source(client: ScholarlyClient, check: Check) -> Source | None:
    """The cited work's abstract: from the matched record, else from OpenAlex, S2 or arXiv."""
    work = check.work
    if work is None:
        return None
    if work.abstract:
        lookup = next((lk for lk in check.lookups if work in lk.works), None)
        if lookup is not None:
            return Source(work, work.abstract, lookup)
    candidates: list[Lookup] = []
    if work.doi:
        for service in (Service.OPENALEX, Service.SEMANTIC_SCHOLAR):
            if client.has(service):
                candidates.append(client.doi(service, work.doi))
                if candidates[-1].outcome is Outcome.FOUND and candidates[-1].works[0].abstract:
                    break
    arxiv_id = work.arxiv_id or check.reference.arxiv_id
    if arxiv_id and client.has(Service.ARXIV):
        candidates.append(client.arxiv([arxiv_id])[arxiv_id])
    for lookup in candidates:
        for found in lookup.works:
            if found.abstract:
                return Source(found, found.abstract, lookup)
    return None


def judge_citations(
    client: ScholarlyClient, citations: Sequence[Citation], checks: Mapping[int, Check]
) -> list[Pair]:
    sources: dict[int, Source | None] = {}
    pairs: list[Pair] = []
    seen: set[tuple[int, int]] = set()
    for citation in citations:
        check = checks.get(citation.reference)
        if check is None or check.status is not Status.VERIFIED:
            continue
        key = (citation.reference, citation.sentence.start)
        if key in seen or len(pairs) >= MAX_PAIRS:
            continue
        seen.add(key)
        if citation.reference not in sources:
            sources[citation.reference] = abstract_source(client, check)
        source = sources[citation.reference]
        if source is None or _OWN_WORK.search(citation.claim):
            continue
        pairs.append(Pair(citation, source, judge(citation.claim, source.abstract)))
    return pairs


def contradiction_confidence(pair: Pair) -> float:
    judgement, citation = pair.judgement, pair.citation
    value = 0.55 + 0.1 * min(len(judgement.cues), 2)
    if judgement.entity_shared:
        value += 0.05
    if judgement.mixed:
        value -= 0.1
    if citation.cites > 1:
        value -= 0.1
    if _HEDGE.search(citation.claim):
        value -= 0.05
    if _CONTRAST.search(citation.sentence.text):
        value = min(value, CONTRAST_CAP)
    return round(max(0.3, min(MAX_CONFIDENCE, value)), 3)


def _impact(pair: Pair, abstract: tuple[int, int] | None) -> ImpactTier:
    start = pair.citation.sentence.start
    if abstract is not None and abstract[0] <= start < abstract[1]:
        return ImpactTier.CORE_THESIS
    if any(cue.startswith("the claim gives") for cue in pair.judgement.cues):
        return ImpactTier.QUANTITATIVE_METRIC
    return ImpactTier.SUPPORTING_DETAIL


def _evidence(pair: Pair, paper: PaperText) -> list[EvidenceAnchor]:
    sentence = pair.citation.sentence
    return [
        paper.anchor(sentence.start, sentence.end),
        pair.source.anchor(pair.judgement.premise),
    ]


def laundering_findings(
    pairs: Sequence[Pair],
    displays: Mapping[int, str],
    paper: PaperText,
    abstract: tuple[int, int] | None,
) -> list[Finding]:
    findings: list[Finding] = []
    irrelevant = 0
    supported: list[Pair] = []
    for pair in pairs:
        citation, judgement = pair.citation, pair.judgement
        display = displays.get(citation.reference, citation.marker)
        page = paper.page_at(citation.sentence.start)
        cited = work_phrase(pair.source.work)
        if judgement.relation is Relation.CONTRADICTS:
            explanation = (
                f'On page {page} the paper cites {display} ({cited}) for: "{citation.claim}". '
                f'The cited abstract ({pair.source.url}) says: "{judgement.premise}". '
                f"Lexical check: {'; '.join(judgement.cues)}. This reading covers the abstract "
                "only; a reviewer should compare the claim with the full cited work."
            )
            findings.append(
                make_finding(
                    engine=EngineId.PAPER,
                    detector=DETECTOR,
                    title=f"Claim citing {display} conflicts with the cited abstract",
                    claim_text=citation.claim,
                    impact=_impact(pair, abstract),
                    verdict=Verdict.CONTRADICTED_BY_SOURCE,
                    basis=Basis.PROBABILISTIC,
                    confidence=contradiction_confidence(pair),
                    explanation=explanation,
                    evidence=_evidence(pair, paper),
                    claim_anchors=[paper.anchor(citation.sentence.start, citation.sentence.end)],
                    tags=[FindingTag.CITATION_LAUNDERING],
                    trace=_trace(pair),
                    key=f"{citation.reference}:{citation.sentence.start}",
                )
            )
        elif judgement.relation is Relation.IRRELEVANT:
            if citation.cites > 1 or irrelevant >= MAX_IRRELEVANT or judgement.premise is None:
                continue
            irrelevant += 1
            explanation = (
                f'On page {page} the paper cites {display} ({cited}) for: "{citation.claim}". '
                f"The cited abstract shares little with this sentence (best overlap "
                f'{judgement.relevance:.0%}, with: "{truncate(judgement.premise, 240)}"). The '
                "claim may rest on the full text, which was not checked; a reviewer should "
                "confirm that the cited work supports it."
            )
            findings.append(
                make_finding(
                    engine=EngineId.PAPER,
                    detector=DETECTOR,
                    title=f"Cited abstract of {display} does not mention the claim",
                    claim_text=citation.claim,
                    impact=ImpactTier.SUPPORTING_DETAIL,
                    verdict=Verdict.UNVERIFIED_BOAST,
                    basis=Basis.PROBABILISTIC,
                    confidence=IRRELEVANT_CONFIDENCE,
                    explanation=explanation,
                    evidence=_evidence(pair, paper),
                    claim_anchors=[paper.anchor(citation.sentence.start, citation.sentence.end)],
                    tags=[FindingTag.CITATION_LAUNDERING],
                    trace=_trace(pair),
                    key=f"{citation.reference}:{citation.sentence.start}",
                )
            )
        else:
            supported.append(pair)
    if supported:
        findings.append(_support_summary(supported, displays, paper))
    return findings


def _support_summary(
    pairs: Sequence[Pair], displays: Mapping[int, str], paper: PaperText
) -> Finding:
    anchors: list[EvidenceAnchor] = []
    for pair in pairs[:MAX_SUPPORT_ANCHORS]:
        anchors.extend(_evidence(pair, paper))
    cited = ", ".join(
        dict.fromkeys(displays.get(p.citation.reference, p.citation.marker) for p in pairs)
    )
    traces: list[JsonValue] = [_trace(pair) for pair in pairs[:MAX_SUPPORT_ANCHORS]]
    return make_finding(
        engine=EngineId.PAPER,
        detector="paper.citation_support",
        title=f"{len(pairs)} citing sentence(s) agree with the cited abstracts",
        claim_text=f"Citations in {paper.name} are used for what the cited works report.",
        impact=ImpactTier.BACKGROUND_TRIVIA,
        verdict=Verdict.VERIFIED,
        basis=Basis.PROBABILISTIC,
        confidence=SUPPORT_CONFIDENCE,
        explanation=(
            f"For {cited}, the citing sentence shares its key terms with a sentence of the cited "
            "abstract and no negation, opposite wording or number conflict was found. This is a "
            "lexical comparison, not a reading of the full cited work."
        ),
        evidence=anchors,
        trace={"pairs": traces},
    )


def _trace(pair: Pair) -> dict[str, JsonValue]:
    judgement = pair.judgement
    shared: list[JsonValue] = list(judgement.shared)
    cues: list[JsonValue] = list(judgement.cues)
    return {
        "relation": judgement.relation.value,
        "relevance": judgement.relevance,
        "shared": shared,
        "cues": cues,
        "mixed": judgement.mixed,
        "source": pair.source.lookup.service.value,
        "url": pair.source.lookup.url,
        "page": pair.source.url,
    }


def documents(
    pairs: Sequence[Pair], displays: Mapping[int, str], paper: PaperText
) -> list[AuditDocument]:
    """Claim and cited-abstract pairs for the peer-reviewer LLM stage, contradictions first."""
    order = {Relation.CONTRADICTS: 0, Relation.IRRELEVANT: 1, Relation.SUPPORTS: 2}
    ranked = sorted(pairs, key=lambda p: (order[p.judgement.relation], p.citation.sentence.start))
    out: list[AuditDocument] = []
    for pair in ranked[:MAX_DOCUMENTS]:
        citation = pair.citation
        display = displays.get(citation.reference, citation.marker)
        page = paper.page_at(citation.sentence.start)
        text = (
            f"CITING SENTENCE (page {page}): {citation.sentence.text}\n\n"
            f"CITED WORK {display}: {work_phrase(pair.source.work)}\n"
            f"CITED ABSTRACT ({pair.source.url}): {pair.source.abstract}"
        )
        out.append(
            AuditDocument(
                f"citation-{citation.reference}-{citation.sentence.start}",
                f"Claim citing {display} and the cited abstract",
                text,
                quotable=False,
            )
        )
    return out
