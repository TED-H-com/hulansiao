"""Deleted-slide ghost detector.

Typed page numbers ("15", "p. 15", "第 15 頁") are static text: deleting slides does not
renumber them. A jump 15 -> 20 between adjacent slides therefore shows that pages 16-19 were
removed after the deck was numbered. Slide-number fields (<a:fld type="slidenum">) are
recomputed by PowerPoint, so they are ignored here. Hidden slides (p:sld/@show="0") stay in
the file but are skipped in a slideshow; they are reported as withheld content.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise
from typing import Final

from hulansiao.core.models import (
    Basis,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    SlideAnchor,
    Verdict,
)
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck, PrintedNumber, Slide

PAGINATION: Final = "pptx.pagination"
HIDDEN: Final = "pptx.hidden_slide"

#: Below this share of consistent (+1) steps the numbering is too irregular to trust.
MIN_CONSISTENT_SHARE: Final = 0.6
_DIGIT = re.compile(r"\d")


@dataclass(frozen=True)
class PageGap:
    before: Slide
    after: Slide
    missing_from: int
    missing_to: int

    @property
    def missing(self) -> int:
        return self.missing_to - self.missing_from + 1


@dataclass(frozen=True)
class Numbering:
    """Typed page numbers in physical slide order and how regular they are."""

    numbered: tuple[Slide, ...]
    gaps: tuple[PageGap, ...]
    consistent_steps: int
    steps: int

    @property
    def regular(self) -> bool:
        return self.steps >= 2 and self.consistent_steps / self.steps >= MIN_CONSISTENT_SHARE


def _static(slide: Slide) -> PrintedNumber | None:
    printed = slide.printed_number
    return printed if printed is not None and printed.source == "static_text" else None


def analyze_numbering(deck: Deck) -> Numbering:
    numbered = tuple(s for s in deck.slides if _static(s) is not None)
    gaps: list[PageGap] = []
    consistent = 0
    for before, after in pairwise(numbered):
        a, b = _static(before), _static(after)
        if a is None or b is None:
            continue
        index_step = after.index - before.index
        printed_step = b.value - a.value
        if printed_step == index_step:
            consistent += 1
        elif printed_step > index_step:
            first = a.value + index_step
            gaps.append(PageGap(before, after, missing_from=first, missing_to=b.value - 1))
    return Numbering(numbered, tuple(gaps), consistent, max(len(numbered) - 1, 0))


def pagination_findings(deck: Deck) -> list[Finding]:
    numbering = analyze_numbering(deck)
    findings: list[Finding] = []
    for gap in numbering.gaps:
        a, b = _static(gap.before), _static(gap.after)
        if a is None or b is None:
            continue
        confidence = 0.95 if numbering.regular else 0.7
        if gap.missing > max(30, 3 * len(deck.slides)):
            confidence = min(confidence, 0.5)
        pages = (
            f"page {gap.missing_from}"
            if gap.missing == 1
            else f"pages {gap.missing_from}–{gap.missing_to}"
        )
        multi = gap.missing >= 2
        tags = [FindingTag.DELETED_SLIDES]
        if multi:
            tags.append(FindingTag.CRITICAL_OMISSION)
        findings.append(
            make_finding(
                engine=EngineId.PPTX,
                detector=PAGINATION,
                title=f"Printed page numbers jump {a.value} → {b.value}: {pages} missing",
                claim_text=(
                    f"Slide {gap.before.index} is printed as page {a.value} and the next "
                    f"numbered slide ({gap.after.index}) as page {b.value}."
                ),
                impact=ImpactTier.QUANTITATIVE_METRIC if multi else ImpactTier.SUPPORTING_DETAIL,
                verdict=Verdict.CHERRY_PICKED,
                basis=Basis.DETERMINISTIC,
                confidence=confidence,
                explanation=(
                    f"The page numbers on these slides are typed text, which PowerPoint does not "
                    f"renumber when slides are deleted. {pages.capitalize()} existed when the deck "
                    f"was numbered and are not in this file. "
                    f"{numbering.consistent_steps} of {numbering.steps} other steps in the "
                    f"numbering are regular. Ask for the missing pages before relying on the "
                    f"slides around them."
                ),
                evidence=[_page_anchor(gap.before, a), _page_anchor(gap.after, b)],
                claim_anchors=[_page_anchor(gap.before, a)],
                tags=tags,
                trace={
                    "missing_pages": list(range(gap.missing_from, gap.missing_to + 1)),
                    "before_slide": gap.before.index,
                    "after_slide": gap.after.index,
                    "consistent_steps": numbering.consistent_steps,
                    "steps": numbering.steps,
                },
                key=f"{gap.before.part}->{gap.after.part}",
            )
        )
    return findings


def hidden_slide_findings(deck: Deck) -> list[Finding]:
    findings: list[Finding] = []
    for slide in deck.slides:
        if not slide.hidden:
            continue
        text = slide.text.strip()
        has_numbers = bool(_DIGIT.search(text))
        label = slide.title or "(no text)"
        findings.append(
            make_finding(
                engine=EngineId.PPTX,
                detector=HIDDEN,
                title=f"Slide {slide.index} is hidden from the slideshow: {truncate(label, 60)}",
                claim_text=f"Hidden slide {slide.index}: {truncate(text or label, 200)}",
                impact=ImpactTier.SUPPORTING_DETAIL,
                verdict=Verdict.CHERRY_PICKED,
                basis=Basis.PROBABILISTIC,
                confidence=0.6 if has_numbers else 0.4,
                explanation=(
                    f'Slide {slide.index} is marked show="0": it stays in the file but PowerPoint '
                    "skips it when presenting. Hidden slides are often backups, yet they can hold "
                    "figures the presenter chose not to show. Compare it with the visible slides."
                ),
                evidence=[
                    SlideAnchor(
                        slide_index=slide.index,
                        part=slide.part,
                        quote=truncate(text, 400),
                        xpath="/p:sld/@show",
                    )
                ],
                tags=[FindingTag.HIDDEN_CONTENT],
                trace={"has_numbers": has_numbers, "notes": truncate(slide.notes_text, 400)},
                key=slide.part,
            )
        )
    return findings


def _page_anchor(slide: Slide, printed: PrintedNumber) -> SlideAnchor:
    return SlideAnchor(
        slide_index=slide.index,
        part=slide.part,
        quote=printed.raw,
        xpath=printed.block.xpath,
        printed_number=printed.raw,
    )
