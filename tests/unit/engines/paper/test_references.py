"""Reference lists: finding them, splitting entries, and reading identifiers, titles, authors."""

from __future__ import annotations

import pytest

from hulansiao.engines.paper_forensics.pdftext import PaperText
from hulansiao.engines.paper_forensics.references import (
    Kind,
    Style,
    clean_doi,
    extract_arxiv,
    extract_doi,
    extract_title,
    extract_year,
    find_reference_list,
    repair_identifiers,
    surnames,
)
from hulansiao.engines.paper_forensics.structure import sections
from hulansiao_testkit.pdfs import HALLUCINATED_DOI, PaperFactory


def test_fixture_reference_list(fixture_paper: PaperText) -> None:
    found = find_reference_list(fixture_paper, sections(fixture_paper))
    assert found is not None
    assert found.style is Style.BRACKET
    refs = found.references
    assert [r.label for r in refs] == ["1", "2", "3"]
    assert [r.display for r in refs] == ["[1]", "[2]", "[3]"]
    first, second, third = refs
    assert first.doi == HALLUCINATED_DOI
    assert first.title == "Recurrent attention is necessary for long-range sequence transduction"
    assert first.authors == ("Lindqvist", "Okafor")
    assert first.year == 2019
    assert second.arxiv_id == "1706.03762"
    assert second.title == "Attention is all you need"
    assert second.authors[0] == "Vaswani"
    assert len(second.authors) == 8
    assert third.doi == "10.99999/flrt.2021.0014"
    assert third.kind is Kind.ARTICLE
    assert fixture_paper.page_at(first.start) == 2
    assert fixture_paper.flat[first.start : first.end].startswith("[1] M. Lindqvist")


def test_numbered_entries(make_paper: PaperFactory) -> None:
    paper = make_paper(
        [],
        [
            (
                "1. Okafor, R., & Lindqvist, M. (2020). Sparse gating for neural sequence models. "
                "Journal of Fictional Machine Learning, 4(2), 101-120. "
                "https://doi.org/10.99999/jfml.2020.0042"
            ),
            (
                "2. Brannigan, T. (2018). Low-resource translation: A survey of methods. "
                "Fictional Press."
            ),
            (
                "3. Quennell, T. 2021. Recurrent Models Revisited for Tiny Corpora. In Proceedings "
                "of the Fictional Conference on Language, 33-41."
            ),
        ],
    )
    found = find_reference_list(paper, sections(paper))
    assert found is not None
    assert found.style is Style.NUMBERED
    one, two, three = found.references
    assert one.doi == "10.99999/jfml.2020.0042"
    assert one.title == "Sparse gating for neural sequence models"
    assert one.authors == ("Okafor", "Lindqvist")
    assert two.kind is Kind.BOOK
    assert two.title == "Low-resource translation: A survey of methods"
    assert three.title == "Recurrent Models Revisited for Tiny Corpora"
    assert three.year == 2021


def test_author_year_entries(make_paper: PaperFactory) -> None:
    paper = make_paper(
        [],
        [
            (
                "Okafor, R., & Lindqvist, M. (2020). Sparse gating for neural sequence models. "
                "Journal of Fictional Machine Learning, 4(2), 101-120. doi:10.99999/jfml.2020.0042."
            ),
            (
                "Quennell, T., van der Berg, A., and Smith, J. (2021a). Recurrent models revisited "
                "for tiny corpora. arXiv preprint arXiv:2104.01234."
            ),
            (
                "Quennell, T. (2021b). Gated units in practice. Fictional Workshop on Units, "
                "pages 1-9."
            ),
            (
                "Fictional Toolkit Team (2022). SparseGate toolkit, version 2.1. "
                "https://example.org/sparsegate."
            ),
        ],
        heading="Bibliography",
    )
    found = find_reference_list(paper, sections(paper))
    assert found is not None
    assert found.style is Style.AUTHOR_YEAR
    refs = found.references
    assert len(refs) == 4
    assert refs[0].doi == "10.99999/jfml.2020.0042"
    assert refs[1].arxiv_id == "2104.01234"
    assert refs[1].authors == ("Quennell", "van der Berg", "Smith")
    assert refs[2].title == "Gated units in practice"
    assert refs[3].kind is Kind.SOFTWARE
    assert all(ref.label is None for ref in refs)
    assert refs[0].display == "reference 1"


def test_no_reference_section(make_paper: PaperFactory) -> None:
    paper = make_paper(["A body sentence without any reference list."])
    assert find_reference_list(paper, sections(paper)) is None


@pytest.mark.parametrize(
    ("text", "doi"),
    [
        (f"doi:{HALLUCINATED_DOI}.", HALLUCINATED_DOI),
        ("https://doi.org/10.99999/flrt.2021.0014).", "10.99999/flrt.2021.0014"),
        ("DOI 10.1016/S0140-6736(20)30183-5.", "10.1016/S0140-6736(20)30183-5"),
        ("see <10.99999/sk.2020.kks>", "10.99999/sk.2020.kks"),
        ("no identifier here", None),
    ],
)
def test_extract_doi(text: str, doi: str | None) -> None:
    assert extract_doi(text) == doi


def test_clean_doi_strips_unbalanced_brackets() -> None:
    assert clean_doi("10.99999/abc(1)2).") == "10.99999/abc(1)2"
    assert clean_doi("10.99999/x]") == "10.99999/x"


@pytest.mark.parametrize(
    ("text", "arxiv_id"),
    [
        ("arXiv:1706.03762v5", "1706.03762"),
        ("arXiv preprint arXiv:1810.04805, 2018.", "1810.04805"),
        ("https://arxiv.org/abs/hep-th/9901001v2", "hep-th/9901001"),
        ("CoRR, abs/1512.03385, 2015.", "1512.03385"),
        ("doi:10.48550/arXiv.2203.02155", "2203.02155"),
        ("arXiv: 2104. 01234", "2104.01234"),
        ("published 2019 in a journal", None),
    ],
)
def test_extract_arxiv(text: str, arxiv_id: str | None) -> None:
    assert extract_arxiv(text) == arxiv_id


def test_identifiers_broken_across_lines_are_rejoined() -> None:
    text = "doi:10.99999/jnsm.\n2019.0312 and arXiv:1706.\n03762 and https://example.org/a/\nb"
    repaired = repair_identifiers(text)
    assert "10.99999/jnsm.2019.0312" in repaired
    assert "arXiv:1706.03762" in repaired
    assert "https://example.org/a/b" in repaired


@pytest.mark.parametrize(
    ("text", "year"),
    [
        ("Okafor, R. (2020a). Title words here.", 2020),
        ("A. Author, Title, Venue, 2017, pp. 1-9.", 2017),
        ("A. Author, Title, Venue 12(2019), 3-9, 2018.", 2019),
        ("A. Author, Title, Venue, pp. 1999-2004.", None),
    ],
)
def test_extract_year(text: str, year: int | None) -> None:
    assert extract_year(text) == year


@pytest.mark.parametrize(
    ("text", "title"),
    [
        (
            "I. Marrowfield, “A study of gated recurrence,” Fictional Letters, 2016.",
            "A study of gated recurrence",
        ),
        (
            "Okafor, R. (2020). Sparse gating for sequence models. J. Fict. ML, 4.",
            "Sparse gating for sequence models",
        ),
        (
            "Quennell, T. 2021. Recurrent Models Revisited. In Proc. of FCL.",
            "Recurrent Models Revisited",
        ),
        (
            "Marrowfield I, Quennell T: Gated units for tiny corpora. Fict. Lett. 2016.",
            "Gated units for tiny corpora",
        ),
        ("Proceedings of the Fictional Workshop, 2019.", None),
    ],
)
def test_extract_title(text: str, title: str | None) -> None:
    assert extract_title(text)[0] == title


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("A. Vaswani, N. Shazeer, and I. Polosukhin", ("Vaswani", "Shazeer", "Polosukhin")),
        ("Okafor, R., & Lindqvist, M.", ("Okafor", "Lindqvist")),
        ("Marrowfield IA, Quennell T", ("Marrowfield", "Quennell")),
        ("Lindqvist, M. et al.", ("Lindqvist",)),
        ("A. van der Berg and J. de Vries", ("van der Berg", "de Vries")),
    ],
)
def test_surnames(text: str, names: tuple[str, ...]) -> None:
    assert surnames(text) == names
