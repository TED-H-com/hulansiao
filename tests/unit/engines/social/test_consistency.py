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
