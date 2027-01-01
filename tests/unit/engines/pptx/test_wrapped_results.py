"""A physical line break after an explicit result label preserves the original proof."""

from pathlib import Path

import pytest

from hulansiao.core.models import TextSpanAnchor
from hulansiao.engines.base import EngineContext
from hulansiao.engines.claim_queries import inventory, suggestions
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine

FIRST = "Sales consisted of 180 online bookings and 30 box office bookings, for a combined total"
TICKETS = (
    "Final ticket sales consisted of 186 online bookings and 47 box office bookings, "
    "for a combined total of "
)
SHIPMENTS = "North shipped 23 crates and South shipped 19 crates, for a combined total of 53"


@pytest.mark.parametrize(
    ("line", "tail", "status"),
    [
        (FIRST, "of 243 bookings.", "discrepancy"),
        (FIRST, "of 210 bookings.", "arithmetic_match"),
        (TICKETS + "243", "bookings.", "discrepancy"),
        (TICKETS + "233", "bookings.", "arithmetic_match"),
        (SHIPMENTS, "crates.", "discrepancy"),
        ("甲組得票21張，乙組得票39張，兩組合計60", "張。", "arithmetic_match"),
        ("共100名學員參加測驗，75人及格，及格率為", "55%。", "discrepancy"),
    ],
)
def test_tail_remains_part_of_exact_source(
    tmp_path: Path, line: str, tail: str, status: str
) -> None:
    lines = ("Public summary", line, tail, "Page 1")
    pages = PdfPages("results.pdf", "c" * 64, 123, (lines,), 1)
    result = PptxEngine().analyze_pdf(pages, EngineContext(workdir=tmp_path))
    (check,) = (*result.findings, *result.verifications)
    (anchor,) = check.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.quote == "\n".join(lines)[anchor.start : anchor.end]
    assert "\n" in anchor.quote
    assert anchor.page == 1
    (item,) = inventory(result, result.findings).entries
    assert item.status == status
    assert item.passage.quote == line + "\n" + tail
    assert item.finding_ids == (check.id,)
    assert all("\n" not in s.text for s in suggestions(result.material))


@pytest.mark.parametrize(
    "headers",
    [
        ((FIRST,), ("of 243 bookings.",)),
        ((FIRST + "?", "of 243 bookings."),),
        ((FIRST, "of 243 boxes."),),
        ((TICKETS + "243",), ("bookings.",)),
        ((TICKETS + "243.", "bookings."),),
        ((TICKETS + "243", "bookings including refunds."),),
        ((TICKETS + "243", "seats."),),
        ((SHIPMENTS, "boxes."),),
        ((FIRST, "of 243 bookings including refunds."),),
        ((FIRST, "Page 2", "of 243 bookings."),),
    ],
)
def test_no_merge_on_uncertain_boundaries(
    tmp_path: Path, headers: tuple[tuple[str, ...], ...]
) -> None:
    pages = PdfPages("results.pdf", "f" * 64, 200, headers, len(headers))
    result = PptxEngine().analyze_pdf(pages, EngineContext(workdir=tmp_path))
    assert not result.findings
    assert not result.verifications
