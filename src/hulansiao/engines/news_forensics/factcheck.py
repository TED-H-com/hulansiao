"""Fact-check lookups: which claims are looked up, and how the answers become findings.

The headline and a few check-worthy body sentences (figures, policies, announcements,
rumour words) are sent to the configured services (Cofacts, Taiwan FactCheck Center,
MyGoPen). A record counts as a match only when it contains most of the claim's terms. All
matches for one claim become one finding, so three services agreeing do not triple its
weight in the score:

* both accurate and conflicting ratings          -> notices only
* any record rated false (RUMOR, 錯誤)              -> CONTRADICTED_BY_SOURCE
* else any rated partly false or misleading       -> CHERRY_PICKED
* else any rated accurate (NOT_RUMOR, 正確)        -> VERIFIED
* opinion, unclear or unanswered records          -> notices only

When the article itself frames the claim as false (澄清, 假訊息, debunked), it reports the
rumour instead of spreading it, and a notice is written instead of a finding.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    ExternalSourceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    StageRecord,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.claim_queries import CHECK_CUES
from hulansiao.engines.news_forensics.article import Article, BodySentence
from hulansiao.engines.news_forensics.evidence import BODY, HEADLINE, pair, quoted, side
from hulansiao.engines.news_forensics.figures import extract_figures, measured
from hulansiao.engines.news_forensics.lexicon import CLAUSE_SPLIT, DEBUNK, SPEECH_ZH
from hulansiao.engines.news_forensics.similarity import containment, features

Rating = Literal["false", "misleading", "true", "opinion", "unclear", "unanswered"]

DETECTOR: Final = "news.fact_check"
MAX_BODY_CLAIMS: Final = 4
MAX_QUERY_CHARS: Final = 1000
CACHE_TTL_S: Final = 86_400
MIN_CLAIM_CHARS: Final = 12
MAX_CLAIM_CHARS: Final = 400
SERVICE_NAMES: Final = {
    "cofacts": "Cofacts",
    "google_factcheck": "Google Fact Check Tools (TFC)",
    "tfc": "Taiwan FactCheck Center",
    "mygopen": "MyGoPen",
}

#: Lead-ins that are not part of the claim: a dateline (【記者X／台北報導】,
#: （中央社記者X台北28日電）, LUMEN HARBOR —), an attribution (宋柏翰表示，) or a connective.
_LEAD: Final = re.compile(
    r"^(?:\s*[【〔［\[（(][^】〕］\]）)]{2,40}[】〕］\]）)]\s*|[A-Z][A-Z .'’,]{1,40}\s[—–-]{1,2}\s+"
    rf"|[^，,。]{{0,24}}?{SPEECH_ZH}[，,：:]\s*|(?:另外|此外|而且|同時|不過|但)[，,]?\s*)+"
)


@dataclass(frozen=True)
class CheckClaim:
    """A statement sent to the fact-check services, with where it is in the article."""

    document: str
    start: int
    end: int
    text: str
    impact: ImpactTier
    sentence: BodySentence | None = None

    def anchor(self) -> TextSpanAnchor:
        return TextSpanAnchor(
            document=self.document, start=self.start, end=self.end, quote=self.text
        )


@dataclass(frozen=True)
class Hit:
    """One fact-check record that matches a claim."""

    service: str
    claim: CheckClaim
    rating: Rating
    label: str
    overlap: float
    confidence: float
    anchor: ExternalSourceAnchor
    summary: str
    record_text: str


@dataclass
class LookupOutcome:
    hits: list[Hit] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    stages: list[StageRecord] = field(default_factory=list)


# --------------------------------------------------------------------------- claims


def select_claims(article: Article, limit: int = MAX_BODY_CLAIMS) -> list[CheckClaim]:
    """The headline, then up to `limit` body sentences that carry a figure, a policy or
    announcement word, or a rumour word (earlier paragraphs first on ties)."""
    claims: list[CheckClaim] = []
    if len(article.headline) >= 6:
        claims.append(
            CheckClaim(HEADLINE, 0, len(article.headline), article.headline, ImpactTier.CORE_THESIS)
        )
    scored: list[tuple[int, int, CheckClaim]] = []
    for sentence in article.sentences:
        lead = _LEAD.match(sentence.text)
        offset = lead.end() if lead else 0
        text = sentence.text[offset:]
        if not MIN_CLAIM_CHARS <= len(text) <= MAX_CLAIM_CHARS:
            continue
        has_figure = any(measured(f) for f in extract_figures(text))
        score = 2 * has_figure + 2 * bool(CHECK_CUES.search(text))
        score += 1 if sentence.paragraph < 3 else 0
        if score < 2:
            continue
        impact = ImpactTier.QUANTITATIVE_METRIC if has_figure else ImpactTier.SUPPORTING_DETAIL
        claim = CheckClaim(
            BODY, sentence.start + offset, sentence.end, text, impact, sentence=sentence
        )
        scored.append((-score, sentence.start, claim))
    scored.sort(key=lambda entry: (entry[0], entry[1]))
    chosen = sorted((entry[2] for entry in scored[:limit]), key=lambda c: c.start)
    return [*claims, *chosen]


def query_text(claim: CheckClaim) -> str:
    return claim.text[:MAX_QUERY_CHARS]


def claim_overlap(claim: str, record: str) -> float:
    """Share of the claim's terms found in a fact-check record. A long claim is also tried
    clause by clause, because a record often repeats only the rumour, not the reporting."""
    have = features(record)
    whole = containment(features(claim), have)
    best = 0.0
    pos = 0
    bounds = [m.start() for m in CLAUSE_SPLIT.finditer(claim)] + [len(claim)]
    for cut in bounds:
        part = features(claim[pos:cut])
        if len(part) >= 6:
            best = max(best, containment(part, have))
        pos = cut + 1
    return max(whole, 0.9 * best)


# --------------------------------------------------------------------------- findings


def _disputed(article: Article, claim: CheckClaim) -> str | None:
    """A debunking word in the claim's sentence or paragraph, if the article frames the
    claim as false itself."""
    if claim.sentence is None:
        match = DEBUNK.search(article.headline)
        return match.group(0) if match else None
    paragraph = article.paragraphs[claim.sentence.paragraph]
    match = DEBUNK.search(paragraph.text)
    return match.group(0) if match else None


_VERDICTS: Final[dict[Rating, tuple[Verdict, str]]] = {
    "false": (Verdict.CONTRADICTED_BY_SOURCE, "Claim matches a fact-check rated false"),
    "misleading": (
        Verdict.CHERRY_PICKED,
        "Claim matches a fact-check rated partly false or misleading",
    ),
    "true": (Verdict.VERIFIED, "Claim matches a fact-check rated accurate"),
}
_RATING_WORDS: Final[dict[Rating, str]] = {
    "false": "rated false",
    "misleading": "rated partly false or misleading",
    "true": "rated accurate",
    "opinion": "answered as opinion",
    "unclear": "answered without a clear rating",
    "unanswered": "not yet answered",
}


def attribution(hits: Sequence[Hit]) -> str:
    if any(h.service == "cofacts" for h in hits):
        return (
            " Source data: Cofacts, CC BY-SA 4.0."
            " 本編輯資料取自「Cofacts 真的假的」訊息回報機器人與查證協作社群，"
            "採 CC BY-SA 4.0 授權提供。"
            "若欲補充資訊請訪問 Cofacts LINE bot https://line.me/ti/p/@cofacts"
        )
    return ""


def _external_side(hit: Hit) -> dict[str, JsonValue]:
    return {
        "document": "external",
        "service": hit.service,
        "url": hit.anchor.url,
        "label": hit.label,
        "rating": hit.rating,
        "text": truncate(hit.record_text, 400),
    }


def _claim_side(article: Article, claim: CheckClaim) -> dict[str, JsonValue]:
    return side(article, claim.document, claim.start, claim.end, sentence=claim.sentence)


def factcheck_findings(article: Article, hits: Sequence[Hit]) -> tuple[list[Finding], list[str]]:
    groups: dict[tuple[str, int, int], list[Hit]] = {}
    notices: list[str] = []
    for hit in hits:
        if hit.service == "google_factcheck":
            notices.append(
                f"{hit.summary}. Compare the indexed statement {quoted(hit.record_text, 120)} "
                f"with {quoted(hit.claim.text, 80)} manually (unscored): {hit.anchor.url}"
            )
            continue
        groups.setdefault((hit.claim.document, hit.claim.start, hit.claim.end), []).append(hit)
    findings: list[Finding] = []
    for group in groups.values():
        claim = group[0].claim
        ratings = {h.rating for h in group}
        if "true" in ratings and ratings.intersection({"false", "misleading"}):
            links = ", ".join(f"{SERVICE_NAMES[h.service]} ({h.anchor.url})" for h in group)
            notices.append(
                f"Conflicting fact-check ratings for {quoted(claim.text, 80)}. "
                f"Review these records manually (unscored): {links}.{attribution(group)}"
            )
            continue
        chosen: Rating | None = next(
            (r for r in ("false", "misleading", "true") if r in ratings), None
        )
        if chosen is None:
            notices.extend(
                f"{SERVICE_NAMES[hit.service]}: a record similar to {quoted(claim.text, 60)} "
                f"is {_RATING_WORDS[hit.rating]} ({hit.anchor.url}); no finding raised."
                for hit in group
            )
            continue
        cue = _disputed(article, claim) if chosen != "true" else None
        if cue is not None:
            urls = ", ".join(h.anchor.url for h in group)
            notices.append(
                f"The article frames {quoted(claim.text, 60)} as disputed ({quoted(cue)}); "
                f"matching fact-check records: {urls}. No finding raised."
            )
            continue
        findings.append(_finding(article, claim, group, chosen))
    return findings, notices


def _finding(article: Article, claim: CheckClaim, group: list[Hit], chosen: Rating) -> Finding:
    verdict, title = _VERDICTS[chosen]
    winners = [h for h in group if h.rating == chosen]
    others = [h for h in group if h.rating != chosen]
    confidence = max(h.confidence for h in winners)
    where = "headline" if claim.document == HEADLINE else "body sentence"
    summaries = "; ".join(h.summary for h in winners)
    other = ""
    if others:
        other = " Other matching records: " + "; ".join(
            f"{SERVICE_NAMES[h.service]} {_RATING_WORDS[h.rating]} ({h.anchor.url})" for h in others
        )
        other += "."
    explanation = (
        f"The {where} {quoted(claim.text)} matches {len(winners)} fact-check record(s) "
        f"{_RATING_WORDS[chosen]}: {summaries}.{other}{attribution(group)} Flag for human "
        "review: confirm that the record and the claim concern the same statement."
    )
    evidence: list[EvidenceAnchor] = [h.anchor for h in winners]
    evidence.extend(h.anchor for h in others)
    services: list[JsonValue] = [*sorted({h.service for h in group})]
    alignment: list[JsonValue] = [
        pair(
            f"fact-check-{claim.start}-{h.service}-{index}",
            relation=(
                "CONTRADICTS"
                if h.rating == "false"
                else "PARTIAL"
                if h.rating == "misleading"
                else "SUPPORTS"
                if h.rating == "true"
                else "NOT_ENOUGH_INFO"
            ),
            conflict="FACT_CHECK",
            method=f"lookup:{h.service}",
            deterministic=False,
            claim=_claim_side(article, claim),
            evidence=_external_side(h),
            similarity=h.overlap,
        )
        for index, h in enumerate(group)
    ]
    return make_finding(
        engine=EngineId.NEWS,
        detector=DETECTOR,
        title=title,
        claim_text=claim.text,
        impact=claim.impact,
        verdict=verdict,
        basis=Basis.EXTERNAL_LOOKUP,
        confidence=max(0.3, confidence),
        explanation=explanation,
        evidence=evidence,
        claim_anchors=[claim.anchor()],
        tags=[FindingTag.FACT_CHECKED_CLAIM],
        trace={
            "alignment": alignment,
            "services": services,
        },
        key=f"{claim.document}|{claim.start}|{chosen}",
    )
