"""Coordinate configured claim checks. Only the news engine scores external matches."""

from __future__ import annotations

from dataclasses import replace

from hulansiao.core.models import ClaimSource, ImpactTier, StageRecord, StageStatus
from hulansiao.core.options import GOOGLE_FACTCHECK_API_KEY, service_url
from hulansiao.core.text import truncate
from hulansiao.engines.base import EngineContext, EngineResult
from hulansiao.engines.claim_queries import suggestions
from hulansiao.engines.news_forensics.cofacts import lookup_cofacts
from hulansiao.engines.news_forensics.factcheck import CheckClaim, LookupOutcome, attribution
from hulansiao.engines.news_forensics.google import lookup_google
from hulansiao.engines.news_forensics.sites import lookup_sites
from hulansiao.engines.news_forensics.vtaiwan import lookup_vtaiwan


def lookups(ctx: EngineContext, claims: list[CheckClaim]) -> LookupOutcome:
    """Google indexes original reviews. A URL found twice is still one source."""
    sources = [lookup_cofacts(ctx, claims), lookup_sites(ctx, claims)]
    if ctx.options.get(GOOGLE_FACTCHECK_API_KEY):
        sources.append(lookup_google(ctx, claims))
    if service_url(ctx.options, "vtaiwan"):
        sources.append(lookup_vtaiwan(ctx, claims))
    seen: set[tuple[str, int, str]] = set()
    merged = LookupOutcome()
    for source in sources:
        merged.stages.extend(source.stages)
        merged.notices.extend(source.notices)
        for hit in source.hits:
            key = (hit.claim.document, hit.claim.start, hit.anchor.url.rstrip("/"))
            if key not in seen:
                seen.add(key)
                merged.hits.append(hit)
    return merged


def claim_sources(outcome: LookupOutcome) -> tuple[ClaimSource, ...]:
    return tuple(
        ClaimSource(
            document=h.claim.document, start=h.claim.start, rating=h.rating, source=h.anchor
        )
        for h in outcome.hits
    )


def check_report(ctx: EngineContext, result: EngineResult) -> EngineResult:
    """Explicit opt-in only. Keep external leads separate from evidence and scores."""
    selected = suggestions(result.material, limit=3)
    if not selected or ctx.fetcher is None:
        detail = "no eligible statements" if not selected else "offline"
        return replace(
            result,
            stages=(
                *result.stages,
                StageRecord(name="report.factcheck", status=StageStatus.SKIPPED, detail=detail),
            ),
            notices=(*result.notices, f"External fact checks skipped: {detail}."),
        )
    claims = [
        CheckClaim(s.document, s.start, s.start + len(s.text), s.text, ImpactTier.SUPPORTING_DETAIL)
        for s in selected
    ]
    outcome = lookups(ctx, claims)
    locations = {
        (s.document, s.start): f"page {s.page}" if s.page else s.document for s in selected
    }
    notices = list(outcome.notices)
    if any(s.status == StageStatus.RAN for s in outcome.stages):
        notices.append(
            "External lookup candidates for manual review only (unscored): "
            + " | ".join(
                f"{locations[c.document, c.start]} “{truncate(c.text, 120)}”" for c in claims
            )
        )
    elif not any(s.status == StageStatus.FAILED for s in outcome.stages):
        notices.append(
            "No fact-check provider ran. Configure a provider or enable TFC site search."
        )
    for hit in outcome.hits:
        claim = hit.claim
        notices.append(
            f"{locations[claim.document, claim.start]} “{truncate(claim.text, 80)}” — "
            f"{hit.summary}. Review the original statement and date: {hit.anchor.url}"
        )
    if credit := attribution(outcome.hits):
        notices.append(credit.strip())
    stages = tuple(
        s.model_copy(update={"name": s.name.replace("news.", "report.", 1)}) for s in outcome.stages
    )
    return replace(
        result,
        sources=claim_sources(outcome),
        notices=tuple(dict.fromkeys([*result.notices, *notices])),
        stages=(*result.stages, *stages),
    )
