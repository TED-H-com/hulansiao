"""Fact-check lookups: which claims are looked up, and how the answers become findings.

The headline and a few check-worthy body sentences (figures, policies, announcements,
rumour words) are sent to the configured services (Cofacts, Taiwan FactCheck Center,
MyGoPen). A record counts as a match only when it contains most of the claim's terms. All
matches for one claim become one finding, so three services agreeing do not triple its
weight in the score:

* any record rated false (RUMOR, 錯誤)              -> CONTRADICTED_BY_SOURCE
* else any rated partly false or misleading       -> CHERRY_PICKED
* else any rated accurate (NOT_RUMOR, 正確)        -> VERIFIED
* opinion, unclear or unanswered records          -> notices only

When the article itself frames the claim as false (澄清, 假訊息, debunked), it reports the
rumour instead of spreading it, and a notice is written instead of a finding.
"""

from __future__ import annotations

import re
import unicodedata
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
    "tfc": "Taiwan FactCheck Center",
    "mygopen": "MyGoPen",
}

_CHECK_CUES: Final = re.compile(
    r"政府|市府|縣府|政院|部會|衛福部|補助|補貼|津貼|發放|免費|政策|新制|規定|法案|禁止|罰款|"
    r"研究|證實|宣布|網傳|傳言|據傳|謠言|疫苗|"
    r"(?<![A-Za-z])(?:government|ministry|subsid\w*|grants?|free|policy|law|ban(?:s|ned)?|"
    r"study|research|announc\w*|viral|vaccines?)(?![A-Za-z])",
    re.IGNORECASE,
)
#: Lead-ins that are not part of the claim: a dateline (【記者X／台北報導】,
#: （中央社記者X台北28日電）, LUMEN HARBOR —), an attribution (宋柏翰表示，) or a connective.
_LEAD: Final = re.compile(
    r"^(?:\s*[【〔［\[（(][^】〕］\]）)]{2,40}[】〕］\]）)]\s*|[A-Z][A-Z .'’,]{1,40}\s[—–-]{1,2}\s+"
    rf"|[^，,。]{{0,24}}?{SPEECH_ZH}[，,：:]\s*|(?:另外|此外|而且|同時|不過|但)[，,]?\s*)+"
)
_CJK: Final = "㐀-䶿一-鿿豈-﫿"
#: Function words and time words removed before choosing search keywords.
_FUNCTION_WORDS: Final = """表示 指出 提到 強調 宣布 宣稱 透露 認為 今年 明年 去年 後年 今天
    今日 昨天 昨日 目前 未來 近日 日前 已經 可能 可望 有望 將會 沒有 以及 並且 而且 如果 因為
    所以 但是 不過 這個 那個 他們 我們 你們 的 了 在 是 將 於 為 對 從 把 被 也 都 就 還 再 又
    並 而 且 與 和 及 或 這 那 其 之 起 每 已 可 會 要 有 沒 不 很 更 最 只 讓 使 給 到 說 稱 向
    跟 同 以 所 因 若 如 但 卻 則 即 便 仍 才 約 近 逾 個 位 名"""
_FUNCTION: Final = re.compile("|".join(sorted(_FUNCTION_WORDS.split(), key=len, reverse=True)))
_LATIN_STOP_WORDS: Final = """the and for with from that this will would have has had are was
    were been being into over about after before said says more most than then also just they
    their its"""
_LATIN_STOP: Final = frozenset(_LATIN_STOP_WORDS.split())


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
        score = 2 * has_figure + 2 * bool(_CHECK_CUES.search(text))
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


def keywords(text: str, limit: int = 2) -> str:
    """Search terms for keyword search engines (WordPress, Blogger). Chinese has no spaces,
    so the claim is cut at function words: the first chunk (usually the subject) and the
    tail of the longest other chunk (usually the head noun) are kept."""
    norm = unicodedata.normalize("NFKC", text)
    chunks = [c for c in re.split(rf"[^{_CJK}]+", _FUNCTION.sub(" ", norm)) if len(c) >= 2]
    latin = [
        w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", norm) if w.lower() not in _LATIN_STOP
    ]
    if len("".join(chunks)) >= len("".join(latin)) and chunks:
        terms = [chunks[0][:5]]
        rest = sorted(chunks[1:], key=len, reverse=True)
        if rest:
            terms.append(rest[0][-4:])
        return " ".join(dict.fromkeys(terms[:limit]))
    capitalised = [w for w in latin if w[0].isupper()]
    ordered = [*capitalised, *sorted(latin, key=len, reverse=True)]
    return " ".join(list(dict.fromkeys(ordered))[:limit])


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


def _attribution(hits: Sequence[Hit]) -> str:
    if any(h.service == "cofacts" for h in hits):
        return " Source data: Cofacts, CC BY-SA 4.0."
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
    for hit in hits:
        groups.setdefault((hit.claim.document, hit.claim.start, hit.claim.end), []).append(hit)
    findings: list[Finding] = []
    notices: list[str] = []
    for group in groups.values():
        claim = group[0].claim
        ratings = {h.rating for h in group}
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
    if any(h.rating in {"false", "true"} and h.rating != chosen for h in others):
        confidence -= 0.2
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
        f"{_RATING_WORDS[chosen]}: {summaries}.{other}{_attribution(group)} Flag for human "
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
