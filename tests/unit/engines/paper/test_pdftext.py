"""PDF text layer: pages kept per character, headings, encrypted and scanned files, limits."""

from __future__ import annotations

from dataclasses import replace

import pytest

from hulansiao.core.errors import AuditCancelledError, InputError, UnsupportedTargetError
from hulansiao.core.limits import DEFAULT_LIMITS
from hulansiao.core.ports import CancelToken
from hulansiao.engines import pdf
from hulansiao.engines.base import EngineContext
from hulansiao.engines.paper_forensics import pdftext
from hulansiao.engines.paper_forensics.pdftext import PaperText, TextStatus, is_heading, read_pdf
from hulansiao_testkit.pdfs import (
    FIXTURE_TITLE,
    LAUNDERING_SENTENCE,
    Heading,
    encrypted_pdf,
    form_pdf,
    image_only_pdf,
    text_pdf,
)

MENU = "Fictional Bakery price list"


class CancelOnCheck(CancelToken):
    """Cancels itself on its n-th check, like a time limit that runs out in the middle of a page."""

    def __init__(self, on_check: int) -> None:
        super().__init__()
        self.on_check = on_check
        self.checks = 0

    def _check(self) -> None:
        self.checks += 1
        if self.checks == self.on_check:
            self.cancel("time limit reached")

    @property
    def cancelled(self) -> bool:
        self._check()
        return super().cancelled

    def raise_if_cancelled(self) -> None:
        self._check()
        super().raise_if_cancelled()


def test_fixture_text_keeps_pages_and_headings(fixture_paper: PaperText) -> None:
    assert fixture_paper.status is TextStatus.OK
    assert fixture_paper.page_count == 2
    assert fixture_paper.pages_read == 2
    assert fixture_paper.title == FIXTURE_TITLE
    assert [h.text for h in fixture_paper.headings] == [
        "Abstract",
        "1 Introduction",
        "2 Results",
        "References",
    ]
    assert len(fixture_paper.flat) == len(fixture_paper.text)
    assert fixture_paper.notices == ()
    start = fixture_paper.flat.index(LAUNDERING_SENTENCE)
    assert fixture_paper.page_at(start) == 1
    assert fixture_paper.page_at(fixture_paper.flat.index("[1] M. Lindqvist")) == 2


def test_anchor_quotes_the_flat_text_with_its_page(fixture_paper: PaperText) -> None:
    start = fixture_paper.flat.index(LAUNDERING_SENTENCE)
    anchor = fixture_paper.anchor(start - 1, start + len(LAUNDERING_SENTENCE) + 1)
    assert anchor.quote == LAUNDERING_SENTENCE
    assert anchor.start == start
    assert anchor.page == 1
    assert anchor.document == "paper.pdf"


def test_long_anchor_is_cut_at_a_word_boundary(fixture_paper: PaperText) -> None:
    anchor = fixture_paper.anchor(0, len(fixture_paper.flat))
    assert len(anchor.quote) <= pdftext.MAX_QUOTE_CHARS
    assert fixture_paper.flat[anchor.end] == " "


def test_paragraphs_run_on_across_lines(offline_ctx: EngineContext) -> None:
    sentence = (
        "This sentence is long enough to wrap over several lines of the page, and the "
        "rebuilt text joins those lines with single line breaks that the flat text turns "
        "into spaces."
    )
    paper = read_pdf(text_pdf([[Heading("Introduction"), sentence]], wrap=40), "p.pdf", offline_ctx)
    assert sentence in paper.flat
    assert "\n" in paper.text[paper.flat.index(sentence) :]


def test_hyphenated_line_ends_are_rejoined_when_the_word_is_known(
    offline_ctx: EngineContext,
) -> None:
    lines = ["We report the evaluation protocol. The evalu-", "ation uses six corpora."]
    paper = read_pdf(text_pdf([lines], wrap=200), "p.pdf", offline_ctx)
    assert "The evaluation uses six corpora." in paper.flat


def test_compound_hyphens_are_kept(offline_ctx: EngineContext) -> None:
    lines = ["Attention captures long-", "range dependencies in text."]
    paper = read_pdf(text_pdf([lines], wrap=200), "p.pdf", offline_ctx)
    assert "long-range dependencies" in paper.flat


def test_running_headers_and_page_numbers_are_dropped(offline_ctx: EngineContext) -> None:
    words = ["alpha", "beta", "gamma", "delta"]
    pages = [
        [f"Journal of Fictional Results, vol. {n}", f"The {word} paragraph says something.", str(n)]
        for n, word in enumerate(words, start=1)
    ]
    paper = read_pdf(text_pdf(pages, wrap=200), "p.pdf", offline_ctx)
    assert "Journal of Fictional Results" not in paper.text
    assert "The gamma paragraph says something." in paper.text
    assert "\n3\n" not in paper.text
    assert [page.number for page in paper.pages] == [1, 2, 3, 4]


def test_encrypted_pdf_gives_a_notice(offline_ctx: EngineContext) -> None:
    data = encrypted_pdf([[Heading("Abstract"), "Secret text of the paper."]], password="pw")
    paper = read_pdf(data, "locked.pdf", offline_ctx)
    assert paper.status is TextStatus.ENCRYPTED
    assert paper.text == ""
    assert "encrypted with a password" in paper.notices[0]
    assert paper.size == len(data)
    assert len(paper.sha256) == 64


def test_image_only_pdf_gives_an_ocr_notice(offline_ctx: EngineContext) -> None:
    paper = read_pdf(image_only_pdf(3, title="Scanned Report"), "scan.pdf", offline_ctx)
    assert paper.status is TextStatus.NO_TEXT
    assert paper.page_count == 3
    assert paper.title == "Scanned Report"
    assert "no text layer" in paper.notices[0]
    assert "OCR" in paper.notices[0]


def test_non_pdf_bytes_are_rejected(offline_ctx: EngineContext) -> None:
    with pytest.raises(UnsupportedTargetError, match="not a PDF file") as caught:
        read_pdf(b"PK\x03\x04 a zip file", "x.pdf", offline_ctx)
    assert "DOI" in caught.value.hint


def test_damaged_pdf_is_an_input_error(offline_ctx: EngineContext) -> None:
    with pytest.raises(InputError, match="not a readable PDF") as caught:
        read_pdf(b"%PDF-1.4\nthis is not a PDF body\n", "bad.pdf", offline_ctx)
    assert "re-export" in caught.value.hint


def test_page_limit_reads_the_first_pages_only(
    offline_ctx: EngineContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf, "MAX_PAGES", 2)
    pages = [[f"Page {n} carries a full sentence of body text."] for n in range(1, 5)]
    paper = read_pdf(text_pdf(pages, wrap=200), "long.pdf", offline_ctx)
    assert paper.page_count == 4
    assert paper.pages_read == 2
    assert "only the first 2 were read" in paper.notices[0]
    assert "Page 3" not in paper.text


def test_text_limit_stops_reading(offline_ctx: EngineContext) -> None:
    ctx = replace(offline_ctx, limits=replace(DEFAULT_LIMITS, text_max_chars=60))
    pages = [[f"Page {n} carries a full sentence of body text, long enough."] for n in (1, 2, 3)]
    paper = read_pdf(text_pdf(pages, wrap=200), "p.pdf", ctx)
    assert paper.pages_read < 3
    assert any("text limit of 60 characters" in notice for notice in paper.notices)


def test_blank_pages_are_listed(offline_ctx: EngineContext) -> None:
    pages = [["The first page has a sentence of real text."], ["x"]]
    paper = read_pdf(text_pdf(pages, wrap=200), "p.pdf", offline_ctx)
    assert paper.status is TextStatus.OK
    assert any("Pages 2 have little or no extractable text" in notice for notice in paper.notices)


def test_cancellation_stops_reading(offline_ctx: EngineContext) -> None:
    offline_ctx.cancel.cancel()
    with pytest.raises(AuditCancelledError):
        read_pdf(text_pdf([["Some text on the page."]]), "p.pdf", offline_ctx)


def test_a_cancel_during_a_page_stops_that_page(offline_ctx: EngineContext) -> None:
    # The page draws a five-operator form 100 times: 600 content-stream operators in all.
    token = CancelOnCheck(on_check=10)
    data = form_pdf(MENU, draws=100)
    with pytest.raises(AuditCancelledError, match="time limit reached"):
        read_pdf(data, "menu.pdf", replace(offline_ctx, cancel=token))
    assert token.checks < 50


def test_form_draws_per_page_are_capped(offline_ctx: EngineContext) -> None:
    # Without a time limit, the cap is what bounds the work spent on one page.
    paper = read_pdf(form_pdf(MENU, draws=3 * pdf.MAX_FORM_DRAWS), "menu.pdf", offline_ctx)
    assert paper.status is TextStatus.OK
    assert paper.text.count(MENU) == pdf.MAX_FORM_DRAWS


@pytest.mark.parametrize(
    ("line", "previous", "following", "expected"),
    [
        ("References", "The end of the body.", None, True),
        ("2 Related Work", "unfinished line of", None, True),
        ("參考文獻", None, None, True),
        ("4 Scaling Behaviour", "Results are shown above.", "We first", True),
        ("4 Scaling Behaviour", "results are shown in", "We first", False),
        ("3 Experiments", "Done.", None, True),
        ("3 Results Section for the", "Done.", None, False),
        ("12 Corpora Were Used", "Done.", "and then we", False),
        ("A Proofs of the Main Lemmas", "Done.", None, True),
        ("A small set of examples", "Done.", None, False),
        ("1 We propose a new model.", "Done.", None, False),
    ],
)
def test_is_heading(line: str, previous: str | None, following: str | None, expected: bool) -> None:
    assert is_heading(line, previous, following) is expected


def test_metadata_placeholders_are_ignored(offline_ctx: EngineContext) -> None:
    data = text_pdf([["A paragraph of text on the page."]], title="Microsoft Word - draft3.docx")
    assert read_pdf(data, "p.pdf", offline_ctx).title is None
