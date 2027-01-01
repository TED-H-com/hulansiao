"""A matching number stays distinct from issues and never certifies the input data."""

from pathlib import Path

import pytest

from hulansiao.core.models import Severity, SlideAnchor, TextSpanAnchor, Verdict
from hulansiao.engines.base import EngineContext
from hulansiao.engines.equations import DECK_EQUATION_LIMIT
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao_testkit.decks import SlideSpec, build_deck


@pytest.mark.parametrize("errors", [0, 1, 10])
def test_ten_distinct_claims_have_ten_results(tmp_path: Path, errors: int) -> None:
    lines = tuple(
        (f"第{num + 1}組的100人中有{num + 11}人（占{44 if num < errors else num + 11}%）。",)
        for num in range(10)
    )
    result = PptxEngine().analyze_pdf(
        PdfPages("report.pdf", "a" * 64, 123, lines=lines, page_count=10), EngineContext(tmp_path)
    )
    assert len(result.findings) == errors
    assert len(result.verifications) == 10 - errors
    for f in result.verifications:
        assert f.verdict is Verdict.VERIFIED
        assert f.severity is Severity.INFO
        assert "÷" in str(f.trace["formula"])
        (anchor,) = f.evidence
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.page
        assert anchor.page > errors
        assert lines[anchor.page - 1][0][anchor.start : anchor.end] == anchor.quote == f.claim.text


def test_explicit_matches_keep_slide_locators_and_skip_near_misses(tmp_path: Path) -> None:
    body = (
        "1 of 3 respondents (33.3%)\nSales rose from 40 to 60, up 50%.\n"
        "從100戶增加至120戶，增幅20%。"
    )
    extra = "12 of 50 (25%)\nSales grew by 12% from 100 to 110.\nSales rose from 0 to 10, up 90%."
    data = build_deck(
        [SlideSpec("Survey", body=body, notes="1 of 2 (50%)"), SlideSpec("More", body=extra)]
    )
    result = PptxEngine().analyze_bytes(data, "report.pptx", EngineContext(tmp_path))
    assert not result.findings
    assert len(result.verifications) == 3
    for f in result.verifications:
        (anchor,) = f.evidence
        assert isinstance(anchor, SlideAnchor)
        assert anchor.xpath
        assert anchor.slide_index == 1
        assert anchor.quote in body
        assert f.claim.anchors == f.evidence
        assert f.trace["operation"] in {"proportion", "change"}


def test_cap_visible_and_duplicates_count_once(tmp_path: Path) -> None:
    lines = tuple(f"{i} of 1000 ({i / 10}%)" for i in range(DECK_EQUATION_LIMIT + 1))
    result = PptxEngine().analyze_pdf(
        PdfPages("report.pdf", "a" * 64, 123, lines=((lines[0], *lines),), page_count=1),
        EngineContext(tmp_path),
    )
    assert len(result.verifications) == DECK_EQUATION_LIMIT
    assert any("pptx.proportion reached the limit" in n for n in result.notices)
