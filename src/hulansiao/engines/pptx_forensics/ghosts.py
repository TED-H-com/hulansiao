"""Ghosts of removed content in the package: statistics, sections, comments and metadata.

PowerPoint writes the slide count and every slide title into docProps/app.xml when it saves,
and lists the slide ids of each section in ppt/presentation.xml. Slides removed afterwards by
another program leave the old count, titles and ids behind. A comment file no slide refers to
belonged to a slide that is gone. Reviewer comments that ask to delete or change content are
quoted for human review (their meaning is read from words, so those are probabilistic).
File metadata (dates, revision, application) is reported as notices, never as findings.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, date, datetime
from typing import Final
from xml.sax.saxutils import escape

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    SlideAnchor,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import APP_XML, PRESENTATION_XML, Comment, Deck
from hulansiao.engines.pptx_forensics.facts import FactTable, slide_name
from hulansiao.engines.pptx_forensics.lexicon import METRICS, REMOVALS

GHOSTS: Final = "pptx.ghosts"
COMMENTS: Final = "pptx.comments"

#: Localised names of the docProps/app.xml heading that lists slide titles.
SLIDE_TITLE_HEADINGS: Final = frozenset(
    {
        "slide titles",
        "投影片標題",
        "幻灯片标题",
        "幻燈片標題",
        "スライド タイトル",
        "슬라이드 제목",
        "folientitel",
        "titres des diapositives",
        "títulos de diapositiva",
        "titoli diapositive",
        "diatitels",
    }
)
_PAGE_WORDS: Final = re.compile(r"頁|張|投影片|簡報頁|slides?|pages?", re.IGNORECASE)
_QUOTE: Final = 200


def _span(document: str, text: str, pattern: str, quote: str) -> TextSpanAnchor:
    """Anchor the first match of `pattern` (its first group, if any) in a package part.

    When the pattern is not found the anchor points at the start of the part.
    """
    match = re.search(pattern, text)
    if match is None:
        return TextSpanAnchor(document=document, start=0, end=0, quote=quote)
    group = 1 if match.re.groups else 0
    start, end = match.span(group)
    return TextSpanAnchor(document=document, start=start, end=end, quote=match.group(group))


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def recorded_titles(deck: Deck) -> tuple[str, ...] | None:
    """Slide titles docProps/app.xml recorded at the last save, or None when absent."""
    offset = 0
    slides = _int(deck.app.get("Slides"))
    for position, (name, count) in enumerate(deck.app_headings):
        last = position == len(deck.app_headings) - 1
        if name.strip().casefold() in SLIDE_TITLE_HEADINGS or (
            last and slides is not None and count == slides and count > 0
        ):
            return deck.app_titles[offset : offset + count]
        offset += count
    return None


def ghost_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    findings: list[Finding] = []
    stale = _stale_count(deck)
    if stale is not None:
        findings.append(stale)
    findings.extend(_section_findings(deck))
    findings.extend(_orphan_findings(deck))
    return findings


def _stale_count(deck: Deck) -> Finding | None:
    recorded = _int(deck.app.get("Slides"))
    actual = len(deck.slides)
    if recorded is None or recorded <= actual:
        return None
    current = Counter(s.title.strip() for s in deck.slides if s.title.strip())
    ghosts: list[str] = []
    for title in recorded_titles(deck) or ():
        name = title.strip()
        if not name:
            continue
        if current[name] > 0:
            current[name] -= 1
        else:
            ghosts.append(name)
    listed: list[JsonValue] = list(ghosts[:10])
    text = deck.part_text.get(APP_XML, "")
    anchor = _span(
        APP_XML,
        text,
        rf"<(?:\w+:)?Slides>\s*{recorded}\s*</(?:\w+:)?Slides>",
        f"Slides = {recorded}",
    )
    evidence: list[TextSpanAnchor] = [anchor]
    evidence.extend(
        _span(APP_XML, text, rf"<(?:\w+:)?lpstr>({re.escape(escape(name))})<", name)
        for name in ghosts[:10]
    )
    titles = (
        " Titles recorded there that no current slide has: "
        + "; ".join(f'"{truncate(n, 80)}"' for n in ghosts[:10])
        + "."
        if ghosts
        else ""
    )
    return make_finding(
        engine=EngineId.PPTX,
        detector=GHOSTS,
        title=f"docProps/app.xml records {recorded} slides; the file has {actual}",
        claim_text=f"The deck as delivered has {actual} slides.",
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.CHERRY_PICKED,
        basis=Basis.DETERMINISTIC,
        confidence=0.8,
        explanation=(
            f"PowerPoint writes the slide count into docProps/app.xml when it saves the file. "
            f"It records {recorded} slides, but the presentation contains {actual}, which "
            f"indicates that {recorded - actual} slide(s) were removed after PowerPoint last "
            f"saved the file.{titles} Ask for the removed slides or the reason they were taken "
            "out."
        ),
        evidence=list(dict.fromkeys(evidence)),
        tags=[FindingTag.DELETED_SLIDES],
        trace={"recorded": recorded, "actual": actual, "ghost_titles": listed},
        key=f"app|{recorded}|{actual}",
    )


def _section_findings(deck: Deck) -> list[Finding]:
    text = deck.part_text.get(PRESENTATION_XML, "")
    findings: list[Finding] = []
    for section in deck.sections:
        if not section.missing:
            continue
        ids = ", ".join(str(i) for i in section.missing)
        missing: list[JsonValue] = list(section.missing)
        evidence = [
            _span(
                PRESENTATION_XML,
                text,
                rf'<(?:\w+:)?sldId\s+id="{sid}"\s*/>',
                f'section "{section.name}" lists slide id {sid}',
            )
            for sid in section.missing[:10]
        ]
        findings.append(
            make_finding(
                engine=EngineId.PPTX,
                detector=GHOSTS,
                title=f'Section "{section.name}" lists {len(section.missing)} slide id(s) that '
                "are not in the deck",
                claim_text=f'Section "{section.name}"',
                impact=ImpactTier.SUPPORTING_DETAIL,
                verdict=Verdict.CHERRY_PICKED,
                basis=Basis.DETERMINISTIC,
                confidence=0.8,
                explanation=(
                    f'ppt/presentation.xml lists slide ids {ids} in section "{section.name}", '
                    "but no slide with those ids is in the presentation. PowerPoint keeps "
                    "section lists in step with the slides, which indicates that the slides "
                    "were removed by another program. Ask what the removed slides showed."
                ),
                evidence=list(dict.fromkeys(evidence)),
                tags=[FindingTag.DELETED_SLIDES],
                trace={"section": section.name, "missing_ids": missing},
                key=f"section|{section.name}|{ids}",
            )
        )
    return findings


def _orphan_findings(deck: Deck) -> list[Finding]:
    by_part: dict[str, list[Comment]] = {}
    for comment in deck.orphan_comments:
        by_part.setdefault(comment.part, []).append(comment)
    findings: list[Finding] = []
    for part, comments in by_part.items():
        text = deck.part_text.get(part, "")
        quotes = [c.text for c in comments if c.text]
        first = quotes[0] if quotes else part
        anchor = _span(part, text, re.escape(first[:60]), truncate(first, _QUOTE))
        listed = "; ".join(f'"{truncate(q, 120)}"' for q in quotes[:5])
        read = f" They read: {listed}." if listed else ""
        findings.append(
            make_finding(
                engine=EngineId.PPTX,
                detector=GHOSTS,
                title=f"{part} holds comments on a slide that is no longer in the deck",
                claim_text=truncate(first, _QUOTE),
                impact=ImpactTier.SUPPORTING_DETAIL,
                verdict=Verdict.CHERRY_PICKED,
                basis=Basis.DETERMINISTIC,
                confidence=0.75,
                explanation=(
                    f"{part} contains {len(comments)} comment(s) but no slide refers to it, "
                    "which indicates that the slide they were written on was removed while its "
                    f"comments stayed in the file.{read} Ask what the removed slide showed."
                ),
                evidence=[anchor],
                tags=[FindingTag.DELETED_SLIDES],
                trace={"part": part, "comments": len(comments)},
                key=f"orphan|{part}",
            )
        )
    return findings


def comment_findings(deck: Deck, facts: FactTable) -> list[Finding]:
    """Reviewer comments that ask to remove, hide or change content."""
    findings: list[Finding] = []
    for slide in deck.slides:
        for comment in slide.comments:
            hits = REMOVALS.find(comment.text)
            if not hits or not comment.text.strip():
                continue
            pages = _PAGE_WORDS.search(comment.text) is not None
            metric = bool(METRICS.find(comment.text))
            anchor = SlideAnchor(
                slide_index=slide.index,
                part=comment.part,
                quote=truncate(comment.text, _QUOTE),
                xpath=comment.xpath or None,
                printed_number=slide.printed_number.raw if slide.printed_number else None,
            )
            what = "slides" if pages else "content"
            findings.append(
                make_finding(
                    engine=EngineId.PPTX,
                    detector=COMMENTS,
                    title=f"A comment on slide {slide.index} asks to change or remove {what}: "
                    f'"{truncate(comment.text, 60)}"',
                    claim_text=truncate(comment.text, _QUOTE),
                    impact=(
                        ImpactTier.QUANTITATIVE_METRIC if metric else ImpactTier.SUPPORTING_DETAIL
                    ),
                    verdict=Verdict.CHERRY_PICKED,
                    basis=Basis.PROBABILISTIC,
                    confidence=0.6,
                    explanation=(
                        f"A reviewer comment stored with {slide_name(deck, slide.index)} reads "
                        f'"{truncate(comment.text, _QUOTE)}" ("{hits[0].term}"). Comments are '
                        "not shown in a slideshow. Check whether the content it refers to was "
                        "changed or removed before the deck was shared."
                    ),
                    evidence=[anchor],
                    claim_anchors=[anchor],
                    tags=[FindingTag.DELETED_SLIDES if pages else FindingTag.HIDDEN_CONTENT],
                    trace={"term": hits[0].term, "comment_part": comment.part},
                    key=f"{comment.part}|{comment.xpath}",
                )
            )
    return findings


def _when(value: str) -> datetime | None:
    """A W3CDTF timestamp; one written without a zone is read as UTC so any two compare."""
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def metadata_notices(deck: Deck, today: date) -> list[str]:
    """File metadata as neutral notices (dates, revision, application; never author names)."""
    notices: list[str] = []
    core, app = deck.core, deck.app
    parts: list[str] = []
    if core.get("created"):
        parts.append(f"created {core['created']}")
    if core.get("modified"):
        parts.append(f"last modified {core['modified']}")
    if core.get("revision"):
        parts.append(f"revision {core['revision']}")
    if app.get("Application"):
        version = f" {app['AppVersion']}" if app.get("AppVersion") else ""
        parts.append(f"saved by {app['Application']}{version}")
    if parts:
        notices.append("File metadata: " + ", ".join(parts) + ".")
    created, modified = _when(core.get("created", "")), _when(core.get("modified", ""))
    if created is not None and modified is not None and modified < created:
        notices.append(
            "The recorded modification time is earlier than the creation time, which can "
            "happen when the metadata is edited or copied from another file."
        )
    if modified is not None and modified.date() > today:
        notices.append(
            f"The recorded modification time ({core['modified']}) is after the audit date "
            f"({today.isoformat()})."
        )
    recorded, hidden = _int(app.get("Slides")), _int(app.get("HiddenSlides"))
    actual = len(deck.slides)
    if recorded is not None and recorded < actual:
        notices.append(
            f"docProps/app.xml records {recorded} slides but the file has {actual}, which "
            "indicates that the last program to save the file did not update the statistics."
        )
    actual_hidden = sum(1 for s in deck.slides if s.hidden)
    if hidden is not None and recorded == actual and hidden != actual_hidden:
        notices.append(
            f"docProps/app.xml records {hidden} hidden slides; the file has {actual_hidden}."
        )
    return notices
