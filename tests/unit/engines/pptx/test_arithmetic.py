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
        "共有200人，其中40人滿意，不滿意度為50%。",
        "共有200人，其中40人滿意，女性占比為50%。",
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


@pytest.mark.parametrize(
    ("template", "right", "wrong", "operation", "computed"),
    [
        ("上季收到400件申請，本季降至300件，季減{}%。", "25", "40", "change", "-25"),
        ("住房率由去年同期的52%升至61%，提高了{}個百分點。", "9", "11", "percentage_points", "9"),
        ("出席率由52.5%降至40.5%，降低了{}個百分點。", "12", "22", "percentage_points", "-12"),
        ("今年有216個攤位，去年有117個，今年比去年多了{}個。", "99", "89", "difference", "99"),
        ("本月售出120本，上月售出150本，本月較上月少{}本。", "30", "35", "difference", "30"),
        ("場租為16萬元、交通費為9萬元、器材租金為5萬元，三項合計{}萬元。", "30", "32", "sum", "30"),
        ("上午場有42人次參加，下午場有57人次參加，兩場合計{}人次。", "99", "89", "sum", "99"),
        ("四家分店上月共售出2,400杯咖啡，平均每家售出{}杯。", "600", "500", "average", "600"),
        ("3家分店共售出1,000杯咖啡，平均每家售出{}杯。", "333.33", "400", "average", "333.333333"),
        (
            "以每張580元的價格採購了12張椅子，椅子總價為{}元。",
            "6,960",
            "7,050",
            "unit_price",
            "6960",
        ),
        ("本季營收由上季的800萬元增至1,200萬元，季增{}%。", "50", "30", "change", "50"),
        ("去年配送8,000件包裹，今年配送5,600件，年減{}%。", "30", "50", "change", "-30"),
        ("付費訂戶從年初的500戶增加到年底的600戶，全年成⻑了{}%。", "20", "30", "change", "20"),
        ("本月接獲300件客訴，較上月的500件減少{}%。", "40", "20", "change", "-40"),
        ("本期營收300萬元，較前期的200萬元成長{}%。", "50", "40", "change", "50"),
        ("加班時數由16,000小時降至12,000小時，減幅為{}%。", "25", "35", "change", "-25"),
    ],
)
def test_period_and_total_claims(
    tmp_path: Path, *, template: str, right: str, wrong: str, operation: str, computed: str
) -> None:
    lines = ((template.format(right),), (template.format(wrong),))
    result = PptxEngine().analyze_pdf(
        PdfPages("sample.pdf", "b" * 64, 1024, lines=lines, page_count=2), EngineContext(tmp_path)
    )
    (positive,) = result.verifications
    (problem,) = result.findings
    assert positive.verdict is Verdict.VERIFIED
    assert problem.verdict is Verdict.INTERNAL_CONTRADICTION
    for index, finding in enumerate((positive, problem), 1):
        assert finding.trace["operation"] == operation
        assert finding.trace["computed"] == computed
        assert finding.trace["formula"]
        (anchor,) = finding.evidence
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.page == index
        assert anchor.quote == lines[index - 1][0][anchor.start : anchor.end]


@pytest.mark.parametrize(
    "claim",
    [
        "今年營收100萬元，去年利潤80萬元，今年比去年多40萬元。",
        "本月售出100本，上月售出120份，本月較上月少30本。",
        "本季營收由上季的800萬元增至1,200萬元，年增30%。",
        "本季營收由上季的800萬元增至1,200萬元，季減30%。",
        "業績從100萬元成長至150萬元，年增10%。",
        "上季收到400件，本季降至300件，季減24%。",
        "去年配送800件包裹，今年配送600件，月減25%。",
        "去年配送800件包裹，今年回收600件，年減25%。",
        "本期營收300萬元，較前期的0萬元成長20%。",
        "本月營收300萬元，較上月的200美元成長25%。",
        "本月營收300萬元，較上月的200萬元年化成長25%。",
        "本月營收300萬元，較上月的200萬元成長25%？",
        "本月營收300萬元，較上月的200萬元成長25%（經調整）。",
        "入住率從20%升至40%，提高了20%。",
        "入住率由20%升至40%，提高了21個百分點。",
        "房租10萬元、交通費5萬元，三項合計22萬元。",
        "房租10萬元、交通費5萬元，兩項合計16萬元。",
        "房租10萬元、交通費5美元，兩項合計22萬元。",
        "今年訂單150件、其中國內100件，兩項合計150件。",
        "三家分店共售出240杯，平均每人售出20杯。",
        "三家分店共售出240杯，平均每家售出20箱。",
        "十三家分店共售出240杯，平均每家售出20杯。",
        "零家分店共售出240杯，平均每家售出20杯。",
        "每張500元採購5張椅子，含稅總價為2700元。",
        "每張500元採購5張椅子，折扣後總價為2400元。",
        "每張500元採購5箱椅子，椅子總價為2700元。",
        "每張500元採購5張椅子，椅子總價為2700美元。",
    ],
)
def test_ignore_mismatched_periods_units_and_unrelated_totals(claim: str) -> None:
    assert not arithmetic_findings([_source(claim)])


def test_large_product_is_safe_to_compare_at_fine_precision() -> None:
    source = _source("每張999999999999元採購999999999999張椅子，總價為8.000001元。")
    (problem,) = arithmetic_findings([source])
    assert problem.verdict is Verdict.INTERNAL_CONTRADICTION
    assert problem.trace["computed"] == str(999_999_999_999**2)


@pytest.mark.parametrize(
    ("template", "rate"),
    [
        ("今年送驗的32件，佔本批80件的{}%。", 40),
        ("技術人員80位，占所有員工250人的{}%。", 32),
        ("回收了72份，共寄出120份，問卷回收率為{}%。", 60),
        ("學員中有120人續訂，以全體300人為分母，續訂率為{}%。", 40),
        ("本期資料核准36件，資料總數為120件，核准率達{}%。", 30),
        (
            "We sampled 450 items from our shipment of 1,500, accounting for {}% of the shipment.",
            30,
        ),
        ("Our poll got 280 responses from 400 invitations, for a response rate of {}%.", 70),
        ("Responses numbered 40 out of 400 responses, or {}%.", 10),
        ("The team inspected 21 units out of 60 units, representing {}% of the units.", 35),
        ("The panel approved 63 of the 90 applications, for an approval rate of {}%.", 70),
        ("With 75 designers among 500 employees, designers account for {}% of staff.", 15),
    ],
)
def test_subsets_before_denominators(template: str, rate: int) -> None:
    for stated in (rate, rate + 8):
        text = template.format(stated)
        (finding,) = arithmetic_findings([_source(text)])
        assert finding.trace["computed"] == str(rate)
        assert finding.trace["operation"] == "proportion"
        assert finding.verdict is (
            Verdict.VERIFIED if stated == rate else Verdict.INTERNAL_CONTRADICTION
        )
        assert finding.claim.text in text


@pytest.mark.parametrize(
    "text",
    [
        "去年挑選的100件占全部今年1000件的30%。",
        "提案核准36件，申請總數為120件，核准率達30%。",
        "學員中有120人續訂，以全體300人為分母，通過率為40%。",
        "約300人，占全部員工1000人的40%。",
        "討論100件，另有120件，核准率30%。",
        "There were 40 responses from 120 invitations, for a weighted response rate of 50%.",
        "They inspected 30 items out of 70 orders, representing 60%.",
        "They inspected 30 items from a batch of 70, accounting for 60% of sales.",
        "With 25 employees among 125 participants, employees represent 20% of staff.",
        "Reviewers rejected 50 of 100 proposals, for an acceptance rate of 60%.",
        "We received 80 replies to 100 surveys, a response rate of 70% for those under 25.",
        "Sales grew in 35 out of 50 stores, or 50%.",
        "We received 1.5 replies to 4 surveys, a response rate of 25%.",
        "We received 0 replies to 0 surveys, a response rate of 50%.",
        "An estimated 35 out of 50 people, or 50%.",
        "We received 30 responses from 110 invitations, for a response rate of 50%?",
    ],
)
def test_require_matching_subjects_populations_and_periods(text: str) -> None:
    assert not arithmetic_findings([_source(text)])


@pytest.mark.parametrize(
    ("template", "rate"),
    [
        ("庫存由 360 箱升至 450 箱，增幅 {}%。", 25),
        ("用戶數從 90 戶擴增為 117 戶，成長 {}%。", 30),
        ("上月售出 2,500 張，本月售出 3,000 張，較上月增加 {}%。", 20),
        ("去年接待 2,500 人，今年接待 2,000 人，接待人數年減 {}%。", 20),
        ("The inventory climbed from 350 to 420 packages, a gain of {}%.", 20),
        ("Dispatches moved down from 250 to 175 parcels, a loss of {}%.", 30),
        ("Shipments were 250 last month and 275 this month, up {}%.", 10),
        ("Orders stood at 700 last week and 560 this week, down {}%.", 20),
        (
            "Hits went from 30 last quarter to 39 this quarter, a {}% quarter-over-quarter rise.",
            30,
        ),
        (
            "Customers moved from 5,000 last year to 4,000 this year, a {}% year-on-year decline.",
            20,
        ),
        ("The network expanded from 200 to 290, growing by {}%.", 45),
        ("Sales moved up from 800 items to 1,000 items, a gain of {}%.", 25),
    ],
)
def test_growth_uses_the_same_time_basis_and_never_counts_twice(
    tmp_path: Path, template: str, rate: int
) -> None:
    # Keep corrected and uncorrected results in separate reports. Putting
    # contradictory annual rates together is itself a cross-page issue.
    for stated in (rate, rate + 8):
        text = template.format(stated)
        result = PptxEngine().analyze_pdf(
            PdfPages("changes.pdf", "f" * 64, 123, lines=((text,),), page_count=1),
            EngineContext(tmp_path),
        )
        (check,) = (*result.findings, *result.verifications)
        assert check.verdict is (
            Verdict.VERIFIED if stated == rate else Verdict.INTERNAL_CONTRADICTION
        )
        assert check.trace["operation"] == "change"
        assert abs(int(str(check.trace["computed"]))) == rate
        (anchor,) = check.evidence
        assert isinstance(anchor, TextSpanAnchor)
        assert anchor.page == 1
        assert anchor.quote == text[anchor.start : anchor.end]


@pytest.mark.parametrize(
    "claim",
    [
        "上月售出120張，本月售出159張，較上季增加30%。",
        "去年接待250人，今年接待200人，獲獎人數年減20%。",
        "去年受理250件，今年受理200件，受理人數年減20%。",
        "預計分店數從90家擴增為117家，成長30%。",
        "Projected sales expanded from 200 to 290, growing by 45%.",
        "Orders moved up from 700 to 940 thousand tickets, a gain of 50%.",
        "Sales moved up from 700 crates to 940 packages, a gain of 50%.",
        "Intake rose from 100 to 140 items, a decrease of 10%.",
        "Clients served went from 200 last year to 250 this year, a 25% quarter-on-quarter rise.",
        "Clients served went from 200 last year to 250 this month, a 25% year-on-year rise.",
        "Clients served were 200 last year and 250 this year, up 10% among paid members.",
        "Clients served were 200 last year and 250 this year, up 24%.",
        "Clients served were 0 last year and 250 this year, up 24%.",
        "Client rank moved up from 450 to 370, a gain of 25%.",
        "Intake rose from 100 to -500 parcels, a gain of 10%.",
        "Intake rose from 100 to 500 parcels, an increase of 10%?",
    ],
)
def test_growth_guardrails(tmp_path: Path, claim: str) -> None:
    result = PptxEngine().analyze_pdf(
        PdfPages("statement.pdf", "e" * 64, 123, lines=((claim,),), page_count=1),
        EngineContext(tmp_path),
    )
    assert not (*result.findings, *result.verifications)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("收到 90 件申請，其中 45 件獲准參展，核准率為 50%。", Verdict.VERIFIED),
        ("收到 90 件申請，其中 45 件獲准參展，錄取率為 80%。", Verdict.INTERNAL_CONTRADICTION),
        (
            "Of the 80 trainees enrolled in the course, 40 completed it, a completion rate of 50%.",
            Verdict.VERIFIED,
        ),
        (
            "Among 150 candidates, 60 were accepted, an acceptance rate of 65%.",
            Verdict.INTERNAL_CONTRADICTION,
        ),
    ],
)
def test_rate_matches_cohort_outcome(text: str, expected: Verdict) -> None:
    (finding,) = arithmetic_findings([_source(text)])
    assert finding.verdict is expected
    assert finding.trace["operation"] == "proportion"


@pytest.mark.parametrize(
    "text",
    [
        "收到 90 件申請，其中 45 件未獲准參展，錄取率為 80%。",
        "收到 90 件申請，其中 45 件獲准參展，入場率為 80%。",
        "收到 90 件申請，其中 45 件獲准補件，錄取率為 80%。",
        "Among 150 candidates, 60 were rejected, an acceptance rate of 65%.",
        "Of the 80 trainees, 40 completed it, a weighted completion rate of 80%.",
        "Of the 80 trainees, 40 completed it, a pass rate of 80%.",
        "Of the 80 trainees, 40 completed it, a completion rate of 50% last year.",
    ],
)
def test_separate_events_do_not_inherit_the_denominator(text: str) -> None:
    assert not arithmetic_findings([_source(text)])
