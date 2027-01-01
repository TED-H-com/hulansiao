"""The bundled AI tool registry: coverage, dated vendor statements, validation and matching."""

from __future__ import annotations

import copy
from datetime import date
from typing import Any

import pytest
import yaml

from hulansiao.core.errors import ConfigError
from hulansiao.core.models import RegistryAnchor
from hulansiao.engines.social_guru.registry import (
    CapabilityId,
    Support,
    ToolMatcher,
    ToolStatus,
    load_registry,
    parse_registry,
    registry_anchor,
)

AUDIT = date(2026, 12, 30)


def test_registry_covers_the_tools_guru_posts_name() -> None:
    registry = load_registry()
    ids = {entry.id for entry in registry.entries}
    assert {
        "jules",
        "gemini_notebook",
        "chatgpt",
        "codex",
        "claude",
        "claude_code",
        "gemini_cli",
        "github_copilot",
        "cursor",
        "devin",
        "manus",
        "perplexity",
        "n8n",
        "make",
        "zapier",
    } <= ids
    assert registry.as_of == AUDIT
    assert load_registry() is registry


def test_every_dated_statement_quotes_a_vendor_page() -> None:
    for entry in load_registry().entries:
        for event in entry.status_timeline:
            assert event.source_url.startswith("https://"), entry.id
            assert event.quote.strip() == event.quote, entry.id
            assert event.as_of <= AUDIT, entry.id


def test_jules_is_read_only_after_the_notice_and_winds_down_at_year_end() -> None:
    jules = load_registry().get("jules")
    assert jules.sunset_or_readonly_date is not None
    assert jules.sunset_or_readonly_date.date == date(2026, 11, 12)
    on_post_day = jules.status_on(date(2026, 12, 20), audit_date=AUDIT)
    assert on_post_day is not None
    assert on_post_day.status is ToolStatus.READ_ONLY
    assert on_post_day.published == date(2026, 10, 29)
    assert "read-only" in on_post_day.quote
    before = jules.status_on(date(2026, 11, 11), audit_date=AUDIT)
    assert before is not None
    assert before.status is ToolStatus.ACTIVE
    wind_down = jules.status_on(date(2026, 12, 31), audit_date=date(2026, 12, 31))
    assert wind_down is not None
    assert wind_down.status is ToolStatus.DISCONTINUED
    assert wind_down.scheduled
    assert wind_down.quote == "Jules will wind down on December 31, 2026."


def test_statements_published_after_the_audit_date_are_not_used() -> None:
    jules = load_registry().get("jules")
    event = jules.status_on(date(2026, 12, 20), audit_date=date(2026, 10, 28))
    assert event is not None
    assert event.status is ToolStatus.ACTIVE


def test_gemini_notebook_has_a_preview_api_but_no_documented_orchestration() -> None:
    notebook = load_registry().get("gemini_notebook")
    assert "NotebookLM" in notebook.aliases
    assert notebook.has_public_autonomous_api is not None
    assert notebook.has_public_autonomous_api.support is Support.PARTIAL
    orchestrate = notebook.capability(CapabilityId.ORCHESTRATE_AGENTS)
    mcp = notebook.capability(CapabilityId.MCP_SERVER)
    assert orchestrate is not None
    assert orchestrate.support is Support.UNDOCUMENTED
    assert mcp is not None
    assert mcp.support is Support.DOCUMENTED
    assert notebook.capability(CapabilityId.HEADLESS_CLI) is None


def test_undated_and_merged_statuses() -> None:
    registry = load_registry()
    agent = registry.get("chatgpt_agent")
    active = agent.status_on(date(2026, 12, 20), audit_date=AUDIT)
    gone = agent.status_on(AUDIT, audit_date=AUDIT)
    assert active is not None
    assert active.status is ToolStatus.ACTIVE
    assert gone is not None
    assert gone.status is ToolStatus.DISCONTINUED
    assert gone.effective is None
    operator = registry.get("operator").status_on(date(2026, 12, 20), audit_date=AUDIT)
    assert operator is not None
    assert operator.status is ToolStatus.MERGED
    assert operator.successor == "chatgpt_agent"


def test_plan_restrictions_are_separate_from_the_general_status() -> None:
    cli = load_registry().get("gemini_cli")
    general = cli.status_on(date(2026, 12, 20), audit_date=AUDIT)
    assert general is not None
    assert general.status is ToolStatus.ACTIVE
    (restriction,) = cli.restrictions_on(date(2026, 12, 20), audit_date=AUDIT)
    assert "AI Pro" in restriction.applies_to
    assert cli.restrictions_on(date(2026, 6, 17), audit_date=AUDIT) == ()


def test_registry_anchor_carries_the_quote_and_source() -> None:
    jules = load_registry().get("jules")
    event = jules.status_on(date(2026, 12, 20), audit_date=AUDIT)
    assert event is not None
    field = f"status_timeline[{jules.timeline_index(event)}]"
    anchor = registry_anchor(jules, field, event)
    assert anchor == RegistryAnchor(
        entry_id="jules",
        field="status_timeline[2]",
        as_of=AUDIT,
        source_url=event.source_url,
        quote=event.quote,
    )


# --------------------------------------------------------------------------- validation

_FACT: dict[str, Any] = {
    "source_url": "https://vendor.example/notice",
    "quote": "The tool is read-only from today.",
    "as_of": "2026-12-01",
}


def _minimal() -> dict[str, Any]:
    return {
        "format": "hulansiao.ai_tool_registry/1",
        "as_of": "2026-12-30",
        "entries": [
            {
                "id": "tool_a",
                "name": "Tool A",
                "vendor": "Vendor",
                "category": "coding_agent",
                "aliases": ["Tool A"],
                "status_timeline": [
                    {"status": "active", "effective": "2026-01-01", **_FACT},
                    {"status": "read_only", "effective": "2026-11-01", **_FACT},
                ],
                "sunset_or_readonly_date": {"date": "2026-11-01", "label": "read-only", **_FACT},
            }
        ],
    }


def _parse(data: dict[str, Any]) -> None:
    parse_registry(yaml.safe_dump(data, allow_unicode=True), source="test.yaml")


def test_minimal_registry_is_valid() -> None:
    registry = parse_registry(yaml.safe_dump(_minimal()))
    assert [entry.id for entry in registry.entries] == ["tool_a"]


def _with(change: str) -> dict[str, Any]:
    data = copy.deepcopy(_minimal())
    entry = data["entries"][0]
    timeline = entry["status_timeline"]
    if change == "alias collision":
        data["entries"].append({**copy.deepcopy(entry), "id": "tool_b", "aliases": ["TOOL a"]})
    elif change == "duplicate id":
        data["entries"].append({**copy.deepcopy(entry), "aliases": ["Tool B"]})
    elif change == "scheduled before announcement":
        timeline[1].update(scheduled=True, published="2026-11-01")
    elif change == "checked after the registry":
        timeline[0]["as_of"] = "2027-01-02"
    elif change == "unsorted timeline":
        timeline.reverse()
    elif change == "sunset mismatch":
        entry["sunset_or_readonly_date"]["date"] = "2026-10-01"
    elif change == "retired without sunset":
        del entry["sunset_or_readonly_date"]
    elif change == "restricted without audience":
        timeline.append({"status": "restricted", "effective": "2026-12-01", **_FACT})
    elif change == "audience on a general event":
        timeline[0]["applies_to"] = ["free tier"]
    elif change == "multi-line quote":
        timeline[0]["quote"] = "first line\nsecond line"
    elif change == "plain http source":
        timeline[0]["source_url"] = "http://vendor.example/notice"
    elif change == "unknown successor":
        timeline[1]["successor"] = "nowhere"
    elif change == "no names":
        entry["aliases"] = []
    elif change == "published after checked":
        timeline[0]["published"] = "2026-12-02"
    elif change == "boolean support level":
        entry["has_public_autonomous_api"] = {"support": True, **_FACT}
    elif change == "capability twice":
        entry["capabilities"] = [{"id": "public_api", "support": "documented", **_FACT}] * 2
    elif change == "sunset without retired event":
        timeline[1]["status"] = "active"
    elif change == "scheduled without announcement":
        timeline[1]["scheduled"] = True
    elif change == "id not a slug":
        entry["id"] = "Tool-A"
    return data


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("alias collision", "tool_b: alias 'TOOL a' is used by tool_a and tool_b"),
        ("duplicate id", "entries: registry ids must be unique"),
        ("scheduled before announcement", "tool_a.status_timeline.1: a scheduled event must"),
        ("checked after the registry", "tool_a.status_timeline.0: a fact is checked after"),
        ("unsorted timeline", "effective-date order"),
        ("sunset mismatch", "must equal the first retired event date"),
        ("retired without sunset", "no sunset_or_readonly_date"),
        ("restricted without audience", "applies_to"),
        ("audience on a general event", "only meaningful for restricted"),
        ("multi-line quote", "status_timeline.0.quote: Value error, quote must be a single"),
        ("plain http source", "https URL"),
        ("unknown successor", "unknown successor 'nowhere'"),
        ("no names", "tool_a: has no names to match"),
        ("published after checked", "published must not be after as_of"),
        ("boolean support level", "support"),
        ("capability twice", "tool_a: lists a capability twice"),
        ("sunset without retired event", "has a sunset date but no retired status event"),
        ("scheduled without announcement", "needs both effective and published dates"),
        ("id not a slug", "registry id 'Tool-A' must be a lowercase slug"),
    ],
)
def test_invalid_registries_are_rejected(change: str, message: str) -> None:
    with pytest.raises(ConfigError, match=r"test\.yaml failed validation") as caught:
        _parse(_with(change))
    assert message in caught.value.message
    assert "verbatim quote" in caught.value.hint


def test_every_problem_is_counted_and_the_first_is_named() -> None:
    data = _with("scheduled before announcement")
    data["entries"][0]["status_timeline"][0]["as_of"] = "2027-01-02"
    with pytest.raises(ConfigError) as caught:
        _parse(data)
    assert caught.value.message == (
        "test.yaml failed validation: 2 problem(s); first: tool_a.status_timeline.0: "
        "a fact is checked after the registry as_of 2026-12-30"
    )


def test_unparseable_yaml_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="not valid YAML"):
        parse_registry("entries: [unclosed", source="broken.yaml")


# --------------------------------------------------------------------------- matching


@pytest.fixture(scope="module")
def matcher() -> ToolMatcher:
    return ToolMatcher(load_registry())


def test_plain_aliases_match_case_insensitively(matcher: ToolMatcher) -> None:
    (mention,) = matcher.find("我們用 notebooklm 整理資料")
    assert mention.entry_id == "gemini_notebook"
    assert mention.alias == "notebooklm"
    assert not mention.contextual


def test_longest_name_wins(matcher: ToolMatcher) -> None:
    (mention,) = matcher.find("Google Jules opened a pull request")
    assert mention.alias == "Google Jules"
    assert not mention.contextual


def test_common_word_names_need_ai_context(matcher: ToolMatcher) -> None:
    assert matcher.find("Jules Verne wrote novels.") == []
    assert matcher.find("I make dinner at home.") == []
    (jules,) = matcher.find("Jules 每天自動寫程式")
    assert jules.entry_id == "jules"
    assert jules.contextual
    assert [m.entry_id for m in matcher.find("Make 一個蛋糕")] == []
    assert [m.entry_id for m in matcher.find("Make 自動化流程")] == ["make"]


def test_another_tool_counts_as_context(matcher: ToolMatcher) -> None:
    found = matcher.find("Devin 和 ChatGPT 一起開會")
    assert [m.entry_id for m in found] == ["devin", "chatgpt"]


def test_context_stays_in_its_sentence_and_excludes_the_alias_itself(
    matcher: ToolMatcher,
) -> None:
    text = "Copilot. Jules Verne。A.I.Cursor! Google Jules. Devin 跟 ChatGPT 開會。Make"
    assert [m.alias for m in matcher.find(text)] == [
        "Cursor",
        "Google Jules",
        "Devin",
        "ChatGPT",
    ]
    assert matcher.find("Gemİni Notebook") == []


def test_repeated_names_preserve_offsets_and_longest_match(matcher: ToolMatcher) -> None:
    text = "Jules and Google Jules and ChatGPT. " * 1_000
    matches = matcher.find(text)
    assert [m.alias for m in matches] == ["Jules", "Google Jules", "ChatGPT"] * 1_000
    assert all(text[m.start : m.end] == m.alias for m in matches)


def test_context_can_be_forced(matcher: ToolMatcher) -> None:
    assert [m.entry_id for m in matcher.find("Cursor", context=True)] == ["cursor"]
    assert matcher.find("Cursor 是 AI 工具", context=False) == []


def test_names_do_not_match_inside_words(matcher: ToolMatcher) -> None:
    assert matcher.find("xn8n and Zapiers") == []
    assert [m.entry_id for m in matcher.find("n8n, Zapier")] == ["n8n", "zapier"]


def test_chinese_names(matcher: ToolMatcher) -> None:
    assert [m.entry_id for m in matcher.find("用文心一言寫文案")] == ["ernie"]
    assert [m.entry_id for m in matcher.find("深度求索的模型")] == ["deepseek"]
