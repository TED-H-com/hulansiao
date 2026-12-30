"""Sections and sentences of an extracted paper (offsets into PaperText.flat)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from hulansiao.core.text import Sentence, split_sentences
from hulansiao.engines.paper_forensics.pdftext import PaperText, Span

_NUMBER_PREFIX = re.compile(
    r"^(?:\d{1,2}(?:\.\d{1,2}){0,3}\.?|[IVXLC]{1,6}\.|[A-Z]\.?|第[一二三四五六七八九十]+[章節])\s+"
)
#: Abbreviations after which a period does not end a sentence.
_ABBREVIATION_END = re.compile(
    r"(?:(?i:\b(?:et al|e\.g|i\.e|cf|figs?|eqs?|secs?|tabs?|refs?|nos?|vols?|pp|vs|approx|"
    r"resp|dr|prof|inc|ltd|co|jr|sr|st|ch|app|proc|conf|int|univ|dept|eds?|al))"
    r"|(?<![A-Za-z])[A-Z])\.$"
)
_INLINE_ABSTRACT = re.compile(r"(?im)^\s*abstract\s*[—–:.\-]\s*")
ABSTRACT_FALLBACK_CHARS: Final = 3000
#: Pieces are not merged back into a sentence longer than this.
MAX_SENTENCE_CHARS: Final = 1500
CANONICAL: Final = {
    "acknowledgment": "acknowledgments",
    "acknowledgement": "acknowledgments",
    "acknowledgements": "acknowledgments",
    "related works": "related work",
    "conclusions": "conclusion",
    "methods": "method",
    "methodology": "method",
    "appendices": "appendix",
    "摘要": "abstract",
    "參考文獻": "references",
    "参考文献": "references",
    "引用文獻": "references",
    "結論": "conclusion",
    "致謝": "acknowledgments",
    "附錄": "appendix",
}


@dataclass(frozen=True)
class Section:
    """A heading and the body that follows it up to the next heading."""

    name: str
    heading: Span
    start: int
    end: int


def section_name(heading: str) -> str:
    """'3.1 Related Works:' -> 'related work'; numbering and trailing colons removed."""
    name = _NUMBER_PREFIX.sub("", heading.strip()).rstrip(":：").strip().lower()
    name = re.sub(r"\s+", " ", name)
    if name.startswith("appendix"):
        return "appendix"
    return CANONICAL.get(name, name)


def sections(paper: PaperText) -> list[Section]:
    out: list[Section] = []
    for index, heading in enumerate(paper.headings):
        end = (
            paper.headings[index + 1].start if index + 1 < len(paper.headings) else len(paper.text)
        )
        out.append(Section(section_name(heading.text), heading, heading.end, end))
    return out


def abstract_span(paper: PaperText, found: list[Section]) -> tuple[int, int] | None:
    """Body of the 'Abstract' section, or the paragraph after an inline 'Abstract—' label."""
    for section in found:
        if section.name == "abstract":
            return section.start, section.end
    match = _INLINE_ABSTRACT.search(paper.text, 0, min(len(paper.text), 20_000))
    if match is None:
        return None
    later = [s.heading.start for s in found if s.heading.start > match.end()]
    end = min([*later, match.end() + ABSTRACT_FALLBACK_CHARS, len(paper.text)])
    return match.end(), end


def sentences(paper: PaperText, start: int = 0, end: int | None = None) -> list[Sentence]:
    """Sentences of flat[start:end] with absolute offsets; headings are left out.

    core.text.split_sentences cuts after every period followed by a capital and at every
    semicolon, so 'et al. (2017)', 'Fig. 3' or '(Okafor, 2020; Quennell, 2021)' would end a
    sentence; such pieces are merged back here.
    """
    stop = len(paper.flat) if end is None else end
    heading_spans = {(h.start, h.end) for h in paper.headings}
    merged: list[Sentence] = []
    for piece in split_sentences(paper.flat[start:stop]):
        absolute = Sentence(piece.text, piece.start + start, piece.end + start)
        if (absolute.start, absolute.end) in heading_spans:
            continue
        if (
            merged
            and (_ABBREVIATION_END.search(merged[-1].text) or _unclosed(merged[-1].text))
            and "\n\n" not in paper.text[merged[-1].end : absolute.start]
            and absolute.end - merged[-1].start <= MAX_SENTENCE_CHARS
        ):
            first = merged.pop()
            absolute = Sentence(paper.flat[first.start : absolute.end], first.start, absolute.end)
        merged.append(absolute)
    return merged


def _unclosed(text: str) -> bool:
    """An opening parenthesis or bracket without its partner, as in '(Okafor, 2020;'."""
    return text.count("(") > text.count(")") or text.count("[") > text.count("]")
