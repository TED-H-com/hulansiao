"""Lexical checks on the post text: engagement bait and AI-workforce claims without artifacts."""

from __future__ import annotations

from hulansiao.core.models import Basis, FindingTag, ImpactTier, TextSpanAnchor, Verdict
from hulansiao.engines.social_guru.rhetoric import (
    engagement_bait_findings,
    zero_artifact_findings,
)
from hulansiao_testkit import guru

_BAIT = "想要同一套 AI 組織圖？留言「AI」我私訊你完整流程，留言+1 拿模板！"


def test_comment_for_a_resource() -> None:
    view = guru.view(guru.post(_BAIT))
    (finding,) = engagement_bait_findings(view)
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.claim.impact is ImpactTier.BACKGROUND_TRIVIA
    assert finding.confidence == 0.8
    assert finding.tags == (FindingTag.ENGAGEMENT_BAIT,)
    assert finding.trace["matches"] == ["留言「AI」我私訊你", "留言+1 拿"]
    assert finding.trace["patterns"] == [
        "comment +1",
        "comment a keyword to receive",
        "private message offer",
    ]
    spans = [a for a in finding.evidence if isinstance(a, TextSpanAnchor)]
    assert [_BAIT[a.start : a.end] for a in spans] == ["留言「AI」我私訊你", "留言+1 拿"]
    assert finding.claim.text == "留言「AI」我私訊你完整流程，留言+1 拿模板！"


def test_english_bait() -> None:
    view = guru.view(guru.post("Comment AGENT below to get the full template."))
    (finding,) = engagement_bait_findings(view)
    assert finding.confidence == 0.75
    assert finding.trace["patterns"] == ["comment a keyword to receive"]


def test_no_bait() -> None:
    assert engagement_bait_findings(guru.view(guru.post("歡迎留言分享你的看法。"))) == []


def test_workforce_claim_without_anything_to_check() -> None:
    text = "我們是 13 個 AI 員工、零真人的公司。上個月營收 NT$1,280,000，滿意度 98%。"
    view = guru.view(guru.post(text))
    (finding,) = zero_artifact_findings(view)
    assert finding.title == "AI-workforce claim with nothing to check it against"
    assert finding.claim.impact is ImpactTier.CORE_THESIS
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence == 0.8
    assert finding.tags == (FindingTag.ZERO_ARTIFACT,)
    (anchor,) = finding.evidence
    assert isinstance(anchor, TextSpanAnchor)
    assert anchor.quote == "我們是 13 個 AI 員工、零真人的公司。"
    assert finding.trace["claims"] == ["13 個 AI 員工", "零真人"]
    assert "The figures it gives (NT$1,280,000, 98%) carry no source." in finding.explanation


def test_english_workforce_claim() -> None:
    view = guru.view(guru.post("We are a zero-human company run by 13 AI agents."))
    (finding,) = zero_artifact_findings(view)
    assert finding.trace["claims"] == ["zero-human", "13 AI agents"]


def test_linked_work_or_no_claim_means_no_finding() -> None:
    linked = guru.post(
        "我們是 13 個 AI 員工的公司，原始碼在 https://gitlab.com/yam-planet-fictional/agents"
    )
    assert zero_artifact_findings(guru.view(linked)) == []
    assert zero_artifact_findings(guru.view(guru.post("我們團隊有 13 位工程師。"))) == []


def test_long_numeric_runs_and_staff_counts_do_not_claim_zero_employees() -> None:
    text = "9" * 64_000 + "。我們有 10 名員工，20 位真人。"
    assert not guru.view(guru.post(text)).workforce
    for claim in ("0 名員工", "十三位 AI 代理", "20 AI agents"):
        view = guru.view(guru.post(f"我們有 {claim}。"))
        (hit,) = view.workforce
        assert hit.doc.text[hit.start : hit.end] == claim


def test_malformed_link_is_neither_a_crash_nor_a_supporting_artifact() -> None:
    view = guru.view(guru.post("We have 13 AI agents. https://[broken"))
    assert not view.artifacts
    assert len(zero_artifact_findings(view)) == 1


def test_many_workforce_claims_keep_the_first_three_sentences_and_all_claim_types() -> None:
    text = "我們有13個 AI 員工。" * 1_000 + "團隊有0位真人。"
    view = guru.view(guru.post(text))
    (finding,) = zero_artifact_findings(view)
    assert len(finding.evidence) == 3
    assert finding.trace["claims"] == ["13個 AI 員工", "0位真人"]
