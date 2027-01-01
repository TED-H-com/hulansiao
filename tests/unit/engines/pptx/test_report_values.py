"""Report consistency needs dated numbers, matching row labels and openable locations."""

from pathlib import Path

import pytest

from hulansiao.core.models import SlideAnchor, TextSpanAnchor, Verdict
from hulansiao.engines.base import EngineContext, EngineResult
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics.report_values import REPORT_LIMIT
from hulansiao_testkit.decks import SlideSpec, build_deck


def _audit(tmp_path: Path, *pages: str) -> EngineResult:
    lines = tuple(tuple(t.splitlines()) for t in pages)
    return PptxEngine().analyze_pdf(
        PdfPages("report.pdf", "c" * 64, 90, lines, len(lines)), EngineContext(tmp_path)
    )


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("2025 年北區營收 100 萬元", "2025 年南區營收 200 萬元"),
        ("2025年甲公司營收100萬元", "2025年乙公司營收180萬元"),
        ("2025 年投訴件數 100 件", "2025年查核件數為120件"),
        ("2025 年投訴件數 100 件", "2026年投訴件數為120件"),
        ("2025 Q1 投訴件數 100 件", "2025年第二季投訴件數為120件"),
        ("2025 Q1 投訴件數 100 件", "2025年投訴件數為120件"),
        ("2025 年投訴件數 100 件", "2025年投訴件數為120人"),
        ("2025 年投訴件數 100 件", "2025年預計投訴件數為120件"),
        ("2025 年投訴件數 100 件", "2025年投訴件數約120件"),
        ("2025 年投訴件數 100 件", "2025年投訴件數為120"),
        ("投訴件數 100件", "投訴件數 120件"),
        ("2025年外銷金額100美元", "2025年外銷金額120港元"),
        ("2025年回收率50%", "2025年回收率50.1%"),
        ("2025年合計100件", "2025年合計200件"),
        ("2025年投訴件數100件\n2025年投訴件數98件", "2025年投訴件數120件"),
        ("指標｜2025年（件）\n投訴件數｜100", "投訴件數｜120"),
    ],
)
def test_avoid_different_scopes_or_uncertain_values(tmp_path: Path, left: str, right: str) -> None:
    result = _audit(tmp_path, left, right)
    assert not (*result.findings, *result.verifications)


def test_recognized_finance_claim_is_reported_only_once(tmp_path: Path) -> None:
    result = _audit(
        tmp_path, "甲公司2025年營收100萬元", "2025年甲公司營收180萬元", "2025年甲公司營收220萬元"
    )
    (issue,) = result.findings
    assert "甲公司" in issue.title
    assert issue.detector == "pptx.cross_slide"
    assert not result.verifications


def test_report_values_compare_quarter_periods_and_equivalent_scales(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        "2025 Q1 投訴件數100件\n2025年外銷金額100萬元",
        "2025年第一季投訴件數為120件。\n2025年外銷金額1,000,000元",
    )
    (issue,) = result.findings
    (match,) = result.verifications
    assert issue.detector == "pptx.report_values"
    assert issue.trace["period"] == "2025 Q1"
    assert issue.trace["formula"] == "100件 ≠ 120件"
    assert match.verdict is Verdict.VERIFIED
    assert match.trace["formula"] == "1000000元 = 1000000元"


def test_native_tables_anchor_values_rows_and_headings(tmp_path: Path) -> None:
    data = build_deck(
        [
            SlideSpec(
                "明細",
                table=(("項目", "2025年（萬元）"), ("北區營收", value), ("南區營收", "220")),
                hidden=(i == 2),
            )
            for i, value in enumerate(("120", "140", "180"))
        ]
    )
    result = PptxEngine().analyze_bytes(data, "report.pptx", EngineContext(tmp_path))
    (issue,) = [f for f in result.findings if f.detector == "pptx.report_values"]
    (check,) = result.verifications
    assert issue.trace["label"] == "北區營收"
    assert check.trace["label"] == "南區營收"
    assert len(issue.evidence) == 6
    for index, evidence in enumerate(issue.evidence):
        assert isinstance(evidence, SlideAnchor)
        assert evidence.slide_index == 1 + index // 3
        assert evidence.xpath
        assert "/a:tc[" in evidence.xpath
        assert evidence.quote in {"北區營收", "2025年（萬元）", "120", "140"}


def test_pdf_matrix_to_prose_has_physical_row_and_header_evidence(tmp_path: Path) -> None:
    pages = (
        "指標｜2025 年（件）｜2026 年（件）\n投訴件數｜100｜220",
        "報表摘要\n2025年投訴件數120件\n2026年投訴件數220件",
    )
    result = _audit(tmp_path, *pages)
    (issue,) = result.findings
    (check,) = result.verifications
    assert issue.trace["period"] == "2025"
    assert check.trace["period"] == "2026"
    for finding in (issue, check):
        assert len(finding.evidence) == 3
        for anchor in finding.evidence:
            assert isinstance(anchor, TextSpanAnchor)
            assert anchor.page
            assert pages[anchor.page - 1][anchor.start : anchor.end] == anchor.quote


def test_output_cap_disclosed(tmp_path: Path) -> None:
    page = "\n".join(f"{year}年投訴件數100件" for year in range(1900, 1900 + REPORT_LIMIT + 1))
    result = _audit(tmp_path, page, page)
    assert len(result.verifications) == REPORT_LIMIT
    assert any("dated row comparison limit" in notice for notice in result.notices)


def test_matching_rows_cannot_hide_late_discrepancy(tmp_path: Path) -> None:
    common = "\n".join(f"{year}年投訴件數100件" for year in range(1900, 1900 + REPORT_LIMIT))
    result = _audit(tmp_path, f"{common}\n2028年商品退貨100件", f"{common}\n2028年商品退貨900件")
    (issue,) = result.findings
    assert issue.trace["label"] == "商品退貨"
    assert issue.trace["formula"] == "100件 ≠ 900件"
    assert len(result.verifications) == REPORT_LIMIT - 1
    assert any("dated row comparison limit" in notice for notice in result.notices)


def test_ambiguous_page_prevents_false_agreement(tmp_path: Path) -> None:
    repeated = "2025年投訴件數100件"
    result = _audit(tmp_path, repeated, repeated, f"{repeated}\n2025年投訴件數38件")
    assert not result.verifications


def test_repeated_table_rows_count_once_per_unit_subject_and_period(tmp_path: Path) -> None:
    row = "項目｜2025年（件）\n投訴件數｜100"
    result = _audit(tmp_path, *(row for _ in range(30)))
    (agreement,) = result.verifications
    assert agreement.trace["operation"] == "cross_page"
    assert not result.findings


@pytest.mark.parametrize(
    ("template", "unit"),
    [
        ("2023 年度，霜谷書社全年寄送 {} 箱樣書。", "箱"),
        ("暮潮交通於 2023 年底保有 {} 輛接駁車。", "輛"),
        ("青岫研究所在 2023 年取得 {} 張專利證書。", "張"),
        ("For fiscal year 2023, Frost Bay dispatched {} refrigerated parcels.", "parcels"),
        ("The west division received {} new applications in 2023.", "applications"),
        ("In 2023, the coastal laboratory tested {} samples.", "samples"),
        ("The year-end 2023 number of recorded incidents was {}.", "count"),
    ],
)
def test_single_dated_quantity_preserves_subject_unit_and_offsets(
    tmp_path: Path,
    template: str,
    unit: str,
) -> None:
    pages = [template.format("1,250"), "Appendix", template.format("1,289")]
    result = _audit(tmp_path, *pages)
    (finding,) = result.findings
    assert finding.detector == "pptx.report_values"
    assert finding.trace["unit"] == unit
    assert finding.trace["period"] == "2023"
    for anchor in finding.evidence:
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.page
        assert pages[anchor.page - 1][anchor.start : anchor.end] == anchor.quote
    assert not result.verifications
    repeated = _audit(tmp_path, pages[0], pages[0])
    assert not repeated.findings
    assert len(repeated.verifications) == 1


@pytest.mark.parametrize(
    "other",
    [
        "The east division received 80 new applications in 2023.",
        "The west division approved 80 new applications in 2023.",
        "The west division received 80 amended applications in 2023.",
        "The west division received 80 new applications in 2024.",
        "The west division received 80 new applications during Q1 2023.",
        "The west division received 80 new applications by the end of 2023.",
        "The west division received 80 new parcels in 2023.",
        "The west division received about 80 new applications in 2023.",
        "The west division received 80 new applications in 2023 and 16 more later.",
    ],
)
def test_prose_needs_matching_subject_metric_unit_and_time(tmp_path: Path, other: str) -> None:
    result = _audit(tmp_path, "The west division received 62 new applications in 2023.", other)
    assert not (*result.findings, *result.verifications)


@pytest.mark.parametrize(
    "template",
    [
        "The lab processed 2021 samples and {} extra requests.",
        "By 2023 the lab might process {} samples.",
        "In 2023, the lab could process {} samples.",
        "The lab accepted at least {} samples in 2023.",
        "The lab accepted an estimated {} samples in 2023.",
        "The lab's workload in 2023 was {}.",
        "The lab accepted {} samples in 2022 and 2023.",
        "The lab received {} samples and 6 returns in 2023.",
        "The lab received {}–900 samples in 2023.",
        "2024年度，茶坊預期配送{}箱茶籽。",
        "2024 年度，茶坊可能配送 {} 箱茶籽。",
        "2024 年度，茶坊配送 {} 箱至 700 箱茶籽。",
    ],
)
def test_repeated_template_does_not_turn_uncertainty_into_a_conflict(
    tmp_path: Path, template: str
) -> None:
    result = _audit(tmp_path, template.format(70), template.format(110))
    assert not (*result.findings, *result.verifications)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("截至 2024 年底，北灣物流共有 72 輛冷凍貨車。", "北灣物流的冷凍貨車數於2024年底為96輛。"),
        ("2023年末，海弦航運在役的補給車共21輛。", "海弦航運2023年底的在役補給車總數為32輛。"),
        (
            "珊石家飾2024年全年營收為新臺幣720萬元。",
            "依據財務報表，珊石家飾2024年全年營收總計新台幣580萬元。",
        ),
        (
            "In fiscal year 2023, Jetmist printed 420 posters at its south plant.",
            "Jetmist printed a total of 750 posters at its south plant in fiscal year 2023.",
        ),
    ],
)
def test_dated_rewording_preserves_both_original_passages(
    tmp_path: Path, left: str, right: str
) -> None:
    result = _audit(tmp_path, left, right)
    (issue,) = result.findings
    assert issue.verdict is Verdict.INTERNAL_CONTRADICTION
    assert {(a.page, a.quote) for a in issue.evidence if isinstance(a, TextSpanAnchor)} == {
        (1, left),
        (2, right),
    }


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("截至2024年底，北灣物流共有72輛冷凍貨車。", "南灣物流的冷凍貨車數於2024年底為96輛。"),
        ("截至2024年底，北灣物流共有72輛冷凍貨車。", "北灣物流的冷凍貨車數於2024年初為96輛。"),
        ("截至2024年底，北灣物流共有72輛冷凍貨車。", "北灣物流的冷凍貨車數於2023年底為96輛。"),
        ("截至2024年底，北灣物流共有72輛冷凍貨車。", "北灣物流的冷凍貨車數於2024年底為96台。"),
        ("截至2024年底，北灣物流共有72輛冷凍貨車。", "北灣物流的冷凍貨車數於2024年底為約96輛。"),
        (
            "珊石家飾2024年全年營收為新臺幣720萬元。",
            "依據財務報表，珊石家飾2024年上半年營收總計新台幣580萬元。",
        ),
        (
            "In fiscal year 2023, Jetmist printed 420 posters at its south plant.",
            "Jetmist printed a total of 750 posters at its north plant in fiscal year 2023.",
        ),
        (
            "In fiscal year 2023, Jetmist printed 420 posters at its south plant.",
            "Jetmist printed a total of 750 posters at its south plant in calendar year 2023.",
        ),
    ],
)
def test_dated_rewording_does_not_erase_differences(tmp_path: Path, left: str, right: str) -> None:
    result = _audit(tmp_path, left, right)
    assert not (*result.findings, *result.verifications)


def test_fiscal_year_at_sentence_end_survives_a_running_header(tmp_path: Path) -> None:
    left = "Ashbay Tools reported consolidated net sales of $6.5 million for fiscal 2024."
    right = "For fiscal 2024, consolidated net sales at Ashbay Tools totaled $8.2 million."
    pages = [f"Report excerpt\n{t}\nFooter page {i}" for i, t in enumerate([left, right], 1)]
    result = _audit(tmp_path, *pages)
    (issue,) = result.findings
    assert issue.detector == "pptx.cross_slide"
    assert [(a.page, a.quote) for a in issue.evidence if isinstance(a, TextSpanAnchor)] == [
        (1, left),
        (2, right),
    ]
    assert not result.verifications


@pytest.mark.parametrize(
    "replacement",
    [
        ("Ashbay Tools", "Stillpoint Tools"),
        ("fiscal", "calendar"),
        ("2024", "2023"),
        ("net", "gross"),
        ("consolidated net", "net"),
        ("$8.2 million", "HK$8.2 million"),
        ("$8.2 million", "$6,510,000"),
    ],
)
def test_named_fiscal_figures_keep_scope_and_scale(
    tmp_path: Path, replacement: tuple[str, str]
) -> None:
    left = "Ashbay Tools reported consolidated net sales of $6.5 million for fiscal 2024."
    right = "For fiscal 2024, consolidated net sales at Ashbay Tools totaled $8.2 million."
    result = _audit(tmp_path, left, right.replace(*replacement))
    assert not (*result.findings, *result.verifications)
