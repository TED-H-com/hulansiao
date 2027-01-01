"""Cofacts lookups (https://cofacts.tw): crowd-sourced replies to messages forwarded in
Taiwanese chat groups. Data is published under CC BY-SA 4.0; every finding says so.

One GraphQL query per claim (ListArticles with a moreLikeThis filter) goes to the configured
base URL (`service.cofacts`, e.g. https://api.cofacts.tw) using a registered app secret
(`x-app-secret`) or app ID (`x-app-id`). Without a base URL (offline) or credentials
the lookup is skipped with a notice. Reply types:
RUMOR (false), NOT_RUMOR (accurate), OPINIONATED (opinion), NOT_ARTICLE (not a claim).
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from typing import Final
from urllib.parse import urlsplit

from pydantic import JsonValue

from hulansiao.core.errors import InputError, NetworkError
from hulansiao.core.models import ExternalSourceAnchor, StageRecord, StageStatus
from hulansiao.core.options import COFACTS_APP_ID, COFACTS_APP_SECRET, service_url
from hulansiao.core.ports import FetchResult, SingleAttemptFetcher
from hulansiao.core.text import truncate
from hulansiao.engines.base import EngineContext
from hulansiao.engines.news_forensics.evidence import quoted
from hulansiao.engines.news_forensics.factcheck import (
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
_NEGATIVE: Final = re.compile(
    r"不|未(?!來)|沒|無|並非|否認|禁止|取消|(?<![a-z])(?:no|not|never|without|denied|cannot)(?![a-z])"
    r"|n['’]t(?![a-z])"
)
_UNIT: Final = r"(?:美元|美金|台幣|[%元百千萬億兆倍成人家戶名年月日季次天件])"
_NUMBER: Final = re.compile(
    rf"[-+−]?\d+(?:\.\d+)?\s*{_UNIT}*|[零一二三四五六七八九十兩]{{1,12}}{_UNIT}+"
    r"|(?:今|明|去|前|後)年|(?<![a-z])(?:usd|ntd|twd|million|billion|trillion|percent)(?![a-z])"
)
QUERY: Final = """query ($text: String!, $first: Int!) {
  ListArticles(
    filter: {moreLikeThis: {like: $text, minimumShouldMatch: "10%"}}
    orderBy: [{_score: DESC}]
    first: $first
  ) {
    edges {
      node {
        id
        text
        articleReplies(statuses: [NORMAL]) {
          reply { type text status }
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


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _same_qualifiers(claim: str, message: str) -> bool:
    """High token overlap can hide a different amount, date or negation."""

    def qualifiers(text: str) -> tuple[list[str], list[str]]:
        norm = unicodedata.normalize("NFKC", text).casefold()
        numbers = ["".join(n.split()) for n in _NUMBER.findall(norm)]
        return _NEGATIVE.findall(norm), numbers

    return qualifiers(claim) == qualifiers(message)


def _rating(types: Counter[str]) -> Rating | None:
    rumor, accurate = types["RUMOR"], types["NOT_RUMOR"]
    if rumor and accurate:
        # The number of community replies is not independent corroboration.
        return "unclear"
    if rumor:
        return "false"
    if accurate:
        return "true"
    if types["OPINIONATED"]:
        return "opinion"
    if types["NOT_ARTICLE"]:
        return None
    return "unanswered"


def _confidence(rating: Rating, overlap: float) -> float:
    strength = min(1.0, max(0.0, (overlap - MATCH) / 0.3))
    confidence = 0.75 + 0.15 * strength
    if rating == "unclear":
        confidence = min(confidence, 0.6)
    if rating == "true":
        confidence = min(confidence, 0.8)
    return round(confidence, 3)


def parse_hits(
    payload: object, claim: CheckClaim, base: str, result: FetchResult
) -> tuple[list[Hit], list[str]]:
    """Reject partial GraphQL answers. Upstream error messages may echo credentials."""
    root = _as_dict(payload)
    if root.get("errors"):
        return [], ["GraphQL error"]
    listing = _as_dict(_as_dict(root.get("data")).get("ListArticles"))
    edges = listing.get("edges")
    if not isinstance(edges, list):
        return [], ["invalid ListArticles response"]
    hits: list[Hit] = []
    for edge in edges[:RESULTS_PER_CLAIM]:
        node = _as_dict(_as_dict(edge).get("node"))
        article_id = _as_str(node.get("id"))
        text = _as_str(node.get("text"))
        replies = node.get("articleReplies")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", article_id) or not isinstance(replies, list):
            return [], ["invalid Cofacts message"]
        if not text:  # Multimedia messages can have null text.
            continue
        overlap = claim_overlap(claim.text, text)
        if overlap < MATCH:
            continue
        types: Counter[str] = Counter()
        texts: dict[str, str] = {}
        for reply in replies:
            # A connection can outlive the reply. Never score a cached replyType alone.
            body = _as_dict(_as_dict(reply).get("reply"))
            kind = _as_str(body.get("type"))
            quote = _as_str(body.get("text")).strip()
            if body.get("status") != "NORMAL" or not quote:
                continue
            if kind not in {"RUMOR", "NOT_RUMOR", "OPINIONATED", "NOT_ARTICLE"}:
                continue
            types[kind] += 1
            texts.setdefault(kind, quote)
        rating = _rating(types)
        if rating is None:
            continue
        if rating in {"true", "false"} and not _same_qualifiers(claim.text, text):
            rating = "unclear"
        label = {"false": "RUMOR", "true": "NOT_RUMOR", "opinion": "OPINIONATED"}.get(
            rating, rating.upper()
        )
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
                label=label,
                overlap=round(overlap, 3),
                confidence=_confidence(rating, overlap),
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
    return hits, []


def lookup_cofacts(ctx: EngineContext, claims: list[CheckClaim]) -> LookupOutcome:
    outcome = LookupOutcome()
    base = service_url(ctx.options, SERVICE)
    app_id = ctx.options.get(COFACTS_APP_ID, "").strip()
    secret = ctx.options.get(COFACTS_APP_SECRET, "").strip()
    credential = secret or app_id
    reason = ""
    if ctx.fetcher is None or base is None:
        reason = "offline or no Cofacts URL configured"
    elif not credential:
        reason = "set COFACTS_APP_SECRET or COFACTS_APP_ID"
    elif not credential.isascii() or not credential.isprintable():
        reason = "invalid Cofacts credential format"
    elif not claims:
        reason = "no claim to look up"
    if reason or ctx.fetcher is None or base is None:
        outcome.notices.append(f"Cofacts lookup skipped: {reason}.")
        outcome.stages.append(StageRecord(name=STAGE, status=StageStatus.SKIPPED, detail=reason))
        return outcome
    started = ctx.clock.now()
    failures: list[str] = []
    headers = {"accept": "application/json", "x-app-secret" if secret else "x-app-id": credential}
    fetcher = ctx.fetcher
    if isinstance(fetcher, SingleAttemptFetcher):
        fetcher = fetcher.single_attempt()
    for position, claim in enumerate(claims):
        ctx.step(
            STAGE, f"Cofacts: {position + 1}/{len(claims)}", 0.6 + 0.1 * position / len(claims)
        )
        body: dict[str, JsonValue] = {
            "query": QUERY,
            "variables": {"text": query_text(claim), "first": RESULTS_PER_CLAIM},
        }
        try:
            result = fetcher.post(
                f"{base}/graphql",
                json_body=body,
                headers=headers,
                cache_ttl_s=0,
                trusted=True,
            )
        except (NetworkError, InputError, UnicodeError):
            failures.append("network or request error")
            continue
        if not result.ok:
            failures.append(f"HTTP {result.status}")
            continue
        try:
            payload = json.loads(result.body)
        except (ValueError, RecursionError):
            failures.append("the answer was not JSON")
            continue
        hits, errors = parse_hits(payload, claim, base, result)
        outcome.hits.extend(hits)
        failures.extend(errors)
    elapsed = round(max(0.0, (ctx.clock.now() - started).total_seconds() * 1000), 2)
    detail = (
        f"{len(claims) - len(failures)}/{len(claims)} queries completed, "
        f"{len(outcome.hits)} matching messages"
    )
    if failures:
        outcome.notices.append(
            f"Cofacts lookup: {len(failures)} of {len(claims)} queries failed "
            f"({'; '.join(dict.fromkeys(failures))})."
        )
    elif not outcome.hits:
        outcome.notices.append(
            "Cofacts returned no close matches. This does not verify the claims."
        )
    status = StageStatus.FAILED if len(failures) == len(claims) else StageStatus.RAN
    outcome.stages.append(
        StageRecord(name=STAGE, status=status, detail=detail, duration_ms=elapsed)
    )
    return outcome
