"""Does each reference exist, and is it the work the paper says it is?

Per reference: the printed identifier is resolved first (arXiv id in arXiv; DOI in Crossref,
OpenAlex, then Semantic Scholar, stopping at the first record), and the record is compared
with the reference. When nothing resolves, or the identifier belongs to another work, the
title is searched in every configured index. Only when every index answered and none knows
the identifier or the title is a reference called unregistered with high confidence; a
timeout, rate limit or server error anywhere leaves the result below the confirmation bar.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.paper_forensics.citations import Citation
from hulansiao.engines.paper_forensics.lookup import (
    DOI_SERVICES,
    SEARCH_SERVICES,
    Lookup,
    Outcome,
    ScholarlyClient,
    Service,
    Work,
    base_arxiv_id,
    is_datacite,
)
from hulansiao.engines.paper_forensics.matching import Comparison, best_match, compare
from hulansiao.engines.paper_forensics.pdftext import PaperText
from hulansiao.engines.paper_forensics.references import Kind, Reference

DETECTOR: Final = "paper.reference_existence"
CONFIRMED: Final = 0.95
WRONG_WORK_CONFIRMED: Final = 0.9
PARTIAL: Final = 0.7
TITLE_ONLY: Final = 0.55
TITLE_ONLY_PARTIAL: Final = 0.4
MISATTRIBUTED: Final = 0.5
RETRACTED: Final = 0.9
FOUND_CONFIDENCE: Final = 0.9
MAX_CITING_ANCHORS: Final = 3
MAX_SUMMARY_ANCHORS: Final = 20
MAX_LISTED: Final = 30
UNINDEXED: Final = 0.4

#: Chinese, Japanese and Korean script: literature the indexes cover only patchily.
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")


class Status(StrEnum):
    VERIFIED = "verified"
    #: Printed identifier unknown everywhere and the title found nowhere.
    NOT_FOUND = "not_found"
    #: Printed identifier resolves to a different work and the cited title is found nowhere.
    WRONG_WORK = "wrong_work"
    #: The cited work exists, but under another identifier than the printed one.
    MISATTRIBUTED_ID = "misattributed_id"
    #: No identifier printed and the title is found nowhere.
    TITLE_NOT_FOUND = "title_not_found"
    #: Found nowhere, but the indexes cover this kind of work poorly (see `indexed`).
    UNINDEXED = "unindexed"
    INCONCLUSIVE = "inconclusive"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class Check:
    reference: Reference
    status: Status
    #: The cited work as found (VERIFIED, MISATTRIBUTED_ID).
    work: Work | None = None
    #: The work the printed identifier resolves to, when that is not the cited one.
    other: Work | None = None
    identifier_lookups: tuple[Lookup, ...] = ()
    searches: tuple[Lookup, ...] = ()
    #: Every configured index answered every request made for this reference.
    complete: bool = False

    @property
    def lookups(self) -> tuple[Lookup, ...]:
        return self.identifier_lookups + self.searches

    @property
    def unanswered(self) -> tuple[Lookup, ...]:
        return tuple(lookup for lookup in self.lookups if not lookup.answered)


@dataclass(frozen=True)
class _Search:
    match: tuple[Work, Comparison] | None
    lookups: tuple[Lookup, ...]
    complete: bool


def _search(client: ScholarlyClient, reference: Reference) -> _Search:
    """Title search in every configured index until one holds the cited work."""
    if not reference.searchable or reference.title is None:
        return _Search(None, (), complete=False)
    services = [s for s in SEARCH_SERVICES if client.has(s)]
    if client.has(Service.ARXIV) and "arxiv" in reference.raw.lower() and not reference.arxiv_id:
        services.append(Service.ARXIV)
    lookups: list[Lookup] = []
    for service in services:
        lookup = client.search(service, title=reference.title, bibliographic=reference.query)
        lookups.append(lookup)
        match = best_match(reference, lookup.works) if lookup.answered else None
        if match is not None:
            return _Search(match, tuple(lookups), complete=True)
    complete = bool(lookups) and all(lookup.answered for lookup in lookups)
    return _Search(None, tuple(lookups), complete)


def _resolve(
    client: ScholarlyClient, reference: Reference, arxiv: Mapping[str, Lookup]
) -> tuple[Work | None, list[Lookup]]:
    """The work behind the printed identifiers, and the lookups made to find it."""
    lookups: list[Lookup] = []
    if reference.arxiv_id and client.has(Service.ARXIV):
        lookup = arxiv.get(reference.arxiv_id)
        if lookup is None:
            lookup = client.arxiv([reference.arxiv_id])[reference.arxiv_id]
        lookups.append(lookup)
        if lookup.outcome is Outcome.FOUND:
            return lookup.works[0], lookups
    doi = reference.doi
    if doi is None or _same_arxiv(doi, reference.arxiv_id, lookups):
        return None, lookups
    for service in DOI_SERVICES:
        if not client.has(service) or (service is Service.CROSSREF and is_datacite(doi)):
            continue
        lookup = client.doi(service, doi)
        lookups.append(lookup)
        if lookup.outcome is Outcome.FOUND:
            return lookup.works[0], lookups
    return None, lookups


def indexed(reference: Reference) -> bool:
    """Whether Crossref, OpenAlex and Semantic Scholar can be expected to know the reference.

    They cover Crossref-registered journals and arXiv well, but DOIs registered with DataCite
    (datasets, software, repositories) or with Chinese, Japanese and Korean agencies, and
    literature in those languages, only patchily: absence there is weak evidence.
    """
    doi = reference.doi
    if doi is not None and is_datacite(doi) and reference.arxiv_id is None:
        return False
    return _CJK.search(reference.raw) is None


def check_reference(
    client: ScholarlyClient, reference: Reference, arxiv: Mapping[str, Lookup]
) -> Check:
    resolved, id_lookups = _resolve(client, reference, arxiv)
    ids = tuple(id_lookups)
    if resolved is not None:
        comparable = reference.title is not None or bool(reference.authors)
        if not (compare(reference, resolved).different and comparable):
            return Check(reference, Status.VERIFIED, resolved, None, ids, (), True)
        search = _search(client, reference)
        if search.match is not None:
            return Check(
                reference,
                Status.MISATTRIBUTED_ID,
                search.match[0],
                resolved,
                ids,
                search.lookups,
                True,
            )
        return Check(
            reference, Status.WRONG_WORK, None, resolved, ids, search.lookups, search.complete
        )

    if not ids and (reference.kind in (Kind.WEB, Kind.SOFTWARE) or not reference.searchable):
        return Check(reference, Status.SKIPPED)
    search = _search(client, reference)
    # Nothing resolved, so every identifier lookup is NOT_FOUND or INCONCLUSIVE.
    ids_unknown = any(lookup.outcome is Outcome.NOT_FOUND for lookup in ids)
    if search.match is not None:
        status = Status.MISATTRIBUTED_ID if ids_unknown else Status.VERIFIED
        return Check(reference, status, search.match[0], None, ids, search.lookups, True)
    if ids_unknown:
        answered = {lookup.service for lookup in ids + search.lookups if lookup.answered}
        every_id_answered = all(lookup.answered for lookup in ids)
        complete = search.complete and every_id_answered and len(answered) >= 2
        status = Status.NOT_FOUND if indexed(reference) else Status.UNINDEXED
        return Check(reference, status, None, None, ids, search.lookups, complete)
    if not ids and any(lookup.answered for lookup in search.lookups):
        return Check(
            reference, Status.TITLE_NOT_FOUND, None, None, ids, search.lookups, search.complete
        )
    return Check(reference, Status.INCONCLUSIVE, None, None, ids, search.lookups)


def _same_arxiv(doi: str, arxiv_id: str | None, lookups: Sequence[Lookup]) -> bool:
    """An arXiv DOI (10.48550/arXiv.X) adds nothing once arXiv itself answered for X."""
    if arxiv_id is None or not doi.lower().startswith("10.48550/arxiv."):
        return False
    same = doi.lower().removeprefix("10.48550/arxiv.") == base_arxiv_id(arxiv_id).lower()
    return same and any(lookup.service is Service.ARXIV and lookup.answered for lookup in lookups)


# --------------------------------------------------------------------------- findings


def services_phrase(lookups: Sequence[Lookup]) -> str:
    """'Crossref, OpenAlex or Semantic Scholar' for the services of these lookups."""
    labels = list(dict.fromkeys(lookup.service.label for lookup in lookups))
    if len(labels) <= 1:
        return "".join(labels) or "no index"
    return ", ".join(labels[:-1]) + " or " + labels[-1]


def _identifier_phrase(reference: Reference) -> str:
    parts = []
    if reference.doi:
        parts.append(f"DOI {reference.doi}")
    if reference.arxiv_id:
        parts.append(f"arXiv id {reference.arxiv_id}")
    return " and ".join(parts) or "no identifier"


def work_phrase(work: Work) -> str:
    year = f", {work.year}" if work.year else ""
    return f'"{truncate(work.title, 160)}" ({work.first_author}{year}; {work.service.label})'


def _citing_phrase(citing: Sequence[Citation], paper: PaperText) -> str:
    if not citing:
        return " The paper does not cite this entry in a sentence the audit could locate."
    first = citing[0]
    page = paper.page_at(first.sentence.start)
    more = f" (and {len(citing) - 1} more place(s))" if len(citing) > 1 else ""
    return f' It is cited on page {page}{more}: "{truncate(first.sentence.text, 200)}"'


def _with_status(lookups: Sequence[Lookup]) -> list[Lookup]:
    """Answered lookups that carry an HTTP status, i.e. can serve as evidence."""
    return [lookup for lookup in lookups if lookup.answered and lookup.status is not None]


@dataclass(frozen=True)
class _Context:
    check: Check
    cited: Sequence[Citation]
    paper: PaperText
    as_of: str

    @property
    def gaps(self) -> str:
        missing = self.check.unanswered
        if not missing:
            return ""
        reasons = "; ".join(dict.fromkeys(lookup.reason for lookup in missing))
        return (
            f" {services_phrase(missing)} did not answer ({reasons}), so this result is not final."
        )

    def evidence(self, lookups: Sequence[Lookup]) -> list[EvidenceAnchor]:
        ref = self.check.reference
        anchors: list[EvidenceAnchor] = [self.paper.anchor(ref.start, ref.end)]
        anchors.extend(lookup.anchor() for lookup in lookups)
        seen: set[int] = set()
        for citation in self.cited:
            if citation.sentence.start in seen or len(seen) >= MAX_CITING_ANCHORS:
                continue
            seen.add(citation.sentence.start)
            anchors.append(self.paper.anchor(citation.sentence.start, citation.sentence.end))
        return anchors

    def finding(
        self,
        *,
        detector: str,
        title: str,
        verdict: Verdict,
        confidence: float,
        explanation: str,
        evidence: Sequence[EvidenceAnchor],
        tags: Sequence[FindingTag] = (),
    ) -> Finding:
        ref = self.check.reference
        return make_finding(
            engine=EngineId.PAPER,
            detector=detector,
            title=title,
            claim_text=truncate(ref.raw, 300),
            impact=ImpactTier.SUPPORTING_DETAIL,
            verdict=verdict,
            basis=Basis.EXTERNAL_LOOKUP,
            confidence=confidence,
            explanation=explanation,
            evidence=evidence,
            claim_anchors=[self.paper.anchor(ref.start, ref.end)],
            tags=tags,
            trace=_trace(self.check),
            key=f"{ref.index}:{ref.raw[:120]}",
        )


def _trace(check: Check) -> dict[str, JsonValue]:
    ref = check.reference
    return {
        "reference": ref.display,
        "doi": ref.doi,
        "arxiv_id": ref.arxiv_id,
        "title": ref.title,
        "status": check.status.value,
        "complete": check.complete,
        "lookups": [
            {
                "service": lookup.service.value,
                "url": lookup.url,
                "outcome": lookup.outcome.value,
                "status": lookup.status,
                "reason": lookup.reason,
            }
            for lookup in check.lookups
        ],
    }


def existence_findings(
    checks: Sequence[Check],
    citing: Mapping[int, Sequence[Citation]],
    paper: PaperText,
    audit_date: date,
) -> list[Finding]:
    findings: list[Finding] = []
    for check in checks:
        context = _Context(
            check, citing.get(check.reference.index, ()), paper, audit_date.isoformat()
        )
        for build in (
            _unregistered,
            _wrong_work,
            _misattributed,
            _title_not_found,
            _unindexed,
            _retracted,
        ):
            finding = build(context)
            if finding is not None:
                findings.append(finding)
    verified = [c for c in checks if c.status is Status.VERIFIED and c.work is not None]
    if verified:
        findings.append(_verified_summary(verified, len(checks), paper, audit_date.isoformat()))
    return findings


def _unregistered(context: _Context) -> Finding | None:
    check = context.check
    if check.status is not Status.NOT_FOUND:
        return None
    ref = check.reference
    ids = _with_status(check.identifier_lookups)
    searched = _with_status(check.searches)
    if searched:
        title_part = (
            f' A title search for "{truncate(ref.title or "", 160)}" in '
            f"{services_phrase(searched)} found no matching work."
        )
    else:
        title_part = " The title could not be read from the entry, so it was not searched."
    explanation = (
        f"{ref.display} gives {_identifier_phrase(ref)}, which is not found in "
        f"{services_phrase(ids)} as of {context.as_of}.{title_part}{context.gaps}"
        f"{_citing_phrase(context.cited, context.paper)} The reference may be invented or "
        "garbled; check it by hand."
    )
    return context.finding(
        detector=DETECTOR,
        title=f"{ref.display} not found in any index",
        verdict=Verdict.FABRICATED_OR_ANACHRONISM,
        confidence=CONFIRMED if check.complete else PARTIAL,
        explanation=explanation,
        evidence=context.evidence(ids + searched),
        tags=[FindingTag.HALLUCINATED_REFERENCE],
    )


def _wrong_work(context: _Context) -> Finding | None:
    check = context.check
    if check.status is not Status.WRONG_WORK or check.other is None:
        return None
    ref = check.reference
    ids = _with_status(check.identifier_lookups)
    searched = _with_status(check.searches)
    search_part = (
        f" No index searched ({services_phrase(searched)}) holds a work with the cited title as "
        f"of {context.as_of}."
        if searched
        else " The cited title could not be searched."
    )
    explanation = (
        f"{ref.display} gives {_identifier_phrase(ref)}, but that identifier belongs to "
        f'{work_phrase(check.other)}, not to the cited "{truncate(ref.title or ref.raw, 160)}".'
        f"{search_part}{context.gaps}{_citing_phrase(context.cited, context.paper)}"
        " Check the reference by hand."
    )
    return context.finding(
        detector=DETECTOR,
        title=f"{ref.display} identifier belongs to another work",
        verdict=Verdict.FABRICATED_OR_ANACHRONISM,
        confidence=WRONG_WORK_CONFIRMED if check.complete else PARTIAL,
        explanation=explanation,
        evidence=context.evidence(ids + searched),
        tags=[FindingTag.HALLUCINATED_REFERENCE],
    )


def _misattributed(context: _Context) -> Finding | None:
    check = context.check
    if check.status is not Status.MISATTRIBUTED_ID or check.work is None:
        return None
    ref = check.reference
    printed = _identifier_phrase(ref)
    if check.other is not None:
        problem = f"{printed} belongs to {work_phrase(check.other)}"
    else:
        problem = f"{printed} is not registered in the indexes that answered"
    found_id = check.work.doi or check.work.arxiv_id or check.work.page_url or "no identifier"
    explanation = (
        f"The cited work exists: {work_phrase(check.work)}, identifier {found_id}. However, "
        f"{problem} (as of {context.as_of}). The identifier in the paper is probably mistyped; "
        "readers following it will not reach the cited work."
    )
    return context.finding(
        detector=DETECTOR,
        title=f"{ref.display} identifier does not match the cited work",
        verdict=Verdict.UNVERIFIED_BOAST,
        confidence=MISATTRIBUTED,
        explanation=explanation,
        evidence=context.evidence(_with_status(check.lookups)),
    )


def _title_not_found(context: _Context) -> Finding | None:
    check = context.check
    if check.status is not Status.TITLE_NOT_FOUND:
        return None
    ref = check.reference
    searched = _with_status(check.searches)
    explanation = (
        f'{ref.display} prints no DOI or arXiv id, and a title search for "'
        f'{truncate(ref.title or "", 160)}" in {services_phrase(searched)} found no matching '
        f"work as of {context.as_of}.{context.gaps}"
        f"{_citing_phrase(context.cited, context.paper)} Books, theses, reports and very recent "
        "work are often missing from these indexes; check it by hand."
    )
    return context.finding(
        detector=DETECTOR,
        title=f"{ref.display} not found by title",
        verdict=Verdict.UNVERIFIED_BOAST,
        confidence=TITLE_ONLY if check.complete else TITLE_ONLY_PARTIAL,
        explanation=explanation,
        evidence=context.evidence(searched),
        tags=[FindingTag.HALLUCINATED_REFERENCE],
    )


def _unindexed(context: _Context) -> Finding | None:
    check = context.check
    if check.status is not Status.UNINDEXED:
        return None
    ref = check.reference
    ids = _with_status(check.identifier_lookups)
    searched = _with_status(check.searches)
    search_part = (
        f" A title search in {services_phrase(searched)} found no matching work either."
        if searched
        else ""
    )
    explanation = (
        f"{ref.display} gives {_identifier_phrase(ref)}, which is not found in "
        f"{services_phrase(ids)} as of {context.as_of}.{search_part} These indexes cover "
        "DataCite DOIs (datasets, software, repositories) and Chinese-, Japanese- or "
        "Korean-language literature only partly, so this is weak evidence."
        f"{context.gaps}{_citing_phrase(context.cited, context.paper)} Resolve the identifier "
        "at https://doi.org/ or the publisher's site by hand."
    )
    return context.finding(
        detector=DETECTOR,
        title=f"{ref.display} not found in the indexes consulted",
        verdict=Verdict.UNVERIFIED_BOAST,
        confidence=UNINDEXED,
        explanation=explanation,
        evidence=context.evidence(ids + searched),
        tags=[FindingTag.HALLUCINATED_REFERENCE],
    )


def _retracted(context: _Context) -> Finding | None:
    check = context.check
    work = check.work
    if work is None or work.retraction is None:
        return None
    ref = check.reference
    retraction = work.retraction
    kind = "withdrawn" if retraction.kind == "withdrawal" else "retracted"
    details = [f"notice {retraction.notice_doi}"] if retraction.notice_doi else []
    if retraction.date:
        details.append(f"dated {retraction.date}")
    detail = f" ({', '.join(details)})" if details else ""
    source = next((lk for lk in _with_status(check.lookups) if work in lk.works), None)
    evidence: list[EvidenceAnchor] = [context.paper.anchor(ref.start, ref.end)]
    if source is not None:
        evidence.append(source.anchor(quote=f"{work.title}: {retraction.kind}{detail}"))
    evidence.extend(
        context.paper.anchor(c.sentence.start, c.sentence.end)
        for c in context.cited[:MAX_CITING_ANCHORS]
    )
    explanation = (
        f"{work.service.label} lists {work_phrase(work)} as {kind}{detail} as of "
        f"{context.as_of}. Claims the paper supports with {ref.display} rest on a work that its "
        "publisher or authors no longer stand behind; the citation may predate the retraction."
        f"{_citing_phrase(context.cited, context.paper)}"
    )
    return context.finding(
        detector="paper.retracted_reference",
        title=f"{ref.display} cites a {kind} work",
        verdict=Verdict.CONTRADICTED_BY_SOURCE,
        confidence=RETRACTED,
        explanation=explanation,
        evidence=evidence,
    )


def _verified_summary(
    verified: Sequence[Check], total: int, paper: PaperText, as_of: str
) -> Finding:
    anchors: list[EvidenceAnchor] = []
    for check in verified[:MAX_SUMMARY_ANCHORS]:
        work = check.work
        source = next((lk for lk in _with_status(check.lookups) if work in lk.works), None)
        if source is not None and work is not None:
            anchors.append(source.anchor(quote=truncate(work.title, 200)))
    if not anchors:
        first = verified[0].reference
        anchors.append(paper.anchor(first.start, first.end))
    labels = ", ".join(check.reference.display for check in verified[:MAX_LISTED])
    more = f" and {len(verified) - MAX_LISTED} more" if len(verified) > MAX_LISTED else ""
    return make_finding(
        engine=EngineId.PAPER,
        detector="paper.references_found",
        title=f"{len(verified)} of {total} references found in scholarly indexes",
        claim_text=f"The reference list of {paper.name} names existing works.",
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.VERIFIED,
        basis=Basis.EXTERNAL_LOOKUP,
        confidence=FOUND_CONFIDENCE,
        explanation=(
            f"These references resolve to a record whose title and authors match, as of "
            f"{as_of}: {labels}{more}."
        ),
        evidence=anchors,
        trace={"verified": [check.reference.display for check in verified]},
    )
