"""vTaiwan Fact Check Core's text-only POST contract over fictional Cofacts replies.

Only retrieval is simulated. No AI synthesis or payment is performed.
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from hulansiao.mock_upstream.factcheck import fact_check_data, rank_articles


async def fact_check(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        body = None
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 10_000:
        return JSONResponse({"error": "INVALID_INPUT"}, status_code=400)
    text = text.strip()
    ranked = rank_articles(text, fact_check_data().articles)
    checks = [
        {
            "type": "cofacts_human",
            "text": reply.text,
            "url": f"{request.base_url}cofacts/article/{article.article_id}",
            "retrieval_score": score,
        }
        for score, article in ranked
        for reply in article.replies
        if reply.status == "NORMAL" and reply.reply_type in ("RUMOR", "NOT_RUMOR")
    ]
    return JSONResponse(
        {
            "text": text,
            "status": "completed",
            "related_checks": checks,
            "verdict": "insufficient_evidence",
            "feedback": "Fictional retrieval only. No AI synthesis.",
            "meta": {
                "cofacts_candidates": len(ranked),
                "cofacts_human_checks": len(checks),
                "no_relevant_evidence": not checks,
                "warnings": [],
            },
        },
        headers={"Cache-Control": "no-store"},
    )


def routes() -> list[BaseRoute]:
    return [Route("/vtaiwan/fact-check", fact_check, methods=["POST"])]
