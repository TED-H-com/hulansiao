"""Opt-in searches of Taiwan FactCheck Center (TFC) and MyGoPen.

Neither site offers a documented API, so these lookups read public search interfaces and are
off unless the user lists them in the option `factcheck.sites` (e.g. "tfc,mygopen"):

* TFC (WordPress): /wp-json/wp/v2/fact-check-reports?search=..., rating from the
  `fact-check-report-classification-<slug>` entry of class_list; when that endpoint fails,
  the search feed /?s=...&feed=rss2 (no rating, so matches become notices).
* MyGoPen (Blogger): /feeds/posts/summary?alt=json&q=..., rating from the 【錯誤】 title
  prefix or a rating label among the post's categories.

Ratings map to 錯誤 -> false, 部分錯誤 / 誤導 / 易誤解 -> misleading, 正確 -> true, and
事實釐清 / 證據不足 -> unclear. Both sites search by keywords, so a record must contain at
least half of the claim's terms before it counts, and confidence stays at or below 0.85.
Every answer is parsed defensively: missing fields skip the record, never the audit.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from hulansiao.core.errors import InputError, NetworkError
from hulansiao.core.models import ExternalSourceAnchor, StageRecord, StageStatus
from hulansiao.core.options import FACTCHECK_SITES, service_url
from hulansiao.core.ports import Fetcher, FetchResult
from hulansiao.core.text import truncate
from hulansiao.core.xmlsafe import parse_xml
from hulansiao.engines.base import EngineContext
from hulansiao.engines.claim_queries import keywords
from hulansiao.engines.news_forensics.evidence import quoted
from hulansiao.engines.news_forensics.factcheck import (
    CACHE_TTL_S,
    SERVICE_NAMES,
    CheckClaim,
    Hit,
    LookupOutcome,
    Rating,
    claim_overlap,
)

SITES: Final = ("tfc", "mygopen")
MATCH: Final = 0.5
RESULTS_PER_QUERY: Final = 5
_TFC_CLASS: Final = "fact-check-report-classification-"
_TAG: Final = re.compile(r"<[^>]+>")
_PREFIX: Final = re.compile(r"^\s*【([^】]{1,8})】")
#: Rating labels as the sites publish them (titles, categories, taxonomy slugs).
LABELS: Final[dict[str, Rating]] = {
    "錯誤": "false",
    "假的": "false",
    "詐騙": "false",
    "假LINE": "false",
    "部分錯誤": "misleading",
    "誤導": "misleading",
    "易誤解": "misleading",
    "正確": "true",
    "事實釐清": "unclear",
    "證據不足": "unclear",
}
#: TFC classification slugs (class_list entries) and the labels the site prints.
TFC_SLUGS: Final[dict[str, str]] = {
    "incorrect": "錯誤",
    "partially-incorrect": "部分錯誤",
    "fact-clarification": "事實釐清",
    "correct": "正確",
    "evidence-insufficient": "證據不足",
}


@dataclass(frozen=True)
class Record:
    """One search result: what the site says, where, and its published rating label."""

    title: str
    url: str
    excerpt: str
    label: str
    published: str


def enabled_sites(options: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Sites listed in the opt-in option, and notices for names that are not known."""
    raw = options.get(FACTCHECK_SITES, "")
    names = [n.strip().lower() for n in re.split(r"[,\s]+", raw) if n.strip()]
    unknown = [n for n in names if n not in SITES]
    notices = [
        f"Unknown fact-check site {name!r} ignored (known: {', '.join(SITES)})." for name in unknown
    ]
    return [n for n in SITES if n in names], notices


def _text(raw: str) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", raw)).split())


def _http_url(value: str) -> str:
    if re.search(r"[\\\s\x00-\x1f]", value):
        return ""
    try:
        parts = urlsplit(value)
    except (ValueError, RecursionError):
        return ""
    if not parts.hostname or parts.username is not None or parts.password is not None:
        return ""
    return value if parts.scheme in {"http", "https"} else ""


def _as_dict(value: object) -> dict[str, object]:
    return {str(k): v for k, v in value.items()} if isinstance(value, dict) else {}


def _as_list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def _rendered(value: object) -> str:
    """WordPress fields are {"rendered": "..."}; Blogger fields are {"$t": "..."}."""
    if isinstance(value, str):
        return value
    node = _as_dict(value)
    for key in ("rendered", "$t"):
        text = node.get(key)
        if isinstance(text, str):
            return text
    return ""


def _title_label(title: str) -> str:
    match = _PREFIX.match(title)
    return match.group(1) if match and match.group(1) in LABELS else ""


# --------------------------------------------------------------------------- TFC


def parse_tfc_json(payload: object) -> list[Record]:
    records: list[Record] = []
    for item in _as_list(payload):
        node = _as_dict(item)
        title = _text(_rendered(node.get("title")))
        url = _http_url(str(node.get("link") or ""))
        if not title or not url:
            continue
        label = _title_label(title)
        for entry in _as_list(node.get("class_list")):
            slug = str(entry)
            if slug.startswith(_TFC_CLASS):
                label = TFC_SLUGS.get(slug[len(_TFC_CLASS) :], label)
        info = _as_dict(node.get("taxonomy_info"))
        for term in _as_list(info.get("fact-check-report-classification")):
            name = str(_as_dict(term).get("label") or "")
            if name in LABELS:
                label = name
        records.append(
            Record(
                title=title,
                url=url,
                excerpt=_text(_rendered(node.get("excerpt"))),
                label=label,
                published=str(node.get("date_gmt") or ""),
            )
        )
    return records


def parse_rss(data: bytes) -> list[Record]:
    """Items of an RSS 2.0 search feed; the rating can only come from a 【】 title prefix."""
    root = parse_xml(data, part="search feed", max_bytes=8_000_000)
    records: list[Record] = []
    for item in root.iter("item"):
        title = _text(item.findtext("title") or "")
        url = _http_url((item.findtext("link") or "").strip())
        if not title or not url:
            continue
        categories = [(c.text or "").strip() for c in item.iter("category")]
        label = _title_label(title) or next((c for c in categories if c in LABELS), "")
        records.append(
            Record(
                title=title,
                url=url,
                excerpt=_text(item.findtext("description") or ""),
                label=label,
                published=(item.findtext("pubDate") or "").strip(),
            )
        )
    return records


def _json(data: bytes) -> object:
    """The parsed body, or None when it is not JSON."""
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


def _tfc_search(fetcher: Fetcher, base: str, query: str) -> tuple[FetchResult, list[Record]]:
    result = fetcher.get(
        f"{base}/wp-json/wp/v2/fact-check-reports",
        params={
            "search": query,
            "per_page": str(RESULTS_PER_QUERY),
            "_fields": "id,date_gmt,link,title,excerpt,class_list,taxonomy_info",
        },
        headers={"accept": "application/json"},
        cache_ttl_s=CACHE_TTL_S,
        trusted=True,
    )
    # A search answers a JSON list; anything else (an error object, an HTML page) means the
    # REST route is not available, so the site's search feed is read instead.
    payload = _json(result.body) if result.ok else None
    if isinstance(payload, list):
        return result, parse_tfc_json(payload)
    feed = fetcher.get(
        f"{base}/",
        params={"s": query, "feed": "rss2"},
        headers={"accept": "application/rss+xml, application/xml;q=0.9"},
        cache_ttl_s=CACHE_TTL_S,
        trusted=True,
    )
    if not feed.ok:
        raise NetworkError(f"TFC search answered HTTP {result.status} and {feed.status}")
    return feed, parse_rss(feed.body)


# --------------------------------------------------------------------------- MyGoPen


def parse_blogger_json(payload: object) -> list[Record]:
    feed = _as_dict(_as_dict(payload).get("feed"))
    records: list[Record] = []
    for item in _as_list(feed.get("entry")):
        node = _as_dict(item)
        title = _text(_rendered(node.get("title")))
        url = ""
        for link in _as_list(node.get("link")):
            entry = _as_dict(link)
            if entry.get("rel") == "alternate":
                url = _http_url(str(entry.get("href") or ""))
        if not title or not url:
            continue
        terms = [str(_as_dict(c).get("term") or "") for c in _as_list(node.get("category"))]
        label = _title_label(title) or next((t for t in terms if t in LABELS), "")
        records.append(
            Record(
                title=title,
                url=url,
                excerpt=_text(_rendered(node.get("summary"))),
                label=label,
                published=_rendered(node.get("published")),
            )
        )
    return records


def _mygopen_search(fetcher: Fetcher, base: str, query: str) -> tuple[FetchResult, list[Record]]:
    result = fetcher.get(
        f"{base}/feeds/posts/summary",
        params={"alt": "json", "q": query, "max-results": str(RESULTS_PER_QUERY)},
        headers={"accept": "application/json"},
        cache_ttl_s=CACHE_TTL_S,
        trusted=True,
    )
    if not result.ok:
        raise NetworkError(f"MyGoPen search answered HTTP {result.status}")
    try:
        return result, parse_blogger_json(json.loads(result.body))
    except (ValueError, RecursionError) as exc:
        raise NetworkError("MyGoPen search did not answer JSON") from exc


# --------------------------------------------------------------------------- lookups

Search = Callable[[Fetcher, str, str], tuple[FetchResult, list[Record]]]
_SEARCHES: Final[dict[str, Search]] = {"tfc": _tfc_search, "mygopen": _mygopen_search}


def _hit(site: str, claim: CheckClaim, record: Record, result: FetchResult) -> Hit | None:
    overlap = claim_overlap(claim.text, f"{record.title} {record.excerpt}")
    if overlap < MATCH:
        return None
    rating: Rating = LABELS.get(record.label, "unclear")
    strength = min(1.0, max(0.0, (overlap - MATCH) / 0.4))
    label = record.label or "no rating label"
    return Hit(
        service=site,
        claim=claim,
        rating=rating,
        label=label,
        overlap=round(overlap, 3),
        confidence=round(min(0.85, 0.6 + 0.25 * strength), 3),
        anchor=ExternalSourceAnchor(
            url=record.url,
            source=site,
            retrieved_at=result.retrieved_at,
            status=result.status,
            quote=truncate(record.title, 300),
        ),
        summary=(
            f"{SERVICE_NAMES[site]} report {quoted(record.title, 120)} labelled "
            f"{quoted(label)} ({overlap:.0%} of the claim's terms)"
        ),
        record_text=f"{record.title}\n{record.excerpt}",
    )


def lookup_sites(ctx: EngineContext, claims: list[CheckClaim]) -> LookupOutcome:
    """Search each opted-in site once per claim and keep records that match the claim."""
    outcome = LookupOutcome()
    sites, notices = enabled_sites(ctx.options)
    outcome.notices.extend(notices)
    fetcher = ctx.fetcher
    for site in SITES:
        stage = f"news.{site}"
        base = service_url(ctx.options, site)
        reason = ""
        if site not in sites:
            reason = f"opt-in search not enabled (add {site} to {FACTCHECK_SITES})"
        elif fetcher is None or base is None:
            reason = f"offline or no {SERVICE_NAMES[site]} URL configured"
        if reason or fetcher is None or base is None:
            if site in sites:
                outcome.notices.append(f"{SERVICE_NAMES[site]} search skipped: {reason}.")
            outcome.stages.append(
                StageRecord(name=stage, status=StageStatus.SKIPPED, detail=reason)
            )
            continue
        started = ctx.clock.now()
        failures: list[str] = []
        found = 0
        # Claims that reduce to the same keywords share one search.
        queries: dict[str, list[CheckClaim]] = {}
        for claim in claims:
            query = keywords(claim.text)
            if query:
                queries.setdefault(query, []).append(claim)
        if not queries:
            outcome.stages.append(
                StageRecord(name=stage, status=StageStatus.SKIPPED, detail="no search terms")
            )
            continue
        for query, asked in queries.items():
            ctx.step(stage, f"{SERVICE_NAMES[site]}: {query}")
            try:
                result, records = _SEARCHES[site](fetcher, base, query)
            except (NetworkError, InputError) as exc:
                failures.append(exc.message)
                continue
            for claim in asked:
                for record in records:
                    hit = _hit(site, claim, record, result)
                    if hit is not None:
                        outcome.hits.append(hit)
                        found += 1
        if failures:
            outcome.notices.append(
                f"{SERVICE_NAMES[site]} search: {len(failures)} of {len(queries)} queries failed "
                f"({'; '.join(dict.fromkeys(failures))})."
            )
        elif not found:
            outcome.notices.append(
                f"{SERVICE_NAMES[site]} returned no close matches. This does not verify the claims."
            )
        elapsed = max(0.0, (ctx.clock.now() - started).total_seconds() * 1000)
        outcome.stages.append(
            StageRecord(
                name=stage,
                status=(
                    StageStatus.FAILED
                    if failures and len(failures) >= len(queries)
                    else StageStatus.RAN
                ),
                detail=f"{len(queries)} queries, {found} matching reports",
                duration_ms=round(elapsed, 2),
            )
        )
    return outcome
