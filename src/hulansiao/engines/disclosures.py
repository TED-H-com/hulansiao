"""Match explicit monthly revenue to one dated TWSE listing, without sending claims.

Dataset definition and units: https://data.gov.tw/dataset/18420 . The source reports
NT$ thousands. A disclosure is the issuer's statement, not an independent financial audit.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from hulansiao.core.errors import InputError, NetworkError
from hulansiao.core.models import ClaimSource, ExternalSourceAnchor, StageRecord, StageStatus
from hulansiao.core.numbers import normalize_width
from hulansiao.core.ports import FetchResult, SingleAttemptFetcher
from hulansiao.engines.base import AuditMaterial, EngineContext
from hulansiao.engines.claim_queries import Suggestion, local_statements

ENDPOINT: Final = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
_STAGE: Final = "report.twse"
_MONTHLY = re.compile(
    r"(?:(?P<name>[\u3400-\u9fffA-Za-z-]{2,25})\s*\((?P<code>[0-9]{4})\)|"
    r"(?:股票代號|公司代號|上市公司|TWSE)\s*[:：]?\s*(?P<listed>[0-9]{4}))"
    r"\s*(?:於|在|的|,)?\s*(?:(?:民國\s*(?P<roc>1[0-9]{2}))|(?P<year>20[0-9]{2}))"
    r"\s*年\s*(?P<month>0?[1-9]|1[0-2])\s*月\s*(?:份|的)?\s*(?:單月|當月)?"
    r"\s*(?:合併)?(?:營收|營業收入)\s*(?:為|是|達|:)?\s*"
    r"(?:新台幣|新臺幣|NT\$)?\s*(?P<amount>(?:[0-9]{1,3}(?:,[0-9]{3}){1,4}|[0-9]{1,15})(?:\.[0-9]{1,6})?)"
    r"\s*(?P<unit>千元|仟元|萬元|百萬元|億元|元)[。.]?",
    re.IGNORECASE,
)
_SCALE: Final = {
    "元": 1,
    "仟元": 1000,
    "千元": 1000,
    "萬元": 10000,
    "百萬元": 1000000,
    "億元": 100000000,
}


@dataclass(frozen=True)
class _Statement:
    passage: Suggestion
    code: str
    name: str | None
    period: str
    value: Decimal
    unit: str


def _statement(lead: Suggestion) -> _Statement | None:
    m = _MONTHLY.fullmatch(normalize_width(lead.text).strip())
    if not m:
        return None
    roc = int(m["roc"]) if m["roc"] else int(m["year"]) - 1911
    period = f"{roc:03d}{int(m['month']):02d}"
    return _Statement(
        lead,
        m["code"] or m["listed"],
        m["name"],
        period,
        Decimal(m["amount"].replace(",", "")),
        m["unit"],
    )


def _checked_rows(response: FetchResult, today: date) -> dict[tuple[str, str], dict[str, str]]:
    if response.url != ENDPOINT or response.status != 200 or len(response.body) > 4_000_000:
        raise ValueError
    rows = json.loads(response.body)
    if not isinstance(rows, list) or not 0 < len(rows) <= 5000:
        raise ValueError
    counts: Counter[tuple[str, str]] = Counter()
    checked = {}
    for row in rows:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str)
            for k in ("公司代號", "公司名稱", "資料年月", "出表日期", "營業收入-當月營收")
        ):
            raise ValueError
        key = (row["公司代號"], row["資料年月"])
        counts[key] += 1
        published = row["出表日期"]
        if not re.fullmatch(r"[0-9]{7}", published) or not re.fullmatch(r"[0-9]{5}", key[1]):
            continue
        try:
            issued = date(1911 + int(published[:3]), int(published[3:5]), int(published[5:]))
            period = date(1911 + int(key[1][:3]), int(key[1][3:]), 1)
        except ValueError:
            continue
        if period <= issued <= today and re.fullmatch(r"[0-9]{1,15}", row["營業收入-當月營收"]):
            checked[key] = row
    unique = {key: value for key, value in checked.items() if counts[key] == 1}
    if not unique:
        raise ValueError
    return unique


def _compare(claim: _Statement, row: dict[str, str], retrieved: datetime) -> ClaimSource | None:
    if claim.name and claim.name != row["公司名稱"].strip():
        return None
    amount = Decimal(row["營業收入-當月營收"])
    displayed = amount * 1000 / _SCALE[claim.unit]
    if _SCALE[claim.unit] < 1000 and claim.value % 1000 != 0:
        return None
    rating = (
        "agrees"
        if displayed.quantize(claim.value, rounding=ROUND_HALF_UP) == claim.value
        else "differs"
    )
    excerpt = (
        f"{claim.code} {row['公司名稱']} · 資料年月 {claim.period} · "
        f"當月營收 {amount} 千元 · 出表日期 {row['出表日期']}"
    )
    return ClaimSource(
        document=claim.passage.document,
        start=claim.passage.start,
        rating=rating,
        source=ExternalSourceAnchor(
            source="twse.monthly", url=ENDPOINT, retrieved_at=retrieved, status=200, quote=excerpt
        ),
    )


def lookup_disclosures(
    ctx: EngineContext, material: AuditMaterial | None
) -> tuple[tuple[ClaimSource, ...], StageRecord, tuple[str, ...]]:
    """A single fixed-origin download, independent of the name or code in the report."""
    claims = [item for lead in local_statements(material) if (item := _statement(lead))]
    if not claims or ctx.fetcher is None:
        detail = (
            "No eligible stock code, month and single-month revenue." if not claims else "Offline."
        )
        return (), StageRecord(name=_STAGE, status=StageStatus.SKIPPED, detail=detail), ()
    ctx.cancel.raise_if_cancelled()
    fetcher = ctx.fetcher
    if isinstance(fetcher, SingleAttemptFetcher):
        fetcher = fetcher.single_attempt()
    try:
        result = fetcher.get(ENDPOINT, trusted=True)
        rows = _checked_rows(result, ctx.clock.today())
    except (NetworkError, InputError, ValueError, RecursionError, OverflowError):
        detail = "TWSE single-month disclosures unavailable. No comparison was made."
        return (), StageRecord(name=_STAGE, status=StageStatus.FAILED, detail=detail), (detail,)
    ctx.cancel.raise_if_cancelled()
    sources = []
    for claim in claims:
        row = rows.get((claim.code, claim.period))
        if row and (source := _compare(claim, row, result.retrieved_at)):
            sources.append(source)
    detail = (
        f"TWSE single-month revenue comparisons {len(sources)}/{len(claims)}. "
        "Missing or ambiguous entries remain unverified."
    )
    return (
        tuple(sources),
        StageRecord(name=_STAGE, status=StageStatus.RAN, detail=detail),
        (detail,),
    )
