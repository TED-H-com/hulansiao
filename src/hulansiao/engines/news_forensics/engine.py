"""news_article_forensics engine: a news page checked against itself, then against fact-checks.

Order of work: load (URL through the SSRF-guarded fetcher with trusted=False, or a saved
.html file), extract, deterministic checks (headline figures, figure conflicts), lexical
checks (hedges, absolute words, quotes, date conflicts), then the optional lookups: source
credibility from a user-supplied MBFC CSV, Cofacts, and the opt-in TFC / MyGoPen searches.
Lookups that cannot run are skipped with a notice; a failing service never fails the audit.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from hulansiao.core.errors import (
    ConfigError,
    InputError,
    LimitExceededError,
    UnsupportedTargetError,
    UpstreamError,
)
from hulansiao.core.models import EngineId, Finding, StageRecord, StageStatus
from hulansiao.core.options import MBFC_CSV
from hulansiao.core.router import Target
from hulansiao.core.text import counted, fold, truncate
from hulansiao.engines.base import (
    AuditDocument,
    AuditMaterial,
    EngineContext,
    EngineResult,
    dedupe,
    read_target_bytes,
)
from hulansiao.engines.news_forensics.article import (
    Article,
    decode_html,
    extract_article,
    looks_like_html,
)
from hulansiao.engines.news_forensics.cofacts import lookup_cofacts
from hulansiao.engines.news_forensics.consistency import contradiction_findings
from hulansiao.engines.news_forensics.credibility import credibility_check, normalize_host
from hulansiao.engines.news_forensics.evidence import body_anchor, headline_anchor, quoted
from hulansiao.engines.news_forensics.factcheck import factcheck_findings, select_claims
from hulansiao.engines.news_forensics.facts import body_figures, headline_figures
from hulansiao.engines.news_forensics.headline import headline_findings
from hulansiao.engines.news_forensics.similarity import match_score
from hulansiao.engines.news_forensics.sites import lookup_sites
from hulansiao.engines.proportions import ProportionSource, proportion_findings

ACCEPT_HTML: Final = "text/html,application/xhtml+xml;q=0.9,text/plain;q=0.5"
_PAGE_TYPES: Final = frozenset({"text/html", "application/xhtml+xml", "text/plain", "text/xml"})
HEADLINE_DRIFT: Final = 0.6


@dataclass(frozen=True)
class Page:
    text: str
    sha256: str
    size: int
    url: str | None
    media_type: str


def load_page(target: Target, ctx: EngineContext) -> Page:
    """Bytes of the page: fetched (untrusted URL, size-limited) or read from a file."""
    if target.url is not None:
        if ctx.fetcher is None:
            raise InputError(
                f"{target.url} needs network access",
                hint="Run without --offline, or save the page as .html and pass the file.",
            )
        result = ctx.fetcher.get(target.url, headers={"accept": ACCEPT_HTML}, trusted=False)
        if not result.ok:
            raise UpstreamError(f"{target.url} answered HTTP {result.status}")
        limit = ctx.limits.max_input_bytes
        if len(result.body) > limit:
            raise LimitExceededError(f"{target.url} is larger than {limit} bytes")
        content_type = result.headers.get("content-type", "")
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type and media_type not in _PAGE_TYPES:
            raise UnsupportedTargetError(
                f"{target.url} is {media_type}, not a news page",
                hint="Pass the URL of the article page itself.",
            )
        return Page(
            text=decode_html(result.body, content_type),
            sha256=hashlib.sha256(result.body).hexdigest(),
            size=len(result.body),
            url=result.url or target.url,
            media_type=media_type or "text/html",
        )
    data = read_target_bytes(target, ctx)
    return Page(
        text=decode_html(data, target.media_type),
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        url=None,
        media_type=target.media_type or "text/html",
    )


class NewsEngine:
    engine_id = EngineId.NEWS

    def analyze(self, target: Target, ctx: EngineContext) -> EngineResult:
        ctx.step("news.load", f"loading {target.display_name}", 0.05)
        page = load_page(target, ctx)
        ctx.step("news.extract", "extracting headline, body and metadata", 0.15)
        article = extract_article(page.text, base_url=page.url, max_chars=ctx.limits.text_max_chars)
        if not article.headline and not article.body:
            raise InputError(
                f"no headline or article text was found in {target.display_name}",
                hint="Pass the page of a single article, not a section front or a search page.",
            )
        notices = [inventory(article), *page_notices(article, page, ctx)]
        stages = [
            StageRecord(
                name="news.extract",
                status=StageStatus.RAN,
                detail=f"{len(article.paragraphs)} paragraphs via {article.container}",
            )
        ]
        body = body_figures(article)
        findings: list[Finding] = []

        def record(name: str, results: list[Finding]) -> None:
            findings.extend(results)
            stages.append(
                StageRecord(
                    name=name, status=StageStatus.RAN, detail=counted(len(results), "finding")
                )
            )

        if article.truncated or not article.sentences or not article.headline:
            reason = "incomplete body" if article.truncated else "no headline or readable body"
            stages.append(
                StageRecord(name="news.headline", status=StageStatus.SKIPPED, detail=reason)
            )
            notices.append(f"Headline comparison skipped ({reason}).")
        else:
            ctx.step("news.headline", "comparing the headline with the body", 0.3)
            record("news.headline", headline_findings(article, headline_figures(article), body))
        if len(article.paragraphs) >= 2:
            ctx.step("news.consistency", "aligning figures and dates across paragraphs", 0.45)
            record("news.consistency", contradiction_findings(article, body))
        else:
            stages.append(
                StageRecord(
                    name="news.consistency",
                    status=StageStatus.SKIPPED,
                    detail="fewer than two paragraphs",
                )
            )
        ctx.step("news.proportion", "checking percentages against counts", 0.48)
        sources = (
            ProportionSource(article.body, partial(body_anchor, article)),
            ProportionSource(article.headline, partial(headline_anchor, article)),
        )
        record("news.proportion", proportion_findings(EngineId.NEWS, sources))

        ctx.step("news.credibility", "source credibility", 0.5)
        found, said, stage = source_credibility(article, page, ctx)
        findings.extend(found)
        notices.extend(said)
        stages.append(stage)

        claims = select_claims(article)
        cofacts = lookup_cofacts(ctx, claims)
        sites = lookup_sites(ctx, claims)
        checked, said = factcheck_findings(article, [*cofacts.hits, *sites.hits])
        findings.extend(checked)
        notices.extend([*cofacts.notices, *sites.notices, *said])
        stages.extend([*cofacts.stages, *sites.stages])
        ctx.step("news.done", counted(len(findings), "finding"), 1.0)
        return EngineResult(
            title=article.headline or target.display_name,
            findings=dedupe(findings),
            notices=tuple(dict.fromkeys(notices)),
            stages=tuple(stages),
            target_sha256=page.sha256,
            target_size=page.size,
            material=material(article) if article.sentences and not article.truncated else None,
            review_skip_reason=(
                "incomplete article body"
                if article.truncated
                else "no readable article body"
                if not article.sentences
                else ""
            ),
        )


def inventory(article: Article) -> str:
    published = article.published_raw or "no publication date"
    byline = f"; byline {article.byline}" if article.byline else ""
    body_quotes = sum(1 for q in article.quotes if q.document == "body")
    return (
        f"Read {len(article.paragraphs)} paragraphs ({len(article.body)} characters, "
        f"{len(article.sentences)} sentences), {body_quotes} quotes and {len(article.links)} "
        f"links from the {article.container} container; headline from {article.headline_source}; "
        f"published {published}{byline}."
    )


def page_notices(article: Article, page: Page, ctx: EngineContext) -> list[str]:
    notices: list[str] = []
    if not looks_like_html(page.text):
        notices.append("The input does not look like HTML; it was read as plain text.")
    if not article.body:
        notices.append("No article body was found; only the headline and metadata were read.")
    if article.truncated:
        notices.append(
            f"The body is longer than {ctx.limits.text_max_chars} characters; only the "
            "beginning was audited."
        )
    if article.hidden_blocks:
        notices.append(
            f"{article.hidden_blocks} hidden page elements were not read as article text."
        )
    variants = dict(article.headline_variants)
    share, h1 = variants.get("og:title", ""), variants.get("h1", "")
    if share and h1 and fold(share) != fold(h1) and match_score(share, h1) < HEADLINE_DRIFT:
        notices.append(
            f"The share title (og:title) {quoted(share)} differs from the on-page headline "
            f"(h1) {quoted(h1)}; the audit used the {article.headline_source} version."
        )
    if page.url and article.canonical_url:
        fetched = normalize_host(page.url)
        declared = normalize_host(article.canonical_url)
        if fetched and declared and fetched != declared:
            notices.append(
                f"The page was fetched from {fetched} but declares {declared} as its address."
            )
    return notices


def source_credibility(
    article: Article, page: Page, ctx: EngineContext
) -> tuple[list[Finding], list[str], StageRecord]:
    stage = "news.credibility"
    csv_path = ctx.options.get(MBFC_CSV, "").strip()
    if not csv_path:
        reason = "no MBFC CSV configured (set HULANSIAO_MBFC_CSV)"
        return [], [], StageRecord(name=stage, status=StageStatus.SKIPPED, detail=reason)
    address = page.url or article.canonical_url
    host = (urlsplit(address).hostname or "") if address else ""
    if not host:
        reason = "the saved page declares no canonical URL, so its outlet is unknown"
        notice = f"Source credibility not checked: {reason}."
        return [], [notice], StageRecord(name=stage, status=StageStatus.SKIPPED, detail=reason)
    try:
        findings, notices = credibility_check(
            Path(csv_path).expanduser(), host, self_declared=page.url is None
        )
    except ConfigError as exc:
        detail = f"{exc.message}. {exc.hint}".strip()
        notice = f"Source credibility not checked: {truncate(detail, 300)}"
        return [], [notice], StageRecord(name=stage, status=StageStatus.FAILED, detail=exc.message)
    detail = f"{normalize_host(host)}: {counted(len(findings), 'finding')}"
    return findings, notices, StageRecord(name=stage, status=StageStatus.RAN, detail=detail)


def material(article: Article) -> AuditMaterial:
    documents = [AuditDocument("headline", "Headline", article.headline)]
    if article.body:
        documents.append(AuditDocument("body", "Article body", article.body))
    return AuditMaterial(
        persona="investigative_journalist",
        documents=tuple(documents),
        focus=(
            "Compare the headline with the body; look for figures that change between "
            "paragraphs, hedges the headline drops, quotes attributed to a different speaker "
            "and claims that no named source supports."
        ),
    )
