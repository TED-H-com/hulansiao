"""The paper engine end to end through AuditService, online and offline."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from hulansiao.core.errors import AuditCancelledError, InputError
from hulansiao.core.limits import Limits
from hulansiao.core.models import (
    AuditReport,
    EngineId,
    ReportLabel,
    StageStatus,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.ports import CancelToken, FixedClock, ProgressEvent
from hulansiao.core.router import route
from hulansiao.engines.adversarial import Corpus, anchor_for
from hulansiao.engines.base import EngineContext
from hulansiao.engines.paper_forensics import PaperEngine, engine
from hulansiao.engines.paper_forensics.engine import direct_pdf_link
from hulansiao.engines.pdf import PdfPages
from hulansiao.service.audit import Adapters, AuditService, engine_for
from hulansiao_testkit.pdfs import (
    FIXTURE_TITLE,
    MOCK_BASE,
    Heading,
    MockUpstreamFetcher,
    citation_fixture_paper,
    encrypted_pdf,
    image_only_pdf,
    scholarly_options,
    text_pdf,
)


@dataclass
class Events:
    """A progress sink that keeps every event."""

    events: list[ProgressEvent] = field(default_factory=list)

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)


def _service(clock: FixedClock, fetcher: MockUpstreamFetcher | None) -> AuditService:
    options = scholarly_options() if fetcher is not None else {}
    return AuditService(clock=clock, options=options, adapters=Adapters(fetcher=fetcher))


def _fixture(tmp_path: Path) -> Path:
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(citation_fixture_paper())
    return pdf


def _stages(report: AuditReport) -> dict[str, StageStatus]:
    return {stage.name: stage.status for stage in report.stages}


def test_engine_for_paper() -> None:
    assert isinstance(engine_for(EngineId.PAPER), PaperEngine)


def test_fixture_online(tmp_path: Path, clock: FixedClock, fetcher: MockUpstreamFetcher) -> None:
    events = Events()
    report = _service(clock, fetcher).audit(str(_fixture(tmp_path)), progress=events)
    assert report.engine is EngineId.PAPER
    assert report.title == FIXTURE_TITLE
    assert report.labels == (ReportLabel.HALLUCINATED_CITATIONS,)
    assert report.score.value >= 70
    detectors = Counter(f.detector for f in report.findings)
    assert detectors == {
        "paper.reference_existence": 1,
        "paper.references_found": 1,
        "paper.citation_laundering": 1,
        "paper.citation_support": 1,
        "paper.overclaim": 3,
    }
    stages = _stages(report)
    for name in ("paper.text", "paper.references", "paper.lookups", "paper.citations"):
        assert stages[name] is StageStatus.RAN
    assert report.notices[0].startswith(
        "Read 2 of 2 page(s); 3 reference(s) (bracket style), 3 of them cited in 3 sentence(s); "
    )
    assert fetcher.calls
    assert all(call.trusted for call in fetcher.calls)
    lookups = [e.fraction for e in events.events if e.stage == "paper.lookups"]
    fractions = [fraction for fraction in lookups if fraction is not None]
    assert len(fractions) == len(lookups) == 3
    assert fractions == sorted(fractions)
    assert fractions[-1] == pytest.approx(0.7)


def test_fixture_offline(tmp_path: Path, clock: FixedClock) -> None:
    report = _service(clock, None).audit(str(_fixture(tmp_path)))
    assert {f.detector for f in report.findings} == {"paper.overclaim"}
    assert report.labels == ()
    assert (
        "Reference lookups and the citation check were skipped (offline: no network access); "
        "the offline checks ran." in report.notices
    )
    stages = _stages(report)
    assert stages["paper.lookups"] is StageStatus.SKIPPED
    assert stages["paper.citations"] is StageStatus.SKIPPED
    assert stages["paper.overclaim"] is StageStatus.RAN


def test_fetcher_without_configured_indexes(
    tmp_path: Path, clock: FixedClock, fetcher: MockUpstreamFetcher
) -> None:
    service = AuditService(clock=clock, adapters=Adapters(fetcher=fetcher))
    report = service.audit(str(_fixture(tmp_path)))
    assert any("no scholarly index is configured" in notice for notice in report.notices)
    assert fetcher.calls == []


def test_rate_limited_index_blocks_the_label(tmp_path: Path, clock: FixedClock) -> None:
    fetcher = MockUpstreamFetcher(clock, overrides={f"{MOCK_BASE}/semantic_scholar": 429})
    report = _service(clock, fetcher).audit(str(_fixture(tmp_path)))
    assert report.labels == ()
    (existence,) = [f for f in report.findings if f.detector == "paper.reference_existence"]
    assert existence.confidence == 0.7
    assert any(
        notice.startswith("Some index lookups got no answer (Semantic Scholar: HTTP 429")
        for notice in report.notices
    )


def test_lookup_cap(
    tmp_path: Path,
    clock: FixedClock,
    fetcher: MockUpstreamFetcher,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine, "MAX_CHECKED", 1)
    report = _service(clock, fetcher).audit(str(_fixture(tmp_path)))
    assert (
        "Only the first 1 of 3 references were looked up; not checked: [2], [3]." in report.notices
    )


def test_material_for_the_peer_reviewer(fixture_pdf: bytes, ctx: EngineContext) -> None:
    result = PaperEngine().analyze_bytes(fixture_pdf, "paper.pdf", ctx)
    material = result.material
    assert material is not None
    assert material.persona == "peer_reviewer"
    ids = [doc.doc_id for doc in material.documents]
    assert ids[0] == "abstract"
    assert ids[-1] == "body"
    assert [i.split("-")[1] for i in ids[1:-1]] == ["2", "3"]
    assert material.documents[0].text.startswith("We introduce SparseGate")
    body = material.documents[-1].text
    assert body.startswith("1 Introduction")
    assert "References" not in body


def test_paper_without_references(tmp_path: Path, clock: FixedClock) -> None:
    pdf = tmp_path / "plain.pdf"
    pdf.write_bytes(
        text_pdf([[Heading("A Fictional Note"), "Gated units are fast. We like them."]])
    )
    report = _service(clock, None).audit(str(pdf))
    assert report.notices[0] == "Read 1 of 1 page(s); no reference list found."
    assert any(notice.startswith("No reference list") for notice in report.notices)
    assert _stages(report)["paper.references"] is StageStatus.SKIPPED


def test_encrypted_pdf(tmp_path: Path, clock: FixedClock) -> None:
    pdf = tmp_path / "locked.pdf"
    pdf.write_bytes(encrypted_pdf([["A fictional locked page."]], password="fictional"))
    report = _service(clock, None).audit(str(pdf))
    assert report.findings == ()
    assert any("is encrypted with a password" in notice for notice in report.notices)
    assert _stages(report)["paper.text"] is StageStatus.FAILED


def test_image_only_pdf(tmp_path: Path, clock: FixedClock) -> None:
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(image_only_pdf(2))
    report = _service(clock, None).audit(str(pdf))
    assert report.findings == ()
    assert any("has no text layer" in notice and "OCR" in notice for notice in report.notices)


def test_cancellation(tmp_path: Path, clock: FixedClock, fetcher: MockUpstreamFetcher) -> None:
    token = CancelToken()
    token.cancel("user")
    with pytest.raises(AuditCancelledError):
        _service(clock, fetcher).audit(str(_fixture(tmp_path)), cancel=token)
    assert fetcher.calls == []


# --------------------------------------------------------------------------- identifiers


def test_doi_target(clock: FixedClock, fetcher: MockUpstreamFetcher) -> None:
    report = _service(clock, fetcher).audit("https://doi.org/10.99999/jnsm.2018.0107")
    assert report.title == "Deterministic Gains from Synthetic Data Augmentation in Tiny Corpora"
    verdicts = sorted(f.verdict.value for f in report.findings)
    assert verdicts == [Verdict.CONTRADICTED_BY_SOURCE.value, Verdict.VERIFIED.value]
    assert report.notices[0].startswith(
        "Only the index records and abstract of doi:10.99999/jnsm.2018.0107 were checked."
    )
    assert _stages(report)["paper.lookups"] is StageStatus.RAN


def test_hallucinated_doi_target(clock: FixedClock, fetcher: MockUpstreamFetcher) -> None:
    report = _service(clock, fetcher).audit("10.99999/jnsm.2019.0312")
    assert report.labels == (ReportLabel.HALLUCINATED_CITATIONS,)
    (finding,) = report.findings
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert report.score.value == 100


def test_identifier_material_carries_the_abstract(
    ctx: EngineContext, fetcher: MockUpstreamFetcher
) -> None:
    result = PaperEngine().analyze(route("arXiv:1706.03762"), ctx)
    assert result.material is not None
    (document,) = result.material.documents
    assert "only index records" in result.review_skip_reason
    assert "dispensing with recurrence and convolutions entirely" in document.text
    assert result.title == "Attention Is All You Need"


def test_future_arxiv_id_needs_no_lookup(clock: FixedClock, fetcher: MockUpstreamFetcher) -> None:
    report = _service(clock, fetcher).audit("arXiv:2712.00001")
    (finding,) = report.findings
    assert finding.detector == "paper.arxiv_anachronism"
    assert fetcher.calls == []
    assert _stages(report)["paper.lookups"] is StageStatus.SKIPPED


def test_identifier_offline_is_an_input_error(clock: FixedClock) -> None:
    with pytest.raises(InputError) as caught:
        _service(clock, None).audit("10.99999/flrt.2021.0014")
    assert "can only be checked in scholarly indexes" in caught.value.message
    assert "--offline" in caught.value.hint


def test_arxiv_pdf_link_is_audited_in_full(clock: FixedClock) -> None:
    link = "https://arxiv.org/pdf/2105.00001"
    fetcher = MockUpstreamFetcher(clock, files={link: citation_fixture_paper()})
    assert direct_pdf_link(route(link)) == link
    assert direct_pdf_link(route("https://arxiv.org/abs/2105.00001")) is None
    report = _service(clock, fetcher).audit(link)
    assert report.title == FIXTURE_TITLE
    pdf_call = fetcher.calls[0]
    assert pdf_call.url == link
    assert pdf_call.trusted is False
    assert all(call.trusted for call in fetcher.calls[1:])


def test_pdf_url_is_fetched_untrusted(clock: FixedClock) -> None:
    link = "https://papers.example.org/fictional/sparsegate.pdf"
    fetcher = MockUpstreamFetcher(clock, files={link: citation_fixture_paper()})
    report = _service(clock, fetcher).audit(link)
    assert report.labels == (ReportLabel.HALLUCINATED_CITATIONS,)
    assert fetcher.calls[0].trusted is False
    spans = [
        anchor
        for finding in report.findings
        for anchor in finding.evidence
        if isinstance(anchor, TextSpanAnchor)
    ]
    assert spans
    assert {span.document for span in spans} == {"sparsegate.pdf"}


def test_partial_paper_abstains_on_missing_material_but_checks_local_math(
    ctx: EngineContext, fetcher: MockUpstreamFetcher
) -> None:
    pages = PdfPages(
        "sample.pdf",
        "a" * 64,
        1000,
        lines=(
            (
                "Abstract",
                "We achieve state-of-the-art results [8]. We counted 12 of 50 users (60%).",
            ),
            (),
            ("References", "[1] H. Skyvale, A fictional grain study. Fictional Letters, 2024."),
        ),
        page_count=3,
        partial_pages=(2, 3),
    )
    result = PaperEngine().analyze_pdf(pages, ctx)
    assert result.notices[0].startswith("Read 2 of 3")
    assert [f.detector for f in result.findings] == ["paper.proportion"]
    assert any("incomplete" in n for n in result.notices)
    assert result.material is None
    stages = {s.name: s.status for s in result.stages}
    assert stages["paper.overclaim"] is StageStatus.SKIPPED
    assert stages["paper.citations"] is StageStatus.SKIPPED
    assert not fetcher.calls


def test_cut_within_final_page_is_incomplete(offline_ctx: EngineContext) -> None:
    data = text_pdf(
        [
            [
                "We achieve state-of-the-art results [8].",
                Heading("References"),
                "[1] L. Daylight, Methods of growing fictional plants. Fictional Letters, 2024.",
                "[2] H. Skyvale, Growing fictional plants in spring. Fictional Letters, 2024.",
            ]
        ]
    )
    ctx = replace(offline_ctx, limits=replace(offline_ctx.limits, text_max_chars=142))
    result = PaperEngine().analyze_bytes(data, "cut.pdf", ctx)
    assert any("text limit" in n for n in result.notices)
    assert not result.findings
    assert {s.name: s.status for s in result.stages}["paper.overclaim"] is StageStatus.SKIPPED


def test_ambiguous_label_notice(offline_ctx: EngineContext) -> None:
    entries = [
        f"[{n}] M. Hillcrest, A fictional study of grain {i}. Fictional Letters, 2024."
        for i, n in enumerate((1, 2, 3, 3, 4, 5, 6))
    ]
    data = text_pdf(
        [["Our fictional study extends the result [3]."], [Heading("References"), *entries]]
    )
    result = PaperEngine().analyze_bytes(data, "labels.pdf", offline_ctx)
    assert any("[3] on page 2" in n and "unlinked" in n for n in result.notices)


def test_partial_reference_list_preserves_complete_entries(offline_ctx: EngineContext) -> None:
    pages = PdfPages(
        "study.pdf",
        "a" * 64,
        900,
        lines=(
            ("Abstract", "Our new study extends two results [1, 2]."),
            (
                "References",
                "[1] M. Hillcrest, The fictional field. arXiv:2711.00001, 2027.",
                "[2] J. Skyvale, The fictional forest. arXiv:2712.00002",
            ),
        ),
        page_count=3,
    )
    result = PaperEngine().analyze_pdf(pages, offline_ctx)
    assert [f.trace["arxiv_id"] for f in result.findings] == ["2711.00001"]
    assert any("skipped: [2]" in n for n in result.notices)
    assert len(result.stages) == len({s.name for s in result.stages})


def test_sparse_figure_page_does_not_disable_complete_bibliography(
    offline_ctx: EngineContext,
) -> None:
    pages = PdfPages(
        "study.pdf",
        "a" * 64,
        900,
        lines=(
            ("Abstract", "Our new study extends two results [1, 2]."),
            ("Figure 1",),
            ("References", "[1] M. Hillcrest, The fictional field. Fictional Letters, 2024."),
        ),
        page_count=3,
    )
    result = PaperEngine().analyze_pdf(pages, offline_ctx)
    assert [f.detector for f in result.findings] == ["paper.dangling_citation"]
    assert result.material is not None


def test_peer_review_quote_uses_physical_page_after_trimmed_abstract(
    offline_ctx: EngineContext,
) -> None:
    pages = PdfPages(
        "study.pdf",
        "a" * 64,
        500,
        page_count=3,
        lines=(
            ("Abstract", "We report our findings on fictional orchards."),
            ("Introduction", "Our first group studied the western orchard."),
            ("Results", "The eastern orchard outperformed all others."),
        ),
    )
    result = PaperEngine().analyze_pdf(pages, offline_ctx)
    assert result.material is not None
    corpus = Corpus(result.material.documents)
    for doc, quote, page in (
        ("abstract", "findings on fictional orchards", 1),
        ("body", "the western orchard", 2),
        ("body", "eastern orchard outperformed", 3),
    ):
        located = corpus.locate(quote, doc)
        assert located is not None
        anchor = anchor_for(located, {})
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.page == page
        assert located.document.text[anchor.start : anchor.end] == anchor.quote == quote


def test_cut_identifier_is_never_looked_up_or_scored(ctx: EngineContext) -> None:
    pages = PdfPages(
        "study.pdf",
        "a" * 64,
        500,
        page_count=2,
        partial_pages=(2,),
        lines=(
            ("Abstract", "Our fictional orchard study follows previous work [1, 2]."),
            (
                "References",
                "[1] H. Skyvale, A fictional grain study. Fictional Letters, 2024.",
                "[2] M. Hillcrest, The fictional field. arXiv:2712.00001",
            ),
        ),
    )
    result = PaperEngine().analyze_pdf(pages, ctx)
    assert any("skipped: [2]" in n for n in result.notices)
    assert all("2712.00001" not in str(f) for f in result.findings)
    assert not result.labels
    states = {s.name: s.status for s in result.stages}
    assert states["paper.lookups"] is StageStatus.RAN
    assert states["paper.dangling"] is states["paper.overclaim"] is StageStatus.SKIPPED


def test_cut_before_bibliography_explains_every_skipped_check(
    tmp_path: Path, clock: FixedClock
) -> None:
    path = tmp_path / "short.pdf"
    path.write_bytes(
        text_pdf(
            [
                [Heading("Abstract"), "An orchard study with a missing reference [5]. " * 4],
                [
                    Heading("References"),
                    "[1] H. Skyvale, A fictional study. Fictional Letters, 2024.",
                ],
            ]
        )
    )
    service = AuditService(clock=clock, limits=Limits(text_max_chars=100))
    report = service.audit(str(path))
    assert not report.findings
    assert "no reference list found in the extracted text" in report.notices[0]
    assert [s.name for s in report.stages if s.status is StageStatus.SKIPPED] == [
        "paper.references",
        "paper.dangling",
        "paper.lookups",
        "paper.citations",
        "paper.overclaim",
        "adversarial_llm",
    ]


def test_does_not_join_counts_across_an_unreadable_page(offline_ctx: EngineContext) -> None:
    pages = PdfPages(
        "study.pdf",
        "a" * 64,
        500,
        page_count=3,
        partial_pages=(2,),
        lines=(
            ("Abstract", "The survey found that exactly 12 of"),
            (),
            ("50 respondents (60%) provided a different answer.",),
        ),
    )
    result = PaperEngine().analyze_pdf(pages, offline_ctx)
    assert not result.findings


@pytest.mark.parametrize("section", ["abstract", "body", "exact"])
def test_bounded_peer_review_excerpt_never_certifies_a_cut_paper(
    offline_ctx: EngineContext, monkeypatch: pytest.MonkeyPatch, section: str
) -> None:
    abstract = "We examined orchard records for the past year."
    body = "Twelve teams documented three fictional orchards each."
    limit = len("Introduction\n\n" + body)
    monkeypatch.setattr(engine, "MAX_BODY_CHARS", limit)
    tail = " This sentence is outside the bounded review excerpt."
    lines = (
        "Abstract",
        abstract + (tail if section == "abstract" else ""),
        "Introduction",
        body + (tail if section == "body" else ""),
    )
    pages = PdfPages("study.pdf", "a" * 64, 500, (lines,), 1)
    result = PaperEngine().analyze_pdf(pages, offline_ctx)
    assert result.material is not None
    assert all(len(doc.text) <= limit for doc in result.material.documents)
    if section == "exact":
        assert not result.review_skip_reason
        assert len(result.material.documents[-1].text) == limit
    else:
        assert section in result.review_skip_reason
        assert any("review limit" in notice for notice in result.notices)


def test_paper_abstract_without_body_cannot_complete_double_review(
    offline_ctx: EngineContext,
) -> None:
    lines = ("Abstract", "We report a new model of fictional orchards.")
    pages = PdfPages("study.pdf", "a" * 64, 500, (lines,), 1)
    result = PaperEngine().analyze_pdf(pages, offline_ctx)
    assert "no paper body" in result.review_skip_reason


@pytest.mark.parametrize("middle", [("Figure 1",), ()], ids=["sparse", "empty"])
def test_only_a_missing_page_precludes_ai_review_with_a_complete_body(
    offline_ctx: EngineContext, middle: tuple[str, ...]
) -> None:
    lines = (
        ("Introduction", "We examined several fictional orchards."),
        middle,
        ("Results", "The fruit was counted twice after the harvest."),
    )
    pages = PdfPages("study.pdf", "a" * 64, 500, lines, 3)
    result = PaperEngine().analyze_pdf(pages, offline_ctx)
    assert result.review_skip_reason == ("" if middle else "some PDF pages had no usable text")
