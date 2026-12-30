"""A DOI or arXiv id on its own: existence, retraction and abstract through the indexes."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from hulansiao.core.errors import InputError
from hulansiao.core.models import (
    Basis,
    Finding,
    FindingTag,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.ports import FixedClock
from hulansiao.core.router import route
from hulansiao.engines.base import EngineContext
from hulansiao.engines.paper_forensics.identifier import (
    anachronism,
    identifier_findings,
    identifier_of,
    look_up,
)
from hulansiao.engines.paper_forensics.lookup import ScholarlyClient, Service
from hulansiao_testkit.pdfs import (
    HALLUCINATED_DOI,
    MOCK_BASE,
    MockUpstreamFetcher,
    scholarly_options,
)

AUDIT_DATE = date(2026, 12, 30)


def test_identifier_of_doi_and_arxiv_targets() -> None:
    doi = identifier_of(route("https://doi.org/10.99999/flrt.2021.0014"))
    assert (doi.doi, doi.arxiv_id, doi.display) == (
        "10.99999/flrt.2021.0014",
        None,
        "doi:10.99999/flrt.2021.0014",
    )
    assert doi.indexed
    arxiv_doi = identifier_of(route("10.48550/arXiv.1706.03762"))
    assert arxiv_doi.arxiv_id == "1706.03762"
    assert arxiv_doi.indexed
    arxiv = identifier_of(route("arXiv:1706.03762"))
    assert (arxiv.doi, arxiv.arxiv_id) == (None, "1706.03762")
    zenodo = identifier_of(route("10.5281/zenodo.9999999"))
    assert not zenodo.indexed
    anchor = arxiv.anchor()
    assert anchor.document == "input"
    assert anchor.quote == "arXiv:1706.03762"


def test_identifier_of_rejects_targets_without_one(tmp_path: Path) -> None:
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    with pytest.raises(InputError) as caught:
        identifier_of(route(str(pdf)))
    assert "DOI" in caught.value.hint


def _record_findings(raw: str, ctx: EngineContext) -> list[Finding]:
    client = ScholarlyClient(ctx)
    return identifier_findings(look_up(client, identifier_of(route(raw))), AUDIT_DATE)


def test_registered_doi(ctx: EngineContext, fetcher: MockUpstreamFetcher) -> None:
    (finding,) = _record_findings("10.99999/flrt.2021.0014", ctx)
    assert finding.verdict is Verdict.VERIFIED
    assert finding.basis is Basis.EXTERNAL_LOOKUP
    assert finding.title == "doi:10.99999/flrt.2021.0014 is listed in Crossref"
    assert [call.url.split("/")[3] for call in fetcher.calls] == ["crossref", "openalex"]


def test_retracted_doi(ctx: EngineContext) -> None:
    registered, retracted = _record_findings("10.99999/jnsm.2018.0107", ctx)
    assert registered.verdict is Verdict.VERIFIED
    assert retracted.verdict is Verdict.CONTRADICTED_BY_SOURCE
    assert retracted.confidence == 0.9
    assert retracted.claim.impact is ImpactTier.CORE_THESIS
    assert retracted.title == "doi:10.99999/jnsm.2018.0107 is listed as retracted"
    assert "(notice 10.99999/jnsm.2020.0201, dated 2020-03-02)" in retracted.explanation


def test_unregistered_doi(ctx: EngineContext, fetcher: MockUpstreamFetcher) -> None:
    (finding,) = _record_findings(HALLUCINATED_DOI, ctx)
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert finding.confidence == 0.95
    assert finding.confirmed
    assert finding.tags == (FindingTag.HALLUCINATED_REFERENCE,)
    assert finding.explanation.startswith(
        f"doi:{HALLUCINATED_DOI} is not found in Crossref, OpenAlex or Semantic Scholar as of "
        "2026-12-30."
    )
    first = finding.evidence[0]
    assert isinstance(first, TextSpanAnchor)
    assert first.quote == HALLUCINATED_DOI
    assert len(fetcher.calls) == 3


def test_unregistered_doi_with_an_index_down(tmp_path: Path, clock: FixedClock) -> None:
    fetcher = MockUpstreamFetcher(clock, overrides={f"{MOCK_BASE}/openalex": 503})
    ctx = EngineContext(workdir=tmp_path, clock=clock, fetcher=fetcher, options=scholarly_options())
    (finding,) = _record_findings(HALLUCINATED_DOI, ctx)
    assert finding.confidence == 0.7
    assert "OpenAlex did not answer (HTTP 503), so this is not final." in finding.explanation


def test_every_index_down_gives_no_finding(tmp_path: Path, clock: FixedClock) -> None:
    overrides = {MOCK_BASE: 503}
    fetcher = MockUpstreamFetcher(clock, overrides=overrides)
    ctx = EngineContext(workdir=tmp_path, clock=clock, fetcher=fetcher, options=scholarly_options())
    assert _record_findings(HALLUCINATED_DOI, ctx) == []


def test_datacite_doi_found_nowhere(ctx: EngineContext, fetcher: MockUpstreamFetcher) -> None:
    (finding,) = _record_findings("10.5281/zenodo.9999999", ctx)
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.confidence == 0.4
    assert "DataCite" in finding.explanation
    assert all("/crossref/" not in call.url for call in fetcher.calls)


def test_arxiv_id_found_in_arxiv(ctx: EngineContext, fetcher: MockUpstreamFetcher) -> None:
    (finding,) = _record_findings("arXiv:1706.03762v5", ctx)
    assert finding.verdict is Verdict.VERIFIED
    assert finding.title == "arXiv:1706.03762v5 is listed in arXiv"
    assert len(fetcher.calls) == 1


def test_unknown_arxiv_id(ctx: EngineContext, fetcher: MockUpstreamFetcher) -> None:
    (finding,) = _record_findings("arXiv:2301.99999", ctx)
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert finding.confidence == 0.95
    services = [call.url.split("/")[3] for call in fetcher.calls]
    assert services == ["arxiv", "semantic_scholar"]


def test_arxiv_id_from_the_future() -> None:
    identifier = identifier_of(route("arXiv:2712.00001"))
    finding = anachronism(identifier, AUDIT_DATE)
    assert finding is not None
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.confidence == 0.9
    assert finding.claim.impact is ImpactTier.CORE_THESIS
    assert "encodes 2027-12, later than the audit date 2026-12-30" in finding.explanation
    assert anachronism(identifier_of(route("arXiv:2612.00001")), AUDIT_DATE) is None


def test_look_up_skips_semantic_scholar_once_found(
    ctx: EngineContext, fetcher: MockUpstreamFetcher
) -> None:
    record = look_up(ScholarlyClient(ctx), identifier_of(route("10.99999/flrt.2021.0014")))
    assert [lookup.service for lookup in record.lookups] == [Service.CROSSREF, Service.OPENALEX]
    assert record.work is not None
    assert record.abstract is not None
