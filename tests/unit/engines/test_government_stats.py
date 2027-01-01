"""Offline fixtures follow the schema of https://data.gov.tw/dataset/14228.

Population values are invented for this test. The column order is intentionally
different from the published CSV to catch positional lookups of an area.
"""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from hulansiao.core.errors import AuditCancelledError, NetworkError
from hulansiao.core.limits import Limits
from hulansiao.core.models import StageStatus
from hulansiao.core.ports import Fetcher, FetchResult, FixedClock, SingleAttemptFetcher
from hulansiao.engines.base import AuditDocument, AuditMaterial, EngineContext, EngineResult
from hulansiao.engines.claim_queries import inventory
from hulansiao.engines.government_stats import POPULATION_URL, lookup_statistics

_CLOCK = FixedClock(datetime(2026, 3, 10, tzinfo=UTC))
_AREAS = (
    "臺北市,新北市,桃園市,臺中市,臺南市,高雄市,宜蘭縣,新竹縣,苗栗縣,彰化縣,南投縣,雲林縣,"
    "嘉義縣,屏東縣,臺東縣,花蓮縣,澎湖縣,基隆市,新竹市,嘉義市,金門縣,連江縣"
)
_HEADER = "土地面積、戶數與人口數,區域別總計," + _AREAS
_COUNTS = ",".join(str(n) for n in range(100, 122))
_ROW = f'"115年 1月/ 人口數(人)",2431,{_COUNTS}'
_BODY = (
    "\r\n".join(
        (
            _HEADER,
            "115年/ 人口數(人),9000",
            "115年 (1~2月)/ 人口數(人),5000",
            "115年 1月/ 戶數(戶),4000",
            _ROW,
            "",
        )
    )
).encode("utf-8-sig")
_CLAIM = "截至2026年1月底，臺灣戶籍人口數為2,431人。"


def _material(text: str) -> AuditMaterial:
    return AuditMaterial("report", (AuditDocument("page-3", "Population", text),))


def _response(*, url: str = POPULATION_URL, status: int = 200, body: bytes = _BODY) -> FetchResult:
    return FetchResult(
        url=url,
        status=status,
        headers={"content-type": "application/octet-stream"},
        body=body,
        retrieved_at=_CLOCK.now(),
    )


def _context(path: Path, reply: FetchResult | Exception) -> tuple[EngineContext, Mock]:
    client = Mock(spec=SingleAttemptFetcher)
    once = Mock(spec=Fetcher)
    client.single_attempt.return_value = once
    if isinstance(reply, Exception):
        once.get.side_effect = reply
    else:
        once.get.return_value = reply
    return EngineContext(path, clock=_CLOCK, fetcher=client), client


def test_population_links_correct_offsets_and_device_sends_only_fixed_url(tmp_path: Path) -> None:
    ctx, client = _context(tmp_path, _response())
    area = "民國１１５年１月底台北市戶籍登記人口數為１０５人。"
    text = f"註記：本段不外送。  {_CLAIM}\n  {area}\n新北市設籍人口於2026年01月底為101人。"
    material = _material(text)
    sources, stage, notices = lookup_statistics(ctx, material)
    assert stage.status is StageStatus.RAN
    assert stage.name == "report.government_stats"
    assert not notices
    client.single_attempt.assert_called_once_with()
    client.single_attempt.return_value.get.assert_called_once_with(POPULATION_URL, trusted=True)
    client.get.assert_not_called()
    client.single_attempt.return_value.post.assert_not_called()
    assert POPULATION_URL.startswith("https://statis.moi.gov.tw/micst/webMain.aspx?")
    assert "funid=c0110101" in POPULATION_URL
    assert [s.rating for s in sources] == ["agrees", "differs", "agrees"]
    assert [s.start for s in sources] == [
        text.index(_CLAIM),
        text.index(area),
        text.index("新北市"),
    ]
    for source, quote in zip(
        sources,
        ("全國戶籍人口數 2,431 人", "臺北市戶籍人口數 100 人", "新北市戶籍人口數 101 人"),
        strict=True,
    ):
        assert source.document == "page-3"
        assert source.source.source == "moi.population"
        assert source.source.quote
        assert "2026年01月底" in source.source.quote
        assert quote in source.source.quote
        assert source.source.url == POPULATION_URL
        assert source.source.retrieved_at == _CLOCK.now()
    result = EngineResult("test", (), material=material, sources=sources)
    assert {e.sources[0].start for e in inventory(result, ()).entries if e.sources} == {
        s.start for s in sources
    }
    assert not (*result.findings, *result.verifications)


@pytest.mark.parametrize(
    "text",
    [
        "2026年1月底臺灣人口數為2,431人。",
        "臺灣戶籍人口為2,431人。",
        "2026年1月底戶籍人口為2,431人。",
        "2026年1月底臺北市中山區戶籍人口為100人。",
        "2026年1月底臺灣戶籍人口為2000至3000人。",
        "2026年1月底臺灣戶籍人口不是2,431人。",
        "2026年1月底臺灣戶籍人口約為2,431人。",
        "預估2026年1月底臺灣戶籍人口為2,431人。",
        "2026年1月底臺灣戶籍人口為2,431人？",
        "2026年1月底臺灣戶籍人口為2,431戶。",
        "2026年1月底臺灣戶籍人口為2,431萬人。",
        "2026年1月底臺灣常住人口為2,431人。",
        "2026年1月底臺灣戶籍人口為2 431人。",
        "2026年1月底臺灣戶籍人口為2,43人。",
        "2026年1月底臺灣戶籍人口為2,431人，比去年成長10%。",
        "2026年3月底臺灣戶籍人口為2,431人。",
        "2026年13月底臺灣戶籍人口為2,431人。",
        "2010年12月底臺灣戶籍人口為2,431人。",
        "2028年1月底臺灣戶籍人口為2,431人。",
        "2026年1月底臺灣戶籍人口為" + "1" * 5000 + "人。",
    ],
)
def test_no_request_for_unqualified_claims_or_open_month(tmp_path: Path, text: str) -> None:
    ctx, client = _context(tmp_path, _response())
    sources, stage, _ = lookup_statistics(ctx, _material(text))
    assert not sources
    assert stage.status is StageStatus.SKIPPED
    client.single_attempt.assert_not_called()


def test_hidden_derived_notes_and_ocr_never_trigger_lookup(tmp_path: Path) -> None:
    ctx, client = _context(tmp_path, _response())
    documents = (
        AuditDocument("slide-1", "Hidden", _CLAIM, hidden=True),
        AuditDocument("body", "Derived", _CLAIM, quotable=False),
        AuditDocument("notes-1", "Notes", _CLAIM),
        AuditDocument("ocr-1", "OCR", _CLAIM),
    )
    for material in (None, AuditMaterial("previews", documents)):
        sources, stage, _ = lookup_statistics(ctx, material)
        assert not sources
        assert stage.status is StageStatus.SKIPPED
    client.single_attempt.assert_not_called()


def test_missing_month_never_substitutes_another_or_an_annual_value(tmp_path: Path) -> None:
    ctx, _ = _context(tmp_path, _response())
    missing = _CLAIM.replace("1月", "2月")
    sources, stage, notices = lookup_statistics(ctx, _material(missing))
    assert not sources
    assert stage.status is StageStatus.RAN
    assert "0 of 1" in stage.detail
    assert notices
    sources, stage, notices = lookup_statistics(ctx, _material(missing + "\n" + _CLAIM))
    assert len(sources) == 1
    assert "1 of 2" in stage.detail
    assert notices


@pytest.mark.parametrize(
    "reply",
    [
        _response(status=206),
        _response(status=502),
        _response(url="https://example.test/"),
        _response(body=b"bad csv"),
        _response(body=b"\xff\xfe"),
        _response(body=_BODY.replace(b"2431", b"4321")),
        _response(body=_BODY.replace(b"2431", b"24.31")),
        _response(body=_BODY.replace("臺北市".encode(), "新北市".encode())),
        _response(body=_BODY + _ROW.encode()),
        _response(body=_BODY + b"\n" * 4100),
        NetworkError("sensitive error"),
        TimeoutError("sensitive error"),
    ],
)
def test_reject_invalid_responses_without_leaking_details(
    tmp_path: Path, reply: FetchResult | Exception
) -> None:
    ctx, client = _context(tmp_path, reply)
    sources, stage, notices = lookup_statistics(ctx, _material(_CLAIM))
    assert not sources
    assert stage.status is StageStatus.FAILED
    assert notices
    assert "sensitive" not in str((stage, notices))
    client.single_attempt.return_value.get.assert_called_once()


def test_offline_limits_and_cancellation(tmp_path: Path) -> None:
    ctx, client = _context(tmp_path, _response())
    assert (
        lookup_statistics(replace(ctx, fetcher=None), _material(_CLAIM))[1].status
        is StageStatus.SKIPPED
    )
    clipped = replace(ctx, limits=Limits(text_max_chars=len(_CLAIM) - 1))
    sources, stage, notices = lookup_statistics(clipped, _material(_CLAIM))
    assert not sources
    assert stage.status is StageStatus.SKIPPED
    assert notices
    client.single_attempt.assert_not_called()
    limited = replace(ctx, limits=Limits(http_max_bytes=10))
    assert lookup_statistics(limited, _material(_CLAIM))[1].status is StageStatus.FAILED
    sources, stage, notices = lookup_statistics(ctx, _material("\n".join([_CLAIM] * 40)))
    assert len(sources) == 32
    assert notices
    ctx.cancel.cancel()
    with pytest.raises(AuditCancelledError):
        lookup_statistics(ctx, _material(_CLAIM))


def test_all_areas_share_one_plain_fetcher_request(tmp_path: Path) -> None:
    client = Mock(spec=Fetcher)
    client.get.return_value = _response()
    ctx = EngineContext(tmp_path, clock=_CLOCK, fetcher=client)
    lines = [
        f"{region}2026年1月底設籍人口數為{value}人。"
        for value, region in enumerate(_AREAS.split(","), 100)
    ]
    sources, stage, notices = lookup_statistics(ctx, _material("\n".join(lines)))
    assert len(sources) == 22
    assert all(source.rating == "agrees" for source in sources)
    assert stage.status is StageStatus.RAN
    assert not notices
    client.get.assert_called_once_with(POPULATION_URL, trusted=True)
