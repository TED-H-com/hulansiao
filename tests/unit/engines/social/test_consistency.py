from pathlib import Path

import pytest

from hulansiao.core.models import Basis, Finding, TextSpanAnchor
from hulansiao.core.router import route
from hulansiao.engines.base import EngineContext
from hulansiao.engines.social_guru import SocialGuruEngine


def _check(text: str, path: Path) -> list[Finding]:
    result = SocialGuruEngine().analyze(route(text), EngineContext(workdir=path))
    return [f for f in result.findings if f.detector == "social.internal_contradiction"]


@pytest.mark.parametrize(
    ("text", "basis"),
    [
        ("營收 4,800 萬。其他說明。營收 3,900 萬。", Basis.PROBABILISTIC),
        ("12 of 50 participants (60%). 營收達4,800萬。營收達3,900萬。", Basis.PROBABILISTIC),
        ("霧葉電子今年營收4,800萬元。\n霧葉電子今年營收3,900萬元。", Basis.DETERMINISTIC),
        ("Revenue was $48 million. Revenue was $39 million.", Basis.PROBABILISTIC),
    ],
)
def test_compare_post_sentences(text: str, basis: Basis, tmp_path: Path) -> None:
    (finding,) = _check(text, tmp_path)
    assert finding.basis is basis
    first, second = finding.evidence
    for span in (first, second):
        assert isinstance(span, TextSpanAnchor)
        assert span.document == "post"
        assert text[span.start : span.end] == span.quote


@pytest.mark.parametrize(
    "other",
    [
        "霧葉電子去年營收3,900萬元。",
        "霧葉電子今年營收預估3,900萬元。",
        "霧葉電子今年營收更正為3,900萬元。",
        "波紋電子今年營收3,900萬元。",
        "霧葉電子今年淨利3,900萬元。",
        "霧葉電子今年營收0.48億元。",
        "霧葉電子今年上半年營收3,900萬元。",
        "霧葉電子今年海外營收3,900萬元。",
    ],
)
def test_non_comparable_post_numbers(other: str, tmp_path: Path) -> None:
    assert not _check("霧葉電子今年營收4,800萬元。" + other, tmp_path)


@pytest.mark.parametrize("prefix", ["12 of 50 participants (60%).", "５０人中有１２人（占６０％）"])
def test_survey_line_cannot_become_revenue_subject(prefix: str, tmp_path: Path) -> None:
    text = f"{prefix}\n營收 4,800 萬\r\n  營收 3,900 萬。"
    result = SocialGuruEngine().analyze(route(text), EngineContext(workdir=tmp_path))
    assert sorted(f.detector for f in result.findings) == [
        "social.internal_contradiction",
        "social.proportion",
    ]
    finding = next(f for f in result.findings if f.detector == "social.internal_contradiction")
    assert finding.basis is Basis.PROBABILISTIC
    for span, expected in zip(finding.evidence, ["營收 4,800 萬", "營收 3,900 萬。"], strict=True):
        assert isinstance(span, TextSpanAnchor)
        assert text[span.start : span.end] == span.quote == expected


def test_manual_scan_page_label_is_not_a_company(tmp_path: Path) -> None:
    text = "[OCR 摘錄 第 1 頁]\n營收 4,800 萬。\n[OCR 摘錄 第 2 頁]\n營收 3,900 萬。"
    (conflict,) = _check(text, tmp_path)
    assert conflict.claim.text == "營收 4,800 萬。"


@pytest.mark.parametrize(
    "headings",
    [
        ("霧葉電子", "波紋電子"),
        ("2025年", "2026年"),
        ("今年實際", "今年預估"),
        ("星元", "星萬"),
    ],
)
def test_wrapped_heading_remains_with_amount(headings: tuple[str, str], tmp_path: Path) -> None:
    first, second = headings
    assert not _check(f"{first}\n營收 4,800 萬\n{second}\n營收 3,900 萬", tmp_path)
