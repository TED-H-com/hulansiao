"""Headline versus body.

* Figures (deterministic arithmetic): a headline figure the body states lower or higher, or
  does not state at all. Figures are aligned by metric word, qualifier and period, and every
  reading of a change word counts (增加2倍 is x2 or x3), so only clear gaps are reported.
* Hedges (lexical): the body hedges (可能, 恐, 據傳, may, reportedly ...) what the headline
  states flatly.
* Absolute words (lexical): 首次, 史上, 全部, first, never ... that no body sentence uses.
* Quotes (lexical): a headline quote the body attributes to someone else or does not contain.

Lexical detectors report Basis.PROBABILISTIC with confidence below 0.85.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.core.text import fold
from hulansiao.engines.base import make_finding
from hulansiao.engines.news_forensics.article import (
    Article,
    BodySentence,
    Quote,
    normalize_speaker,
)
from hulansiao.engines.news_forensics.evidence import (
    BODY,
    HEADLINE,
    body_anchor,
    headline_anchor,
    pair,
    paragraph_label,
    quoted,
    sentence_anchor,
    side,
)
from hulansiao.engines.news_forensics.facts import Located
from hulansiao.engines.news_forensics.figures import (
    Comparison,
    FigureContext,
    compare,
    compatible,
    derived,
    ratio_text,
)
from hulansiao.engines.news_forensics.lexicon import (
    ABSOLUTES,
    CLAUSE_SPLIT,
    CONJUNCTION_EN,
    HEDGE_EN,
    HEDGE_ZH,
    QUESTION_MARK,
    SUPERLATIVE_ZH,
)
from hulansiao.engines.news_forensics.similarity import cjk_ratio, containment, features

ENGINE: Final = EngineId.NEWS
NUMBER: Final = "news.headline_number"
HEDGE: Final = "news.headline_hedge"
ABSOLUTE: Final = "news.headline_absolute"
QUOTE: Final = "news.headline_quote"

#: Headline clauses: Chinese headlines separate clauses with spaces and full-width spaces.
_HEAD_SPLIT_ZH: Final = re.compile(r"[\s　，,；;：:。！？!?|｜、]+")
#: English headlines join clauses with conjunctions as often as with punctuation.
_HEAD_SPLIT_EN: Final = re.compile(
    rf"{CLAUSE_SPLIT.pattern}|{CONJUNCTION_EN.pattern}", re.IGNORECASE
)
_COLON_QUOTE: Final = re.compile(
    r"^\s*(?P<speaker>[^\s：:，,「」“”\"]{2,16})\s*[：:]\s*(?P<text>\S.{3,})$"
)
_PRONOUNS: Final = frozenset(
    {"他", "她", "他們", "她們", "對方", "本人", "其", "he", "she", "they", "him", "her", "it"}
)
MIN_CLAUSE_FEATURES: Final = 3
MIN_SHARED: Final = 2
HEDGE_MATCH: Final = 0.34
QUOTE_MATCH: Final = 0.8


def headline_findings(article: Article, heads: list[Located], body: list[Located]) -> list[Finding]:
    if not article.headline or not article.sentences:
        return []
    return [
        *number_findings(article, heads, body),
        *hedge_findings(article),
        *absolute_findings(article),
        *quote_findings(article),
    ]


# --------------------------------------------------------------------------- figures


@dataclass(frozen=True)
class _Candidate:
    item: Located
    relevance: float
    comparison: Comparison
    by_metric: bool
    similarity: float


def period_conflict(a: FigureContext, b: FigureContext) -> bool:
    return bool(
        (a.year and b.year and a.year != b.year) or (a.span and b.span and a.span != b.span)
    )


def _related(head: Located, item: Located) -> bool:
    """Same kind of figure, no conflicting metric word and no conflicting period."""
    hc, bc = head.context, item.context
    if not compatible(head.figure, item.figure):
        return False
    if hc.metric and bc.metric and hc.metric != bc.metric:
        return False
    return not period_conflict(hc, bc)


def _candidates(head: Located, body: list[Located]) -> list[_Candidate]:
    clause = features(head.clause, numbers=False)
    out: list[_Candidate] = []
    for item in body:
        if not _related(head, item):
            continue
        hc, bc = head.context, item.context
        if hc.qualifiers and bc.qualifiers and hc.qualifiers != bc.qualifiers:
            continue
        similarity = containment(clause, features(item.text, numbers=False))
        by_metric = bool(hc.metric) and hc.metric == bc.metric
        if not by_metric and similarity < 0.3:
            continue
        relevance = 0.7 + 0.3 * similarity if by_metric else 0.3 + 0.5 * similarity
        if hc.qualifiers != bc.qualifiers:
            relevance -= 0.15
        out.append(
            _Candidate(item, relevance, compare(head.figure, item.figure), by_metric, similarity)
        )
    return out


def _supported(head: Located, body: list[Located]) -> bool:
    related = [item for item in body if _related(head, item)]
    if any(compare(head.figure, item.figure) == "supports" for item in related):
        return True
    if head.figure.primary.unit not in {"PERCENT", "MULTIPLE"}:
        return False
    amounts = [
        item
        for item in body
        if item.figure.primary.unit not in {"PERCENT", "MULTIPLE"}
        and not (head.context.metric and item.context.metric != head.context.metric)
    ]
    return any(
        derived(head.figure, base.figure, current.figure)
        for base in amounts
        for current in amounts
        if base is not current
    )


def number_findings(article: Article, heads: list[Located], body: list[Located]) -> list[Finding]:
    findings: list[Finding] = []
    for head in heads:
        if _supported(head, body):
            continue
        candidates = _candidates(head, body)
        if candidates:
            best = max(candidates, key=lambda c: (c.relevance, -c.item.start))
            if best.comparison in ("larger", "smaller"):
                findings.append(_mismatch(article, head, best))
            continue
        if any(_related(head, item) for item in body):
            continue
        findings.append(_missing(article, head))
    return findings


def _metric_phrase(context: FigureContext) -> str:
    """The metric as the headline words it (訂單, ridership), not its canonical key."""
    word = context.metric_word or context.metric
    return f" for {quoted(word)}" if word else ""


def _number_pair(
    article: Article, head: Located, item: Located, relation: str, similarity: float
) -> dict[str, JsonValue]:
    return pair(
        f"headline-number-{head.start}-{item.start}",
        relation="CONTRADICTS" if relation != "missing" else "NOT_ENOUGH_INFO",
        conflict="NUMERIC",
        method=f"deterministic:{NUMBER}",
        deterministic=True,
        claim=side(article, HEADLINE, head.start, head.end),
        evidence=side(article, BODY, item.start, item.end, sentence=item.body_sentence),
        normalized={
            "claim_value": str(head.figure.primary.value),
            "evidence_value": str(item.figure.primary.value),
            "unit": head.figure.primary.unit,
            "metric": head.context.metric or item.context.metric,
            "period": item.context.period,
            "comparison": relation,
        },
        similarity=similarity,
    )


def _mismatch(article: Article, head: Located, best: _Candidate) -> Finding:
    item = best.item
    sentence = item.body_sentence
    larger = best.comparison == "larger"
    ratio = ratio_text(head.figure, item.figure)
    if not best.by_metric:
        confidence = 0.7
    elif head.context.qualifiers == item.context.qualifiers:
        confidence = 0.9
    else:
        confidence = 0.75
    # A gap under 10 % may be an update or a rounding the parser did not recognise.
    close = head.figure.primary.value < item.figure.primary.value * Decimal("1.1")
    if not larger or (ratio is not None and close):
        confidence = min(confidence, 0.6)
    ratio_part = f" The headline value is {ratio} the body value." if ratio else ""
    explanation = (
        f"The headline states {quoted(head.figure.raw)}{_metric_phrase(head.context)}; "
        f"the body states {quoted(item.figure.raw)} in {paragraph_label(sentence)}: "
        f"{quoted(sentence.text)}.{ratio_part} "
        "No body sentence states the headline figure. Flag for human review: check which "
        "figure the article stands behind."
    )
    tags = [FindingTag.HEADLINE_BODY_MISMATCH]
    if larger:
        tags.append(FindingTag.OVERCLAIM)
    return make_finding(
        engine=ENGINE,
        detector=NUMBER,
        title=(
            "Headline figure larger than in the body"
            if larger
            else "Headline figure smaller than in the body"
        ),
        claim_text=article.headline,
        impact=ImpactTier.CORE_THESIS if larger else ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=confidence,
        explanation=explanation,
        evidence=[
            headline_anchor(article, head.start, head.end),
            sentence_anchor(article, sentence),
        ],
        claim_anchors=[headline_anchor(article)],
        tags=tags,
        trace={
            "alignment": [
                _number_pair(article, head, item, best.comparison, best.similarity),
            ],
            "aligned_by": "metric" if best.by_metric else "context similarity",
        },
        key=f"{head.figure.raw}|{item.start}",
    )


def _closest_sentence(article: Article, text: str) -> tuple[BodySentence | None, float]:
    wanted = features(text, numbers=False)
    best: tuple[BodySentence | None, float] = (None, 0.0)
    for sentence in article.sentences:
        score = containment(wanted, features(sentence.text, numbers=False))
        if score > best[1]:
            best = (sentence, score)
    return best


def _missing(article: Article, head: Located) -> Finding:
    sentence, similarity = _closest_sentence(article, head.clause)
    evidence: list[EvidenceAnchor] = [headline_anchor(article, head.start, head.end)]
    context = ""
    alignment: list[JsonValue] = []
    if sentence is not None and similarity >= 0.3:
        evidence.append(sentence_anchor(article, sentence))
        context = (
            f" The closest body sentence ({paragraph_label(sentence)}) is {quoted(sentence.text)}."
        )
        alignment.append(
            pair(
                f"headline-number-{head.start}-missing",
                relation="NOT_ENOUGH_INFO",
                conflict="NUMERIC",
                method=f"deterministic:{NUMBER}",
                deterministic=True,
                claim=side(article, HEADLINE, head.start, head.end),
                evidence=side(article, BODY, sentence.start, sentence.end, sentence=sentence),
                normalized={
                    "claim_value": str(head.figure.primary.value),
                    "unit": head.figure.primary.unit,
                    "metric": head.context.metric,
                },
                similarity=similarity,
            )
        )
    explanation = (
        f"The headline states {quoted(head.figure.raw)}{_metric_phrase(head.context)}, but "
        "no body sentence states a figure of this kind for it, and it cannot be derived from "
        f"two figures in the body.{context} Flag for human review: the body does not support "
        "the headline figure."
    )
    return make_finding(
        engine=ENGINE,
        detector=NUMBER,
        title="Headline figure not stated in the body",
        claim_text=article.headline,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.DETERMINISTIC,
        confidence=0.7 if head.context.metric else 0.6,
        explanation=explanation,
        evidence=evidence,
        claim_anchors=[headline_anchor(article)],
        tags=[FindingTag.HEADLINE_BODY_MISMATCH, FindingTag.OVERCLAIM],
        trace={"alignment": alignment, "body_figures_checked": True},
        key=f"{head.figure.raw}|missing",
    )


# --------------------------------------------------------------------------- hedges


def headline_clauses(headline: str) -> list[tuple[int, int]]:
    splitter = _HEAD_SPLIT_ZH if cjk_ratio(headline) >= 0.3 else _HEAD_SPLIT_EN
    spans: list[tuple[int, int]] = []
    pos = 0
    for match in splitter.finditer(headline):
        if match.start() > pos:
            spans.append((pos, match.start()))
        pos = match.end()
    if pos < len(headline):
        spans.append((pos, len(headline)))
    return spans


def _hedges(text: str) -> list[re.Match[str]]:
    return [*HEDGE_ZH.finditer(text), *HEDGE_EN.finditer(text)]


def _hedge_in_shared_clause(sentence: BodySentence, shared: frozenset[str]) -> re.Match[str] | None:
    """A hedge whose clause carries the words the headline shares with the sentence."""
    for match in sorted(_hedges(sentence.text), key=lambda m: m.start()):
        left = 0
        for split in CLAUSE_SPLIT.finditer(sentence.text, 0, match.start()):
            left = split.end()
        end = CLAUSE_SPLIT.search(sentence.text, match.end())
        right = end.start() if end else len(sentence.text)
        clause = features(sentence.text[left:right], numbers=False)
        if len(clause & shared) >= min(MIN_SHARED, len(shared)):
            return match
    return None


def hedge_findings(article: Article) -> list[Finding]:
    headline = article.headline
    if QUESTION_MARK.search(headline):
        return []
    sentence_features = [(s, features(s.text, numbers=False)) for s in article.sentences]
    findings: list[Finding] = []
    for start, end in headline_clauses(headline):
        clause = headline[start:end]
        wanted = features(clause, numbers=False)
        if len(wanted) < MIN_CLAUSE_FEATURES or _hedges(clause):
            continue
        scored = [
            (containment(wanted, have), s, wanted & have)
            for s, have in sentence_features
            if len(wanted & have) >= MIN_SHARED
        ]
        scored = [entry for entry in scored if entry[0] >= HEDGE_MATCH]
        if not scored:
            continue
        score, sentence, shared = max(scored, key=lambda e: (e[0], -e[1].start))
        hedge = _hedge_in_shared_clause(sentence, shared)
        if hedge is None:
            continue
        if any(other >= score - 0.1 and not _hedges(s.text) for other, s, _ in scored):
            continue
        findings.append(_hedge_finding(article, (start, end), sentence, hedge, score))
    return findings


def _hedge_finding(
    article: Article,
    span: tuple[int, int],
    sentence: BodySentence,
    hedge: re.Match[str],
    score: float,
) -> Finding:
    start, end = span
    clause = article.headline[start:end]
    hedge_start = sentence.start + hedge.start()
    hedge_end = sentence.start + hedge.end()
    return make_finding(
        engine=ENGINE,
        detector=HEDGE,
        title="Headline drops a hedge the body uses",
        claim_text=article.headline,
        impact=ImpactTier.CORE_THESIS,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.PROBABILISTIC,
        confidence=min(0.8, 0.5 + 0.4 * score),
        explanation=(
            f"The headline states {quoted(clause)} without qualification; the closest body "
            f"sentence ({paragraph_label(sentence)}) says {quoted(sentence.text)}, hedged "
            f"with {quoted(hedge.group(0))}. Lexical match on {score:.0%} of the headline "
            "clause's terms; flag for human review."
        ),
        evidence=[headline_anchor(article, start, end), sentence_anchor(article, sentence)],
        claim_anchors=[headline_anchor(article)],
        tags=[FindingTag.HEADLINE_BODY_MISMATCH, FindingTag.OVERCLAIM],
        trace={
            "alignment": [
                pair(
                    f"headline-hedge-{start}-{sentence.start}",
                    relation="PARTIAL",
                    conflict="HEDGE_DROPPED",
                    method=f"lexical:{HEDGE}",
                    deterministic=False,
                    claim=side(article, HEADLINE, start, end),
                    evidence=side(article, BODY, hedge_start, hedge_end, sentence=sentence),
                    normalized={"hedge": hedge.group(0)},
                    similarity=score,
                )
            ]
        },
        key=f"{clause}|{sentence.start}",
    )


# --------------------------------------------------------------------------- absolutes


def _absolute_groups(headline: str) -> list[tuple[str, re.Match[str], re.Pattern[str]]]:
    found: list[tuple[str, re.Match[str], re.Pattern[str]]] = []
    for canonical, pattern in ABSOLUTES:
        match = pattern.search(headline)
        if match:
            found.append((canonical, match, pattern))
    found.extend(
        (match.group(0), match, re.compile(re.escape(match.group(0))))
        for match in SUPERLATIVE_ZH.finditer(headline)
    )
    return found


def absolute_findings(article: Article) -> list[Finding]:
    findings: list[Finding] = []
    for canonical, match, pattern in _absolute_groups(article.headline):
        if any(pattern.search(s.text) for s in article.sentences):
            continue
        start, end = match.span()
        evidence: list[EvidenceAnchor] = [headline_anchor(article, start, end)]
        sentence, similarity = _closest_sentence(article, article.headline)
        context = ""
        alignment: list[JsonValue] = []
        if sentence is not None and similarity >= 0.3:
            evidence.append(sentence_anchor(article, sentence))
            context = (
                f" The body sentence closest to the headline ({paragraph_label(sentence)}) is "
                f"{quoted(sentence.text)}."
            )
            alignment.append(
                pair(
                    f"headline-absolute-{start}-{sentence.start}",
                    relation="NOT_ENOUGH_INFO",
                    conflict="QUANTIFIER_ABSOLUTE",
                    method=f"lexical:{ABSOLUTE}",
                    deterministic=False,
                    claim=side(article, HEADLINE, start, end),
                    evidence=side(article, BODY, sentence.start, sentence.end, sentence=sentence),
                    normalized={"absolute": canonical},
                    similarity=similarity,
                )
            )
        findings.append(
            make_finding(
                engine=ENGINE,
                detector=ABSOLUTE,
                title="Headline absolute not used in the body",
                claim_text=article.headline,
                impact=ImpactTier.SUPPORTING_DETAIL,
                verdict=Verdict.UNVERIFIED_BOAST,
                basis=Basis.PROBABILISTIC,
                confidence=0.55,
                explanation=(
                    f"The headline uses {quoted(match.group(0))}; no body sentence uses it or "
                    f"an equivalent word.{context} Lexical check; flag for human review."
                ),
                evidence=evidence,
                claim_anchors=[headline_anchor(article)],
                tags=[FindingTag.HEADLINE_BODY_MISMATCH, FindingTag.OVERCLAIM],
                trace={
                    "absolute": canonical,
                    "matched": match.group(0),
                    "alignment": alignment,
                },
                key=f"{canonical}|{start}",
            )
        )
    return findings


# --------------------------------------------------------------------------- quotes


@dataclass(frozen=True)
class _HeadQuote:
    text: str
    start: int
    end: int
    speaker: str | None


def _headline_quotes(article: Article) -> list[_HeadQuote]:
    headline = article.headline
    colon = _COLON_QUOTE.match(headline)
    colon_speaker = normalize_speaker(colon["speaker"]) if colon else None
    quotes = [
        _HeadQuote(q.text, q.start, q.end, q.speaker or colon_speaker)
        for q in article.quotes
        if q.document == HEADLINE
    ]
    if colon and not quotes:
        start, end = colon.span("text")
        quotes.append(_HeadQuote(headline[start:end], start, end, colon_speaker))
    return quotes


def _speaker_key(name: str | None) -> str | None:
    if not name:
        return None
    key = fold(name)
    return None if key in _PRONOUNS else key


def same_speaker(a: str, b: str) -> bool:
    if a == b or a in b or b in a:
        return True
    if cjk_ratio(a) >= 0.5 and cjk_ratio(b) >= 0.5:
        # 宋董 / 宋柏翰: an abbreviated title form keeps the surname.
        return a[0] == b[0] and min(len(a), len(b)) <= 2
    return a.rsplit(maxsplit=1)[-1] == b.rsplit(maxsplit=1)[-1]


def quote_findings(article: Article) -> list[Finding]:
    findings: list[Finding] = []
    body_quotes = [q for q in article.quotes if q.document == BODY]
    folded_body = fold(article.body)
    for quote in _headline_quotes(article):
        key = fold(quote.text)
        if len(key) < 2:
            continue
        scored = [
            (
                1.0
                if key in fold(bq.text) or fold(bq.text) in key
                else difflib.SequenceMatcher(None, key, fold(bq.text)).ratio(),
                bq,
            )
            for bq in body_quotes
        ]
        best = max(scored, key=lambda e: e[0], default=None)
        if best is not None and best[0] >= QUOTE_MATCH:
            ratio, body_quote = best
            head_speaker = _speaker_key(quote.speaker)
            body_speaker = _speaker_key(body_quote.speaker)
            if head_speaker and body_speaker and not same_speaker(head_speaker, body_speaker):
                findings.append(_attribution(article, quote, body_quote, ratio))
            continue
        if key in folded_body or len(key) < 6:
            continue
        findings.append(_quote_missing(article, quote, best))
    return findings


def _quote_missing(
    article: Article, quote: _HeadQuote, closest: tuple[float, Quote] | None
) -> Finding:
    evidence: list[EvidenceAnchor] = [headline_anchor(article, quote.start, quote.end)]
    context = ""
    alignment: list[JsonValue] = []
    if closest is not None and closest[0] >= 0.4:
        ratio, nearest = closest
        evidence.append(body_anchor(article, nearest.start, nearest.end))
        context = f" The most similar body quote is {quoted(nearest.text)}."
        alignment.append(
            pair(
                f"headline-quote-{quote.start}-{nearest.start}",
                relation="NOT_ENOUGH_INFO",
                conflict="QUOTE_MISSING",
                method=f"lexical:{QUOTE}",
                deterministic=False,
                claim=side(article, HEADLINE, quote.start, quote.end),
                evidence=side(
                    article,
                    BODY,
                    nearest.start,
                    nearest.end,
                    sentence=article.sentence_at(nearest.start),
                ),
                normalized={"claim_speaker": quote.speaker, "evidence_speaker": nearest.speaker},
                similarity=ratio,
            )
        )
    speaker = f" attributed to {quoted(quote.speaker)}" if quote.speaker else ""
    return make_finding(
        engine=ENGINE,
        detector=QUOTE,
        title="Headline quote not found in the body",
        claim_text=article.headline,
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.PROBABILISTIC,
        confidence=0.55,
        explanation=(
            f"The headline quotes {quoted(quote.text)}{speaker}; these words do not appear in "
            f"the body.{context} The headline may paraphrase; flag for human review."
        ),
        evidence=evidence,
        claim_anchors=[headline_anchor(article)],
        tags=[FindingTag.HEADLINE_BODY_MISMATCH],
        trace={"quote": quote.text, "speaker": quote.speaker, "alignment": alignment},
        key=f"{quote.text}|missing",
    )


def _attribution(article: Article, quote: _HeadQuote, body_quote: Quote, ratio: float) -> Finding:
    sentence = article.sentence_at(body_quote.start)
    evidence: list[EvidenceAnchor] = [headline_anchor(article, quote.start, quote.end)]
    if sentence is not None:
        evidence.append(sentence_anchor(article, sentence))
    else:
        evidence.append(body_anchor(article, body_quote.start, body_quote.end))
    where = f" in {paragraph_label(sentence)}" if sentence is not None else ""
    return make_finding(
        engine=ENGINE,
        detector=QUOTE,
        title="Headline quote attributed to a different speaker",
        claim_text=article.headline,
        impact=ImpactTier.CORE_THESIS,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.PROBABILISTIC,
        confidence=0.7,
        explanation=(
            f"The headline attributes {quoted(quote.text)} to {quoted(quote.speaker or '')}; "
            f"the body{where} attributes the same words to {quoted(body_quote.speaker or '')}. "
            "Speaker names were read next to speech verbs; flag for human review."
        ),
        evidence=evidence,
        claim_anchors=[headline_anchor(article)],
        tags=[FindingTag.HEADLINE_BODY_MISMATCH],
        trace={
            "alignment": [
                pair(
                    f"headline-quote-{quote.start}-{body_quote.start}",
                    relation="CONTRADICTS",
                    conflict="QUOTE_ATTRIBUTION",
                    method=f"lexical:{QUOTE}",
                    deterministic=False,
                    claim=side(article, HEADLINE, quote.start, quote.end),
                    evidence=side(
                        article, BODY, body_quote.start, body_quote.end, sentence=sentence
                    ),
                    normalized={
                        "claim_speaker": quote.speaker,
                        "evidence_speaker": body_quote.speaker,
                    },
                    similarity=ratio,
                )
            ]
        },
        key=f"{quote.text}|{body_quote.start}",
    )
