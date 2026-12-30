"""A DOI or arXiv id on its own: does the work exist, is it retracted, what is its abstract.

Only the indexes' metadata and the abstract are read; the user passes the PDF or a direct
link to it for the full audit of references, citations and claims. An arXiv id whose year
and month lie after the audit date cannot exist yet and is reported without any lookup.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

from pydantic import JsonValue

from hulansiao.core.errors import InputError
from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.router import LocatorKind, Target
from hulansiao.engines.base import make_finding
from hulansiao.engines.paper_forensics.consistency import arxiv_month, is_future
from hulansiao.engines.paper_forensics.existence import services_phrase, work_phrase
from hulansiao.engines.paper_forensics.lookup import (
    DOI_SERVICES,
    Lookup,
    Outcome,
    ScholarlyClient,
    Service,
    Work,
    is_datacite,
)

FOUND_CONFIDENCE: Final = 0.9
CONFIRMED: Final = 0.95
PARTIAL: Final = 0.7
UNINDEXED: Final = 0.4
RETRACTED: Final = 0.9
ANACHRONISM: Final = 0.9
ARXIV_DOI_PREFIX: Final = "10.48550/arxiv."


@dataclass(frozen=True)
class Identifier:
    """What the user passed and how the report names it."""

    doi: str | None
    arxiv_id: str | None
    display: str
    raw: str

    @property
    def indexed(self) -> bool:
        """DataCite DOIs (other than arXiv's) are only partly covered by the indexes."""
        return self.doi is None or self.arxiv_id is not None or not is_datacite(self.doi)

    def anchor(self) -> TextSpanAnchor:
        """The identifier as the user typed it."""
        text = self.raw.strip() or self.display
        return TextSpanAnchor(document="input", start=0, end=len(text), quote=text)


def identifier_of(target: Target) -> Identifier:
    value = (target.identifier or "").strip()
    if not value:
        raise InputError(
            f"{target.display_name} carries no DOI or arXiv id",
            hint="Pass a DOI such as 10.1234/abcd, an arXiv id such as 1706.03762, or a PDF.",
        )
    if target.locator is LocatorKind.ARXIV:
        return Identifier(None, value, target.display_name, target.raw)
    arxiv_id = (
        value[len(ARXIV_DOI_PREFIX) :] if value.lower().startswith(ARXIV_DOI_PREFIX) else None
    )
    return Identifier(value, arxiv_id, target.display_name, target.raw)


@dataclass(frozen=True)
class Record:
    identifier: Identifier
    lookups: tuple[Lookup, ...]

    @property
    def found(self) -> tuple[tuple[Work, Lookup], ...]:
        return tuple(
            (lookup.works[0], lookup)
            for lookup in self.lookups
            if lookup.outcome is Outcome.FOUND and lookup.works
        )

    @property
    def work(self) -> Work | None:
        return self.found[0][0] if self.found else None

    @property
    def abstract(self) -> tuple[Work, Lookup] | None:
        return next(((work, lookup) for work, lookup in self.found if work.abstract), None)


def look_up(client: ScholarlyClient, identifier: Identifier) -> Record:
    """arXiv ids in arXiv, then Semantic Scholar; DOIs in Crossref and OpenAlex, then S2."""
    lookups: list[Lookup] = []

    def found() -> bool:
        return any(lookup.outcome is Outcome.FOUND for lookup in lookups)

    arxiv_id = identifier.arxiv_id
    if arxiv_id is not None:
        if client.has(Service.ARXIV):
            lookups.append(client.arxiv([arxiv_id])[arxiv_id])
        if not found() and client.has(Service.SEMANTIC_SCHOLAR):
            lookups.append(client.semantic_scholar_arxiv(arxiv_id))
        return Record(identifier, tuple(lookups))
    doi = identifier.doi or ""
    for service in DOI_SERVICES:
        if not client.has(service) or (service is Service.CROSSREF and is_datacite(doi)):
            continue
        # Crossref and OpenAlex are both asked: either may know of a retraction.
        if service is Service.SEMANTIC_SCHOLAR and found():
            continue
        lookups.append(client.doi(service, doi))
    return Record(identifier, tuple(lookups))


def anachronism(identifier: Identifier, today: date) -> Finding | None:
    arxiv_id = identifier.arxiv_id
    if arxiv_id is None or not is_future(arxiv_id, today):
        return None
    year, month = arxiv_month(arxiv_id) or (0, 0)
    anchor = identifier.anchor()
    return make_finding(
        engine=EngineId.PAPER,
        detector="paper.arxiv_anachronism",
        title=f"{identifier.display} is an arXiv id from the future",
        claim_text=f"{identifier.display} identifies an arXiv preprint.",
        impact=ImpactTier.CORE_THESIS,
        verdict=Verdict.FABRICATED_OR_ANACHRONISM,
        basis=Basis.DETERMINISTIC,
        confidence=ANACHRONISM,
        explanation=(
            f"arXiv identifiers start with the year and month of submission. {arxiv_id} "
            f"encodes {year}-{month:02d}, later than the audit date {today.isoformat()}, so no "
            "such preprint can exist yet. The identifier is mistyped or invented."
        ),
        evidence=[anchor],
        claim_anchors=[anchor],
        tags=[FindingTag.HALLUCINATED_REFERENCE],
        trace={"arxiv_id": arxiv_id, "encoded": f"{year}-{month:02d}"},
        key=arxiv_id,
    )


def identifier_findings(record: Record, today: date) -> list[Finding]:
    """Registered (and possibly retracted), or not found in any index that answered."""
    if record.found:
        work, lookup = record.found[0]
        findings = [_registered(record, work, lookup, today)]
        retracted = next(((w, lk) for w, lk in record.found if w.retraction is not None), None)
        if retracted is not None:
            findings.append(_retracted(record, retracted[0], retracted[1], today))
        return findings
    answered = [lk for lk in record.lookups if lk.answered and lk.status is not None]
    if not answered:
        return []
    return [_not_found(record, answered, today)]


def _trace(record: Record) -> dict[str, JsonValue]:
    lookups: list[JsonValue] = [
        {
            "service": lookup.service.value,
            "url": lookup.url,
            "outcome": lookup.outcome.value,
            "status": lookup.status,
            "reason": lookup.reason,
        }
        for lookup in record.lookups
    ]
    return {
        "doi": record.identifier.doi,
        "arxiv_id": record.identifier.arxiv_id,
        "lookups": lookups,
    }


def _registered(record: Record, work: Work, lookup: Lookup, today: date) -> Finding:
    ident = record.identifier
    return make_finding(
        engine=EngineId.PAPER,
        detector="paper.identifier_found",
        title=f"{ident.display} is listed in {work.service.label}",
        claim_text=f"{ident.display} identifies a published work.",
        impact=ImpactTier.BACKGROUND_TRIVIA,
        verdict=Verdict.VERIFIED,
        basis=Basis.EXTERNAL_LOOKUP,
        confidence=FOUND_CONFIDENCE,
        explanation=(
            f"{work.service.label} lists {ident.display} as {work_phrase(work)} as of "
            f"{today.isoformat()}. Only the record and its abstract were read; the paper's "
            "references and claims were not checked."
        ),
        evidence=[lookup.anchor(quote=work.title)],
        trace=_trace(record),
        key=ident.display,
    )


def _retracted(record: Record, work: Work, lookup: Lookup, today: date) -> Finding:
    ident = record.identifier
    retraction = work.retraction
    kind = (
        "withdrawn" if retraction is not None and retraction.kind == "withdrawal" else "retracted"
    )
    details: list[str] = []
    if retraction is not None and retraction.notice_doi:
        details.append(f"notice {retraction.notice_doi}")
    if retraction is not None and retraction.date:
        details.append(f"dated {retraction.date}")
    detail = f" ({', '.join(details)})" if details else ""
    return make_finding(
        engine=EngineId.PAPER,
        detector="paper.retracted_work",
        title=f"{ident.display} is listed as {kind}",
        claim_text=f"The work behind {ident.display} stands as published.",
        impact=ImpactTier.CORE_THESIS,
        verdict=Verdict.CONTRADICTED_BY_SOURCE,
        basis=Basis.EXTERNAL_LOOKUP,
        confidence=RETRACTED,
        explanation=(
            f"{work.service.label} lists {work_phrase(work)} as {kind}{detail} as of "
            f"{today.isoformat()}. Its results should not be relied on without reading the "
            "notice."
        ),
        evidence=[lookup.anchor(quote=f"{work.title}: {kind}{detail}")],
        trace=_trace(record),
        key=f"{ident.display}:{kind}",
    )


def _not_found(record: Record, answered: Sequence[Lookup], today: date) -> Finding:
    ident = record.identifier
    missing = [lookup for lookup in record.lookups if not lookup.answered]
    services = services_phrase(answered)
    gaps = ""
    if missing:
        reasons = "; ".join(dict.fromkeys(lookup.reason for lookup in missing))
        gaps = f" {services_phrase(missing)} did not answer ({reasons}), so this is not final."
    evidence: list[EvidenceAnchor] = [ident.anchor()]
    evidence.extend(lookup.anchor() for lookup in answered)
    if not ident.indexed:
        return make_finding(
            engine=EngineId.PAPER,
            detector="paper.identifier_found",
            title=f"{ident.display} not found in the indexes consulted",
            claim_text=f"{ident.display} identifies a published work.",
            impact=ImpactTier.CORE_THESIS,
            verdict=Verdict.UNVERIFIED_BOAST,
            basis=Basis.EXTERNAL_LOOKUP,
            confidence=UNINDEXED,
            explanation=(
                f"{ident.display} is not found in {services} as of {today.isoformat()}. It is "
                "registered with DataCite (datasets, software, repositories), which these "
                f"indexes cover only partly, so this is weak evidence.{gaps} Resolve it at "
                "https://doi.org/ by hand."
            ),
            evidence=evidence,
            claim_anchors=[ident.anchor()],
            trace=_trace(record),
            key=ident.display,
        )
    complete = not missing and len({lookup.service for lookup in answered}) >= 2
    return make_finding(
        engine=EngineId.PAPER,
        detector="paper.identifier_found",
        title=f"{ident.display} not found in any index",
        claim_text=f"{ident.display} identifies a published work.",
        impact=ImpactTier.CORE_THESIS,
        verdict=Verdict.FABRICATED_OR_ANACHRONISM,
        basis=Basis.EXTERNAL_LOOKUP,
        confidence=CONFIRMED if complete else PARTIAL,
        explanation=(
            f"{ident.display} is not found in {services} as of {today.isoformat()}.{gaps} "
            "The identifier may be mistyped or invented; check it by hand."
        ),
        evidence=evidence,
        claim_anchors=[ident.anchor()],
        tags=[FindingTag.HALLUCINATED_REFERENCE],
        trace=_trace(record),
        key=ident.display,
    )
