"""Contradictions inside the body.

Two sentences in different paragraphs contradict each other when they state

* the same metric for the same subject, qualifier and period with values that do not
  support each other (前三季營收8.2億元 / 前三季營收6.4億元), or
* the same kind of event for the same subject and object on different dates
  (明年下半年進軍歐洲 / 後年進軍歐洲).

Figure pairs whose periods are both stated and equal, and whose clauses state the same
subject (the same name, or 公司 / it in both), are compared deterministically. Pairs whose
period or subject is implied, and every date pair, are aligned lexically and reported as
Basis.PROBABILISTIC. Targets and forecasts (目標, 預估, expected) are never compared with
reported figures, nor are figures introduced as a part or a peer (其中, 同業, rival). Each
finding carries the aligned pair in trace["alignment"].
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from hulansiao.core.models import Basis, EngineId, Finding, ImpactTier, Verdict
from hulansiao.core.text import fold
from hulansiao.engines.base import make_finding
from hulansiao.engines.news_forensics.article import Article, BodySentence
from hulansiao.engines.news_forensics.evidence import (
    BODY,
    pair,
    paragraph_label,
    quoted,
    sentence_anchor,
    side,
)
from hulansiao.engines.news_forensics.facts import Located, published_year
from hulansiao.engines.news_forensics.figures import (
    FigureContext,
    clause_bounds,
    clause_subject,
    compare,
    compatible,
    same_unit,
)
from hulansiao.engines.news_forensics.lexicon import (
    EVENT_KEY,
    EVENT_RE,
    PART_OR_PEER,
    YEAR_WORDS,
)
from hulansiao.engines.news_forensics.similarity import dice, features

DETECTOR: Final = "news.internal_contradiction"
CONTEXT_MATCH: Final = 0.35
DATE_CONTEXT_MATCH: Final = 0.3

_MONTHS: Final = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_PART_MONTHS: Final = {
    "上半年": (1, 6),
    "下半年": (7, 12),
    "年初": (1, 3),
    "初": (1, 3),
    "年中": (5, 8),
    "年底": (10, 12),
    "底": (10, 12),
    "first half": (1, 6),
    "second half": (7, 12),
}
_QUARTER: Final = re.compile(r"第\s*([1-4一二三四])\s*季|Q([1-4])", re.IGNORECASE)
_REL: Final = r"今年|本年|明年|後年|去年|前年|this year|next year|last year"
_ZH_DATE: Final = re.compile(
    r"(?<![0-9前第~～至到\-–])"
    rf"(?:(?P<y>(?:19|20)[0-9]{{2}})\s*年\s*|(?P<rel>{_REL})\s*)?"
    r"(?P<m>1[0-2]|0?[1-9])\s*月(?:\s*(?P<d>3[01]|[12][0-9]|0?[1-9])\s*[日號])?",
    re.IGNORECASE,
)
_ISO_DATE: Final = re.compile(
    r"(?<![0-9])(?P<y>(?:19|20)[0-9]{2})[-/.](?P<m>1[0-2]|0?[1-9])"
    r"(?:[-/.](?P<d>3[01]|[12][0-9]|0?[1-9]))?(?![0-9])"
)
_EN_DATE: Final = re.compile(
    r"(?<![A-Za-z])(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
    r"(?:\s+(?P<d>3[01]|[12][0-9]|0?[1-9])(?:st|nd|rd|th)?)?"
    r"(?:,?\s+(?P<y>(?:19|20)[0-9]{2}))?(?![0-9])"
)
_YEAR_PART: Final = re.compile(
    rf"(?:(?P<y>(?:19|20)[0-9]{{2}})\s*年(?:度)?|(?P<rel>{_REL})"
    r"|(?<![A-Za-z])in (?P<iy>(?:19|20)[0-9]{2}))"
    r"\s*(?:(?:the\s+)?(?P<part>上半年|下半年|年初|年中|年底|初|底|first half|second half)"
    r"|(?P<q>第\s*[1-4一二三四]\s*季|Q[1-4]))?",
    re.IGNORECASE,
)
_SUBJECT_TAIL: Final = re.compile(
    r"(?:可能|預計|預估|預期|預定|排定|規劃|可望|有望|計畫|計劃|打算|準備|最快|最晚|最慢|即將|擬|"
    r"將於|將在|將|會|要|已|於|在|"
    r"will|would|plans? to|(?:is|are|was|were) (?:expected|scheduled|set|due|slated) to|"
    r"expects? to|scheduled to|slated to|due to)\s*$",
    re.IGNORECASE,
)
_CN_DIGIT: Final = {"一": 1, "二": 2, "三": 3, "四": 4}


# --------------------------------------------------------------------------- figures


def _subjects_compatible(a: str, b: str) -> bool:
    if not a or not b:
        return True
    fa, fb = fold(a), fold(b)
    return fa == fb or fa in fb or fb in fa


def _period_text(context: FigureContext) -> str:
    parts: list[str] = []
    if context.year:
        parts.append(context.year)
    if context.span:
        lo, _, hi = context.span.removeprefix("M").partition("-")
        parts.append(f"months {lo}-{hi}")
    return f" ({', '.join(parts)})" if parts else ""


def _explicit(a: FigureContext, b: FigureContext) -> bool:
    """Both figures state the same period themselves (span, or year without a span)."""
    if a.span and a.span == b.span:
        return not (a.year and b.year and a.year != b.year)
    return bool(a.year and a.year == b.year and not a.span and not b.span)


def _same_subject(a: FigureContext, b: FigureContext) -> bool:
    """Both clauses state their (compatible) subject: two names, or 公司 / it in both. A name
    against a reference, or a subject taken from an earlier clause, is only a lexical match."""
    return a.subject_stated and b.subject_stated and bool(a.subject) == bool(b.subject)


def _part_or_peer(item: Located) -> bool:
    """The sentence introduces the figure as a part or a peer (其中, 同業, rival)."""
    return PART_OR_PEER.search(item.text, 0, item.figure.start) is not None


def _conflicts(a: Located, b: Located) -> bool:
    ca, cb = a.context, b.context
    if ca.metric is None or ca.metric != cb.metric or ca.qualifiers != cb.qualifiers:
        return False
    if not compatible(a.figure, b.figure):
        return False
    if (ca.year and cb.year and ca.year != cb.year) or (ca.span and cb.span and ca.span != cb.span):
        return False
    if not _subjects_compatible(ca.subject, cb.subject) or _part_or_peer(a) or _part_or_peer(b):
        return False
    return compare(a.figure, b.figure) != "supports" and compare(b.figure, a.figure) != "supports"


@dataclass(frozen=True)
class _Conflict:
    a: Located
    b: Located
    similarity: float
    #: What the alignment had to assume ("period", "subject"); empty when deterministic.
    implied: tuple[str, ...]

    @property
    def deterministic(self) -> bool:
        return not self.implied


def figure_conflicts(body: list[Located]) -> list[_Conflict]:
    items = [item for item in body if item.context.metric and not item.forecast and item.sentence]
    best: dict[tuple[str, str], _Conflict] = {}
    for index, a in enumerate(items):
        for b in items[index + 1 :]:
            if a.body_sentence.paragraph == b.body_sentence.paragraph or not _conflicts(a, b):
                continue
            similarity = dice(features(a.clause, numbers=False), features(b.clause, numbers=False))
            implied = tuple(
                word
                for word, stated in (
                    ("period", _explicit(a.context, b.context)),
                    ("subject", _same_subject(a.context, b.context)),
                )
                if not stated
            )
            if implied and similarity < CONTEXT_MATCH:
                continue
            key = (a.context.metric or "", a.context.period or b.context.period or "")
            current = best.get(key)
            candidate = _Conflict(a, b, similarity, implied)
            if current is None or (candidate.deterministic, similarity) > (
                current.deterministic,
                current.similarity,
            ):
                best[key] = candidate
    return sorted(best.values(), key=lambda c: (c.a.start, c.b.start))


def _difference(a: Located, b: Located) -> str:
    ra, rb = a.figure.primary, b.figure.primary
    if not same_unit(ra.unit, rb.unit) or max(ra.value, rb.value) == 0:
        return ""
    share = abs(ra.value - rb.value) / max(abs(ra.value), abs(rb.value)) * 100
    return f" The two values differ by {share:.0f}% of the larger one."


def _figure_finding(article: Article, conflict: _Conflict) -> Finding:
    a, b = conflict.a, conflict.b
    first, second = a.body_sentence, b.body_sentence
    metric = a.context.metric or ""
    word = a.context.metric_word or metric
    word = word.lower() if word.isascii() else word
    period = _period_text(a.context) or _period_text(b.context)
    explanation = (
        f"{paragraph_label(first).capitalize()} states {word}{period} as "
        f"{quoted(a.figure.raw)}: {quoted(first.text)}. {paragraph_label(second).capitalize()} "
        f"states {quoted(b.figure.raw)}: {quoted(second.text)}.{_difference(a, b)} "
        "Flag for human review: the article gives two values for the same figure."
    )
    if conflict.implied:
        verb = "is" if len(conflict.implied) == 1 else "are"
        explanation += (
            f" The {' and the '.join(conflict.implied)} of one figure {verb} implied, "
            "so the alignment is lexical."
        )
    return make_finding(
        engine=EngineId.NEWS,
        detector=DETECTOR,
        title=f"Article states two different values for {word}",
        claim_text=first.text,
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC if conflict.deterministic else Basis.PROBABILISTIC,
        confidence=0.9 if conflict.deterministic else 0.7,
        explanation=explanation,
        evidence=[sentence_anchor(article, first), sentence_anchor(article, second)],
        claim_anchors=[sentence_anchor(article, first)],
        trace={
            "alignment": [
                pair(
                    f"figure-{a.start}-{b.start}",
                    relation="CONTRADICTS",
                    conflict="NUMERIC",
                    method=(
                        f"deterministic:{DETECTOR}"
                        if conflict.deterministic
                        else f"lexical:{DETECTOR}"
                    ),
                    deterministic=conflict.deterministic,
                    claim=side(article, BODY, a.start, a.end, sentence=first),
                    evidence=side(article, BODY, b.start, b.end, sentence=second),
                    normalized={
                        "claim_value": str(a.figure.primary.value),
                        "evidence_value": str(b.figure.primary.value),
                        "unit": a.figure.primary.unit,
                        "metric": metric,
                        "period": a.context.period or b.context.period,
                        "subject": a.context.subject or b.context.subject or None,
                    },
                    similarity=conflict.similarity,
                )
            ]
        },
        key=f"{metric}|{a.start}|{b.start}",
    )


# --------------------------------------------------------------------------- dates


@dataclass(frozen=True)
class DateMention:
    """A date as stated: year (or a relative year offset when the article date is unknown),
    an inclusive month range and a day, each None when not stated."""

    start: int
    end: int
    raw: str
    year: int | None
    relative: int | None
    months: tuple[int, int] | None
    day: int | None


def _year(match: re.Match[str], published: int | None) -> tuple[int | None, int | None]:
    groups = match.groupdict()
    numeric = groups.get("y") or groups.get("iy")
    if numeric:
        return int(numeric), None
    rel = groups.get("rel")
    if rel:
        offset = YEAR_WORDS.get(rel.lower(), YEAR_WORDS.get(rel, 0))
        return (published + offset, None) if published is not None else (None, offset)
    return None, None


def date_mentions(text: str, published: int | None) -> list[DateMention]:
    """Event dates in a sentence: 2027年3月, 明年3月15日, 2027-03-15, March 15, 2027,
    明年下半年, 2027年第二季, in 2027."""
    found: list[DateMention] = []
    taken: list[tuple[int, int]] = []

    def add(match: re.Match[str], mention: DateMention) -> None:
        if any(match.start() < e and s < match.end() for s, e in taken):
            return
        taken.append(match.span())
        found.append(mention)

    for pattern in (_ZH_DATE, _ISO_DATE):
        for match in pattern.finditer(text):
            year, relative = _year(match, published)
            month = int(match["m"])
            day = int(match["d"]) if match["d"] else None
            add(
                match,
                DateMention(
                    match.start(), match.end(), match[0], year, relative, (month, month), day
                ),
            )
    for match in _EN_DATE.finditer(text):
        if not (match["d"] or match["y"]):
            continue
        month = _MONTHS[match["mon"].lower()[:3]]
        year = int(match["y"]) if match["y"] else None
        day = int(match["d"]) if match["d"] else None
        add(
            match,
            DateMention(match.start(), match.end(), match[0], year, None, (month, month), day),
        )
    for match in _YEAR_PART.finditer(text):
        year, relative = _year(match, published)
        months: tuple[int, int] | None = None
        if match["part"]:
            months = _PART_MONTHS[match["part"].lower()]
        elif match["q"]:
            quarter = _QUARTER.search(match["q"])
            if quarter:
                digit = quarter.group(1) or quarter.group(2)
                n = int(digit) if digit.isdigit() else _CN_DIGIT[digit]
                months = (3 * n - 2, 3 * n)
        add(match, DateMention(match.start(), match.end(), match[0], year, relative, months, None))
    found.sort(key=lambda m: m.start)
    return found


def dates_conflict(a: DateMention, b: DateMention) -> bool:
    """True when the dates differ where both state a value (year, month range, day)."""
    if a.year is not None and b.year is not None and a.year != b.year:
        return True
    if a.relative is not None and b.relative is not None and a.relative != b.relative:
        return True
    if a.months and b.months and (a.months[1] < b.months[0] or b.months[1] < a.months[0]):
        return True
    return bool(a.months == b.months and a.day and b.day and a.day != b.day)


def _strip_tail(raw: str) -> str:
    """Drop trailing modal and hedge words: 公司可能於 -> 公司."""
    subject = raw.strip()
    while True:
        shorter = _SUBJECT_TAIL.sub("", subject).strip()
        if shorter == subject:
            return subject
        subject = shorter


@dataclass(frozen=True)
class _Event:
    sentence: BodySentence
    date: DateMention
    key: str
    subject: str
    obj: frozenset[str]
    context: frozenset[str]


def _events(article: Article) -> list[_Event]:
    year = published_year(article)
    out: list[_Event] = []
    for sentence in article.sentences:
        text = sentence.text
        for date in date_mentions(text, year):
            left, right = clause_bounds(text, date.start, date.end)
            event = EVENT_RE.search(text, date.end, right)
            if event is None:
                before = list(EVENT_RE.finditer(text, left, date.start))
                event = before[-1] if before else None
            if event is None:
                continue
            first = min(date.start, event.start())
            rest = text[event.end() : right].replace(date.raw, " ")
            out.append(
                _Event(
                    sentence=sentence,
                    date=date,
                    key=EVENT_KEY[event.group(0).casefold()],
                    subject=clause_subject(_strip_tail(text[left:first])),
                    obj=features(rest, numbers=False),
                    context=features(text[left:right], numbers=False),
                )
            )
    return out


def _same_event(a: _Event, b: _Event) -> bool:
    if a.key != b.key or a.sentence.paragraph == b.sentence.paragraph:
        return False
    if not _subjects_compatible(a.subject, b.subject):
        return False
    if a.obj and b.obj and not a.obj & b.obj:
        return False
    return dice(a.context, b.context) >= DATE_CONTEXT_MATCH or bool(a.obj & b.obj)


def date_findings(article: Article) -> list[Finding]:
    events = _events(article)
    findings: list[Finding] = []
    reported: set[str] = set()
    for index, a in enumerate(events):
        for b in events[index + 1 :]:
            if a.key in reported or not _same_event(a, b) or not dates_conflict(a.date, b.date):
                continue
            reported.add(a.key)
            similarity = dice(a.context, b.context)
            a_start = a.sentence.start + a.date.start
            b_start = b.sentence.start + b.date.start
            findings.append(
                make_finding(
                    engine=EngineId.NEWS,
                    detector=DETECTOR,
                    title=f"Article states two different dates for {a.key}",
                    claim_text=a.sentence.text,
                    impact=ImpactTier.SUPPORTING_DETAIL,
                    verdict=Verdict.INTERNAL_CONTRADICTION,
                    basis=Basis.PROBABILISTIC,
                    confidence=0.65,
                    explanation=(
                        f"{paragraph_label(a.sentence).capitalize()} dates {a.key} "
                        f"{quoted(a.date.raw)}: {quoted(a.sentence.text)}. "
                        f"{paragraph_label(b.sentence).capitalize()} dates it "
                        f"{quoted(b.date.raw)}: "
                        f"{quoted(b.sentence.text)}. The events were aligned by event word "
                        "and wording; flag for human review."
                    ),
                    evidence=[
                        sentence_anchor(article, a.sentence),
                        sentence_anchor(article, b.sentence),
                    ],
                    claim_anchors=[sentence_anchor(article, a.sentence)],
                    trace={
                        "alignment": [
                            pair(
                                f"date-{a_start}-{b_start}",
                                relation="CONTRADICTS",
                                conflict="TEMPORAL",
                                method=f"lexical:{DETECTOR}",
                                deterministic=False,
                                claim=side(
                                    article,
                                    BODY,
                                    a_start,
                                    a_start + len(a.date.raw),
                                    sentence=a.sentence,
                                ),
                                evidence=side(
                                    article,
                                    BODY,
                                    b_start,
                                    b_start + len(b.date.raw),
                                    sentence=b.sentence,
                                ),
                                normalized={
                                    "event": a.key,
                                    "claim_date": _date_key(a.date),
                                    "evidence_date": _date_key(b.date),
                                },
                                similarity=similarity,
                            )
                        ]
                    },
                    key=f"date|{a.key}|{a_start}|{b_start}",
                )
            )
    return findings


def _date_key(date: DateMention) -> str:
    year = str(date.year) if date.year is not None else f"year{date.relative or 0:+d}"
    if date.relative is None and date.year is None:
        year = "year?"
    months = f"-M{date.months[0]}-{date.months[1]}" if date.months else ""
    day = f"-D{date.day}" if date.day else ""
    return f"{year}{months}{day}"


def contradiction_findings(article: Article, body: list[Located]) -> list[Finding]:
    figures = [_figure_finding(article, conflict) for conflict in figure_conflicts(body)]
    return [*figures, *date_findings(article)]
