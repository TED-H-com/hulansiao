"""Optional vTaiwan Fact Check Core lookup for the first selected claim.

A configured service exposes POST /fact-check (use an /api prefix for the gateway).
The public gateway needs x402 payment. This client never signs, replays, or falls back to
the website's restricted demo. See https://check.vtaiwan.tw/ and g0v/fact-check-core.

Only canonical Cofacts links go into notices. AI judgments can be produced without any
evidence and the same community replies may already have been checked by Cofacts.
"""

from __future__ import annotations

import json
import re
from typing import Final

from hulansiao.core.errors import InputError, NetworkError
from hulansiao.core.models import StageRecord, StageStatus
from hulansiao.core.options import service_url
from hulansiao.core.ports import SingleAttemptFetcher
from hulansiao.engines.base import EngineContext
from hulansiao.engines.news_forensics.cofacts import PUBLIC_SITE
from hulansiao.engines.news_forensics.factcheck import MAX_QUERY_CHARS, CheckClaim, LookupOutcome

SERVICE: Final = "vtaiwan"
STAGE: Final = "news.vtaiwan"
_ARTICLE_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,200}")
_MAX_LINKS: Final = 3


def _links(records: list[object], mirror: str | None) -> list[str]:
    """Deduplicate whole article pages, preferring a community reply to an AI reply."""
    sources: dict[str, str] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        url, kind, text = record.get("url"), record.get("type"), record.get("text")
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            continue
        # Accept only the canonical public page or the explicitly configured Cofacts mirror.
        site, _, article_id = url.rpartition("/article/")
        if site not in (PUBLIC_SITE, mirror) or not _ARTICLE_ID.fullmatch(article_id):
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        if kind == "cofacts_human":
            sources[url] = "community reply"
        elif kind == "cofacts_ai":
            sources.setdefault(url, "AI reply")
    return [
        f"Cofacts {sources[url]} via vTaiwan (CC BY-SA 4.0): {url}"
        for url in sorted(sources, key=lambda url: sources[url] == "AI reply")[:_MAX_LINKS]
    ]


def lookup_vtaiwan(ctx: EngineContext, claims: list[CheckClaim]) -> LookupOutcome:
    """Send one complete claim as text only and return unscored leads for manual review."""
    base = service_url(ctx.options, SERVICE)
    fetcher = ctx.fetcher
    started = ctx.clock.now()

    def finish(status: StageStatus, detail: str, *links: str) -> LookupOutcome:
        elapsed = round(max(0.0, (ctx.clock.now() - started).total_seconds() * 1000), 2)
        return LookupOutcome(
            stages=[StageRecord(name=STAGE, status=status, detail=detail, duration_ms=elapsed)],
            notices=[f"vTaiwan: {detail}.", *links],
        )

    if fetcher is None or not base:
        return finish(StageStatus.SKIPPED, "offline or no vTaiwan URL configured")
    text = claims[0].text.strip() if claims else ""
    if not text or len(text) > MAX_QUERY_CHARS:
        return finish(StageStatus.SKIPPED, "no complete first claim within the query limit")

    ctx.step(STAGE, "vTaiwan: checking the first selected claim")
    if isinstance(fetcher, SingleAttemptFetcher):
        fetcher = fetcher.single_attempt()
    try:
        result = fetcher.post(
            f"{base}/fact-check",
            json_body={"text": text},
            headers={"accept": "application/json"},
            trusted=True,
        )
    except (NetworkError, InputError, UnicodeError):
        return finish(StageStatus.FAILED, "request failed, no retry attempted")
    if result.status == 402:
        return finish(StageStatus.FAILED, "HTTP 402, x402 payment required, no payment sent")
    if not result.ok:
        return finish(StageStatus.FAILED, f"HTTP {result.status}, no retry attempted")
    try:
        payload = json.loads(result.body)
    except (ValueError, RecursionError):
        return finish(StageStatus.FAILED, "invalid JSON response")
    if not isinstance(payload, dict) or payload.get("text") != text:
        return finish(StageStatus.FAILED, "response did not match the submitted claim")
    status = payload.get("status")
    if status == "blocked":
        return finish(StageStatus.FAILED, "request blocked by the provider")
    records, meta = payload.get("related_checks"), payload.get("meta")
    if (
        status not in ("completed", "partial")
        or not isinstance(records, list)
        or not isinstance(meta, dict)
        or not isinstance(meta.get("no_relevant_evidence"), bool)
    ):
        return finish(StageStatus.FAILED, "invalid fact-check response")
    prefix = "partial result, " if status == "partial" else ""
    if meta["no_relevant_evidence"]:
        return finish(StageStatus.RAN, prefix + "no relevant evidence for the first claim")
    links = _links(records, service_url(ctx.options, "cofacts"))
    if not links:
        return finish(StageStatus.FAILED, prefix + "no usable Cofacts sources returned")
    return finish(
        StageStatus.RAN,
        prefix + "related pages for the first claim, for manual review only (unscored)",
        *links,
    )
