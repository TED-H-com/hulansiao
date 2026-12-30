"""Sections, the abstract and sentence splitting of extracted papers."""

from __future__ import annotations

import pytest

from hulansiao.engines.base import EngineContext
from hulansiao.engines.paper_forensics.pdftext import PaperText, read_pdf
from hulansiao.engines.paper_forensics.structure import (
    abstract_span,
    section_name,
    sections,
    sentences,
)
from hulansiao_testkit.pdfs import Block, Heading, text_pdf


@pytest.mark.parametrize(
    ("heading", "name"),
    [
        ("3.1 Related Works:", "related work"),
        ("IV. Conclusions", "conclusion"),
        ("參考文獻", "references"),
        ("Appendix B: Proofs", "appendix"),
        ("2  Methodology", "method"),
        ("Acknowledgements", "acknowledgments"),
    ],
)
def test_section_name(heading: str, name: str) -> None:
    assert section_name(heading) == name


def test_fixture_sections_and_abstract(fixture_paper: PaperText) -> None:
    found = sections(fixture_paper)
    assert [s.name for s in found] == ["abstract", "introduction", "results", "references"]
    span = abstract_span(fixture_paper, found)
    assert span is not None
    abstract = fixture_paper.flat[span[0] : span[1]].strip()
    assert abstract.startswith("We introduce SparseGate")
    assert abstract.endswith("outperforms attention-only models.")


def test_inline_abstract_label(offline_ctx: EngineContext) -> None:
    page: list[Block] = [
        "A Fictional Paper Without An Abstract Heading",
        "Abstract—We measure how gated units behave on tiny corpora.",
        Heading("1 Introduction"),
        "Gated units are common.",
    ]
    paper = read_pdf(text_pdf([page], wrap=200), "p.pdf", offline_ctx)
    span = abstract_span(paper, sections(paper))
    assert span is not None
    assert paper.flat[span[0] : span[1]].strip() == (
        "We measure how gated units behave on tiny corpora."
    )


def test_no_abstract(offline_ctx: EngineContext) -> None:
    paper = read_pdf(text_pdf([["Only a body sentence here."]]), "p.pdf", offline_ctx)
    assert abstract_span(paper, sections(paper)) is None


def test_sentences_merge_abbreviations_and_skip_headings(offline_ctx: EngineContext) -> None:
    page: list[Block] = [
        Heading("1 Introduction"),
        (
            "Lindqvist et al. (2019) report gains on four corpora. As Fig. 3 shows, the gains "
            "shrink with more data, e.g. on the largest corpus. A second sentence follows."
        ),
    ]
    paper = read_pdf(text_pdf([page], wrap=200), "p.pdf", offline_ctx)
    texts = [s.text for s in sentences(paper)]
    assert texts == [
        "Lindqvist et al. (2019) report gains on four corpora.",
        "As Fig. 3 shows, the gains shrink with more data, e.g. on the largest corpus.",
        "A second sentence follows.",
    ]


def test_semicolons_inside_brackets_do_not_end_a_sentence(offline_ctx: EngineContext) -> None:
    page = [
        (
            "Gated units help (Okafor, 2020; Quennell, 2021) and so do gates [1; 3]. "
            "Training is fast; inference is slower."
        )
    ]
    paper = read_pdf(text_pdf([page], wrap=200), "p.pdf", offline_ctx)
    texts = [s.text for s in sentences(paper)]
    assert texts == [
        "Gated units help (Okafor, 2020; Quennell, 2021) and so do gates [1; 3].",
        "Training is fast;",
        "inference is slower.",
    ]


def test_sentence_offsets_are_absolute(fixture_paper: PaperText) -> None:
    start = fixture_paper.flat.index("2 Results")
    for sentence in sentences(fixture_paper, start):
        assert fixture_paper.flat[sentence.start : sentence.end] == sentence.text
        assert sentence.start >= start
