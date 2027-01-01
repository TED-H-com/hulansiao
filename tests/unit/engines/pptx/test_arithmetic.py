"""Check matched and mismatched equations, including the exact source evidence."""

from pathlib import Path

import pytest

from hulansiao.core.models import Basis, Severity, SlideAnchor, TextSpanAnchor, Verdict
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao.engines.pptx_forensics.arithmetic import arithmetic_findings
from hulansiao.engines.proportions import ProportionSource
from hulansiao_testkit.decks import SlideSpec, build_deck


def _source(text: str) -> ProportionSource:
    def anchor(start: int, end: int) -> TextSpanAnchor:
        return TextSpanAnchor(document="report", start=start, end=end, quote=text[start:end])

    return ProportionSource(text, anchor)


@pytest.mark.parametrize(
    ("template", "right", "wrong", "computed"),
    [
        ("本月售出２０0本書，其中小說 60 本，占總銷量的{}。", "３０％", "３５％", "30"),
        ("共回收200份問卷，有120人勾選滿意，滿意度為{}。", "六成", "七成", "60"),
        ("營收為1,200萬元，海外營收240萬元，海外營收占比為{}。", "20%", "30%", "20"),
        ("共有90名會員，其中30名未滿21歲，約占全體會員的{}。", "三分之一", "四分之一", "33.333333"),
        ("105份有效問卷中，有21份來自首次參加的觀眾，占比為{}。", "20%", "25%", "20"),
        ("共100名學員參加測驗，75人及格，及格率為{}。", "75%", "20%", "75"),
        ("抽驗300件成品，發現其中15件不合格，本批的不合格率為{}。", "5%", "12%", "5"),
        ("售出的500本書裡，親子讀物佔{}，共售出60本。", "12%", "32%", "12"),
        ("收到350件補助申請，最終核准280件，核准率達{}。", "80%", "65%", "80"),
        ("共有120間客房，昨晚有24間入住，入住的客房占全部客房的{}。", "20%", "25%", "20"),
        ("受訪者共８0人，其中20人表示滿意，滿意度為{}。", "25%", "45%", "25"),
    ],
)
def test_share_claims(template: str, right: str, wrong: str, computed: str) -> None:
    for stated, verdict in ((right, Verdict.VERIFIED), (wrong, Verdict.INTERNAL_CONTRADICTION)):
        text = "報告。" + template.format(stated) + "未完。"
        (finding,) = arithmetic_findings([_source(text)])
        assert finding.verdict is verdict
        assert finding.basis is Basis.DETERMINISTIC
        assert finding.severity is (Severity.INFO if stated == right else Severity.HIGH)
        assert finding.trace["operation"] == "proportion"
        assert finding.trace["computed"] == computed
        assert "÷" in str(finding.trace["formula"])
        (location,) = finding.evidence
        assert isinstance(location, TextSpanAnchor)
        assert location.quote == text[location.start : location.end] == template.format(stated)[:-1]


@pytest.mark.parametrize(
    "claim",
    [
        "共200人，其中40人，占總營收的50%。",
        "共有200人，其中40件，占比為50%。",
        "共200人，其中40人，加權後占比為50%。",
        "共200人，其中40人，占比為50%？",
        "共約 200人，其中40人，占比為50%。",
        "共0人，其中0人，占比為50%。",
        "共20人，其中40人，占比為50%。",
        "共200人，其中40人，占比為21%。",
        "共200人，其中40人，占比為零分之一。",
        "共200人，其中40人（占50%）。",
        "第200人，其中40人，占比為50%。",
        "抽驗200件，其中40件不合格，合格率為80%。",
        "共有200人，40人出席，滿意度為50%。",
        "共200人，其中40人，占比為50%，另有20人未納入。",
        "共200人，其中40人。占比為50%。",
        "共200人，其中40人，占比為50%至70%。",
        "共200人，其中40人，占比為50%%。",
        "共2,00人，其中40人，占比為50%。",
        "共200人，其中40人。占比為50%？",
        "共200人，其中40人，占比為50%（扣除未回覆者）。",
        "營收100萬元，海外營收40美元，海外營收占比為20%。",
        "共" + "9" * 10_000 + "人，其中40人，占比為50%。",
    ],
)
def test_ignore_ambiguous_or_qualified_share_claims(claim: str) -> None:
    assert not arithmetic_findings([_source(claim)])


def test_same_numbers_different_topics_keep_both_anchors(tmp_path: Path) -> None:
    survey = "共回收200份問卷，有120人勾選滿意，滿意度為六成。"
    funding = "收到200件補助申請，最終核准120件，核准率達60%。"
    lines = ((survey,), (survey,), (funding,))
    result = PptxEngine().analyze_pdf(
        PdfPages("report.pdf", "a" * 64, 123, lines=lines, page_count=len(lines)),
        EngineContext(tmp_path),
    )
    assert not result.findings
    assert len(result.verifications) == 2
    for check, page in zip(result.verifications, (1, 3), strict=True):
        assert check.detector == "pptx.arithmetic"
        (anchor,) = check.evidence
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.page == page
        assert anchor.quote == lines[page - 1][0][:-1]


def test_only_visible_slide_content_checked(tmp_path: Path) -> None:
    statement = "共有 500 人，其中100人，占比為 60%。"
    other = "共有 300 人，其中100人，占比為 60%。"
    deck = build_deck(
        [SlideSpec("統計", body=statement, notes=other), SlideSpec("草稿", body=other, hidden=True)]
    )
    result = PptxEngine().analyze_bytes(deck, "sample.pptx", EngineContext(tmp_path))
    (finding,) = [f for f in result.findings if f.detector == "pptx.arithmetic"]
    (anchor,) = finding.evidence
    assert isinstance(anchor, SlideAnchor)
    assert anchor.slide_index == 1
    assert anchor.quote == statement[:-1]
