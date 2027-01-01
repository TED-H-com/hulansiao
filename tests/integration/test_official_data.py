"""Local comparisons join a fixed dataset with an exact sentence; the request has no claim."""

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from hulansiao.core.errors import NetworkError
from hulansiao.core.models import StageStatus
from hulansiao.core.options import OFFICIAL_DATA
from hulansiao.core.ports import Fetcher, FetchResult, FixedClock
from hulansiao.engines.base import AuditDocument, AuditMaterial, EngineContext
from hulansiao.engines.claim_queries import local_statements, suggestions
from hulansiao.engines.disclosures import ENDPOINT, lookup_disclosures
from hulansiao.report.claims import inventory_line
from hulansiao.service.audit import Adapters, AuditService
from hulansiao.service.config import engine_options, load_settings
from hulansiao_testkit.decks import SlideSpec, build_deck

CLOCK = FixedClock(datetime(2026, 12, 22, tzinfo=UTC))
ROW = {
    "公司代號": "9876",
    "公司名稱": "松霧茶園",
    "資料年月": "11511",
    "出表日期": "1151215",
    "營業收入-當月營收": "123456",
    "累計營業收入-當月累計營收": "654321",
}
CLAIM = "松霧茶園（9876）2026 年 11 月單月營收為新台幣 1.23 億元。"


def _fake(rows: object) -> Mock:
    fetcher = Mock(spec=Fetcher)
    fetcher.get.return_value = FetchResult(
        ENDPOINT, 200, {}, json.dumps(rows).encode(), CLOCK.now()
    )
    return fetcher


@pytest.mark.parametrize(
    ("claim", "expected"),
    [
        (CLAIM, "agrees"),
        ("松霧茶園（9876）2026 年 11 月營收為 123456000 元。", "agrees"),
        ("公司代號9876 2026 年 11 月營業收入１２３４５７０００元。", "differs"),
        ("公司代號9876 民國115年11月營收為12,345.6萬元。", "agrees"),
        ("TWSE 9876 2026年11月合併營收654,321千元。", "differs"),
    ],
)
def test_disclosure_is_local_and_unscored(tmp_path: Path, claim: str, expected: str) -> None:
    path = tmp_path / "revenue.pptx"
    path.write_bytes(build_deck([SlideSpec("每月財務摘要", body=claim)]))
    fetcher = _fake([ROW])
    service = AuditService(
        clock=CLOCK, adapters=Adapters(fetcher=fetcher), options={OFFICIAL_DATA: "1"}
    )
    report = service.audit(str(path))
    (source,) = report.inventory.entries[-1].sources
    assert source.rating == expected
    entry = report.inventory.entries[-1]
    assert entry.status == ("source_match" if expected == "agrees" else "source_difference")
    assert "123456 千元" in inventory_line(entry)
    assert "2026-12-22" in inventory_line(entry)
    assert ENDPOINT in inventory_line(entry)
    assert source.source.retrieved_at == CLOCK.now()
    assert source.source.quote
    assert "123456 千元" in source.source.quote
    assert report.score == AuditService(clock=CLOCK).audit(str(path)).score
    fetcher.get.assert_called_once_with(ENDPOINT, trusted=True)
    fetcher.post.assert_not_called()


@pytest.mark.parametrize(
    "statement",
    [
        "上市公司9876 2026年11月累計營收1.23億元。",
        "上市公司9876 2026年11月預估營收1.23億元。",
        "上市公司9876 2026年11月營收1.23億美元。",
        "上市公司9876 營收1.23億元。",
        "上月營收1.23億元。",
    ],
)
def test_unclear_statement_sends_nothing(tmp_path: Path, statement: str) -> None:
    material = AuditMaterial(
        "finance",
        (
            AuditDocument("body", "Body", statement),
            AuditDocument("notes-1", "Notes", CLAIM),
            AuditDocument("slide-3", "Hidden", CLAIM, hidden=True),
        ),
    )
    fake = _fake([ROW])
    sources, stage, _ = lookup_disclosures(
        EngineContext(workdir=tmp_path, clock=CLOCK, fetcher=fake), material
    )
    assert stage.status is StageStatus.SKIPPED
    assert not sources
    fake.get.assert_not_called()


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [ROW, ROW],
        [{**ROW, "出表日期": "1160101"}],
        [{**ROW, "營業收入-當月營收": "—"}],
        [{**ROW, "公司名稱": "風谷文具"}],
        [{**ROW, "資料年月": "11510"}],
        None,
    ],
)
def test_missing_ambiguous_or_future_disclosures_do_not_suggest_a_result(
    tmp_path: Path, rows: object
) -> None:
    service = _fake(rows)
    if rows is None:
        service.get.side_effect = NetworkError("offline")
    material = AuditMaterial("finance", (AuditDocument("post", "Post", CLAIM),))
    sources, stage, _ = lookup_disclosures(
        EngineContext(workdir=tmp_path, clock=CLOCK, fetcher=service), material
    )
    assert not sources
    assert stage.status in {StageStatus.RAN, StageStatus.FAILED}


def test_public_data_requires_online_opt_in() -> None:
    opt = {"HULANSIAO_OFFICIAL_DATA": "1"}
    assert OFFICIAL_DATA in engine_options(load_settings(opt))
    for env in (
        {},
        {**opt, "HULANSIAO_OFFLINE": "1"},
        {**opt, "HULANSIAO_MOCK_UPSTREAM": "http://127.0.0.1:8791"},
    ):
        assert OFFICIAL_DATA not in engine_options(load_settings(env))


def test_long_amounts_can_only_be_matched_locally() -> None:
    amount = "松霧茶園（9876）2026 年 11 月營收為 123456000 元"
    material = AuditMaterial(
        "finance",
        (
            AuditDocument("body", "Body", amount + "。"),
            AuditDocument("page-2", "Phone", amount + "，請洽 0123456789。"),
            AuditDocument("page-3", "Contact", amount + "，請洽 help＠example.org。"),
            AuditDocument("post", "Token", amount + "，密碼：保密。"),
        ),
    )
    assert [x.document for x in local_statements(material)] == ["body"]
    assert suggestions(material) == []
