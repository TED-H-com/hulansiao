"""Figures located in the headline and in body sentences, with what each one measures."""

from __future__ import annotations

from dataclasses import dataclass, replace

from hulansiao.engines.news_forensics.article import Article, BodySentence
from hulansiao.engines.news_forensics.figures import (
    Figure,
    FigureContext,
    clause_bounds,
    extract_figures,
    figure_context,
    measured,
    period_in,
)
from hulansiao.engines.news_forensics.lexicon import FORECAST, HEDGE_EN, HEDGE_ZH


@dataclass(frozen=True)
class Located:
    """A figure with its context. `text` is the headline or the body sentence the figure's
    offsets refer to; `sentence` is None for headline figures."""

    figure: Figure
    context: FigureContext
    text: str
    sentence: BodySentence | None
    forecast: bool

    @property
    def start(self) -> int:
        """Offset in the document (headline or body)."""
        return self.figure.start + (self.sentence.start if self.sentence else 0)

    @property
    def end(self) -> int:
        return self.figure.end + (self.sentence.start if self.sentence else 0)

    @property
    def body_sentence(self) -> BodySentence:
        """The sentence of a body figure (headline figures have none)."""
        if self.sentence is None:
            raise ValueError("a headline figure has no body sentence")
        return self.sentence

    @property
    def clause(self) -> str:
        left, right = self.context.clause
        return self.text[left:right]


def published_year(article: Article) -> int | None:
    return article.published.year if article.published is not None else None


def _forecast(text: str, figure: Figure) -> bool:
    left, right = clause_bounds(text, figure.start, figure.end)
    clause = text[left:right]
    return bool(FORECAST.search(clause) or HEDGE_ZH.search(clause) or HEDGE_EN.search(clause))


def headline_figures(article: Article) -> list[Located]:
    year = published_year(article)
    text = article.headline
    return [
        Located(f, figure_context(text, f, year), text, None, _forecast(text, f))
        for f in extract_figures(text)
        if measured(f)
    ]


def body_figures(article: Article) -> list[Located]:
    """Measured figures of every body sentence. A figure whose sentence states no period
    inherits the last period stated earlier in the same paragraph."""
    year = published_year(article)
    out: list[Located] = []
    for sentence in article.sentences:
        paragraph = article.paragraphs[sentence.paragraph]
        for figure in extract_figures(sentence.text):
            if not measured(figure):
                continue
            context = figure_context(sentence.text, figure, year)
            if context.year is None and context.span is None:
                inherited_year, inherited_span = period_in(
                    article.body, year, paragraph.start, sentence.start
                )
                context = replace(context, year=inherited_year, span=inherited_span)
            out.append(
                Located(figure, context, sentence.text, sentence, _forecast(sentence.text, figure))
            )
    return out
