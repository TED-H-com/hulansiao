"""Scholarly index lookups through ctx.fetcher against the Local Mock Upstream."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from hulansiao.core.errors import AuditCancelledError, NetworkError
from hulansiao.core.options import CONTACT_EMAIL
from hulansiao.core.ports import CancelToken, FetchResult, FixedClock
from hulansiao.engines.base import EngineContext
from hulansiao.engines.paper_forensics import lookup
from hulansiao.engines.paper_forensics.lookup import (
    Outcome,
    ScholarlyClient,
    Service,
    base_arxiv_id,
    is_datacite,
)
from hulansiao.engines.paper_forensics.matching import TITLE_ABSENT, title_similarity
from hulansiao_testkit.pdfs import AUDIT_TIME, MOCK_BASE, MockUpstreamFetcher, scholarly_options

FICTIONAL_DOI = "10.99999/flrt.2021.0014"
RETRACTED_DOI = "10.99999/jnsm.2018.0107"
UNKNOWN_DOI = "10.99999/jnsm.2019.0312"


def _client(
    tmp_path: Path,
    fetcher: object,
    options: Mapping[str, str] | None = None,
    cancel: CancelToken | None = None,
) -> ScholarlyClient:
    ctx = EngineContext(
        workdir=tmp_path,
        clock=FixedClock(AUDIT_TIME),
        fetcher=fetcher,  # type: ignore[arg-type]
        options=dict(scholarly_options() if options is None else options),
        cancel=cancel or CancelToken(),
    )
    return ScholarlyClient(ctx)


@pytest.fixture
def client(ctx: EngineContext) -> ScholarlyClient:
    return ScholarlyClient(ctx)


@pytest.mark.parametrize("service", [Service.CROSSREF, Service.OPENALEX, Service.SEMANTIC_SCHOLAR])
def test_doi_found(client: ScholarlyClient, fetcher: MockUpstreamFetcher, service: Service) -> None:
    found = client.doi(service, FICTIONAL_DOI)
    assert found.outcome is Outcome.FOUND
    assert found.status == 200
    assert found.retrieved_at is not None
    (work,) = found.works
    assert work.service is service
    assert work.title == "Gated Recurrent Units Remain Competitive on Small Translation Corpora"
    assert work.year == 2021
    assert work.doi == FICTIONAL_DOI
    assert work.abstract is not None
    assert work.abstract.startswith("We compare gated recurrent units")
    assert any("Marrowfield" in name for name in work.authors)
    assert found.url.startswith(f"{MOCK_BASE}/{service.value}/")
    (call,) = fetcher.calls
    assert call.trusted is True
    assert call.headers == {"User-Agent": "hulansiao-tests"}


@pytest.mark.parametrize("service", [Service.CROSSREF, Service.OPENALEX, Service.SEMANTIC_SCHOLAR])
def test_unknown_doi_is_not_found(client: ScholarlyClient, service: Service) -> None:
    missing = client.doi(service, UNKNOWN_DOI)
    assert missing.outcome is Outcome.NOT_FOUND
    assert missing.status == 404
    assert missing.answered
    anchor = missing.anchor()
    assert anchor.status == 404
    assert anchor.source == service.value
    assert anchor.url == missing.url


def test_retraction_is_read_from_crossref_and_openalex(client: ScholarlyClient) -> None:
    crossref = client.doi(Service.CROSSREF, RETRACTED_DOI).works[0]
    assert crossref.retraction is not None
    assert crossref.retraction.kind == "retraction"
    assert crossref.retraction.notice_doi == "10.99999/jnsm.2020.0201"
    assert crossref.retraction.date == "2020-03-02"
    openalex = client.doi(Service.OPENALEX, RETRACTED_DOI).works[0]
    assert openalex.retraction is not None
    fine = client.doi(Service.CROSSREF, FICTIONAL_DOI).works[0]
    assert fine.retraction is None


def test_identifiers_are_encoded_into_the_configured_host(
    client: ScholarlyClient, fetcher: MockUpstreamFetcher
) -> None:
    client.doi(Service.CROSSREF, "10.99999/a b?host=elsewhere#x")
    assert fetcher.calls[-1].url == (
        f"{MOCK_BASE}/crossref/works/10.99999/a%20b%3Fhost%3Delsewhere%23x"
    )


def test_dot_segments_in_a_doi_are_refused(
    client: ScholarlyClient, fetcher: MockUpstreamFetcher
) -> None:
    refused = client.doi(Service.CROSSREF, "10.99999/../../admin")
    assert refused.outcome is Outcome.INCONCLUSIVE
    assert refused.reason == "malformed DOI"
    assert fetcher.calls == []


def test_lookups_are_memoised(client: ScholarlyClient, fetcher: MockUpstreamFetcher) -> None:
    first = client.doi(Service.OPENALEX, FICTIONAL_DOI)
    second = client.doi(Service.OPENALEX, FICTIONAL_DOI)
    assert first is second
    assert len(fetcher.calls) == 1
    assert client.requests == 1


def test_searches_find_the_fictional_work(client: ScholarlyClient) -> None:
    title = "Gated recurrent units remain competitive on small translation corpora"
    entry = f"I. Marrowfield and T. Quennell, “{title},” Fictional Workshop, 2021."
    for service in (Service.CROSSREF, Service.OPENALEX, Service.SEMANTIC_SCHOLAR):
        found = client.search(service, title=title, bibliographic=entry)
        assert found.outcome is Outcome.FOUND, service
        assert any(work.doi == FICTIONAL_DOI for work in found.works), service


def test_search_for_an_unknown_title_finds_only_loose_hits(client: ScholarlyClient) -> None:
    title = "Recurrent attention is necessary for long-range sequence transduction"
    for service in (Service.CROSSREF, Service.OPENALEX, Service.SEMANTIC_SCHOLAR):
        answer = client.search(service, title=title, bibliographic=title)
        assert answer.answered, service
        assert all(title_similarity(title, work.title) < TITLE_ABSENT for work in answer.works), (
            service
        )


def test_arxiv_batch(client: ScholarlyClient, fetcher: MockUpstreamFetcher) -> None:
    found = client.arxiv(["1706.03762", "1706.03762v5", "2301.99999"])
    assert len(fetcher.calls) == 1
    assert fetcher.calls[0].params["id_list"] == "1706.03762,1706.03762v5,2301.99999"
    known = found["1706.03762"]
    assert known.outcome is Outcome.FOUND
    work = known.works[0]
    assert work.title == "Attention Is All You Need"
    assert work.arxiv_id == "1706.03762"
    assert work.abstract is not None
    assert "dispensing with recurrence and convolutions entirely" in work.abstract
    assert work.landing_url is not None
    assert work.landing_url.startswith("https://arxiv.org/abs/1706.03762")
    assert found["1706.03762v5"].outcome is Outcome.FOUND
    assert found["2301.99999"].outcome is Outcome.NOT_FOUND


def test_arxiv_malformed_id_is_rejected_by_arxiv(client: ScholarlyClient) -> None:
    rejected = client.arxiv(["not-an-id"])["not-an-id"]
    assert rejected.outcome is Outcome.NOT_FOUND
    assert rejected.status == 400
    assert "malformed" in rejected.reason


def test_arxiv_batches_are_split(
    client: ScholarlyClient, fetcher: MockUpstreamFetcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lookup, "ARXIV_BATCH", 2)
    client.arxiv(["1706.03762", "2301.99998", "2301.99999"])
    assert [call.params["id_list"] for call in fetcher.calls] == [
        "1706.03762,2301.99998",
        "2301.99999",
    ]


def test_semantic_scholar_resolves_arxiv_ids(client: ScholarlyClient) -> None:
    found = client.semantic_scholar_arxiv("1706.03762v5")
    assert found.outcome is Outcome.FOUND
    assert found.works[0].arxiv_id == "1706.03762"
    assert "ARXIV:1706.03762" in found.url
    malformed = client.semantic_scholar_arxiv("../1706")
    assert malformed.outcome is Outcome.INCONCLUSIVE


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (404, Outcome.NOT_FOUND),
        (410, Outcome.NOT_FOUND),
        (429, Outcome.INCONCLUSIVE),
        (500, Outcome.INCONCLUSIVE),
        (503, Outcome.INCONCLUSIVE),
        (403, Outcome.INCONCLUSIVE),
        (400, Outcome.INCONCLUSIVE),
    ],
)
def test_status_mapping(tmp_path: Path, clock: FixedClock, status: int, outcome: Outcome) -> None:
    fetcher = MockUpstreamFetcher(clock, overrides={f"{MOCK_BASE}/crossref": status})
    client = _client(tmp_path, fetcher)
    answer = client.doi(Service.CROSSREF, FICTIONAL_DOI)
    assert answer.outcome is outcome
    assert answer.status == status
    if outcome is Outcome.INCONCLUSIVE:
        assert answer.reason == f"HTTP {status}"
        assert client.gaps() == {Service.CROSSREF: [f"HTTP {status}"]}
    else:
        assert client.gaps() == {}


def test_unreadable_body_is_inconclusive(tmp_path: Path, clock: FixedClock) -> None:
    fetcher = MockUpstreamFetcher(clock, overrides={f"{MOCK_BASE}/openalex": 200})
    answer = _client(tmp_path, fetcher).doi(Service.OPENALEX, FICTIONAL_DOI)
    assert answer.outcome is Outcome.INCONCLUSIVE
    assert answer.reason == "unreadable OpenAlex response (JSONDecodeError)"


def test_breaker_skips_a_failing_service(tmp_path: Path, clock: FixedClock) -> None:
    fetcher = MockUpstreamFetcher(clock, overrides={f"{MOCK_BASE}/semantic_scholar": 429})
    client = _client(tmp_path, fetcher)
    for n in range(lookup.MAX_FAILURES + 2):
        answer = client.doi(Service.SEMANTIC_SCHOLAR, f"10.99999/x.{n}")
        assert answer.outcome is Outcome.INCONCLUSIVE
    assert len(fetcher.calls) == lookup.MAX_FAILURES
    assert client.gaps()[Service.SEMANTIC_SCHOLAR] == [
        "HTTP 429",
        "skipped after 3 failed requests to Semantic Scholar",
    ]
    assert client.doi(Service.CROSSREF, FICTIONAL_DOI).outcome is Outcome.FOUND


def test_request_budget(
    client: ScholarlyClient, fetcher: MockUpstreamFetcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lookup, "MAX_REQUESTS", 1)
    assert client.doi(Service.CROSSREF, FICTIONAL_DOI).answered
    over = client.doi(Service.OPENALEX, FICTIONAL_DOI)
    assert over.outcome is Outcome.INCONCLUSIVE
    assert over.reason == "request budget of 1 lookups reached"
    assert len(fetcher.calls) == 1


def test_unconfigured_services_are_never_called(
    tmp_path: Path, fetcher: MockUpstreamFetcher
) -> None:
    client = _client(tmp_path, fetcher, scholarly_options(services=("openalex",)))
    assert client.services == (Service.OPENALEX,)
    assert client.has(Service.OPENALEX)
    assert not client.has(Service.CROSSREF)
    skipped = client.doi(Service.CROSSREF, FICTIONAL_DOI)
    assert skipped.outcome is Outcome.INCONCLUSIVE
    assert skipped.reason == "not configured"
    assert fetcher.calls == []


def test_no_fetcher_means_no_services(tmp_path: Path) -> None:
    client = _client(tmp_path, None)
    assert client.services == ()


def test_contact_email_goes_only_into_the_user_agent(
    tmp_path: Path, fetcher: MockUpstreamFetcher
) -> None:
    options = {**scholarly_options(), CONTACT_EMAIL: "lab@example.org"}
    client = _client(tmp_path, fetcher, options)
    found = client.doi(Service.CROSSREF, FICTIONAL_DOI)
    call = fetcher.calls[-1]
    assert call.headers["User-Agent"] == "hulansiao-tests (mailto:lab@example.org)"
    assert "example.org" not in call.url
    assert "example.org" not in found.url
    assert all("example.org" not in value for value in call.params.values())


def test_invalid_contact_email_is_not_sent(tmp_path: Path, fetcher: MockUpstreamFetcher) -> None:
    options = {**scholarly_options(), CONTACT_EMAIL: "not an address"}
    _client(tmp_path, fetcher, options).doi(Service.CROSSREF, FICTIONAL_DOI)
    assert fetcher.calls[-1].headers["User-Agent"] == "hulansiao-tests"


@dataclass
class RaisingFetcher:
    """A fetcher whose every request fails with the given error."""

    error: Exception
    calls: list[str] = field(default_factory=list)

    def get(self, url: str, **_: object) -> FetchResult:
        self.calls.append(url)
        raise self.error

    def post(self, url: str, **_: object) -> FetchResult:
        self.calls.append(url)
        raise self.error


def test_network_errors_are_inconclusive(tmp_path: Path) -> None:
    fetcher = RaisingFetcher(NetworkError("connection reset by the fictional peer"))
    client = _client(tmp_path, fetcher)
    answer = client.doi(Service.CROSSREF, FICTIONAL_DOI)
    assert answer.outcome is Outcome.INCONCLUSIVE
    assert answer.reason == "NetworkError: connection reset by the fictional peer"
    assert answer.status is None


def test_cancellation_propagates(tmp_path: Path, fetcher: MockUpstreamFetcher) -> None:
    raising = RaisingFetcher(AuditCancelledError("audit cancelled: user"))
    with pytest.raises(AuditCancelledError):
        _client(tmp_path, raising).doi(Service.CROSSREF, FICTIONAL_DOI)
    token = CancelToken()
    token.cancel("user")
    with pytest.raises(AuditCancelledError):
        _client(tmp_path, fetcher, cancel=token).doi(Service.CROSSREF, FICTIONAL_DOI)
    assert fetcher.calls == []


def test_helpers() -> None:
    assert is_datacite("10.48550/arXiv.1706.03762")
    assert is_datacite("10.5281/zenodo.1234567")
    assert not is_datacite(FICTIONAL_DOI)
    assert base_arxiv_id("1706.03762v5") == "1706.03762"
    assert base_arxiv_id("hep-th/9901001v2") == "hep-th/9901001"
