"""Offline reference checks: arXiv ids from the future and citations without an entry."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Final

from hulansiao.core.models import Basis, EngineId, Finding, FindingTag, ImpactTier, Verdict
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.paper_forensics.citations import Citation, Dangling
from hulansiao.engines.paper_forensics.pdftext import PaperText
from hulansiao.engines.paper_forensics.references import Reference, ReferenceList

ANACHRONISM_CONFIDENCE: Final = 0.9
DANGLING_CONFIDENCE: Final = 0.8
MAX_DANGLING: Final = 5

_NEW_STYLE = re.compile(r"^(\d{2})(\d{2})\.\d{4,5}(?:v\d+)?$")
_OLD_STYLE = re.compile(r"^[a-z\-]+(?:\.[A-Z]{2})?/(\d{2})(\d{2})\d{3}(?:v\d+)?$")


def arxiv_month(identifier: str) -> tuple[int, int] | None:
    """(year, month) encoded in an arXiv id: '1706.03762' -> (2017, 6)."""
    new = _NEW_STYLE.match(identifier)
    if new:
        year, month = 2000 + int(new.group(1)), int(new.group(2))
    else:
        old = _OLD_STYLE.match(identifier)
        if old is None:
            return None
        two_digit = int(old.group(1))
        year = (1900 if two_digit >= 91 else 2000) + two_digit
        month = int(old.group(2))
    return (year, month) if 1 <= month <= 12 else None


def is_future(identifier: str, today: date) -> bool:
    when = arxiv_month(identifier)
    return when is not None and when > (today.year, today.month)


def anachronism_findings(
    references: Sequence[Reference],
    citing: Mapping[int, Sequence[Citation]],
    paper: PaperText,
    today: date,
) -> list[Finding]:
    findings: list[Finding] = []
    for ref in references:
        if ref.arxiv_id is None or not is_future(ref.arxiv_id, today):
            continue
        year, month = arxiv_month(ref.arxiv_id) or (0, 0)
        anchors = [paper.anchor(ref.start, ref.end)]
        anchors.extend(
            paper.anchor(c.sentence.start, c.sentence.end) for c in citing.get(ref.index, ())[:3]
        )
        findings.append(
            make_finding(
                engine=EngineId.PAPER,
                detector="paper.arxiv_anachronism",
                title=f"{ref.display} has an arXiv id from the future",
                claim_text=truncate(ref.raw, 300),
                impact=ImpactTier.SUPPORTING_DETAIL,
                verdict=Verdict.FABRICATED_OR_ANACHRONISM,
                basis=Basis.DETERMINISTIC,
                confidence=ANACHRONISM_CONFIDENCE,
                explanation=(
                    f"arXiv identifiers start with the year and month of submission. "
                    f"{ref.display} gives arXiv:{ref.arxiv_id}, which encodes {year}-{month:02d}, "
                    f"later than the audit date {today.isoformat()}; no such preprint can exist "
                    "yet. The identifier is mistyped or invented; check the reference by hand."
                ),
                evidence=anchors,
                claim_anchors=[paper.anchor(ref.start, ref.end)],
                tags=[FindingTag.HALLUCINATED_REFERENCE],
                trace={"arxiv_id": ref.arxiv_id, "encoded": f"{year}-{month:02d}"},
                key=f"{ref.index}:{ref.arxiv_id}",
            )
        )
    return findings


def dangling_findings(
    dangling: Sequence[Dangling], reference_list: ReferenceList, paper: PaperText
) -> list[Finding]:
    """Numeric citations beyond the last numbered entry of the reference list."""
    labelled = [ref for ref in reference_list.references if ref.label is not None]
    if not labelled:
        return []
    last = max(labelled, key=lambda ref: int(ref.label or 0))
    highest = int(last.label or 0)
    findings: list[Finding] = []
    reported: set[int] = set()
    for item in dangling:
        if item.label <= highest or item.label in reported or len(reported) >= MAX_DANGLING:
            continue
        reported.add(item.label)
        page = paper.page_at(item.sentence.start)
        findings.append(
            make_finding(
                engine=EngineId.PAPER,
                detector="paper.dangling_citation",
                title=f"Citation [{item.label}] has no entry in the reference list",
                claim_text=truncate(item.sentence.text, 300),
                impact=ImpactTier.SUPPORTING_DETAIL,
                verdict=Verdict.INTERNAL_CONTRADICTION,
                basis=Basis.DETERMINISTIC,
                confidence=DANGLING_CONFIDENCE,
                explanation=(
                    f"The sentence on page {page} cites {item.marker}, but the reference list "
                    f"ends at [{highest}]. The cited source cannot be identified from the paper."
                ),
                evidence=[
                    paper.anchor(item.sentence.start, item.sentence.end),
                    paper.anchor(last.start, last.end),
                ],
                claim_anchors=[paper.anchor(item.sentence.start, item.sentence.end)],
                trace={"label": item.label, "last_label": highest},
                key=f"{item.label}:{item.sentence.start}",
            )
        )
    return findings
