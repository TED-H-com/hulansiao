"""Registry views behind `hulansiao registry list|show`: statuses on a day, fact paths, ids."""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

import pytest
import yaml

from hulansiao.core.errors import NotFoundError
from hulansiao.engines.social_guru.registry import Registry, _facts, load_registry, parse_registry
from hulansiao.engines.social_guru.registry_facts import (
    closest_ids,
    list_tools,
    select_entries,
    sourced_facts,
)

AUDIT = date(2026, 12, 30)
SOURCE: dict[str, Any] = {"source_url": "https://vendor.example/tidewater", "as_of": "2026-12-20"}
BETA = "Tidewater is in public beta."
READ_ONLY = "Tidewater becomes read-only on November 1."
SHUTDOWN = "Tidewater shuts down on January 31, 2027."
LAUNCH = {"published": "2026-01-05", **SOURCE}
NOTICE = {"published": "2026-10-01", **SOURCE}


def registry() -> Registry:
    """Two fictional tools: one with a full timeline, one renamed with nothing else on record."""
    tidewater = {
        "id": "tidewater",
        "name": "Tidewater Agent",
        "vendor": "Example Labs",
        "category": "coding_agent",
        "aliases": ["Tidewater Agent", "Tidewater"],
        "launch_date": {"date": "2026-01-05", "label": "public beta", "quote": BETA, **LAUNCH},
        "sunset_or_readonly_date": {
            "date": "2026-11-01",
            "label": "read-only",
            "quote": READ_ONLY,
            **NOTICE,
        },
        "status_timeline": [
            {"status": "beta", "effective": "2026-01-05", "quote": BETA, **LAUNCH},
            {
                "status": "active",
                "effective": "2026-03-01",
                "quote": "Tidewater is generally available.",
                "published": "2026-03-01",
                **SOURCE,
            },
            {
                "status": "restricted",
                "effective": "2026-06-01",
                "applies_to": ["free tier"],
                "note": "Free accounts stop running tasks.",
                "quote": "Free accounts can no longer start tasks.",
                "published": "2026-05-01",
                **SOURCE,
            },
            {"status": "read_only", "effective": "2026-11-01", "quote": READ_ONLY, **NOTICE},
            {
                "status": "discontinued",
                "effective": "2027-01-31",
                "scheduled": True,
                "quote": SHUTDOWN,
                **NOTICE,
            },
        ],
        "has_public_autonomous_api": {
            "support": "partial",
            "scope": "an alpha REST API",
            "quote": "The Tidewater API is in alpha.",
            **SOURCE,
        },
        "capabilities": [
            {
                "id": "public_api",
                "support": "partial",
                "scope": "alpha",
                "quote": "The Tidewater API is in alpha.",
                **SOURCE,
            }
        ],
        "common_misconceptions": [
            {
                "claim": "Tidewater moved to Harbor Notes.",
                "correction": "Example Labs names no successor.",
                "quote": "There is no automated migration.",
                **SOURCE,
            }
        ],
    }
    harbor = {
        "id": "harbor_notes",
        "name": "Harbor Notes",
        "vendor": "Example Labs",
        "category": "research_assistant",
        "aliases": ["Harbor Notes", "HarborLM"],
        "status_timeline": [
            {
                "status": "renamed",
                "effective": "2026-07-01",
                "successor_name": "Harbor Notes",
                "quote": "Today we rename HarborLM to Harbor Notes.",
                **SOURCE,
            }
        ],
    }
    data = {
        "format": "hulansiao.ai_tool_registry/1",
        "as_of": AUDIT.isoformat(),
        "entries": [tidewater, harbor],
    }
    return parse_registry(yaml.safe_dump(data))


def test_every_quoted_fact_is_listed_under_the_path_reports_cite() -> None:
    entry = registry().get("tidewater")
    refs = sourced_facts(entry)
    assert [ref.field for ref in refs] == [
        "launch_date",
        "sunset_or_readonly_date",
        *(f"status_timeline[{i}]" for i in range(5)),
        "has_public_autonomous_api",
        "capabilities[0]",
        "common_misconceptions[0]",
    ]
    summaries = {ref.field: ref.summary for ref in refs}
    assert summaries["launch_date"] == "launch 2026-01-05 (public beta)"
    assert summaries["sunset_or_readonly_date"] == "read-only or sunset 2026-11-01"
    assert summaries["status_timeline[3]"] == "read-only from 2026-11-01"
    assert summaries["status_timeline[4]"] == "discontinued from 2027-01-31 (announced 2026-10-01)"
    assert (
        summaries["has_public_autonomous_api"]
        == "public autonomous API: partial (an alpha REST API)"
    )
    assert summaries["capabilities[0]"] == "capability public_api: partial (alpha)"
    assert summaries["common_misconceptions[0]"] == (
        "misconception: Tidewater moved to Harbor Notes. Correction: Example Labs names no "
        "successor."
    )
    restricted = refs[4]
    assert restricted.summary == "restricted for some plans or users from 2026-06-01"
    assert restricted.notes == ("applies to: free tier", "note: Free accounts stop running tasks.")
    as_dict = restricted.as_dict()
    assert as_dict["field"] == "status_timeline[2]"
    assert as_dict["quote"] == "Free accounts can no longer start tasks."
    assert as_dict["published"] == "2026-05-01"
    assert as_dict["as_of"] == "2026-12-20"


def test_the_bundled_registry_lists_the_same_facts_the_loader_validates() -> None:
    for entry in load_registry().entries:
        validated = [(re.sub(r"\.(\d+)$", r"[\1]", where), fact) for where, fact in _facts(entry)]
        assert [(ref.field, ref.fact) for ref in sourced_facts(entry)] == validated, entry.id


def test_a_day_shows_the_status_in_effect_and_what_comes_next() -> None:
    listing = list_tools(registry(), date(2026, 7, 1), audit_date=AUDIT)
    tidewater, harbor = listing.tools
    assert tidewater.status_text == (
        "active from 2026-03-01; restricted for some plans or users from 2026-06-01; "
        "next: read-only from 2026-11-01; "
        "next: discontinued from 2027-01-31 (announced 2026-10-01)"
    )
    assert (tidewater.sunset_text, tidewater.api_text) == ("2026-11-01", "partial")
    assert harbor.status_text == "renamed to Harbor Notes from 2026-07-01"
    assert (harbor.sunset_text, harbor.api_text) == ("", "")
    before = list_tools(registry(), date(2025, 12, 1), audit_date=AUDIT).tools[1]
    assert (
        before.status_text == "no status on record; next: renamed to Harbor Notes from 2026-07-01"
    )


def test_an_announcement_stays_an_announcement_after_its_date() -> None:
    (tidewater, _) = list_tools(registry(), date(2027, 2, 15), audit_date=AUDIT).tools
    assert tidewater.status is not None
    assert tidewater.status.field == "status_timeline[4]"
    assert tidewater.status_text == (
        "discontinued from 2027-01-31 (announced 2026-10-01); "
        "restricted for some plans or users from 2026-06-01"
    )


def test_statements_published_after_the_audit_date_are_left_out() -> None:
    (tidewater, _) = list_tools(registry(), date(2026, 7, 1), audit_date=date(2026, 9, 1)).tools
    assert tidewater.status_text == (
        "active from 2026-03-01; restricted for some plans or users from 2026-06-01"
    )
    assert tidewater.sunset_text == ""
    assert tidewater.upcoming == ()


def test_the_listing_serialises_to_json() -> None:
    listing = list_tools(registry(), date(2026, 12, 30), audit_date=AUDIT)
    data = json.loads(json.dumps(listing.as_dict()))
    assert (data["date"], data["audit_date"], data["registry_as_of"]) == (
        "2026-12-30",
        "2026-12-30",
        "2026-12-30",
    )
    assert data["count"] == 2
    tidewater = data["tools"][0]
    assert tidewater["status"]["status"] == "read_only"
    assert tidewater["status"]["field"] == "status_timeline[3]"
    assert [item["field"] for item in tidewater["restrictions"]] == ["status_timeline[2]"]
    assert [item["status"] for item in tidewater["upcoming"]] == ["discontinued"]
    assert tidewater["sunset_or_readonly_date"]["date"] == "2026-11-01"
    assert tidewater["has_public_autonomous_api"]["support"] == "partial"
    assert data["tools"][1]["has_public_autonomous_api"] is None


def test_closest_ids_match_ids_names_and_aliases() -> None:
    tools = registry()
    assert closest_ids(tools, "HarborLM") == ["harbor_notes"]
    assert closest_ids(tools, "tidewatr") == ["tidewater"]
    assert closest_ids(tools, "quasar") == []


def test_entries_are_selected_by_id_in_the_order_given() -> None:
    tools = registry()
    assert select_entries(tools, []) == tools.entries
    chosen = select_entries(tools, [" Harbor_Notes ", "tidewater", "TIDEWATER"])
    assert [entry.id for entry in chosen] == ["harbor_notes", "tidewater"]


def test_an_unknown_id_names_the_closest_ones() -> None:
    with pytest.raises(NotFoundError) as caught:
        select_entries(registry(), ["harborlm"])
    assert caught.value.exit_code == 2
    assert caught.value.message == "the AI tool registry has no entry with id harborlm"
    assert caught.value.hint == (
        "Closest ids: harbor_notes. List every id with `hulansiao registry list`."
    )
    with pytest.raises(NotFoundError) as several:
        select_entries(registry(), ["tidewatr", "quasar", "tidewater", "quasar"])
    assert several.value.message == "the AI tool registry has no entry with ids tidewatr, quasar"
    assert several.value.hint == (
        "Closest ids: tidewatr -> tidewater. List every id with `hulansiao registry list`."
    )
    with pytest.raises(NotFoundError) as nothing_close:
        select_entries(registry(), ["quasar"])
    assert nothing_close.value.hint == "List every id with `hulansiao registry list`."
