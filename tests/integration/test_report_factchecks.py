"""Synthetic report checks through the actual coordinator and Local Mock Upstream."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hulansiao.browser import audit_pptx
from hulansiao.core.models import StageStatus
from hulansiao.engines.base import AuditDocument, AuditMaterial, EngineContext
from hulansiao.engines.claim_queries import suggestions
from hulansiao.service.audit import Adapters, AuditService
from hulansiao.service.config import engine_options, load_settings
from hulansiao_testkit.decks import SlideSpec, build_deck
from hulansiao_testkit.news import AUDIT_CLOCK, FIXTURE, MOCK_BASE, AsgiFetcher
from hulansiao_testkit.pdfs import text_pdf

SUBSIDY = "霧港市政府明年起將補助每戶購買家用儲能設備5萬元。"
PRIVATE = "未公開的市政府政策涉及900萬元。"
CONFIG = {
    "HULANSIAO_MOCK_UPSTREAM": MOCK_BASE,
    "COFACTS_APP_SECRET": "private-cofacts-value",
    "GOOGLE_FACTCHECK_API_KEY": "private-google-value",
    "HULANSIAO_VTAIWAN_URL": "https://gateway.example/api",
    "HULANSIAO_FACTCHECK_SITES": "tfc",
}


def _file() -> bytes:
    return build_deck(
        [
            SlideSpec("地方報告", body=SUBSIDY, notes=PRIVATE),
            SlideSpec("草稿", body=PRIVATE, hidden=True),
        ]
    )


def test_suggestions_show_original_text_without_leaking_notes_or_scoring() -> None:
    out = audit_pptx(_file(), "city.pptx", clock=AUDIT_CLOCK)
    (item,) = json.loads(out["suggestions"])
    assert item["document"] == "slide-1"
    assert item["text"] == SUBSIDY
    assert item["query"] == "霧港市政府 儲能設備"
    assert "suggestions" not in json.loads(out["json"])
    statement = "The city government announced a subsidy for 900 people."
    pdf = text_pdf([["Coastal report"], ["Summary", statement]])
    out = audit_pptx(pdf, "city.pdf", clock=AUDIT_CLOCK)
    (item,) = json.loads(out["suggestions"])
    assert item["page"] == 2
    assert item["text"] == statement
    report = json.loads(out["json"])
    assert report["findings"] == []
    assert report["inventory"]["entries"][0]["status"] == "unresolved"
    for body in (out["html"], out["markdown"]):
        assert "待查證" in body
        assert "readable pages 2/2" in body


def test_selection_limits_location_filters_and_deduplication() -> None:
    body = "Introduction\n" + SUBSIDY
    material = AuditMaterial(
        "test",
        (
            AuditDocument("body", "body", body, page_starts=(-90, 13)),
            AuditDocument("page-3", "same text", SUBSIDY),
            AuditDocument("abstract", "derived", PRIVATE, quotable=False),
            AuditDocument("notes-1", "notes", PRIVATE),
            AuditDocument("slide-2", "draft", PRIVATE, hidden=True),
            AuditDocument("post", "contact", "市政府將提供免費補助，請洽 xyz@example.org。"),
            AuditDocument("comments", "comments", PRIVATE),
            AuditDocument("page-4", "url", "市政府提供免費補助，請洽 https://example.org/。"),
            AuditDocument("page-5", "phone", "市政府發布免費補助，請洽 1234567890。"),
        ),
    )
    (candidate,) = suggestions(material)
    assert candidate.page == 2
    assert body[candidate.start :] == candidate.text == SUBSIDY
    assert suggestions(None) == []
    many = AuditMaterial(
        "test",
        tuple(
            AuditDocument(f"page-{i}", "p", f"霧港市政府提供補助{i}萬元。") for i in range(1, 30)
        ),
    )
    assert len(suggestions(many)) == 8
    assert len(suggestions(many, limit=3)) == 3


@pytest.mark.parametrize(
    "extra", [{}, {"HULANSIAO_FACTCHECK_REPORTS": "1", "HULANSIAO_OFFLINE": "1"}]
)
def test_configuring_news_services_does_not_send_reports(
    tmp_path: Path, extra: dict[str, str]
) -> None:
    target = tmp_path / "example.pptx"
    target.write_bytes(_file())
    fetcher = AsgiFetcher()
    service = AuditService(
        clock=AUDIT_CLOCK,
        adapters=Adapters(fetcher=fetcher),
        options=engine_options(load_settings(CONFIG | extra)),
    )
    service.audit(str(target))
    assert not fetcher.calls


def test_report_opt_in_bounded_private_and_unscored(tmp_path: Path) -> None:
    settings = load_settings(CONFIG | {"HULANSIAO_FACTCHECK_REPORTS": "1"})
    options = engine_options(settings)
    target = tmp_path / "city.pptx"
    target.write_bytes(_file())
    fetcher = AsgiFetcher()
    service = AuditService(clock=AUDIT_CLOCK, adapters=Adapters(fetcher=fetcher), options=options)
    report = service.audit(str(target))
    baseline = AuditService(clock=AUDIT_CLOCK).audit(str(target))
    assert report.score == baseline.score
    assert report.findings == baseline.findings
    assert {
        s.name
        for s in report.stages
        if s.name.startswith("report.") and s.status == StageStatus.RAN
    } == {
        "report.cofacts",
        "report.tfc",
        "report.google_factcheck",
        "report.vtaiwan",
    }
    assert len(fetcher.calls) == 4
    assert not any(PRIVATE in repr(call) for call in fetcher.calls)
    for obj in (settings, service, EngineContext(tmp_path, options=options), report, fetcher.calls):
        assert "private-google-value" not in repr(obj)
        assert "private-cofacts-value" not in repr(obj)
    assert any(c.sources for c in report.inventory.entries)
    assert not any(c.sources for c in baseline.inventory.entries)
    notes = "\n".join(report.notices)
    assert "slide-1" in notes
    assert SUBSIDY in notes
    assert "unscored" in notes
    assert notes.count("/tfc/fact-check-reports/wugang-home-storage-subsidy/") == 1
    assert "/cofacts/article/" in notes
    assert "vTaiwan" in notes


def test_news_google_alone_does_not_change_score() -> None:
    settings = load_settings(
        {"HULANSIAO_MOCK_UPSTREAM": MOCK_BASE, "GOOGLE_FACTCHECK_API_KEY": "example"}
    )
    fetcher = AsgiFetcher()
    service = AuditService(
        clock=AUDIT_CLOCK, adapters=Adapters(fetcher=fetcher), options=engine_options(settings)
    )
    report = service.audit(str(FIXTURE))
    assert any("Google Fact Check Tools" in n and "unscored" in n for n in report.notices)
    assert report.score == AuditService(clock=AUDIT_CLOCK).audit(str(FIXTURE)).score


def test_inventory_keeps_each_location_and_excludes_private_and_hidden_text(tmp_path: Path) -> None:
    claim = "12 of 50 participants (60%)"
    correct = "12 of 50 participants (24%)"
    target = tmp_path / "survey.pptx"
    target.write_bytes(
        build_deck(
            [
                SlideSpec("Survey", body=claim),
                SlideSpec("Survey", body=correct),
                SlideSpec("Update", body="The city government announced a subsidy for 900 people."),
                SlideSpec(
                    "Private",
                    body="The government reached 80 people. root@private.example",
                    hidden=True,
                ),
            ]
        )
    )
    report = AuditService(clock=AUDIT_CLOCK).audit(str(target))
    inv = report.inventory
    assert (inv.pages_readable, inv.pages_total) == (3, 4)
    assert [c.status for c in inv.entries] == ["discrepancy", "arithmetic_match", "unresolved"]
    assert inv.entries[0].passage.quote == claim
    assert inv.entries[1].finding_ids == (report.verifications[0].id,)
    assert not inv.entries[2].finding_ids
    assert not inv.truncated
