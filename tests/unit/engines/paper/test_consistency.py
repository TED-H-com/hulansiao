"""Offline reference checks: arXiv ids from the future and citations without an entry."""

from __future__ import annotations

from datetime import date

import pytest

from hulansiao.core.models import Basis, FindingTag, TextSpanAnchor, Verdict
from hulansiao.engines.paper_forensics.citations import CitationIndex
from hulansiao.engines.paper_forensics.consistency import (
    anachronism_findings,
    arxiv_month,
    dangling_findings,
    is_future,
)
from hulansiao.engines.paper_forensics.engine import layout
from hulansiao_testkit.pdfs import PaperFactory

AUDIT_DATE = date(2026, 12, 30)


@pytest.mark.parametrize(
    ("identifier", "month"),
    [
        ("1706.03762", (2017, 6)),
        ("2612.00001v2", (2026, 12)),
        ("hep-th/9901001", (1999, 1)),
        ("math.AG/0501001", (2005, 1)),
        ("1713.00001", None),
        ("not-an-id", None),
    ],
)
def test_arxiv_month(identifier: str, month: tuple[int, int] | None) -> None:
    assert arxiv_month(identifier) == month


@pytest.mark.parametrize(
    ("identifier", "future"),
    [("2612.00001", False), ("2701.00001", True), ("2712.00001", True), ("1706.03762", False)],
)
def test_is_future(identifier: str, future: bool) -> None:
    assert is_future(identifier, AUDIT_DATE) is future


def test_arxiv_id_from_the_future(make_paper: PaperFactory) -> None:
    paper = make_paper(
        ["Gated units will soon replace attention [1]. Attention is all you need [2]."],
        [
            "[1] T. Quennell, “Gated units for every corpus,” arXiv:2712.00001, 2027.",
            "[2] A. Vaswani et al., “Attention is all you need,” arXiv:1706.03762, 2017.",
        ],
    )
    parts = layout(paper)
    assert parts.references is not None
    references = parts.references.references
    citations, _ = CitationIndex(parts.references).cite(parts.body)
    citing = {ref.index: [c for c in citations if c.reference == ref.index] for ref in references}
    (finding,) = anachronism_findings(references, citing, paper, AUDIT_DATE)
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.confidence == 0.9
    assert finding.tags == (FindingTag.HALLUCINATED_REFERENCE,)
    assert finding.title == "[1] has an arXiv id from the future"
    assert "encodes 2027-12, later than the audit date 2026-12-30" in finding.explanation
    spans = [a for a in finding.evidence if isinstance(a, TextSpanAnchor)]
    assert [a.page for a in spans] == [2, 1]
    assert spans[1].quote == "Gated units will soon replace attention [1]."


def test_citation_beyond_the_reference_list(make_paper: PaperFactory) -> None:
    paper = make_paper(
        [
            (
                "Gated units are common [2]. Missing sources are cited here [3] and here [9, 12]. "
                "The gap at [4] is cited again [4]."
            )
        ],
        [
            "[1] I. Marrowfield, “A study of gated recurrence,” Fictional Letters, 2016.",
            "[2] T. Quennell, “Gated units in practice,” Fictional Workshop on Units, 2021.",
        ],
    )
    parts = layout(paper)
    assert parts.references is not None
    _, dangling = CitationIndex(parts.references).cite(parts.body)
    findings = dangling_findings(dangling, parts.references, paper)
    assert [f.title for f in findings] == [
        "Citation [3] has no entry in the reference list",
        "Citation [9] has no entry in the reference list",
        "Citation [12] has no entry in the reference list",
        "Citation [4] has no entry in the reference list",
    ]
    first = findings[0]
    assert first.verdict is Verdict.INTERNAL_CONTRADICTION
    assert first.basis is Basis.DETERMINISTIC
    assert first.confidence == 0.8
    assert "the reference list ends at [2]" in first.explanation
    sentence, entry = first.evidence
    assert isinstance(sentence, TextSpanAnchor)
    assert isinstance(entry, TextSpanAnchor)
    assert sentence.page == 1
    assert entry.page == 2
    assert entry.quote.startswith("[2] T. Quennell")


def test_gaps_inside_the_numbering_are_not_reported(make_paper: PaperFactory) -> None:
    entries = [
        f"[{n}] T. Quennell, “Gated units in practice, part {n},” Fictional Workshop, 2021."
        for n in (1, 2, 3, 5, 6, 7, 8)
    ]
    paper = make_paper(["Gated units are common [4]. Others disagree [9]."], entries)
    parts = layout(paper)
    assert parts.references is not None
    assert [ref.label for ref in parts.references.references] == ["1", "2", "3", "5", "6", "7", "8"]
    _, dangling = CitationIndex(parts.references).cite(parts.body)
    assert [d.label for d in dangling] == [4, 9]
    findings = dangling_findings(dangling, parts.references, paper)
    assert [f.title for f in findings] == ["Citation [9] has no entry in the reference list"]
