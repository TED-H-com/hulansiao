"""Reference existence checks and the findings they produce."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path

import pytest

from hulansiao.core.models import (
    Basis,
    ExternalSourceAnchor,
    Finding,
    FindingTag,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.ports import FixedClock
from hulansiao.engines.base import EngineContext
from hulansiao.engines.paper_forensics.citations import CitationIndex
from hulansiao.engines.paper_forensics.engine import layout
from hulansiao.engines.paper_forensics.existence import (
    Check,
    Status,
    check_reference,
    existence_findings,
    indexed,
    services_phrase,
)
from hulansiao.engines.paper_forensics.lookup import Lookup, Outcome, ScholarlyClient, Service
from hulansiao.engines.paper_forensics.pdftext import PaperText
from hulansiao.engines.paper_forensics.references import Kind, Reference
from hulansiao_testkit.pdfs import (
    HALLUCINATED_DOI,
    MOCK_BASE,
    MockUpstreamFetcher,
    PaperFactory,
    scholarly_options,
)

AUDIT_DATE = date(2026, 12, 30)
GATED_TITLE = "Gated recurrent units remain competitive on small translation corpora"
INVENTED_TITLE = "Recurrent attention is necessary for long-range sequence transduction"


def _check(paper: PaperText, ctx: EngineContext, number: int = 1) -> tuple[Check, list[Finding]]:
    parts = layout(paper)
    assert parts.references is not None
    reference = parts.references.references[number - 1]
    check = check_reference(ScholarlyClient(ctx), reference, {})
    citations, _ = CitationIndex(parts.references).cite(parts.body)
    citing = {reference.index: [c for c in citations if c.reference == reference.index]}
    return check, existence_findings([check], citing, paper, AUDIT_DATE)


def _only(findings: Sequence[Finding], detector: str) -> Finding:
    (finding,) = [f for f in findings if f.detector == detector]
    return finding


def _external(finding: Finding) -> list[ExternalSourceAnchor]:
    return [a for a in finding.evidence if isinstance(a, ExternalSourceAnchor)]


def _ctx(tmp_path: Path, fetcher: MockUpstreamFetcher) -> EngineContext:
    return EngineContext(
        workdir=tmp_path, clock=fetcher.clock, fetcher=fetcher, options=scholarly_options()
    )


def test_registered_doi_is_verified(make_paper: PaperFactory, ctx: EngineContext) -> None:
    paper = make_paper(
        ["Gated units stay competitive on small corpora [1]."],
        [
            (
                f"[1] I. Marrowfield and T. Quennell, “{GATED_TITLE},” Fictional Workshop on "
                "Low-Resource Translation, 2021, doi:10.99999/flrt.2021.0014."
            )
        ],
    )
    check, findings = _check(paper, ctx)
    assert check.status is Status.VERIFIED
    assert check.work is not None
    assert check.work.service is Service.CROSSREF
    (summary,) = findings
    assert summary.detector == "paper.references_found"
    assert summary.verdict is Verdict.VERIFIED
    assert summary.title == "1 of 1 references found in scholarly indexes"
    (anchor,) = _external(summary)
    assert anchor.status == 200
    assert anchor.quote == "Gated Recurrent Units Remain Competitive on Small Translation Corpora"


def test_unregistered_doi_and_unknown_title(fixture_paper: PaperText, ctx: EngineContext) -> None:
    check, findings = _check(fixture_paper, ctx)
    assert check.status is Status.NOT_FOUND
    assert check.complete
    finding = _only(findings, "paper.reference_existence")
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert finding.basis is Basis.EXTERNAL_LOOKUP
    assert finding.confidence == 0.95
    assert finding.confirmed
    assert FindingTag.HALLUCINATED_REFERENCE in finding.tags
    assert finding.title == "[1] not found in any index"
    assert (
        f"[1] gives DOI {HALLUCINATED_DOI}, which is not found in Crossref, OpenAlex or "
        "Semantic Scholar as of 2026-12-30." in finding.explanation
    )
    assert "check it by hand" in finding.explanation
    first = finding.evidence[0]
    assert isinstance(first, TextSpanAnchor)
    assert first.page == 2
    assert first.quote.startswith("[1] M. Lindqvist")
    statuses = [a.status for a in _external(finding)]
    assert statuses[:3] == [404, 404, 404]
    citing = [a for a in finding.evidence[1:] if isinstance(a, TextSpanAnchor)]
    assert [a.page for a in citing] == [1]
    assert "necessary for long-range" in citing[0].quote


def test_rate_limited_index_keeps_the_result_below_confirmation(
    tmp_path: Path, clock: FixedClock, fixture_paper: PaperText
) -> None:
    fetcher = MockUpstreamFetcher(clock, overrides={f"{MOCK_BASE}/semantic_scholar": 429})
    check, findings = _check(fixture_paper, _ctx(tmp_path, fetcher))
    assert check.status is Status.NOT_FOUND
    assert not check.complete
    finding = _only(findings, "paper.reference_existence")
    assert finding.confidence == 0.7
    assert not finding.confirmed
    assert "Semantic Scholar did not answer (HTTP 429), so this result is not final." in (
        finding.explanation
    )
    assert all(a.source != "semantic_scholar" for a in _external(finding))


def test_every_index_down_is_inconclusive(
    tmp_path: Path, clock: FixedClock, fixture_paper: PaperText
) -> None:
    overrides = {
        f"{MOCK_BASE}/{name}": 503 for name in ("crossref", "openalex", "semantic_scholar")
    }
    fetcher = MockUpstreamFetcher(clock, overrides=overrides)
    check, findings = _check(fixture_paper, _ctx(tmp_path, fetcher))
    assert check.status is Status.INCONCLUSIVE
    assert check.unanswered
    assert findings == []


def test_doi_of_another_work(make_paper: PaperFactory, ctx: EngineContext) -> None:
    paper = make_paper(
        ["Attention over recurrence is necessary [1]."],
        [
            (
                f"[1] M. Lindqvist and R. Okafor, “{INVENTED_TITLE},” Journal of Neural Sequence "
                "Modeling, 2019, doi:10.99999/flrt.2021.0014."
            )
        ],
    )
    check, findings = _check(paper, ctx)
    assert check.status is Status.WRONG_WORK
    assert check.other is not None
    assert check.complete
    finding = _only(findings, "paper.reference_existence")
    assert finding.title == "[1] identifier belongs to another work"
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert finding.confidence == 0.9
    assert 'belongs to "Gated Recurrent Units Remain Competitive' in finding.explanation


def test_existing_work_with_a_mistyped_doi(make_paper: PaperFactory, ctx: EngineContext) -> None:
    paper = make_paper(
        ["Gated units stay competitive [1]."],
        [
            (
                f"[1] I. Marrowfield and T. Quennell, “{GATED_TITLE},” Fictional Workshop, 2021, "
                "doi:10.99999/flrt.2021.0041."
            )
        ],
    )
    check, findings = _check(paper, ctx)
    assert check.status is Status.MISATTRIBUTED_ID
    assert check.work is not None
    assert check.work.doi == "10.99999/flrt.2021.0014"
    finding = _only(findings, "paper.reference_existence")
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.confidence == 0.5
    assert FindingTag.HALLUCINATED_REFERENCE not in finding.tags
    assert "identifier 10.99999/flrt.2021.0014" in finding.explanation


def test_title_only_reference_not_found(make_paper: PaperFactory, ctx: EngineContext) -> None:
    paper = make_paper(
        ["Attention over recurrence is necessary [1]."],
        [
            (
                f"[1] M. Lindqvist and R. Okafor, “{INVENTED_TITLE},” Journal of Neural Sequence "
                "Modeling, vol. 12, 2019."
            )
        ],
    )
    check, findings = _check(paper, ctx)
    assert check.status is Status.TITLE_NOT_FOUND
    finding = _only(findings, "paper.reference_existence")
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.confidence == 0.55
    assert finding.title == "[1] not found by title"
    assert "Books, theses, reports and very recent work" in finding.explanation


def test_web_pages_and_software_are_not_looked_up(
    make_paper: PaperFactory, ctx: EngineContext, fetcher: MockUpstreamFetcher
) -> None:
    paper = make_paper(
        ["The product page lists the features [1]."],
        ["[1] Example Corp. Product page. https://example.org/product, accessed 2024-01-01."],
    )
    check, findings = _check(paper, ctx)
    assert check.reference.kind is Kind.WEB
    assert check.status is Status.SKIPPED
    assert findings == []
    assert fetcher.calls == []


def test_datacite_doi_found_nowhere_is_weak_evidence(
    make_paper: PaperFactory, ctx: EngineContext, fetcher: MockUpstreamFetcher
) -> None:
    paper = make_paper(
        ["The corpus is archived [1]."],
        [
            (
                "[1] T. Quennell, “Parallel corpus of fictional harbour logs,” dataset, 2022, "
                "doi:10.5281/zenodo.9999999."
            )
        ],
    )
    check, findings = _check(paper, ctx)
    assert check.status is Status.UNINDEXED
    finding = _only(findings, "paper.reference_existence")
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.confidence == 0.4
    assert "DataCite DOIs" in finding.explanation
    assert not any("/crossref/works/10.5281" in call.url for call in fetcher.calls)


def test_retracted_reference(make_paper: PaperFactory, ctx: EngineContext) -> None:
    paper = make_paper(
        ["Synthetic data always helps on tiny corpora [1]."],
        [
            (
                "[1] P. Holmgaard and J. Wrexley, “Deterministic gains from synthetic data "
                "augmentation in tiny corpora,” Journal of Neural Sequence Modeling, 2018, "
                "doi:10.99999/jnsm.2018.0107."
            )
        ],
    )
    check, findings = _check(paper, ctx)
    assert check.status is Status.VERIFIED
    finding = _only(findings, "paper.retracted_reference")
    assert finding.verdict is Verdict.CONTRADICTED_BY_SOURCE
    assert finding.basis is Basis.EXTERNAL_LOOKUP
    assert finding.confidence == 0.9
    assert finding.title == "[1] cites a retracted work"
    assert "retracted (notice 10.99999/jnsm.2020.0201, dated 2020-03-02)" in finding.explanation
    (anchor,) = _external(finding)
    assert anchor.status == 200
    assert anchor.quote is not None
    assert anchor.quote.endswith("retraction (notice 10.99999/jnsm.2020.0201, dated 2020-03-02)")


def test_arxiv_reference_is_verified_in_arxiv(
    make_paper: PaperFactory, ctx: EngineContext, fetcher: MockUpstreamFetcher
) -> None:
    paper = make_paper(
        ["Transformers dispense with recurrence [1]."],
        [
            (
                "[1] A. Vaswani, N. Shazeer, and I. Polosukhin, “Attention is all you need,” 2017, "
                "arXiv:1706.03762, doi:10.48550/arXiv.1706.03762."
            )
        ],
    )
    check, _ = _check(paper, ctx)
    assert check.status is Status.VERIFIED
    assert [lookup.service for lookup in check.lookups] == [Service.ARXIV]
    assert len(fetcher.calls) == 1


def _reference(raw: str, doi: str | None = None, arxiv_id: str | None = None) -> Reference:
    return Reference(
        index=1,
        label="1",
        raw=raw,
        start=0,
        end=len(raw),
        doi=doi,
        arxiv_id=arxiv_id,
        title=None,
        authors=(),
        year=None,
        kind=Kind.ARTICLE,
        query=raw,
    )


@pytest.mark.parametrize(
    ("raw", "doi", "arxiv_id", "expected"),
    [
        ("Okafor R. Gated units. 2020.", "10.99999/x.1", None, True),
        ("Okafor R. Corpus. Zenodo, 2020.", "10.5281/zenodo.1", None, False),
        ("Vaswani A. Attention. 2017.", "10.48550/arXiv.1706.03762", "1706.03762", True),
        ("王小明. 低資源機器翻譯研究. 2020.", None, None, False),
        ("山田太郎. ゲート付き回帰. 2019.", None, None, False),
    ],
)
def test_indexed(raw: str, doi: str | None, arxiv_id: str | None, expected: bool) -> None:
    assert indexed(_reference(raw, doi, arxiv_id)) is expected


def test_services_phrase() -> None:
    def lookup(service: Service) -> Lookup:
        return Lookup(service, "u", Outcome.NOT_FOUND)

    assert services_phrase([]) == "no index"
    assert services_phrase([lookup(Service.ARXIV)]) == "arXiv"
    both = [lookup(Service.CROSSREF), lookup(Service.OPENALEX), lookup(Service.CROSSREF)]
    assert services_phrase(both) == "Crossref or OpenAlex"
