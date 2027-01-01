"""In-text citation markers, the references they resolve to, and the claims they support."""

from __future__ import annotations

import pytest

from hulansiao.core.text import Sentence
from hulansiao.engines.paper_forensics.citations import (
    Citation,
    CitationIndex,
    Dangling,
    Marker,
    claim_text,
    numeric_labels,
    strip_markers,
)
from hulansiao.engines.paper_forensics.engine import layout
from hulansiao.engines.paper_forensics.pdftext import PaperText
from hulansiao.engines.paper_forensics.references import ReferenceList, find_reference_list
from hulansiao.engines.paper_forensics.structure import sections
from hulansiao_testkit.pdfs import LAUNDERING_SENTENCE, PaperFactory

AUTHOR_YEAR_REFERENCES = (
    (
        "Lindqvist, M., & Okafor, R. (2019). Recurrent attention for long sequences. Journal of "
        "Fictional Sequence Modeling, 12(3), 211-229."
    ),
    "Quennell, T. (2021a). Gated units in practice. Fictional Workshop on Units, 1-9.",
    "Quennell, T. (2021b). Gated units revisited. Fictional Workshop on Units, 10-19.",
    "van der Berg, A. (2020). Tiny corpora for translation. Fictional Letters, 2, 1-5.",
)


def _reference_list(paper: PaperText) -> ReferenceList:
    found = find_reference_list(paper, sections(paper))
    assert found is not None
    return found


def _cite(paper: PaperText) -> tuple[list[Citation], list[Dangling]]:
    """Citations in the body sentences, the way the engine collects them."""
    return CitationIndex(_reference_list(paper)).cite(layout(paper).body)


@pytest.mark.parametrize(
    ("inner", "labels"),
    [
        ("3", [3]),
        ("1, 3-5", [1, 3, 4, 5]),
        ("2;7", [2, 7]),
        ("4–6", [4, 5, 6]),
        ("5-3", None),
        ("1-99", None),
    ],
)
def test_numeric_labels(inner: str, labels: list[int] | None) -> None:
    assert numeric_labels(inner) == labels


def test_fixture_citations(fixture_paper: PaperText) -> None:
    citations, dangling = _cite(fixture_paper)
    assert dangling == []
    by_reference = {c.reference: c for c in citations}
    assert sorted(by_reference) == [1, 2, 3]
    laundering = by_reference[2]
    assert laundering.marker == "[2]"
    assert laundering.sentence.text == LAUNDERING_SENTENCE
    assert laundering.claim == (
        "Transformer models rely on recurrence and convolutions to capture long-range dependencies"
    )
    assert laundering.cites == 1
    assert fixture_paper.page_at(laundering.sentence.start) == 1
    assert by_reference[1].claim.startswith("Recurrent attention has been shown")


def test_groups_ranges_and_dangling_labels(make_paper: PaperFactory) -> None:
    paper = make_paper(
        [
            (
                "Gated units are widely used in recurrent translation systems [1], [2]. "
                "Earlier surveys cover the field in depth [1-3]. "
                "A missing source is cited here [7]."
            )
        ],
        [
            "[1] I. Marrowfield, “A study of gated recurrence,” Fictional Letters, 2016.",
            "[2] T. Quennell, “Gated units in practice,” Fictional Workshop on Units, 2021.",
            "[3] R. Okafor, “Sparse gating for sequence models,” J. Fict. ML, 2020.",
        ],
    )
    citations, dangling = _cite(paper)
    grouped = [c for c in citations if c.marker == "[1] [2]"]
    assert [c.reference for c in grouped] == [1, 2]
    assert all(c.cites == 2 for c in grouped)
    ranged = [c for c in citations if c.marker == "[1-3]"]
    assert [c.reference for c in ranged] == [1, 2, 3]
    assert [(d.label, d.marker) for d in dangling] == [(7, "[7]")]
    assert dangling[0].sentence.text == "A missing source is cited here [7]."


def test_claim_is_the_clause_before_the_marker(make_paper: PaperFactory) -> None:
    paper = make_paper(
        [
            (
                "Gated units train quickly on small corpora [1], while attention models need far "
                "more parallel data to converge [2]. Both hold [1]."
            )
        ],
        [
            "[1] I. Marrowfield, “A study of gated recurrence,” Fictional Letters, 2016.",
            "[2] T. Quennell, “Gated units in practice,” Fictional Workshop on Units, 2021.",
        ],
    )
    citations, _ = _cite(paper)
    claims = [(c.reference, c.claim) for c in citations]
    assert claims == [
        (1, "Gated units train quickly on small corpora"),
        (2, "attention models need far more parallel data to converge"),
        (1, "Both hold."),
    ]


def test_author_year_markers(make_paper: PaperFactory) -> None:
    paper = make_paper(
        [
            (
                "Recurrent attention helps on long inputs (Lindqvist & Okafor, 2019; see "
                "Quennell, 2021b). Quennell (2021a) reports faster training for gated units. "
                "Tiny corpora remain hard to translate (van der Berg, 2020). Nobody else agrees "
                "(Unknown et al., 2018)."
            )
        ],
        AUTHOR_YEAR_REFERENCES,
    )
    references = _reference_list(paper)
    assert [ref.authors[0] for ref in references.references] == [
        "Lindqvist",
        "Quennell",
        "Quennell",
        "van der Berg",
    ]
    citations, dangling = _cite(paper)
    assert dangling == []
    found = [(c.reference, c.marker) for c in citations]
    assert found == [
        (1, "(Lindqvist & Okafor, 2019; see Quennell, 2021b)"),
        (3, "(Lindqvist & Okafor, 2019; see Quennell, 2021b)"),
        (2, "Quennell (2021a)"),
        (4, "(van der Berg, 2020)"),
    ]


def test_ambiguous_author_year_without_suffix_is_left_unresolved(
    make_paper: PaperFactory,
) -> None:
    paper = make_paper(["Gated units train quickly (Quennell, 2021)."], AUTHOR_YEAR_REFERENCES)
    citations, _ = _cite(paper)
    assert citations == []


def test_strip_markers_and_short_clause_falls_back_to_sentence() -> None:
    text = "Short [1], and then the rest of a longer claim follows here [2]."
    sentence = Sentence(text, 100, 100 + len(text))
    first = Marker(106, 109, "[1]", (0,))
    second_start = 100 + text.index("[2]")
    second = Marker(second_start, second_start + 3, "[2]", (1,))
    markers = [first, second]
    assert strip_markers(text, 100, markers) == (
        "Short, and then the rest of a longer claim follows here."
    )
    assert claim_text(sentence, [first], markers) == strip_markers(text, 100, markers)
    assert claim_text(sentence, [second], markers) == (
        "then the rest of a longer claim follows here"
    )


@pytest.mark.parametrize(
    "interval",
    [
        "95% CI [18, 27]",
        "confidence interval: [1, 2]",
        "range of [18,27]",
        "95% 信賴區間為 [18, 27]",
        "置信区间 [18,27]",
        "[18, 27]%",
    ],
)
def test_interval_bounds_are_neither_citations_nor_dangling_labels(
    fixture_paper: PaperText, interval: str
) -> None:
    index = CitationIndex(_reference_list(fixture_paper))
    markers, dangling = index.markers(f"Results {interval}. Related work [1, 2] and [8, 12].")
    assert [m.references for m in markers] == [(1, 2)]
    assert dangling == [(8, "[8, 12]"), (12, "[8, 12]")]


def test_repeated_label_does_not_silently_resolve_to_last_entry(make_paper: PaperFactory) -> None:
    paper = make_paper(
        ["Previous work [3] differs from the other study [4]."],
        [
            f"[{n}] M. Hillcrest, A fictional study of grain {i}. Fictional Letters, 2024."
            for i, n in enumerate((1, 2, 3, 3, 4, 5, 6))
        ],
    )
    citations, dangling = _cite(paper)
    assert not dangling
    assert [(c.marker, c.reference) for c in citations] == [("[4]", 5)]
