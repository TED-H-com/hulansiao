"""One explicitly linked part, whole and percent, with the native evidence of each engine."""

from pathlib import Path

import pytest

from hulansiao.browser import audit_pptx
from hulansiao.core.models import (
    AuditReport,
    Basis,
    EngineId,
    Finding,
    SlideAnchor,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.router import route
from hulansiao.engines.base import EngineContext
from hulansiao.engines.news_forensics import NewsEngine
from hulansiao.engines.paper_forensics import PaperEngine
from hulansiao.engines.paper_forensics.pdftext import paper_text
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.proportions import MAX_FINDINGS, ProportionSource, proportion_findings
from hulansiao.engines.social_guru import SocialGuruEngine
from hulansiao_testkit.decks import SlideSpec, build_deck
from hulansiao_testkit.pdfs import text_pdf


def _check(text: str) -> list[Finding]:
    def anchor(start: int, end: int) -> TextSpanAnchor:
        return TextSpanAnchor(document="post", start=start, end=end, quote=text[start:end])

    return proportion_findings(EngineId.SOCIAL, [ProportionSource(text, anchor)])


@pytest.mark.parametrize(
    ("claim", "computed"),
    [
        ("12 of 50 participants (60%)", "24"),
        ("12 out of 50 (60.25%)", "24"),
        ("1,200 of 5,000 users (60%)", "24"),
        ("５０人中有１２人（占６０％）", "24"),
        ("50 家，其中 12 家（佔 60%）", "24"),
        ("0 of 50 cases (12%)", "0"),
        ("2 of 3 (95%)", "66.6667"),
    ],
)
def test_recompute_and_keep_original_offsets(claim: str, computed: str) -> None:
    text = f"調查結果，{claim}。"
    (finding,) = _check(text)
    assert finding.trace["computed_percent"] == computed
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.claim.text == claim
    assert finding.evidence == finding.claim.anchors
    (anchor,) = finding.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.quote == text[anchor.start : anchor.end] == claim


@pytest.mark.parametrize(
    "claim",
    [
        "12 of 50 participants (24%)",
        "1 of 3 (33.3%)",
        "12 of 50 (25%)",
        "12 out of 0 (30%)",
        "50 of 12 (40%)",
        "12 / 50 (60%)",
        "Page 12 of 50 (60%)",
        "12.5 of 50 (60%)",
        "-12 of 50 (60%)",
        "1,2 of 50 (60%)",
        "10-12 of 50 (60%)",
        "10 to 12 of 50 (60%)",
        "10 and 12 of 50 (60%)",
        "About 12 of 50 (60%)",
        "12 of 50 (60%) after weighting.",
        "12 of 50 (60%, 95% CI 50–70%)",
        "12 of 50 cases (60% reduction)",
        "50人中有12件（占60%）",
        "50人中有12人（占約60%）",
        "超過50人中有12人（占60%）",
        "加權結果為50人中有12人（占60%）",
        "12 of 50\n(60%)",
    ],
)
def test_rounding_bounds_and_ambiguity(claim: str) -> None:
    assert not _check(claim)


@pytest.mark.parametrize(
    "text",
    [
        "Phase 2 of 3 trials (80%)",
        "Week 3 of 2024 (45%)",
        "Table 2 of 3 (95%)",
        "Figure 2 of 3 (95%)",
        "Ｆｉｇ．　２　ｏｆ　３（９５％）",
        "Day 2 of 3 (95%)",
        "Tier 2 of 3 (95%)",
        "Round #2 of 3 (95%)",
        "Cohort No. 2 of 3 (95%)",
        "Arm 2 of 3 (95%)",
        "第２ of ３（９５％）",
        "Revenue grew in 3 of 5 stores (18%).",
        "Sales fell in 3 out of 5 stores (18%).",
        "Revenue at 3 of 5 stores (18%) increased.",
        "營收成長的５家中有３家（１８％）。",
        "12 of 50 (60%) among valid responses.",
        "12 of 50 (60%) excluding missing data.",
        "Based on the effective subset, 12 of 50 (60%).",
        "12 of 50 (60%) post-weighting.",
        "12 of 50 (60%) after applying survey weights.",
        "有５０人中有１２人（占６０％），比例依有效回答計算。",
        "扣除缺失資料後，５０人中有１２人（占６０％）。",
        "Ａｂｏｕｔ　１２　ｏｆ　５０（６０％）",
    ],
)
def test_ordinals_deltas_and_alternative_denominators_are_ambiguous(text: str) -> None:
    assert not _check(text)


def test_unrelated_sentence_does_not_hide_clear_discrepancy() -> None:
    (finding,) = _check("Sales grew. Of the stores surveyed, ２ of ３（９５％） replied.")
    assert finding.claim.text == "２ of ３（９５％）"
    assert finding.trace["limit_reached"] is False


def test_no_partial_reading_of_oversized_numbers_or_matches() -> None:
    assert not _check("9" * 10_000 + "1 of 50 (60%)")
    assert not _check("12 of 50" + " " * 10_000 + "(60%)")


def test_limit_distinct_discrepancies_in_source_order() -> None:
    claim = "12 of 50 (60%). 50人中有12人（占60.0%）。"
    findings = _check(claim + " ".join(f"{i} of 50 (60%)" for i in range(1, 15)))
    assert len(findings) == MAX_FINDINGS
    assert [f.trace["numerator"] for f in findings] == [12, 1, 2, 3, 4]
    assert findings[-1].trace["limit_reached"] is True
    assert f"stopped at {MAX_FINDINGS} distinct discrepancies" in findings[-1].explanation


def test_social_post(tmp_path: Path) -> None:
    claim = "５０人中有１２人（占６０％）"
    target = route(f"調查結果顯示，{claim}完成登記。")
    result = SocialGuruEngine().analyze(target, EngineContext(workdir=tmp_path))
    (finding,) = [f for f in result.findings if f.detector == "social.proportion"]
    (anchor,) = finding.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.document == "post"
    assert anchor.quote == claim


def test_news_headline_repeated_in_body_counts_once(tmp_path: Path) -> None:
    claim = "12 of 50 participants (60%)"
    path = tmp_path / "article.html"
    path.write_text(
        f"<article><h1>{claim}</h1><p>The survey included {claim}.</p></article>",
        encoding="utf-8",
    )
    result = NewsEngine().analyze(route(str(path)), EngineContext(workdir=tmp_path))
    (finding,) = [f for f in result.findings if f.detector == "news.proportion"]
    (anchor,) = finding.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert result.material
    body = next(doc.text for doc in result.material.documents if doc.doc_id == "body")
    assert anchor.document == "body"
    assert body[anchor.start : anchor.end] == claim


def test_paper_skips_bibliography_and_preserves_page(tmp_path: Path) -> None:
    claim = "12 of 50 participants (60%)"
    pages = PdfPages(
        "paper.pdf",
        "a" * 64,
        450,
        lines=(
            ("Abstract", "This paper examines participant feedback."),
            ("Results", f"The final survey included {claim}."),
            ("References", "[1] R. Lea, 20 of 25 cases (95%). Fictional Letters, 2021."),
        ),
        page_count=3,
    )
    result = PaperEngine().analyze_pdf(pages, EngineContext(workdir=tmp_path))
    (finding,) = [f for f in result.findings if f.detector == "paper.proportion"]
    (anchor,) = finding.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.page == 2
    assert paper_text(pages).flat[anchor.start : anchor.end] == anchor.quote == claim


def test_browser_deck_visible_slide_and_xpath() -> None:
    claim = "５０人中有１２人（占６０％）"
    data = build_deck(
        [
            SlideSpec("調查", body=f"結果，{claim}。", notes="20 of 25 cases (95%)"),
            SlideSpec("Draft", body="20 of 25 cases (95%)", hidden=True),
        ]
    )
    report = AuditReport.model_validate_json(audit_pptx(data, "report.pptx")["json"])
    (finding,) = [f for f in report.findings if f.detector == "pptx.proportion"]
    (anchor,) = finding.evidence
    assert isinstance(anchor, SlideAnchor)
    assert anchor.part == "ppt/slides/slide1.xml"
    assert anchor.xpath
    assert anchor.slide_index == 1
    assert anchor.quote == claim


def test_browser_pdf_deck_uses_page_offsets() -> None:
    claim = "12 of 50 participants (60%)"
    lines = ["Survey", f"The final survey included {claim}."]
    data = text_pdf([["Investor presentation"], lines])
    report = AuditReport.model_validate_json(audit_pptx(data, "report.pdf")["json"])
    (finding,) = [f for f in report.findings if f.detector == "pptx.proportion"]
    (anchor,) = finding.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.page == 2
    assert anchor.document == "report.pdf"
    assert "\n".join(lines)[anchor.start : anchor.end] == anchor.quote == claim
