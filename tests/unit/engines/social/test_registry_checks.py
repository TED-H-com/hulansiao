"""Registry checks: tools named as working after they were retired, and claimed abilities."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import (
    Basis,
    FindingTag,
    ImpactTier,
    RegistryAnchor,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.engines.social_guru.registry import parse_registry
from hulansiao.engines.social_guru.registry_checks import (
    capability_findings,
    retired_tool_findings,
)
from hulansiao.engines.social_guru.view import PostView
from hulansiao_testkit import guru

POST_DAY = date(2026, 12, 20)


def test_retired_tool_on_a_dated_post() -> None:
    view = guru.view(guru.post("Jules 每天自動寫程式、部署上線。", posted_on=POST_DAY))
    (finding,) = retired_tool_findings(view)
    assert finding.title == "Jules named as working after it became read-only"
    assert finding.verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert finding.basis is Basis.REGISTRY
    assert finding.confidence == 0.9
    assert finding.tags == (FindingTag.RETIRED_TOOL,)
    assert finding.claim.impact is ImpactTier.CORE_THESIS
    span, *notices = finding.evidence
    assert span == TextSpanAnchor(document="post", start=0, end=19, quote=view.post.text)
    assert all(isinstance(anchor, RegistryAnchor) for anchor in notices)
    assert [anchor.field for anchor in notices if isinstance(anchor, RegistryAnchor)] == [
        "status_timeline[2]",
        "status_timeline[3]",
    ]
    assert "The post, dated 2026-12-20, describes Jules doing work" in finding.explanation
    assert (
        "Google announced on 2026-10-29 that Jules would be discontinued from 2026-12-31"
        in finding.explanation
    )
    assert finding.trace["effective"] == "2026-11-12"
    assert finding.trace["post_dated"] is True


def test_full_product_name_is_more_certain() -> None:
    view = guru.view(guru.post("Google Jules 每天自動寫程式", posted_on=POST_DAY))
    (finding,) = retired_tool_findings(view)
    assert finding.confidence == 0.93


def test_undated_post_is_read_on_the_audit_date() -> None:
    view = guru.view(guru.post("Jules 每天自動寫程式"))
    (finding,) = retired_tool_findings(view)
    assert finding.confidence == 0.75
    assert "The post carries no date, so it was read as of the audit date 2026-12-30." in (
        finding.explanation
    )
    assert view.notices == (
        (
            "The post carries no publication date; dated tool facts were compared with the "
            "audit date 2026-12-30."
        ),
    )


def test_no_finding_before_the_notice_took_effect() -> None:
    view = guru.view(guru.post("Jules 每天自動寫程式", posted_on=date(2026, 11, 11)))
    assert retired_tool_findings(view) == []


def test_notices_published_after_the_audit_date_are_not_used() -> None:
    view = guru.view(
        guru.post("Jules 每天自動寫程式", posted_on=POST_DAY), audit_date=date(2026, 10, 28)
    )
    assert retired_tool_findings(view) == []
    assert "is later than the audit date 2026-10-28" in view.notices[0]


def test_past_tense_and_mere_mentions_are_not_work_claims() -> None:
    for text in ("去年 Jules 每天自動幫我寫程式", "Jules 是 Google 推出的 AI 工具"):
        assert retired_tool_findings(guru.view(guru.post(text, posted_on=POST_DAY))) == []


def test_later_sentences_are_supporting_detail() -> None:
    view = guru.view(guru.post("大家早安。\nIntegromat 每天自動跑我的流程。", posted_on=POST_DAY))
    (finding,) = retired_tool_findings(view)
    assert finding.title == "Integromat named as working after it became discontinued"
    assert finding.claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert finding.claim.text == "Integromat 每天自動跑我的流程。"


def test_merged_tool_takes_its_successors_status() -> None:
    dated = guru.view(guru.post("OpenAI Operator 每天自動幫我訂位", posted_on=POST_DAY))
    assert retired_tool_findings(dated) == []
    undated = guru.view(guru.post("OpenAI Operator 每天自動幫我訂位"))
    (finding,) = retired_tool_findings(undated)
    assert finding.trace["status_holder"] == "chatgpt_agent"
    assert "(OpenAI Operator was merged into ChatGPT agent mode)" in finding.explanation
    entries = [a.entry_id for a in finding.evidence if isinstance(a, RegistryAnchor)]
    assert entries == ["chatgpt_agent", "operator"]


def test_notebook_credited_with_running_other_agents() -> None:
    view = guru.view(guru.post("NotebookLM 經理自動管理所有 AI 員工", posted_on=POST_DAY))
    (finding,) = capability_findings(view)
    assert finding.title == (
        "Gemini Notebook (formerly NotebookLM) credited with an undocumented ability "
        "(orchestrate agents)"
    )
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.basis is Basis.REGISTRY
    assert finding.confidence == 0.75
    assert finding.tags == (FindingTag.CAPABILITY_MISMATCH,)
    anchor = finding.evidence[1]
    assert isinstance(anchor, RegistryAnchor)
    assert (anchor.entry_id, anchor.field) == ("gemini_notebook", "capabilities[2]")
    assert "“管理所有 AI”" in finding.explanation
    assert "Not corroborated as of 2026-12-30" in finding.explanation


def test_ability_cues_count_only_in_the_tools_own_clause() -> None:
    view = guru.view(guru.post("NotebookLM 整理筆記，Manus 管理所有 AI 員工", posted_on=POST_DAY))
    assert capability_findings(view) == []


def test_plan_restriction() -> None:
    view = guru.view(guru.post("Gemini CLI 用免費額度每天自動寫程式", posted_on=POST_DAY))
    (finding,) = capability_findings(view)
    assert finding.title == "Gemini CLI used on a plan its vendor had stopped serving"
    assert finding.verdict is Verdict.CONTRADICTED_BY_SOURCE
    assert finding.confidence == 0.85
    assert finding.trace["applies_to"] == ["免費"]
    assert "On June 18, 2026" in finding.explanation
    before = guru.view(guru.post("Gemini CLI 用免費額度每天自動寫程式", posted_on=date(2026, 6, 1)))
    assert capability_findings(before) == []


_RULED_OUT = """
format: hulansiao.ai_tool_registry/1
as_of: 2026-12-30
entries:
  - id: chatbot_x
    name: Chatbot X
    vendor: Fictional Vendor
    category: chat_assistant
    aliases: [Chatbot X]
    capabilities:
      - id: scheduled_runs
        support: not_available
        source_url: https://vendor.example/docs/limits
        quote: "Chatbot X cannot run on a schedule."
        as_of: 2026-12-01
"""


def test_ability_the_vendor_rules_out() -> None:
    registry = parse_registry(_RULED_OUT)
    post = guru.post("Chatbot X 每天定時幫我回覆客戶", posted_on=POST_DAY)
    (finding,) = capability_findings(PostView(post, audit_date=guru.AUDIT_DAY, registry=registry))
    assert (
        finding.title == "Chatbot X credited with an ability its vendor rules out (scheduled runs)"
    )
    assert finding.verdict is Verdict.CONTRADICTED_BY_SOURCE
    assert finding.confidence == 0.85
    assert "states that this is not available" in finding.explanation
