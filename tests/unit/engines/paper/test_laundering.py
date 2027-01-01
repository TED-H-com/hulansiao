"""Citation laundering: citing sentences compared with the abstracts of the cited works."""

from __future__ import annotations

from dataclasses import replace

import pytest

from hulansiao.core.models import (
    Basis,
    ExternalSourceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.text import Sentence
from hulansiao.engines.base import EngineContext
from hulansiao.engines.paper_forensics.citations import Citation, CitationIndex
from hulansiao.engines.paper_forensics.engine import layout
from hulansiao.engines.paper_forensics.existence import Check, Status, check_reference
from hulansiao.engines.paper_forensics.laundering import (
    Pair,
    Source,
    abstract_source,
    contradiction_confidence,
    documents,
    judge_citations,
    laundering_findings,
)
from hulansiao.engines.paper_forensics.lookup import (
    Lookup,
    Outcome,
    ScholarlyClient,
    Service,
    Work,
)
from hulansiao.engines.paper_forensics.nli import Judgement, Relation
from hulansiao.engines.paper_forensics.pdftext import PaperText
from hulansiao.engines.paper_forensics.references import Kind, Reference
from hulansiao_testkit.pdfs import LAUNDERING_SENTENCE, MockUpstreamFetcher, PaperFactory

GATED_ENTRY = (
    "[1] I. Marrowfield and T. Quennell, “Gated recurrent units remain competitive on small "
    "translation corpora,” Fictional Workshop on Low-Resource Translation, 2021, "
    "doi:10.99999/flrt.2021.0014."
)


def _pairs(paper: PaperText, ctx: EngineContext) -> tuple[list[Pair], list[Finding]]:
    parts = layout(paper)
    assert parts.references is not None
    client = ScholarlyClient(ctx)
    references = parts.references.references
    checks = {ref.index: check_reference(client, ref, {}) for ref in references}
    citations, _ = CitationIndex(parts.references).cite(parts.body)
    pairs = judge_citations(client, citations, checks)
    displays = {ref.index: ref.display for ref in references}
    return pairs, laundering_findings(pairs, displays, paper, parts.abstract)


def test_fixture_laundering(fixture_paper: PaperText, ctx: EngineContext) -> None:
    pairs, findings = _pairs(fixture_paper, ctx)
    relations = {pair.citation.reference: pair.judgement.relation for pair in pairs}
    assert relations == {2: Relation.CONTRADICTS, 3: Relation.SUPPORTS}
    (laundering,) = [f for f in findings if f.detector == "paper.citation_laundering"]
    assert laundering.verdict is Verdict.CONTRADICTED_BY_SOURCE
    assert laundering.basis is Basis.PROBABILISTIC
    assert laundering.confidence == 0.8
    assert not laundering.confirmed
    assert laundering.tags == (FindingTag.CITATION_LAUNDERING,)
    assert laundering.title == "Claim citing [2] conflicts with the cited abstract"
    assert laundering.claim.impact is ImpactTier.SUPPORTING_DETAIL
    citing, source = laundering.evidence
    assert isinstance(citing, TextSpanAnchor)
    assert citing.page == 1
    assert citing.quote == LAUNDERING_SENTENCE
    assert isinstance(source, ExternalSourceAnchor)
    assert source.source == "arxiv"
    assert source.status == 200
    assert source.url.endswith("/arxiv/api/query?id_list=1706.03762&max_results=1")
    assert source.quote is not None
    assert "dispensing with recurrence and convolutions entirely" in source.quote
    assert "https://arxiv.org/abs/1706.03762" in laundering.explanation
    assert "a reviewer should compare the claim with the full cited work" in (
        laundering.explanation
    )
    (support,) = [f for f in findings if f.detector == "paper.citation_support"]
    assert support.verdict is Verdict.VERIFIED
    assert support.title == "1 citing sentence(s) agree with the cited abstracts"


def test_documents_put_contradictions_first(fixture_paper: PaperText, ctx: EngineContext) -> None:
    pairs, _ = _pairs(fixture_paper, ctx)
    docs = documents(pairs, {2: "[2]", 3: "[3]"}, fixture_paper)
    assert [doc.doc_id.split("-")[1] for doc in docs] == ["2", "3"]
    assert all(not doc.quotable for doc in docs)
    assert docs[0].title == "Claim citing [2] and the cited abstract"
    assert docs[0].text.startswith(f"CITING SENTENCE (page 1): {LAUNDERING_SENTENCE}")
    assert "CITED ABSTRACT (https://arxiv.org/abs/1706.03762" in docs[0].text


def test_unrelated_abstract_gives_a_low_confidence_flag(
    make_paper: PaperFactory, ctx: EngineContext
) -> None:
    paper = make_paper(
        ["Tidal harbours produce steady energy output during winter storms [1]."],
        [GATED_ENTRY],
    )
    pairs, findings = _pairs(paper, ctx)
    assert [pair.judgement.relation for pair in pairs] == [Relation.IRRELEVANT]
    (finding,) = findings
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.confidence == 0.3
    assert finding.title == "Cited abstract of [1] does not mention the claim"
    assert "The claim may rest on the full text, which was not checked" in finding.explanation


def test_sentences_about_the_papers_own_work_are_not_judged(
    make_paper: PaperFactory, ctx: EngineContext
) -> None:
    paper = make_paper(
        ["Unlike our model, gated units need no attention at all [1]."], [GATED_ENTRY]
    )
    pairs, findings = _pairs(paper, ctx)
    assert pairs == []
    assert findings == []


def test_claim_in_the_abstract_is_core_thesis(make_paper: PaperFactory, ctx: EngineContext) -> None:
    paper = make_paper(
        [],
        [GATED_ENTRY],
        abstract=(
            "Gated recurrent units train slower than attention-based models on a single GPU [1]."
        ),
    )
    pairs, findings = _pairs(paper, ctx)
    contradictions = [f for f in findings if f.verdict is Verdict.CONTRADICTED_BY_SOURCE]
    assert [pair.judgement.relation for pair in pairs] == [Relation.CONTRADICTS]
    assert contradictions[0].claim.impact is ImpactTier.CORE_THESIS


def test_abstract_is_fetched_from_another_index_when_missing(
    ctx: EngineContext, fetcher: MockUpstreamFetcher
) -> None:
    client = ScholarlyClient(ctx)
    found = client.doi(Service.CROSSREF, "10.99999/flrt.2021.0014")
    work = replace(found.works[0], abstract=None)
    bare = replace(found, works=(work,))
    raw = GATED_ENTRY
    reference = Reference(
        index=1,
        label="1",
        raw=raw,
        start=0,
        end=len(raw),
        doi="10.99999/flrt.2021.0014",
        arxiv_id=None,
        title=None,
        authors=(),
        year=2021,
        kind=Kind.ARTICLE,
        query=raw,
    )
    check = Check(reference, Status.VERIFIED, work, None, (bare,), (), True)
    source = abstract_source(client, check)
    assert source is not None
    assert source.lookup.service is Service.OPENALEX
    assert source.abstract.startswith("We compare gated recurrent units")
    assert fetcher.calls[-1].url.endswith("/openalex/works/doi:10.99999/flrt.2021.0014")


def _pair(
    sentence: str,
    *,
    cues: int = 1,
    cites: int = 1,
    mixed: bool = False,
    entity: bool = False,
) -> Pair:
    lookup = Lookup(Service.ARXIV, "http://mock.test/arxiv/api/query", Outcome.FOUND, 200)
    claim = sentence.rstrip(".")
    citation = Citation(1, "[1]", Sentence(sentence, 0, len(sentence)), claim, cites)
    work = Work(
        service=Service.ARXIV,
        title="A fictional work",
        authors=("Ilse Marrowfield",),
        year=2021,
        doi=None,
        arxiv_id="2101.00001",
        venue=None,
        abstract="Abstract.",
        landing_url=None,
    )
    judgement = Judgement(
        Relation.CONTRADICTS,
        "Premise.",
        0.6,
        ("a", "b"),
        tuple(f"cue {n}" for n in range(cues)),
        mixed,
        entity,
    )
    return Pair(citation, Source(work, "Abstract.", lookup), judgement)


@pytest.mark.parametrize(
    ("pair", "confidence"),
    [
        (_pair("Gated units train faster."), 0.65),
        (_pair("Gated units train faster.", cues=3, entity=True), 0.8),
        (_pair("Gated units train faster.", cites=2), 0.55),
        (_pair("Gated units train faster.", mixed=True), 0.55),
        (_pair("Gated units may train faster."), 0.6),
        (_pair("Unlike attention models, gated units train faster.", cues=2), 0.45),
    ],
)
def test_contradiction_confidence(pair: Pair, confidence: float) -> None:
    assert contradiction_confidence(pair) == confidence
