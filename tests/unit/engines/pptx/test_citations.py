"""A citation link establishes numbering only, not external corroboration."""

from pathlib import Path

import pytest

from hulansiao.core.models import SlideAnchor, StageStatus, TextSpanAnchor, Verdict
from hulansiao.engines.base import EngineContext, EngineResult
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics.citations import CITATION_LIMIT
from hulansiao_testkit.decks import SlideSpec, build_deck

_LIST = ("參考資料", "[1] 沐江工作室，月報", "[2] 浮丘調查，年度報告")


def _audit(
    tmp_path: Path, text: str, references: tuple[str, ...] = _LIST, *, partial: bool = False
) -> EngineResult:
    lines = (("營運成果", text), references)
    pages = PdfPages(
        "report.pdf", "e" * 64, 105, lines, len(lines), partial_pages=(2,) if partial else ()
    )
    return PptxEngine().analyze_pdf(pages, EngineContext(tmp_path))


def test_numbers_match_only_the_label_with_page_anchors(tmp_path: Path) -> None:
    statement = "各場參與人數來自工作紀錄【１－３】。"
    result = _audit(tmp_path, statement)
    (issue,) = result.findings
    assert issue.detector == "pptx.citations"
    assert issue.verdict is Verdict.INTERNAL_CONTRADICTION
    assert issue.trace["status"] == "missing"
    assert issue.trace["label"] == 3
    assert len(result.verifications) == 2
    for check in result.verifications:
        assert check.verdict is Verdict.VERIFIED
        assert check.trace["status"] == "linked"
        assert "contents were not verified" in check.explanation
    for f in (*result.findings, *result.verifications):
        first, second = f.evidence
        assert isinstance(first, TextSpanAnchor)
        assert isinstance(second, TextSpanAnchor)
        assert first.page == 1
        assert first.quote == statement
        assert second.page == 2
        assert second.quote == "\n".join(_LIST)[second.start : second.end]


def test_duplicate_labels_never_count_as_support(tmp_path: Path) -> None:
    result = _audit(tmp_path, "本季成果依據月報[1]。", (*_LIST, "[1] 植舟報表，全年成本"))
    (issue,) = result.findings
    assert not result.verifications
    assert issue.trace["status"] == "duplicate"
    assert all(isinstance(a, TextSpanAnchor) and a.page == 2 for a in issue.evidence)


@pytest.mark.parametrize(
    "body",
    [
        "樣本平均值信賴區間 [1, 3]。",
        "The range [1-3].",
        "樣本區間為[1, 3]%。",
        "如圖[3]。",
        "詳見附錄[3]。",
        "請參閱[3](https://example.test/doc)。",
        "詳見[2025]。",
        "請參閱[3-1]。",
        "請參閱[3-499]。",
        "[3] 其他資料摘要",
    ],
)
def test_intervals_figures_and_links_are_not_citations(tmp_path: Path, body: str) -> None:
    result = _audit(tmp_path, body)
    assert not (*result.findings, *result.verifications)


@pytest.mark.parametrize(
    "references",
    [
        ("附錄", "[1] 沐江工作室，月報", "[2] 浮丘調查，年度報告"),
        ("參考資料", "[1] 年度報告", "[3] 財務報表"),
        ("參考資料", "[1] 年度報告", "2. 財務報表"),
        ("參考資料", "[1] 年度報告", "[2] 財務報表", "部分文字遺失"),
        ("參考資料", "[1] 年度報告", "[2] 財務報表", "參考資料"),
        ("參考資料", "[1] 年度報告"),
    ],
)
def test_absence_requires_an_unambiguous_list(tmp_path: Path, references: tuple[str, ...]) -> None:
    result = _audit(tmp_path, "各場參與人數來自工作紀錄[4]。", references)
    assert not (*result.findings, *result.verifications)


def test_incomplete_pdf_skips_numbering(tmp_path: Path) -> None:
    result = _audit(tmp_path, "參與人數來自工作紀錄[3]。", partial=True)
    (stage,) = [s for s in result.stages if s.name == "pptx.citations"]
    assert stage.status is StageStatus.SKIPPED
    assert not result.findings


def test_numbered_slide_references_ignore_notes(tmp_path: Path) -> None:
    data = build_deck(
        [
            SlideSpec(
                "Review", body="The count comes from the log [1].", notes="This note cites [6]."
            ),
            SlideSpec("References", body="1. River workshop record.\n2. Hill review."),
        ]
    )
    result = PptxEngine().analyze_bytes(data, "report.pptx", EngineContext(tmp_path))
    (check,) = result.verifications
    assert check.trace["label"] == 1
    assert all(isinstance(a, SlideAnchor) and a.xpath for a in check.evidence)
    assert not [f for f in result.findings if f.detector == "pptx.citations"]


def test_report_cap_prioritizes_unresolved_label(tmp_path: Path) -> None:
    labels = range(1, CITATION_LIMIT + 2)
    refs = ("Sources", *(f"[{i}] Workshop report {i}" for i in labels))
    body = "Summary [" + ",".join(map(str, labels)) + ",120]."
    result = _audit(tmp_path, body, refs)
    (problem,) = result.findings
    assert problem.trace["label"] == 120
    assert len(result.verifications) == CITATION_LIMIT - 1
    assert any("distinct labels" in n for n in result.notices)


def test_formatting_variations_do_not_create_duplicate_sources(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        "報告內容[1]。",
        ("參考資料", "[1] 星橋研究室，年度研究報告", "【１】 星 橋 研究室, 年度研究報告"),
    )
    assert not result.findings
    (check,) = result.verifications
    assert check.trace["label"] == 1


def test_flattened_reference_lines_do_not_create_false_gaps(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        "報告內容[3]。",
        ("參考資料", "[1] 星橋研究室，年度研究報告", "[2] 石井研究所財務資料 [3] 暖江年報"),
    )
    assert not (*result.findings, *result.verifications)


def test_one_missing_range_is_not_many_separate_accusations(tmp_path: Path) -> None:
    result = _audit(tmp_path, "請參閱年度工作紀錄[3-20]。")
    (issue,) = result.findings
    assert issue.trace["labels"] == list(range(3, 21))
    assert issue.trace["status"] == "missing"


@pytest.mark.parametrize(
    "claim", ["樣本數範圍為[3-40]。", "總數落在[4-15]人。", "95% CI = [3-40].", "請檢查矩陣[5]。"]
)
def test_bracketed_ranges_and_indices_are_not_missing_sources(tmp_path: Path, claim: str) -> None:
    result = _audit(tmp_path, claim)
    assert not (*result.findings, *result.verifications)
