"""Cofacts lookups (https://cofacts.tw): crowd-sourced replies to messages forwarded in
Taiwanese chat groups. Data is published under CC BY-SA 4.0; every finding says so.

One GraphQL query per claim (ListArticles with a moreLikeThis filter) goes to the configured
base URL (`service.cofacts`, e.g. https://api.cofacts.tw) with the user's app id in the
`x-app-id` header (option `cofacts.app_id`, environment variable COFACTS_APP_ID). Without
a base URL (offline) or an app id the lookup is skipped with a notice. Reply types:
RUMOR (false), NOT_RUMOR (accurate), OPINIONATED (opinion), NOT_ARTICLE (not a claim).
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Final
from urllib.parse import urlsplit

from pydantic import JsonValue

from hulansiao.core.errors import InputError, NetworkError
from hulansiao.core.models import ExternalSourceAnchor, StageRecord, StageStatus
from hulansiao.core.options import COFACTS_APP_ID, service_url
from hulansiao.core.ports import FetchResult
from hulansiao.core.text import truncate
from hulansiao.engines.base import EngineContext
from hulansiao.engines.news_forensics.evidence import quoted
from hulansiao.engines.news_forensics.factcheck import (
    CACHE_TTL_S,
    CheckClaim,
    Hit,
    LookupOutcome,
    Rating,
    claim_overlap,
    query_text,
)

SERVICE: Final = "cofacts"
STAGE: Final = "news.cofacts"
PUBLIC_SITE: Final = "https://cofacts.tw"
MATCH: Final = 0.6
RESULTS_PER_CLAIM: Final = 5
QUERY: Final = """query ($text: String!, $first: Int!) {
  ListArticles(
    filter: {moreLikeThis: {like: $text, minimumShouldMatch: "10%"}}
    orderBy: [{_score: DESC}]
    first: $first
  ) {
    edges {
      score
      node {
        id
        text
        articleReplies(status: NORMAL) {
          replyType
          reply { id type text reference }
        }
      }
    }
  }
}"""


def article_url(base: str, article_id: str) -> str:
    """Public page of a Cofacts message: cofacts.tw for the public API, else the base URL."""
    host = (urlsplit(base).hostname or "").lower()
    if host == "api.cofacts.tw":
        return f"{PUBLIC_SITE}/article/{article_id}"
    return f"{base}/article/{article_id}"


def _as_dict(value: object) -> dict[str, object]:
    return {str(k): v for k, v in value.items()} if isinstance(value, dict) else {}


def _as_list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _rating(types: Counter[str]) -> Rating | None:
    rumor, accurate = types["RUMOR"], types["NOT_RUMOR"]
    if rumor > accurate:
        return "false"
    if accurate > rumor:
        return "true"
    if rumor:
        return "unclear"
    if types["OPINIONATED"]:
        return "opinion"
    if types["NOT_ARTICLE"]:
        return None
    return "unanswered"


def _confidence(rating: Rating, overlap: float, types: Counter[str]) -> float:
    strength = min(1.0, max(0.0, (overlap - MATCH) / 0.3))
    confidence = 0.75 + 0.15 * strength
    if types["RUMOR"] and types["NOT_RUMOR"]:
        confidence = min(confidence, 0.6)
    if rating == "true":
        confidence = min(confidence, 0.8)
    return round(confidence, 3)


def parse_hits(
    payload: object, claim: CheckClaim, base: str, result: FetchResult
) -> tuple[list[Hit], list[str]]:
    """Matching messages in a ListArticles answer, and the GraphQL errors it reports."""
    root = _as_dict(payload)
    errors = [
        _as_str(_as_dict(e).get("message")) or "unknown error" for e in _as_list(root.get("errors"))
    ]
    listing = _as_dict(_as_dict(root.get("data")).get("ListArticles"))
    hits: list[Hit] = []
    for edge in _as_list(listing.get("edges")):
        node = _as_dict(_as_dict(edge).get("node"))
        article_id = _as_str(node.get("id"))
        text = _as_str(node.get("text"))
        if not article_id or not text:
            continue
        overlap = claim_overlap(claim.text, text)
        if overlap < MATCH:
            continue
        replies = [_as_dict(r) for r in _as_list(node.get("articleReplies"))]
        types: Counter[str] = Counter()
        texts: dict[str, str] = {}
        for reply in replies:
            body = _as_dict(reply.get("reply"))
            kind = _as_str(reply.get("replyType")) or _as_str(body.get("type"))
            types[kind] += 1
            texts.setdefault(kind, _as_str(body.get("text")))
        rating = _rating(types)
        if rating is None:
            continue
        label = {"false": "RUMOR", "true": "NOT_RUMOR", "opinion": "OPINIONATED"}.get(rating, "")
        reply_text = texts.get(label, "")
        url = article_url(base, article_id)
        counts = ", ".join(f"{n} {kind}" for kind, n in sorted(types.items()) if kind)
        summary = (
            f"Cofacts message {article_id} ({overlap:.0%} of the claim's terms; replies: "
            f"{counts or 'none'})"
        )
        if reply_text:
            summary += f", reply: {quoted(reply_text, 140)}"
        hits.append(
            Hit(
                service=SERVICE,
                claim=claim,
                rating=rating,
                label=label or "UNANSWERED",
                overlap=round(overlap, 3),
                confidence=_confidence(rating, overlap, types),
                anchor=ExternalSourceAnchor(
                    url=url,
                    source=SERVICE,
                    retrieved_at=result.retrieved_at,
                    status=result.status,
                    quote=truncate(reply_text or text, 300),
                ),
                summary=summary,
                record_text=text,
            )
        )
    return hits, errors


def lookup_cofacts(ctx: EngineContext, claims: list[CheckClaim]) -> LookupOutcome:
    outcome = LookupOutcome()
    base = service_url(ctx.options, SERVICE)
    app_id = ctx.options.get(COFACTS_APP_ID, "").strip()
    reason = ""
    if ctx.fetcher is None or base is None:
        reason = "offline or no Cofacts URL configured"
    elif not app_id:
        reason = "no Cofacts app id (set COFACTS_APP_ID)"
    elif not claims:
        reason = "no claim to look up"
    if reason or ctx.fetcher is None or base is None:
        outcome.notices.append(f"Cofacts lookup skipped: {reason}.")
        outcome.stages.append(StageRecord(name=STAGE, status=StageStatus.SKIPPED, detail=reason))
        return outcome
    started = ctx.clock.now()
    failures: list[str] = []
    for position, claim in enumerate(claims):
        ctx.step(STAGE, f"Cofacts: {truncate(claim.text, 40)}", 0.6 + 0.1 * position / len(claims))
        body: dict[str, JsonValue] = {
            "query": QUERY,
            "variables": {"text": query_text(claim), "first": RESULTS_PER_CLAIM},
        }
        try:
            result = ctx.fetcher.post(
                f"{base}/graphql",
                json_body=body,
                headers={"x-app-id": app_id, "accept": "application/json"},
                cache_ttl_s=CACHE_TTL_S,
                trusted=True,
            )
        except (NetworkError, InputError) as exc:
            failures.append(exc.message)
            continue
        if not result.ok:
            failures.append(f"HTTP {result.status}")
            continue
        try:
            payload = json.loads(result.body)
        except ValueError:
            failures.append("the answer was not JSON")
            continue
        hits, errors = parse_hits(payload, claim, base, result)
        outcome.hits.extend(hits)
        failures.extend(errors)
    elapsed = round(max(0.0, (ctx.clock.now() - started).total_seconds() * 1000), 2)
    detail = f"{len(claims)} claims, {len(outcome.hits)} matching messages"
    if failures:
        outcome.notices.append(
            f"Cofacts lookup: {len(failures)} of {len(claims)} queries failed "
            f"({'; '.join(dict.fromkeys(failures))})."
        )
    status = StageStatus.FAILED if len(failures) >= len(claims) else StageStatus.RAN
    outcome.stages.append(
        StageRecord(name=STAGE, status=status, detail=detail, duration_ms=elapsed)
    )
    return outcome
