"""Opt-in, unscored comparisons with MOI monthly household-registration population.

Source: Ministry of the Interior, Department of Statistics, table c0110101.
https://data.gov.tw/dataset/14228 documents this CSV API and the ROC month
parameters. The catalogue's static download is a historical snapshot. Use the
documented query instead, with a fixed window and all 22 municipalities. No
parameter, header or URL component comes from the audited document.

The registration basis and month-end convention are described in MOI's release
https://www.moi.gov.tw/News_Content.aspx?n=9&s=343690 . Neither survey estimates
nor figures for the population physically present are comparable.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date
from typing import Final

from hulansiao.core.errors import LimitExceededError, NetworkError
from hulansiao.core.models import ClaimSource, ExternalSourceAnchor, StageRecord, StageStatus
from hulansiao.core.numbers import normalize_width
from hulansiao.core.ports import FetchResult, SingleAttemptFetcher
from hulansiao.core.text import split_sentences
from hulansiao.engines.base import AuditMaterial, EngineContext

_STAGE: Final = "report.government_stats"
# After the 2010 county mergers. The fixed upper bound is a query parameter,
# never an assumption that any particular month's figures have been published.
POPULATION_URL: Final = (
    "https://statis.moi.gov.tw/micst/webMain.aspx?"
    "sys=220&kind=21&type=1&funid=c0110101&cycle=41&outmode=12&utf=1&"
    "compmode=0&outkind=2&fldspc=0,5,&codspc0=0,2,3,2,6,1,9,1,12,1,15,16,&ym=10001&ymt=15012"
)
_MAX_CHECKS: Final = 32
_MAX_ROWS: Final = 4096
_MAX_BYTES: Final = 1024 * 1024
_TOTAL: Final = "區域別總計"
_AREAS: Final = frozenset(
    [
        "新北市",
        "臺北市",
        "桃園市",
        "臺中市",
        "臺南市",
        "高雄市",
        "宜蘭縣",
        "新竹縣",
        "苗栗縣",
        "彰化縣",
        "南投縣",
        "雲林縣",
        "嘉義縣",
        "屏東縣",
        "臺東縣",
        "花蓮縣",
        "澎湖縣",
        "基隆市",
        "新竹市",
        "嘉義市",
        "金門縣",
        "連江縣",
    ]
)
_DOCUMENT = re.compile(r"(?:page|slide)-[1-9][0-9]*|abstract|body|post|headline")
_MONTH = r"(?:0?[1-9]|1[0-2])"
_DATE = rf"(?P<year>20[0-9]{{2}}|民國1[0-9]{{2}})年(?P<month>{_MONTH})月(?:底|末)?(?:止)?"
_REGION = rf"(?P<region>全國|臺灣|中華民國|{'|'.join(sorted(_AREAS))})"
_METRIC = r"(?:戶籍(?:登記)?|設籍)(?:總人口數?|人口(?:總數|數)?)"
_COUNT = (
    r"(?:為|達|有|共|共有|共計|計|是|:)?"
    r"(?P<count>[1-9][0-9]{0,7}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})人[。.!]?"
)
_PATTERNS = tuple(
    re.compile(prefix + _COUNT)
    for prefix in (
        rf"(?:截至|統計至)?{_DATE},?{_REGION}的?{_METRIC}",
        rf"{_REGION}(?:截至|於)?{_DATE},?的?{_METRIC}",
        rf"{_REGION}的?{_METRIC}(?:截至|於)?{_DATE},?",
    )
)
_ROW = re.compile(rf"([1-9][0-9]{{2}})年\s*({_MONTH})月/\s*人口數\(人\)")
_INTEGER = re.compile(r"[1-9][0-9]{0,7}")


@dataclass(frozen=True)
class _Claim:
    document: str
    start: int
    month: date
    region: str
    count: int


def _parse(text: str, today: date) -> tuple[date, str, int] | None:
    if len(text) > 120 or re.search(r"\d\s+\d", text):
        return None
    compact = "".join(normalize_width(text).split()).replace("台", "臺")
    for pattern in _PATTERNS:
        match = pattern.fullmatch(compact)
        if not match:
            continue
        raw = match["year"]
        year = 1911 + int(raw[2:]) if raw.startswith("民國") else int(raw)
        month = date(year, int(match["month"]), 1)
        if not 2011 <= year <= 2061 or month >= today.replace(day=1):
            return None
        area = match["region"]
        return month, area if area in _AREAS else _TOTAL, int(match["count"].replace(",", ""))
    return None


def _claims(ctx: EngineContext, material: AuditMaterial) -> tuple[list[_Claim], bool]:
    remaining = min(200_000, ctx.limits.text_max_chars)
    claims: list[_Claim] = []
    today = ctx.clock.today()
    for doc in material.documents:
        ctx.cancel.raise_if_cancelled()
        if doc.hidden or not doc.quotable or not _DOCUMENT.fullmatch(doc.doc_id):
            continue
        if remaining <= 0:
            return claims, True
        text = doc.text[:remaining]
        remaining -= len(text)
        for line in re.finditer(r"[^\r\n]+", text):
            if line.end() == len(text) < len(doc.text):
                return claims, True
            if "人口" not in line[0]:
                continue
            # Match the claim inventory's original document-relative offsets.
            for sentence in split_sentences(line[0]):
                if parsed := _parse(sentence.text, today):
                    if len(claims) == _MAX_CHECKS:
                        return claims, True
                    claims.append(_Claim(doc.doc_id, line.start() + sentence.start, *parsed))
    return claims, False


def _read_csv(
    ctx: EngineContext, result: FetchResult, months: set[date]
) -> dict[date, dict[str, int]]:
    if result.status != 200 or result.url != POPULATION_URL:
        raise ValueError("unexpected MOI response")
    body = result.body
    if not body or len(body) > min(_MAX_BYTES, ctx.limits.http_max_bytes):
        raise ValueError("unexpected CSV size")
    records = csv.reader(io.StringIO(body.decode("utf-8-sig"), newline=""), strict=True)
    header = next(records, [])
    if (
        header[:2] != ["土地面積、戶數與人口數", _TOTAL]
        or len(header) != len(_AREAS) + 2
        or set(header[2:]) != _AREAS
    ):
        raise ValueError("unexpected MOI header")
    data: dict[date, dict[str, int]] = {}
    seen: set[date] = set()
    for index, row in enumerate(records, 1):
        if index > _MAX_ROWS:
            raise ValueError("too many MOI rows")
        if index % 64 == 0:
            ctx.cancel.raise_if_cancelled()
        # Annual and partial-year summaries, households, land and density
        # are in the same file. Only the monthly population row is eligible.
        if not row or not (label := _ROW.fullmatch(row[0].strip())):
            continue
        month = date(int(label[1]) + 1911, int(label[2]), 1)
        if month in seen:
            raise ValueError("duplicate MOI population month")
        seen.add(month)
        if month not in months:
            continue
        if len(row) != len(header) or not all(_INTEGER.fullmatch(value) for value in row[1:]):
            raise ValueError("invalid MOI population row")
        values = [int(value) for value in row[1:]]
        if values[0] != sum(values[1:]):
            raise ValueError("MOI area counts do not reconcile")
        data[month] = dict(zip(header[1:], values, strict=True))
    if not seen:
        raise ValueError("no monthly population rows")
    return data


def lookup_statistics(
    ctx: EngineContext,
    material: AuditMaterial | None,
) -> tuple[tuple[ClaimSource, ...], StageRecord, tuple[str, ...]]:
    """One fixed official request for all matched months and areas, when opted in."""
    ctx.cancel.raise_if_cancelled()
    if ctx.fetcher is None:
        return (), StageRecord(name=_STAGE, status=StageStatus.SKIPPED, detail="offline"), ()
    claims, limited = _claims(ctx, material) if material else ([], False)
    notices = ["MOI population checks reached the text or claim limit."] if limited else []
    if not claims:
        detail = "No explicit monthly Taiwan household-registration population claim in scope."
        return (
            (),
            StageRecord(name=_STAGE, status=StageStatus.SKIPPED, detail=detail),
            tuple(notices),
        )
    ctx.step(_STAGE, "Comparing monthly household-registration population with MOI table c0110101")
    fetcher = ctx.fetcher
    try:
        if isinstance(fetcher, SingleAttemptFetcher):
            fetcher = fetcher.single_attempt()
        result = fetcher.get(POPULATION_URL, trusted=True)
        ctx.cancel.raise_if_cancelled()
        rows = _read_csv(ctx, result, {c.month for c in claims})
    except (NetworkError, LimitExceededError, OSError, ValueError, csv.Error):
        detail = "The official MOI population table was unavailable or could not be validated."
        return (
            (),
            StageRecord(name=_STAGE, status=StageStatus.FAILED, detail=detail),
            (*notices, detail),
        )
    sources: list[ClaimSource] = []
    for claim in claims:
        if claim.month not in rows:
            continue
        official = rows[claim.month][claim.region]
        region = "全國" if claim.region == _TOTAL else claim.region
        sources.append(
            ClaimSource(
                document=claim.document,
                start=claim.start,
                rating="agrees" if claim.count == official else "differs",
                source=ExternalSourceAnchor(
                    source="moi.population",
                    url=POPULATION_URL,
                    quote=(
                        f"內政部統計處 c0110101 · {claim.month:%Y年%m月}底 · "
                        f"{region}戶籍人口數 {official:,} 人"
                    ),
                    retrieved_at=result.retrieved_at,
                    status=result.status,
                ),
            )
        )
    detail = f"MOI monthly population covered {len(sources)} of {len(claims)} statements."
    if len(sources) < len(claims):
        notices.append("MOI has no matching monthly population row for some statements.")
    return (
        tuple(sources),
        StageRecord(name=_STAGE, status=StageStatus.RAN, detail=detail),
        tuple(notices),
    )
