"""Compare statements within each post or caption, preserving its actual character spans."""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Iterator
from io import StringIO

from hulansiao.core.models import Basis, EngineId, Finding, ImpactTier, Verdict
from hulansiao.core.text import Sentence, split_sentences
from hulansiao.engines.base import make_finding
from hulansiao.engines.news_forensics.article import BodySentence
from hulansiao.engines.news_forensics.consistency import figure_conflicts
from hulansiao.engines.news_forensics.facts import Located, sentence_figures
from hulansiao.engines.social_guru.view import PostView

_CORRECTION = re.compile(
    r"更正|修正|誤植|重編|改列|應為|勘誤|原先|改為|correct(?:ed|ion)|revised|restated",
    re.IGNORECASE,
)
_MAX_FIGURES = 128
_BASELINE = re.compile(r"(?:[從从由自]|\bfrom)\s{0,8}$", re.IGNORECASE)
_TO_LEVEL = re.compile(
    r"(?:to|(?:擴增|增加|增長|增长|成長|提高|上升|上漲|增|升|漲|減少|减少|下降|降低|下跌|減|降|跌)"
    r"(?:至|到|為|为))",
    re.IGNORECASE,
)
# Keep wrapped company names, dates and forecast qualifiers with their amounts.
# A printed percentage or currency amount can end a line without punctuation.
_LINE_END = re.compile(
    r"(?:[0-9０-９][ \t]{0,12}(?:[萬億]元?|元|[%％][)）]?)\.?|"
    r"\[OCR (?:excerpt page [0-9]+|摘錄 第 [0-9]+ 頁)\])"
    r"(?P<space>[ \t]*\r?\n[ \t]*|(?<=\.)[ \t]+(?=[㐀-鿿]))"
)


def _record_sentences(text: str, delimiter: str) -> Iterator[Sentence]:
    """Keep CSV framing out of comparisons while anchoring to the original decoded file.

    Use the reader for record boundaries only. Re-serializing rows would move offsets,
    collapse escaped quotes, and change newlines inside fields. Keep multi-field context
    together so a company name or period in an earlier column is not lost.
    """
    stream = StringIO(text, newline="")
    start = 0
    for row in csv.reader(stream, delimiter=delimiter, strict=True):
        end = stream.tell()
        raw = text[start:end].rstrip("\r\n")
        offset = start
        if len(row) == 1 and raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
            offset += 1
        for sentence in split_sentences(raw):
            yield Sentence(sentence.text, offset + sentence.start, offset + sentence.end)
        start = end


def _delimited_sentences(view: PostView, text: str, delimiter: str) -> Iterator[Sentence]:
    try:
        yield from _record_sentences(text, delimiter)
    except csv.Error:
        view.notices += ("Metric comparison stopped at a malformed or oversized delimited record.",)


def _metric_units(sentences: Iterable[Sentence]) -> Iterator[Sentence]:
    for sentence in sentences:
        start = 0
        for match in _LINE_END.finditer(sentence.text):
            end = match.start("space")
            yield Sentence(sentence.text[start:end], sentence.start + start, sentence.start + end)
            start = match.end()
        if start < len(sentence.text):
            yield Sentence(sentence.text[start:], sentence.start + start, sentence.end)


def _reported_figures(sentence: BodySentence) -> Iterator[Located]:
    """Compare the ending amount of a change, keeping explicitly dated baselines."""
    figures = sentence_figures(sentence)
    for index, item in enumerate(figures):
        if not item.context.metric:
            continue
        if index + 1 < len(figures):
            other = figures[index + 1]
            between = sentence.text[item.figure.end : other.figure.start].strip()
            if (
                item.context.metric == other.context.metric
                and _TO_LEVEL.fullmatch(between)
                and _BASELINE.search(sentence.text, 0, item.figure.start)
            ):
                continue
        yield item


def post_conflicts(view: PostView) -> list[Finding]:
    findings: list[Finding] = []
    for doc in view.docs:
        items: list[Located] = []
        sentences: Iterable[Sentence] = view.sentences(doc)
        if doc.name == "post" and view.post.delimiter:
            sentences = _delimited_sentences(view, doc.text, view.post.delimiter)
        for index, sentence in enumerate(_metric_units(sentences)):
            if _CORRECTION.search(sentence.text):
                continue
            # A post has no structured paragraphs. Use a sentence as the unit of comparison.
            unit = BodySentence(index, index, sentence.text, sentence.start, sentence.end)
            if len(sentence.text) > 4096:
                view.notices += (
                    f"{doc.name}: metric comparison skipped a sentence over 4096 characters.",
                )
                continue
            items.extend(_reported_figures(unit))
            if len(items) > _MAX_FIGURES:
                view.notices += (
                    f"{doc.name}: metric comparison limited to {_MAX_FIGURES} figures.",
                )
                break
        for match in figure_conflicts(items[:_MAX_FIGURES]):
            a, b = match.a, match.b
            ca, cb = a.context, b.context
            # Suppress ambiguous comparisons between an annual total and a subperiod,
            # or a named entity and another entity with a partially matching name.
            if ca.span != cb.span or ca.year != cb.year or ca.subject != cb.subject:
                continue
            first, second = a.body_sentence, b.body_sentence
            metric = ca.metric_word or ca.metric or ""
            anchors = [view.span(doc, s.start, s.end) for s in (first, second)]
            reason = (
                "Both statements specify the subject and period."
                if match.deterministic
                else "Check the implied subject or reporting period before drawing a conclusion."
            )
            findings.append(
                make_finding(
                    engine=EngineId.SOCIAL,
                    detector="social.internal_contradiction",
                    title=f"Post gives two values for {metric}",
                    claim_text=first.text,
                    impact=ImpactTier.QUANTITATIVE_METRIC,
                    verdict=Verdict.INTERNAL_CONTRADICTION,
                    basis=Basis.DETERMINISTIC if match.deterministic else Basis.PROBABILISTIC,
                    confidence=0.9 if match.deterministic else 0.65,
                    explanation=(
                        f"The post gives {a.figure.raw} and {b.figure.raw} for {metric}. {reason}"
                    ),
                    evidence=anchors,
                    claim_anchors=anchors[:1],
                    trace={
                        "metric": metric,
                        "values": [a.figure.raw, b.figure.raw],
                        "implied": list(match.implied),
                    },
                    key=f"{doc.name}:{a.start}:{b.start}",
                )
            )
    return findings
