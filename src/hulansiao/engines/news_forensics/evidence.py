"""Evidence anchors and alignment pairs for news findings.

Offsets index two documents: "headline" (the audited headline string) and "body" (the
paragraphs joined by blank lines). The same strings are handed to the LLM stage as
AuditDocuments, so a quote in any finding can be checked verbatim against them.

An alignment pair records which span of the claim was compared with which span of the
evidence, how they relate (CONTRADICTS, PARTIAL ...), the kind of conflict and the method,
in the trace of the finding.
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import JsonValue

from hulansiao.core.models import TextSpanAnchor
from hulansiao.core.text import truncate
from hulansiao.engines.news_forensics.article import Article, BodySentence
from hulansiao.engines.news_forensics.similarity import cjk_ratio

HEADLINE: Final = "headline"
BODY: Final = "body"

Relation = Literal["SUPPORTS", "CONTRADICTS", "PARTIAL", "NOT_ENOUGH_INFO"]
ConflictType = Literal[
    "NUMERIC",
    "TEMPORAL",
    "HEDGE_DROPPED",
    "QUANTIFIER_ABSOLUTE",
    "QUOTE_ATTRIBUTION",
    "QUOTE_MISSING",
    "FACT_CHECK",
]


def headline_anchor(article: Article, start: int = 0, end: int | None = None) -> TextSpanAnchor:
    stop = len(article.headline) if end is None else end
    return TextSpanAnchor(
        document=HEADLINE, start=start, end=stop, quote=article.headline[start:stop]
    )


def body_anchor(article: Article, start: int, end: int) -> TextSpanAnchor:
    return TextSpanAnchor(document=BODY, start=start, end=end, quote=article.body[start:end])


def sentence_anchor(article: Article, sentence: BodySentence) -> TextSpanAnchor:
    return body_anchor(article, sentence.start, sentence.end)


def side(
    article: Article,
    document: str,
    start: int,
    end: int,
    *,
    sentence: BodySentence | None = None,
) -> dict[str, JsonValue]:
    """One side of an alignment pair: the compared span plus its sentence and paragraph."""
    text = article.headline if document == HEADLINE else article.body
    out: dict[str, JsonValue] = {
        "document": document,
        "start": start,
        "end": end,
        "text": text[start:end],
    }
    if sentence is not None:
        paragraph = article.paragraphs[sentence.paragraph]
        out.update(
            {
                "paragraph": sentence.paragraph + 1,
                "sentence": sentence.index + 1,
                "sentence_text": sentence.text,
                "html_line": paragraph.source_line,
            }
        )
    return out


def pair(
    pair_id: str,
    *,
    relation: Relation,
    conflict: ConflictType,
    method: str,
    claim: dict[str, JsonValue],
    evidence: dict[str, JsonValue],
    deterministic: bool,
    normalized: dict[str, JsonValue] | None = None,
    similarity: float | None = None,
) -> dict[str, JsonValue]:
    out: dict[str, JsonValue] = {
        "pair_id": pair_id,
        "relation": relation,
        "conflict_type": conflict,
        "method": method,
        "deterministic": deterministic,
        "claim": claim,
        "evidence": evidence,
    }
    if normalized is not None:
        out["normalized"] = normalized
    if similarity is not None:
        out["similarity"] = round(similarity, 3)
    return out


def paragraph_label(sentence: BodySentence) -> str:
    return f"paragraph {sentence.paragraph + 1}"


def quoted(text: str, limit: int = 160) -> str:
    """「text」 for Chinese text, "text" otherwise, shortened to `limit` characters."""
    short = truncate(text, limit)
    return f"「{short}」" if cjk_ratio(short) >= 0.3 else f'"{short}"'
