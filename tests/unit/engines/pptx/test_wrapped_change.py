"""Keep arithmetic and precise source spans when a PDF wraps a growth comparison."""

from pathlib import Path

import pytest

from hulansiao.core.models import TextSpanAnchor
from hulansiao.engines.base import EngineContext
from hulansiao.engines.claim_queries import inventory, suggestions
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine

FIRST = "Revenue rose from $100 to $120,"
TAIL = "a 40% increase."


@pytest.mark.parametrize(
    ("lines", "status"),
    [
        ((FIRST, TAIL), "discrepancy"),
        ((FIRST, "a 20% increase."), "arithmetic_match"),
        (("Revenue rose from $100 to", "$120, a 20% increase."), "arithmetic_match"),
        (("Revenue rose from $100", "million to $120 million, a 40% increase."), "discrepancy"),
        (("今年營收從100萬元增至120萬元，", "成長率50%。"), "discrepancy"),
    ],
)
def test_wrapped_growth_is_linked_once(tmp_path: Path, lines: tuple[str, ...], status: str) -> None:
    text = ("Operating results", *lines, "Page 1")
    pages = PdfPages("results.pdf", "a" * 64, 250, (text,), 1)
    result = PptxEngine().analyze_pdf(pages, EngineContext(workdir=tmp_path))
    (check,) = (*result.findings, *result.verifications)
    assert check.detector == "pptx.change"
    (anchor,) = check.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.page == 1
    assert anchor.quote == "\n".join(lines) == "\n".join(text)[anchor.start : anchor.end]
    assert "\n" in check.claim.text
    assert check.claim.text in anchor.quote
    (entry,) = inventory(result, result.findings).entries
    assert entry.status == status
    assert entry.passage.quote == anchor.quote
    assert entry.finding_ids == (check.id,)
    assert all("\n" not in item.text for item in suggestions(result.material))


def test_three_printed_lines_form_one_anchored_rate(tmp_path: Path) -> None:
    lines = ("Sales rose from $100", "million to $120 million,", TAIL)
    pdf = PdfPages("results.pdf", "c" * 64, 300, (lines,), 1)
    result = PptxEngine().analyze_pdf(pdf, EngineContext(workdir=tmp_path))
    (check,) = result.findings
    assert check.detector == "pptx.change"
    (anchor,) = check.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.quote == "\n".join(lines)
    assert check.claim.text.count("\n") == 2


@pytest.mark.parametrize(
    "pages",
    [
        ((FIRST,), (TAIL,)),
        ((FIRST, "Page 2", TAIL),),
        ((FIRST[:-1] + ".", TAIL),),
        ((FIRST, "a 40% increase in freight costs."),),
        ((FIRST, "Margin rose 40%."),),
        ((FIRST, "a 40% increase, adjusted for inflation."),),
        (("Projected " + FIRST, TAIL),),
        ((FIRST, "a 40% increase | Margin"),),
        (("Revenue rose from $100", "million to $120 billion, a 20% increase."),),
        (("Revenue rose from $100 to", "€120, a 20% increase."),),
    ],
)
def test_no_growth_link_across_scope_or_sentence(
    tmp_path: Path, pages: tuple[tuple[str, ...], ...]
) -> None:
    pdf = PdfPages("results.pdf", "b" * 64, 300, pages, len(pages))
    result = PptxEngine().analyze_pdf(pdf, EngineContext(workdir=tmp_path))
    assert not result.findings
    assert not result.verifications


def test_two_baselines_on_three_lines_share_one_inventory_passage(tmp_path: Path) -> None:
    lines = (
        "Net revenue was NT$120 million,",
        "representing a 20% increase from NT$100 million in 2Q25",
        "and a 65% increase from NT$80 million in 3Q24.",
    )
    text = ("Operating summary", *lines, "Expenses were $7,500 in 2024.")
    pages = PdfPages("summary.pdf", "d" * 64, 430, (text,), 1)
    result = PptxEngine().analyze_pdf(pages, EngineContext(workdir=tmp_path))
    (good,) = result.verifications
    (bad,) = result.findings
    assert good.trace["computed"] == "20"
    assert bad.trace["computed"] == "50"
    first, other = inventory(result, result.findings).entries
    assert first.passage.quote == "\n".join(lines)
    assert first.status == "discrepancy"
    assert set(first.finding_ids) == {good.id, bad.id}
    assert other.passage.quote == text[-1]
    assert other.status == "unresolved"
    assert not other.finding_ids
    assert all("\n" not in item.text for item in suggestions(result.material))
