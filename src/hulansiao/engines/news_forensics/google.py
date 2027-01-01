"""Google Fact Check Tools claims:search, limited to TFC. A match is a reading lead.

The index can describe a different date, amount, or even the opposite claim. Preserve
the publisher's original rating and URL, but never apply the rating to the uploaded text.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Final
from urllib.parse import urlsplit

from hulansiao.core.errors import InputError, NetworkError
from hulansiao.core.models import ExternalSourceAnchor, StageRecord, StageStatus
from hulansiao.core.options import GOOGLE_FACTCHECK_API_KEY, service_url
from hulansiao.core.ports import FetchResult, SingleAttemptFetcher
from hulansiao.core.text import truncate
from hulansiao.engines.base import EngineContext
from hulansiao.engines.claim_queries import keywords
from hulansiao.engines.news_forensics.factcheck import CheckClaim, Hit, LookupOutcome, claim_overlap

SERVICE: Final = "google_factcheck"
STAGE: Final = "news.google_factcheck"
_PUBLISHER: Final = "tfc-taiwan.org.tw"
_MAX_RESULTS: Final = 5


def _report_url(url: object, mirror: str | None) -> str | None:
    if not isinstance(url, str) or len(url) > 1000 or re.search(r"[\s\\\x00-\x1f]", url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if (
        mirror
        and url.startswith(mirror + "/fact-check-reports/")
        and re.fullmatch(r"[A-Za-z0-9-]+/?", url.removeprefix(mirror + "/fact-check-reports/"))
    ):
        return url
    if parts.scheme != "https" or parts.netloc.lower() not in {_PUBLISHER, "www." + _PUBLISHER}:
        return None
    if not parts.path.strip("/"):
        return None
    return parts._replace(query="", fragment="").geturl()


def _hits(
    result: FetchResult, claims: list[CheckClaim], today: date, mirror: str | None
) -> list[Hit]:
    payload = json.loads(result.body)
    if not isinstance(payload, dict) or "error" in payload:
        raise ValueError
    # The API can omit an empty repeated field in its JSON response.
    records = payload.get("claims", [])
    if not isinstance(records, list) or (payload and "claims" not in payload):
        raise ValueError
    hits: list[Hit] = []
    for entry in records[:_MAX_RESULTS]:
        if not isinstance(entry, dict):
            raise TypeError
        text, reviews = entry.get("text"), entry.get("claimReview")
        if not isinstance(text, str) or not text.strip() or not isinstance(reviews, list):
            raise ValueError
        for review in reviews[:_MAX_RESULTS]:
            if not isinstance(review, dict):
                raise TypeError
            url = _report_url(review.get("url"), mirror)
            if not url:
                continue
            publisher = review.get("publisher")
            if isinstance(publisher, dict) and publisher.get("site") not in (
                None,
                _PUBLISHER,
                "www." + _PUBLISHER,
            ):
                continue
            published = review.get("reviewDate")
            when = ""
            if isinstance(published, str) and published:
                day = date.fromisoformat(published[:10])
                if day > today:
                    continue
                when = f" ({day.isoformat()})"
            raw = review.get("textualRating")
            label = truncate(" ".join(raw.split()), 60) if isinstance(raw, str) else ""
            for claim in claims:
                overlap = claim_overlap(claim.text, text[:2000])
                if overlap < 0.5:
                    continue
                hits.append(
                    Hit(
                        service=SERVICE,
                        claim=claim,
                        rating="unclear",
                        label=label,
                        overlap=round(overlap, 3),
                        confidence=0,
                        anchor=ExternalSourceAnchor(
                            source=SERVICE,
                            url=url,
                            retrieved_at=result.retrieved_at,
                            status=result.status,
                            quote=truncate(text, 300),
                        ),
                        summary=(
                            f"TFC via Google Fact Check Tools{when}, "
                            f"published rating {label or 'unavailable'}"
                        ),
                        record_text=text[:2000],
                    )
                )
    return hits


def lookup_google(ctx: EngineContext, claims: list[CheckClaim]) -> LookupOutcome:
    outcome = LookupOutcome()
    base = service_url(ctx.options, SERVICE)
    key = ctx.options.get(GOOGLE_FACTCHECK_API_KEY, "").strip()
    fetcher = ctx.fetcher
    groups: dict[str, list[CheckClaim]] = {}
    for claim in claims:
        if query := keywords(claim.text):
            groups.setdefault(query, []).append(claim)
    if not key or not fetcher or not base or not groups:
        detail = (
            "no keywords" if not groups else "offline or Google Fact Check Tools not configured"
        )
        outcome.stages.append(StageRecord(name=STAGE, status=StageStatus.SKIPPED, detail=detail))
        return outcome
    mirror = service_url(ctx.options, "tfc")
    if (
        not base.endswith("/google_factcheck")
        or mirror != base.removesuffix("/google_factcheck") + "/tfc"
    ):
        mirror = None
    if not key.isascii() or not key.isprintable():
        detail = "invalid Google Fact Check Tools credential format"
        outcome.stages.append(StageRecord(name=STAGE, status=StageStatus.SKIPPED, detail=detail))
        outcome.notices.append(detail)
        return outcome
    if isinstance(fetcher, SingleAttemptFetcher):
        fetcher = fetcher.single_attempt()
    failures = 0
    for query, group in groups.items():
        ctx.step(STAGE, "Google Fact Check Tools: searching TFC publications")
        try:
            result = fetcher.get(
                f"{base}/v1alpha1/claims:search",
                params={
                    "query": query,
                    "languageCode": "zh-TW",
                    "reviewPublisherSiteFilter": _PUBLISHER,
                    "pageSize": str(_MAX_RESULTS),
                },
                headers={"x-goog-api-key": key, "accept": "application/json"},
                trusted=True,
            )
            if not result.ok:
                failures += 1
                continue
            outcome.hits.extend(_hits(result, group, ctx.clock.today(), mirror))
        except (InputError, NetworkError, ValueError, TypeError, RecursionError):
            # Upstream responses, including errors, must never echo credentials into the report.
            failures += 1
    detail = f"{len(groups)} searches, {len(outcome.hits)} related records, {failures} failed"
    if failures or not outcome.hits:
        outcome.notices.append(f"Google Fact Check Tools (TFC): {detail}.")
    outcome.stages.append(
        StageRecord(
            name=STAGE,
            status=StageStatus.FAILED if failures == len(groups) else StageStatus.RAN,
            detail=detail,
        )
    )
    return outcome
