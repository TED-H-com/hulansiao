"""paper_forensics engine: the references, citations and claims of a scholarly paper.

A PDF (a file or a direct link) is read page by page. Its reference list is parsed and each
entry is looked up in the configured scholarly indexes (Crossref, OpenAlex, Semantic Scholar,
arXiv); sentences that cite a found work are compared with that work's abstract; the paper's
own strong wording is compared with what it reports about its experiments. A DOI or arXiv id
on its own is checked through the indexes only. Offline, the deterministic checks still run:
arXiv ids from the future, citations without an entry, and overclaims.
"""

from __future__ import annotations

import bisect
import dataclasses
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final
from urllib.parse import urlsplit

from hulansiao.core.errors import InputError
from hulansiao.core.models import (
    EngineId,
    Finding,
    FindingTag,
    ReportLabel,
    StageRecord,
    StageStatus,
    Verdict,
)
from hulansiao.core.router import LocatorKind, Target
from hulansiao.core.text import Sentence, counted
from hulansiao.engines.base import (
    AuditDocument,
    AuditMaterial,
    EngineContext,
    EngineResult,
    dedupe,
    read_target_bytes,
)
from hulansiao.engines.paper_forensics.citations import Citation, CitationIndex, Dangling
from hulansiao.engines.paper_forensics.consistency import (
    anachronism_findings,
    dangling_findings,
    is_future,
)
from hulansiao.engines.paper_forensics.existence import (
    Check,
    Status,
    check_reference,
    existence_findings,
)
from hulansiao.engines.paper_forensics.identifier import (
    anachronism,
    identifier_findings,
    identifier_of,
    look_up,
)
from hulansiao.engines.paper_forensics.laundering import (
    Pair,
    judge_citations,
    laundering_findings,
)
from hulansiao.engines.paper_forensics.laundering import documents as pair_documents
from hulansiao.engines.paper_forensics.lookup import ScholarlyClient, Service
from hulansiao.engines.paper_forensics.overclaim import find_claims, inventory, overclaim_findings
from hulansiao.engines.paper_forensics.pdftext import PaperText, TextStatus, paper_text, read_pdf
from hulansiao.engines.paper_forensics.references import (
    Reference,
    ReferenceList,
    find_reference_list,
)
from hulansiao.engines.paper_forensics.structure import (
    Section,
    abstract_span,
    sections,
    sentences,
)
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.proportions import ProportionSource, proportion_findings

#: References looked up per paper; the rest are named in a notice.
MAX_CHECKED: Final = 150
MAX_BODY_CHARS: Final = 40_000
MAX_LISTED: Final = 12
PERSONA: Final = "peer_reviewer"
CORE_SECTIONS: Final = frozenset(
    {
        "conclusion",
        "concluding remarks",
        "summary",
        "conclusion and future work",
        "conclusions and future work",
        "discussion and conclusion",
        "discussion and conclusions",
    }
)
FOCUS: Final = (
    "Check whether each cited work supports the sentence that cites it, whether the reported "
    "experiments back the paper's strongest claims (baselines, variance, ablations, named "
    "statistical tests), and whether any reference looks invented."
)


class PaperEngine:
    engine_id = EngineId.PAPER

    def analyze(self, target: Target, ctx: EngineContext) -> EngineResult:
        if target.locator in (LocatorKind.DOI, LocatorKind.ARXIV):
            link = direct_pdf_link(target)
            if link is None:
                return analyze_identifier(target, ctx)
            target = dataclasses.replace(target, url=link)
        ctx.step("paper.load", f"loading {target.display_name}", 0.02)
        data = read_target_bytes(target, ctx)
        return self.analyze_bytes(data, target.display_name, ctx)

    def analyze_bytes(self, data: bytes, name: str, ctx: EngineContext) -> EngineResult:
        """Audit PDF bytes; shared by file, URL and upload inputs."""
        stages = Stages()
        ctx.step("paper.text", f"reading the text layer of {name}", 0.05)
        return _analyze_text(read_pdf(data, name, ctx), ctx, stages)

    def analyze_pdf(self, pages: PdfPages, ctx: EngineContext) -> EngineResult:
        """Use the pages already extracted for deck and paper classification."""
        stages = Stages()
        return _analyze_text(paper_text(pages), ctx, stages)


def _analyze_text(paper: PaperText, ctx: EngineContext, stages: Stages) -> EngineResult:
    if paper.status is not TextStatus.OK:
        stages.done("paper.text", f"no text read ({paper.status.value})", StageStatus.FAILED)
        result = EngineResult(
            title=paper.title or paper.name,
            findings=(),
            notices=paper.notices,
            stages=stages.records,
            target_sha256=paper.sha256,
            target_size=paper.size,
        )
    else:
        stages.done("paper.text", f"{paper.pages_read} of {paper.page_count} page(s) read")
        result = audit_paper(paper, ctx, stages)
    return paper.scan.attach(result, "peer_reviewer") if paper.scan else result


def direct_pdf_link(target: Target) -> str | None:
    """An arxiv.org/pdf/<id> link points at the PDF itself, so the full text is audited."""
    raw = target.raw.strip()
    if target.locator is not LocatorKind.ARXIV:
        return None
    if not raw.lower().startswith(("http://", "https://")):
        return None
    return raw if urlsplit(raw).path.lower().startswith("/pdf/") else None


class Stages:
    """Stage records; each duration runs from the previous record (or creation) to `done`."""

    def __init__(self) -> None:
        self._records: list[StageRecord] = []
        self._tick = time.perf_counter()

    @property
    def records(self) -> tuple[StageRecord, ...]:
        return tuple(self._records)

    def done(self, name: str, detail: str, status: StageStatus = StageStatus.RAN) -> None:
        now = time.perf_counter()
        elapsed = round((now - self._tick) * 1000, 2)
        self._records.append(
            StageRecord(name=name, status=status, detail=detail, duration_ms=elapsed)
        )
        self._tick = now


# --------------------------------------------------------------------------- PDF audit


@dataclass(frozen=True)
class Layout:
    """Where the parts of a paper are (offsets into PaperText.flat)."""

    sections: tuple[Section, ...]
    abstract: tuple[int, int] | None
    references: ReferenceList | None
    #: Sentences of the paper's own text: abstract to reference list, and any appendix.
    body: tuple[Sentence, ...]
    body_start: int
    body_end: int
    #: Abstract and conclusion: claims there carry the paper's thesis.
    core_spans: tuple[tuple[int, int], ...]


def layout(paper: PaperText) -> Layout:
    found = sections(paper)
    abstract = abstract_span(paper, found)
    references = find_reference_list(paper, found)
    end = references.heading.start if references is not None else len(paper.flat)
    if abstract is not None:
        start = abstract[0]
    elif found:
        start = found[0].heading.start
    else:
        start = 0
    start = min(start, end)
    body = sentences(paper, start, end)
    if references is not None and references.end < len(paper.flat):
        body.extend(sentences(paper, references.end))
    if paper.gaps:
        # Never splice a claim from opposite sides of an unreadable page.
        body = [
            s
            for s in body
            if bisect.bisect_right(paper.gaps, s.start) == bisect.bisect_left(paper.gaps, s.end)
        ]
    core = [abstract] if abstract is not None else []
    core.extend((s.start, s.end) for s in found if s.name in CORE_SECTIONS)
    return Layout(tuple(found), abstract, references, tuple(body), start, end, tuple(core))


def _reference_gaps(paper: PaperText, refs: ReferenceList) -> list[int]:
    """A sparse figure page outside the bibliography need not disable reference checks."""
    boundaries = {*paper.gaps, *(paper.pages[n - 1].end for n in paper.sparse_pages)}
    return sorted(offset for offset in boundaries if refs.start <= offset <= refs.end)


def audit_paper(paper: PaperText, ctx: EngineContext, stages: Stages) -> EngineResult:
    parts = layout(paper)
    today = ctx.clock.today()
    references = parts.references.references if parts.references is not None else ()
    displays = {ref.index: ref.display for ref in references}
    findings: list[Finding] = []
    notices: list[str] = []

    ctx.step("paper.references", "parsing the reference list and citations", 0.18)
    citations: list[Citation] = []
    dangling: list[Dangling] = []
    if parts.references is not None:
        index = CitationIndex(parts.references)
        citations, dangling = index.cite(parts.body)
        if index.ambiguous:
            repeated = [
                ref for ref in references if ref.label and int(ref.label) in index.ambiguous
            ]
            locations = ", ".join(
                f"{ref.display} on page {paper.page_at(ref.start)}" for ref in repeated[:MAX_LISTED]
            )
            notices.append(
                f"Repeated reference labels ({locations}). Citations to these labels were left "
                "unlinked because the intended entry is ambiguous."
            )
        stages.done("paper.references", f"{len(references)} reference(s), {len(citations)} cited")
        breaks = _reference_gaps(paper, parts.references)
        if paper.incomplete or breaks:
            notices.append("Dangling citation check skipped because the PDF text is incomplete.")
            stages.done("paper.dangling", "incomplete PDF text", StageStatus.SKIPPED)
        else:
            missing = dangling_findings(dangling, parts.references, paper)
            findings.extend(missing)
            stages.done("paper.dangling", counted(len(missing), "finding"))
        if breaks:
            # A partial identifier must never become veto evidence. Only the last entry
            # before each break can run into it. Earlier entries retain their closing boundary.
            starts = [r.start for r in references]
            cut = {bisect.bisect_left(starts, gap) - 1 for gap in breaks}
            skipped = [ref for i, ref in enumerate(references) if i in cut]
            if skipped:
                notices.append(
                    f"References next to a gap in the PDF text were skipped: {_listed(skipped)}."
                )
            references = tuple(ref for i, ref in enumerate(references) if i not in cut)
    else:
        notices.append(
            "No reference list (References, Bibliography, 參考文獻) was found in the extracted "
            "text. References and citations were not checked."
        )
        stages.done("paper.references", "no reference list found", StageStatus.SKIPPED)
        stages.done("paper.dangling", "no reference list found", StageStatus.SKIPPED)
    citing = by_reference(citations)
    findings.extend(anachronism_findings(references, citing, paper, today))

    ctx.step("paper.proportion", "checking percentages against counts", 0.19)
    proportions = proportion_findings(
        EngineId.PAPER,
        (ProportionSource(s.text, paper.anchor, s.start) for s in parts.body),
    )
    findings.extend(proportions)
    stages.done("paper.proportion", counted(len(proportions), "finding"))

    client = ScholarlyClient(ctx)
    pairs: list[Pair] = []
    if references and client.services:
        checks = check_references(client, references, today, ctx)
        findings.extend(existence_findings(checks, citing, paper, today))
        notices.extend(check_notices(checks, references, today))
        stages.done("paper.lookups", f"{len(checks)} reference(s), {client.requests} request(s)")
        ctx.step("paper.citations", "comparing citing sentences with cited abstracts", 0.75)
        by_index = {check.reference.index: check for check in checks}
        pairs = judge_citations(client, citations, by_index)
        findings.extend(laundering_findings(pairs, displays, paper, parts.abstract))
        stages.done("paper.citations", f"{len(pairs)} citing sentence(s) compared")
    elif references:
        reason = offline_reason(ctx)
        notices.append(
            f"Reference lookups and the citation check were skipped ({reason}); the offline "
            "checks ran."
        )
        stages.done("paper.lookups", reason, StageStatus.SKIPPED)
        stages.done("paper.citations", reason, StageStatus.SKIPPED)
    else:
        reason = "no complete entries" if parts.references else "no reference list found"
        stages.done("paper.lookups", reason, StageStatus.SKIPPED)
        stages.done("paper.citations", reason, StageStatus.SKIPPED)

    if paper.incomplete:
        notices.append("Overclaim checks skipped because the PDF text is incomplete.")
        stages.done("paper.overclaim", "incomplete PDF text", StageStatus.SKIPPED)
    else:
        ctx.step("paper.overclaim", "comparing strong wording with the reported results", 0.9)
        found = inventory(parts.body, [section.name for section in parts.sections])
        claims = find_claims(paper, parts.body, found, parts.core_spans)
        findings.extend(overclaim_findings(paper, claims, found))
        stages.done("paper.overclaim", f"{len(claims)} claim(s) flagged")

    gaps = gap_notice(client)
    title = paper.title or paper.name
    review_material, reason = _review_material(paper, parts, pairs, displays, title)
    if reason and not paper.incomplete:
        notices.append(f"AI review unavailable because {reason}.")
    if parts.references is not None and parts.references.end < len(paper.flat):
        notices.append("AI review excludes sections following the reference list.")
    return EngineResult(
        title=title,
        findings=dedupe(findings),
        labels=labels_for(findings),
        notices=(
            summary(paper, parts, citations, client),
            *paper.notices,
            *notices,
            *([gaps] if gaps else []),
        ),
        stages=stages.records,
        target_sha256=paper.sha256,
        target_size=paper.size,
        material=review_material,
        review_skip_reason=reason,
    )


def by_reference(citations: Sequence[Citation]) -> dict[int, list[Citation]]:
    citing: dict[int, list[Citation]] = {}
    for citation in citations:
        citing.setdefault(citation.reference, []).append(citation)
    return citing


def _future(reference: Reference, today: date) -> bool:
    return reference.arxiv_id is not None and is_future(reference.arxiv_id, today)


def check_references(
    client: ScholarlyClient, references: Sequence[Reference], today: date, ctx: EngineContext
) -> list[Check]:
    """Existence checks for each reference except arXiv ids from the future (already flagged)."""
    checked = [ref for ref in references if not _future(ref, today)][:MAX_CHECKED]
    arxiv_ids = [ref.arxiv_id for ref in checked if ref.arxiv_id is not None]
    arxiv = client.arxiv(arxiv_ids) if arxiv_ids and client.has(Service.ARXIV) else {}
    checks: list[Check] = []
    for position, ref in enumerate(checked, start=1):
        ctx.step(
            "paper.lookups",
            f"looking up {ref.display} ({position} of {len(checked)})",
            0.2 + 0.5 * position / len(checked),
        )
        checks.append(check_reference(client, ref, arxiv))
    return checks


def _listed(references: Sequence[Reference]) -> str:
    names = [ref.display for ref in references[:MAX_LISTED]]
    more = f" and {len(references) - MAX_LISTED} more" if len(references) > MAX_LISTED else ""
    return ", ".join(names) + more


def check_notices(
    checks: Sequence[Check], references: Sequence[Reference], today: date
) -> list[str]:
    out: list[str] = []
    candidates = [ref for ref in references if not _future(ref, today)]
    if len(candidates) > len(checks):
        rest = candidates[len(checks) :]
        out.append(
            f"Only the first {len(checks)} of {len(candidates)} references were looked up; "
            f"not checked: {_listed(rest)}."
        )
    inconclusive = [c.reference for c in checks if c.status is Status.INCONCLUSIVE]
    if inconclusive:
        out.append(
            f"No index gave an answer for {_listed(inconclusive)}; these references are not "
            "reported either way."
        )
    skipped = [c.reference for c in checks if c.status is Status.SKIPPED]
    if skipped:
        out.append(
            f"{_listed(skipped)} were not looked up: web pages, software or entries without "
            "a readable title and identifier."
        )
    return out


def offline_reason(ctx: EngineContext) -> str:
    if ctx.fetcher is None:
        return "offline: no network access"
    return (
        "no scholarly index is configured (service.crossref, service.openalex, "
        "service.semantic_scholar, service.arxiv)"
    )


def gap_notice(client: ScholarlyClient) -> str | None:
    gaps = client.gaps()
    if not gaps:
        return None
    parts = [f"{service.label}: {'; '.join(reasons[:3])}" for service, reasons in gaps.items()]
    return (
        f"Some index lookups got no answer ({' | '.join(parts)}). Results that depend on them "
        "stay below the confirmation threshold."
    )


def labels_for(findings: Sequence[Finding]) -> tuple[ReportLabel, ...]:
    hallucinated = any(
        finding.confirmed
        and finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
        and FindingTag.HALLUCINATED_REFERENCE in finding.tags
        for finding in findings
    )
    return (ReportLabel.HALLUCINATED_CITATIONS,) if hallucinated else ()


def summary(
    paper: PaperText, parts: Layout, citations: Sequence[Citation], client: ScholarlyClient
) -> str:
    pages = f"Read {paper.pages_read} of {paper.page_count} page(s)"
    if parts.references is None:
        location = " in the extracted text" if paper.incomplete else ""
        return f"{pages}; no reference list found{location}."
    cited = len({c.reference for c in citations})
    sentences_citing = len({c.sentence.start for c in citations})
    requests = f"; {client.requests} index request(s)" if client.requests else ""
    return (
        f"{pages}; {len(parts.references.references)} reference(s) "
        f"({parts.references.style.value} style), {cited} of them cited in "
        f"{sentences_citing} sentence(s){requests}."
    )


def _review_material(
    paper: PaperText,
    parts: Layout,
    pairs: Sequence[Pair],
    displays: Mapping[int, str],
    title: str,
) -> tuple[AuditMaterial | None, str]:
    """Keep local excerpts bounded and never mark a clipped paper as doubly reviewed."""
    if paper.incomplete:
        return None, "incomplete PDF text"
    documents: list[AuditDocument] = []
    clipped: list[str] = []

    def excerpt(doc_id: str, label: str, start: int, end: int) -> None:
        text = paper.flat[start:end].strip()
        if not text:
            return
        if len(text) > MAX_BODY_CHARS:
            clipped.append(doc_id)
            cut = text.rfind(". ", 0, MAX_BODY_CHARS)
            text = text[: cut + 1] if cut > 0 else text[:MAX_BODY_CHARS]
        # Leading whitespace was stripped, but offsets refer to the full PDF.
        offset = paper.flat.index(text, start, end)
        starts = tuple(page.start - offset for page in paper.pages)
        documents.append(AuditDocument(doc_id, label, text, page_starts=starts))

    body_from = parts.body_start
    if parts.abstract is not None:
        excerpt("abstract", f"Abstract of {title}", *parts.abstract)
        body_from = max(body_from, parts.abstract[1])
    documents.extend(pair_documents(pairs, displays, paper))
    excerpt("body", f"Text of {title} up to its references", body_from, parts.body_end)
    prepared = AuditMaterial(persona=PERSONA, documents=tuple(documents), focus=FOCUS)
    if clipped:
        return (
            prepared,
            f"the {' and '.join(clipped)} exceeded the {MAX_BODY_CHARS}-character review limit",
        )
    if not any(doc.doc_id == "body" for doc in documents):
        return prepared, "no paper body was available beyond the abstract and references"
    if any(page.start == page.end for page in paper.pages):
        return prepared, "some PDF pages had no usable text"
    return prepared, ""


# --------------------------------------------------------------------------- DOI / arXiv id


def analyze_identifier(target: Target, ctx: EngineContext) -> EngineResult:
    """Existence, retraction status and abstract of the work behind a DOI or arXiv id."""
    stages = Stages()
    identifier = identifier_of(target)
    today = ctx.clock.today()
    notices = [
        (
            f"Only the index records and abstract of {identifier.display} were checked. Pass "
            "the PDF file or a direct link to it to audit its references, citations and claims."
        )
    ]
    future = anachronism(identifier, today)
    if future is not None:
        stages.done("paper.lookups", "arXiv id from the future: not looked up", StageStatus.SKIPPED)
        return EngineResult(
            title=identifier.display,
            findings=(future,),
            labels=labels_for([future]),
            notices=tuple(notices),
            stages=stages.records,
        )
    client = ScholarlyClient(ctx)
    if not client.services:
        raise InputError(
            f"{identifier.display} can only be checked in scholarly indexes "
            f"({offline_reason(ctx)})",
            hint="Run without --offline, or pass the PDF file or a direct link to it.",
        )
    ctx.step("paper.lookups", f"looking up {identifier.display}", 0.3)
    record = look_up(client, identifier)
    findings = identifier_findings(record, today)
    stages.done("paper.lookups", f"{client.requests} request(s)")
    gaps = gap_notice(client)
    if gaps:
        notices.append(gaps)
    work = record.work
    documents: tuple[AuditDocument, ...] = ()
    abstract = record.abstract
    if abstract is not None and abstract[0].abstract:
        found_work, lookup = abstract
        documents = (
            AuditDocument(
                "abstract",
                f"Abstract of {found_work.title} ({lookup.service.label}, {lookup.url})",
                found_work.abstract or "",
            ),
        )
    return EngineResult(
        title=work.title if work is not None else identifier.display,
        findings=dedupe(findings),
        labels=labels_for(findings),
        notices=tuple(notices),
        stages=stages.records,
        material=AuditMaterial(persona=PERSONA, documents=documents, focus=FOCUS)
        if documents
        else None,
        review_skip_reason="only index records and an abstract were available" if documents else "",
    )
