"""PDF pitch deck classification, readable coverage and exact page anchors."""

from datetime import date
from pathlib import Path

import pytest

from hulansiao.core.models import TextSpanAnchor
from hulansiao.engines.adversarial import Corpus, anchor_for
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics.benchmark import benchmark_findings
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao.engines.pptx_forensics.pagination import pagination_findings
from hulansiao.engines.pptx_forensics.pdf import NoReadableTextError, is_pdf_deck, read_pdf_deck
from hulansiao.engines.pptx_forensics.windows import short_sample_findings, window_findings
from hulansiao_testkit.pdfs import text_pdf

TODAY = date(2026, 12, 30)


def test_pdf_multiline_evidence_reproduces_the_original_text() -> None:
    lines = ("營運簡報", "毛利率（1–7 月）", "38.6%", "銷售概況", "190 萬", "2–8 月營收")
    pdf = read_pdf_deck(PdfPages("pitch.pdf", "a" * 64, 300, lines=(lines,), page_count=1))
    facts = extract_facts(pdf.deck, today=TODAY)
    (finding,) = window_findings(pdf.deck, facts)
    evidence = pdf.locate(finding).evidence
    assert [a.quote for a in evidence if isinstance(a, TextSpanAnchor)] == [
        "毛利率（1–7 月）\n38.6%",
        "190 萬\n2–8 月營收",
    ]
    for anchor in evidence:
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.page == 1
        assert "\n".join(lines)[anchor.start : anchor.end] == anchor.quote


def _pages(*lines: tuple[str, ...]) -> PdfPages:
    return PdfPages("pitch.pdf", "b" * 64, 450, lines=lines, page_count=len(lines))


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (("藍谷烘焙 投資簡報", "摘要", "年度計畫"), True),
        (("商業說明", "展店目標 18 間", "月營收成長 16%"), True),
        (("Abstract", "We study use of funds by 50 firms.", "References"), False),
        (("Abstract: Quarterly revenue growth in 2024.", "References"), False),
        (("Funding and growth", "Revenue target $4 million", "References"), True),
        (("Methods", "A glossary for measuring 2 types of revenue.", "Bibliography"), False),
        (("No figures",), False),
    ],
)
def test_presentation_or_paper(lines: tuple[str, ...], expected: bool) -> None:
    assert is_pdf_deck(_pages(lines)) is expected


@pytest.mark.parametrize("label", ["{}", "{} / 20", "Page {}"])
def test_a_numbering_jump_at_the_end_has_exact_anchors(label: str) -> None:
    pages = _pages(*[("Operating plan", label.format(n)) for n in [*range(1, 16), 20]])
    pdf = read_pdf_deck(pages)
    (gap,) = pagination_findings(pdf.deck)
    cited = pdf.locate(gap)
    assert cited.trace["missing_pages"] == [16, 17, 18, 19]
    assert cited.claim.anchors == cited.evidence[:1]
    for anchor in cited.evidence:
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.page in (15, 16)
        assert anchor.quote == "\n".join(pages.lines[anchor.page - 1])[anchor.start : anchor.end]


def test_counts_at_the_edges_are_not_page_numbers() -> None:
    pages = _pages(*[("Customers", str(n)) for n in [10, 11, 17, 18]])
    pdf = read_pdf_deck(pages)
    assert not pagination_findings(pdf.deck)
    assert all(slide.printed_number is None for slide in pdf.deck.slides)


def test_page_labels_are_not_readable_content(tmp_path: Path) -> None:
    offline_ctx = EngineContext(workdir=tmp_path)
    engine = PptxEngine()
    with pytest.raises(NoReadableTextError):
        engine.analyze_bytes(text_pdf([["Page 1"], ["Page 2"]]), "scan.pdf", offline_ctx)
    result = engine.analyze_bytes(
        text_pdf([["Investor presentation", "Page 1"], ["Page 2"]]), "partial.pdf", offline_ctx
    )
    assert any("1 of 2 PDF pages" in n for n in result.notices)
    assert any("OCR" in n for n in result.notices)


def test_flattened_table_references_a_model_on_another_page() -> None:
    pages = _pages(
        ("門市經營概況", "春露茶屋|雪溪", "月營收約 80 萬"),
        ("展店", "門店 經營模式 月營收目標", "月谷分店 春露茶屋雪溪店模式 200 萬元"),
    )
    pdf = read_pdf_deck(pages)
    (model,) = benchmark_findings(pdf.deck, extract_facts(pdf.deck, today=TODAY))
    finding = pdf.locate(model)
    assert finding.trace["ratio"] == 2.5
    for a in (*finding.claim.anchors, *finding.evidence):
        assert isinstance(a, TextSpanAnchor)
        assert a.page is not None
        assert a.quote == "\n".join(pages.lines[a.page - 1])[a.start : a.end]


@pytest.mark.parametrize(
    ("extra", "amount", "flagged"),
    [
        ((), "1,440", True),
        ((), "2,340", False),
        (("其他門店",), "1,440", False),
    ],
)
def test_annualization_across_consecutive_lines(
    extra: tuple[str, ...], amount: str, flagged: bool
) -> None:
    pages = _pages(("營收", "開幕首月營收 120 萬元", *extra, f"年化營收 {amount} 萬元"))
    pdf = read_pdf_deck(pages)
    findings = short_sample_findings(pdf.deck, extract_facts(pdf.deck, today=TODAY))
    assert bool(findings) is flagged


def test_llm_quotes_pdf_pages_and_cannot_quote_derived_facts(tmp_path: Path) -> None:
    quote = "Revenue rose to $500 million"
    pages = _pages(("Page 1", "Investor presentation"), ("Page 2", quote))
    result = PptxEngine().analyze_pdf(pages, EngineContext(workdir=tmp_path))
    assert result.material is not None
    docs = result.material.documents
    corpus = Corpus(docs)
    facts = next(doc for doc in docs if doc.doc_id == "facts")
    assert not facts.quotable
    assert corpus.locate(facts.text[:60], "facts") is None
    located = corpus.locate(quote, "page-2")
    assert located is not None
    anchor = anchor_for(located, {})
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.page == 2
    assert "\n".join(pages.lines[1])[anchor.start : anchor.end] == anchor.quote == quote
