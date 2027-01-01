"""pptx_forensics engine: deterministic deck forensics before any LLM call.

The deck is read once (slide XML, notes, comments, chart caches, embedded workbooks), its
facts are extracted once, and every detector works on those two structures. Detectors only
compare what the file states; the facts table is also handed to the adversarial stage.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from functools import partial
from typing import Final, Literal

from hulansiao.core.models import (
    EngineId,
    Finding,
    ReportLabel,
    SlideAnchor,
    StageRecord,
    StageStatus,
    Verdict,
)
from hulansiao.core.numbers import normalize_width
from hulansiao.core.router import Target
from hulansiao.core.text import counted, fold
from hulansiao.engines.base import (
    AuditDocument,
    AuditMaterial,
    EngineContext,
    EngineResult,
    dedupe,
    read_target_bytes,
)
from hulansiao.engines.equations import DECK_EQUATION_LIMIT
from hulansiao.engines.pdf import PdfPages, read_pages
from hulansiao.engines.pptx_forensics.arithmetic import arithmetic_findings
from hulansiao.engines.pptx_forensics.benchmark import benchmark_findings
from hulansiao.engines.pptx_forensics.change import change_findings
from hulansiao.engines.pptx_forensics.citations import CITATION_LIMIT, citation_findings
from hulansiao.engines.pptx_forensics.crops import crop_findings
from hulansiao.engines.pptx_forensics.cross_slide import cross_slide_findings
from hulansiao.engines.pptx_forensics.deck import Deck, Paragraph, Slide, read_deck
from hulansiao.engines.pptx_forensics.dual_track import dual_track_findings
from hulansiao.engines.pptx_forensics.embedded import embedded_findings
from hulansiao.engines.pptx_forensics.facts import FactTable, extract_facts
from hulansiao.engines.pptx_forensics.ghosts import (
    comment_findings,
    ghost_findings,
    metadata_notices,
)
from hulansiao.engines.pptx_forensics.metric_switch import metric_switch_findings
from hulansiao.engines.pptx_forensics.pagination import hidden_slide_findings, pagination_findings
from hulansiao.engines.pptx_forensics.pdf import NoReadableTextError, PdfDeck, read_pdf_deck
from hulansiao.engines.pptx_forensics.same_store import same_store_findings
from hulansiao.engines.pptx_forensics.status import status_findings
from hulansiao.engines.pptx_forensics.windows import short_sample_findings, window_findings
from hulansiao.engines.proportions import ProportionSource, proportion_findings

Detector = Callable[[Deck, FactTable], list[Finding]]


def _deck_only(check: Callable[[Deck], list[Finding]]) -> Detector:
    """Adapt a detector that reads the deck structure only."""

    def run(deck: Deck, facts: FactTable) -> list[Finding]:
        return check(deck)

    return run


def _anchor(slide: Slide, paragraph: Paragraph, start: int, end: int) -> SlideAnchor:
    return SlideAnchor(
        slide_index=slide.index,
        part=slide.part,
        xpath=paragraph.xpath,
        quote=paragraph.text[start:end],
        printed_number=slide.printed_number.raw if slide.printed_number else None,
    )


def _paragraphs(
    deck: Deck, *, join: Literal["arithmetic", "change"] | None = None
) -> Iterator[ProportionSource]:
    for slide in deck.slides:
        if slide.hidden:
            continue
        if join and slide.part.startswith("page:"):
            yield from _pdf_equations(slide, join)
            continue
        for block in slide.content_blocks:
            for p in block.paragraphs:
                yield ProportionSource(p.text, partial(_anchor, slide, p))


def _proportions(deck: Deck) -> list[Finding]:
    return proportion_findings(EngineId.PPTX, _paragraphs(deck), include_verified=True)


_RESULT_BREAK = re.compile(
    r"(?:\b(?:total|average|mean|rate|increase|decrease)(?: of)?"
    r"|合計|總計|總額|平均|率)(?:為|達)?$",
    re.IGNORECASE,
)
_RESULT_TAIL = re.compile(
    r"(?:of )?[$€£¥]?[0-9][0-9,.]* *(?:%|[a-z]{2,20}|[一-鿿]{1,4})?[。.]?", re.IGNORECASE
)
_RESULT_VALUE = re.compile(
    r"(?:\b(?:total(?: of|ing|ling)?|average(?: of)?|mean(?: of)?) "
    r"|(?:合計|總計|總額|平均|率)(?:為|達)? *)[0-9][0-9,.]*$",
    re.IGNORECASE,
)
_UNIT_TAIL = re.compile(r"(?:[a-z]{2,24}s|kg|%|[一-鿿]{1,4})[。.]?", re.IGNORECASE)


def _wrapped_result(left: str, right: str) -> bool:
    """A result may wrap after its label or just before the unit."""
    if len(left) + len(right) >= 300 or re.search(r"[。;!?|｜]|[.](?![0-9])", left):
        return False
    return bool(
        (_RESULT_BREAK.search(left) and _RESULT_TAIL.fullmatch(right))
        or (_RESULT_VALUE.search(left) and _UNIT_TAIL.fullmatch(right))
    )


_CHANGE_START = re.compile(
    r"\b(?:from|representing|revenue|sales|income|profit)\b|[從从由較]|營收", re.IGNORECASE
)
_CHANGE_AFTER_COMMA = re.compile(
    r"(?:representing |a |an |up |down |growing |shrinking |"
    r"成長|增長|增长|增加|增幅|上升|漲幅|減少|减少|下降|降幅|減幅|跌幅|年[增減成降]|[0-9])",
    re.IGNORECASE,
)
_CHANGE_UNIT = re.compile(
    r"(?:thousand|million|billion|mn|bn|to|in)\b|[萬億兆元]|(?:增加|減少|增|減)(?:至|到)",
    re.IGNORECASE,
)
_CHANGE_VALUE = re.compile(r"(?:NT\$|US\$|USD|NTD|TWD|[$€£¥]|新台幣|台幣)? *[0-9]", re.IGNORECASE)


def _wrapped_change(left: str, right: str) -> bool:
    """Allow only a continuation of the same comparison on the same PDF page."""
    if len(left) + len(right) >= 300 or not right:
        return False
    left = normalize_width(left)
    right = normalize_width(right)
    if not _CHANGE_START.search(left) or re.search(r"[。;!?|｜]|[.](?![0-9])", left):
        return False
    if left.endswith((",", "(")):
        return bool(_CHANGE_AFTER_COMMA.match(right))
    if re.search(r"(?:\b(?:from|to)|[至到從从])$", left, re.IGNORECASE):
        return bool(_CHANGE_VALUE.match(right))
    if re.search(r"[0-9]$", left):
        return bool(_CHANGE_UNIT.match(right) or re.match(r"and (?:a |an )?[0-9]", right))
    return False


def _pdf_equations(
    slide: Slide, join: Literal["arithmetic", "change"]
) -> Iterator[ProportionSource]:
    """Check each physical line once, keeping a wrapped unit with its value."""
    footer = slide.printed_number.block if slide.printed_number else None
    continuation = _wrapped_change if join == "change" else _wrapped_result
    extra = 2 if join == "change" else 1
    next_line = 0
    for i, block in enumerate(slide.blocks):
        if i < next_line or block is footer:
            continue
        raw = block.text
        for j, following in enumerate(slide.blocks[i + 1 : i + 1 + extra], start=i + 1):
            if following is footer or not continuation(raw, following.text):
                break
            raw += "\n" + following.text
            next_line = j + 1
        p = Paragraph(raw, block.xpath)
        if join == "change":
            # A comparison may start after the subject. Keep the entire printed
            # sentence together for the page locator and the local inventory.
            yield ProportionSource(raw, partial(_change_anchor, slide, p))
        else:
            yield ProportionSource(raw.replace("\n", " "), partial(_anchor, slide, p))


def _change_anchor(slide: Slide, paragraph: Paragraph, start: int, end: int) -> SlideAnchor:
    if "\n" in paragraph.text:
        start, end = 0, len(paragraph.text)
    return _anchor(slide, paragraph, start, end)


def _arithmetic(deck: Deck) -> list[Finding]:
    return arithmetic_findings(_paragraphs(deck, join="arithmetic"))


def _changes(deck: Deck) -> list[Finding]:
    return change_findings(
        _paragraphs(deck, join="change"),
        include_verified=True,
        join_wrapped_lines=bool(deck.slides and deck.slides[0].part.startswith("page:")),
    )


#: (stage id, progress message, detector) in the order they run.
DETECTORS: Final[tuple[tuple[str, str, Detector], ...]] = (
    ("pptx.pagination", "checking typed page numbers", _deck_only(pagination_findings)),
    ("pptx.hidden", "checking hidden slides", _deck_only(hidden_slide_findings)),
    ("pptx.ghosts", "checking statistics, sections and orphaned comments", ghost_findings),
    ("pptx.slide_notes", "comparing slides with their speaker notes", dual_track_findings),
    ("pptx.windows", "comparing measurement windows", window_findings),
    ("pptx.short_sample", "checking short samples stretched to a year", short_sample_findings),
    ("pptx.same_store", "separating new-store growth from same-store sales", same_store_findings),
    ("pptx.benchmark", "comparing targets with cited benchmarks", benchmark_findings),
    ("pptx.citations", "checking numbered reference labels", _deck_only(citation_findings)),
    ("pptx.cross_slide", "reconciling figures across slides", cross_slide_findings),
    ("pptx.proportion", "checking percentages against counts", _deck_only(_proportions)),
    ("pptx.arithmetic", "checking equations in report text", _deck_only(_arithmetic)),
    ("pptx.change", "comparing start and end values with stated changes", _deck_only(_changes)),
    ("pptx.status", "checking store statuses", status_findings),
    ("pptx.metric_switch", "checking revenue and GMV labels", metric_switch_findings),
    ("pptx.embedded", "comparing charts with their embedded workbooks", embedded_findings),
    ("pptx.crop", "checking cropped pictures", crop_findings),
    ("pptx.comments", "reading reviewer comments", comment_findings),
)

# PDF exports expose visible text, not the original presentation package.
_TEXT_CHECKS: Final = frozenset(
    {
        "pptx.pagination",
        "pptx.windows",
        "pptx.short_sample",
        "pptx.same_store",
        "pptx.benchmark",
        "pptx.citations",
        "pptx.cross_slide",
        "pptx.proportion",
        "pptx.arithmetic",
        "pptx.change",
        "pptx.status",
        "pptx.metric_switch",
    }
)

FINANCIAL_TERMS: Final = tuple(
    fold(term)
    for term in (
        "營收",
        "營業額",
        "毛利",
        "淨利",
        "獲利",
        "虧損",
        "負債",
        "現金流",
        "估值",
        "融資",
        "損益",
        "營業利益",
        "revenue",
        "gmv",
        "ebitda",
        "gross margin",
        "net profit",
        "net income",
        "debt",
        "cash flow",
        "valuation",
        "funding round",
        "burn rate",
        "arr",
        "mrr",
        "p&l",
    )
)
_ASCII_TERM = re.compile(r"^[a-z&]+$")


class PptxEngine:
    engine_id = EngineId.PPTX

    def analyze(self, target: Target, ctx: EngineContext) -> EngineResult:
        ctx.step("pptx.load", f"loading {target.display_name}", 0.05)
        data = read_target_bytes(target, ctx)
        return self.analyze_bytes(data, target.display_name, ctx)

    def analyze_bytes(self, data: bytes, name: str, ctx: EngineContext) -> EngineResult:
        """Entry point shared by the CLI, the web app and the in-browser (Pyodide) build."""
        if data[:1024].lstrip().startswith(b"%PDF-"):
            return self.analyze_pdf(read_pages(data, name, ctx), ctx)
        ctx.step("pptx.read", f"reading the slide XML of {name}", 0.1)
        deck = read_deck(data, limits=ctx.limits, name=name)
        return self._analyze(deck, name, ctx)

    def analyze_pdf(self, pages: PdfPages, ctx: EngineContext) -> EngineResult:
        try:
            pdf = read_pdf_deck(pages)
        except NoReadableTextError:
            if pages.scan is None or not pages.scan.readings:
                raise
            result = EngineResult(
                title=pages.title or pages.name,
                findings=(),
                target_sha256=pages.sha256,
                target_size=pages.size,
                notices=(*pages.notices, "No usable selectable text for PDF deck checks."),
            )
        else:
            result = self._analyze(pdf.deck, pages.name, ctx, pdf)
        return pages.scan.attach(result, "vc_due_diligence") if pages.scan else result

    def _analyze(
        self, deck: Deck, name: str, ctx: EngineContext, pdf: PdfDeck | None = None
    ) -> EngineResult:
        ctx.step("pptx.facts", "extracting figures from the presentation", 0.2)
        facts = extract_facts(deck, today=ctx.clock.today())
        findings: list[Finding] = []
        verifications: list[Finding] = []
        cutoffs: list[str] = []
        records: list[StageRecord] = []
        total = len(DETECTORS) if pdf is None else len(_TEXT_CHECKS)
        incomplete_pdf = pdf is not None and (
            bool(pdf.source.partial_pages) or pdf.readable_pages < pdf.source.page_count
        )
        position = 0
        for stage, message, detector in DETECTORS:
            if pdf is not None and stage not in _TEXT_CHECKS:
                records.append(
                    StageRecord(
                        name=stage,
                        status=StageStatus.SKIPPED,
                        detail="PDF text only. Supply the original PPTX for this check.",
                    )
                )
                continue
            if stage == "pptx.citations" and incomplete_pdf:
                records.append(
                    StageRecord(
                        name=stage,
                        status=StageStatus.SKIPPED,
                        detail="PDF extraction was incomplete. Citation labels were not compared.",
                    )
                )
                continue
            position += 1
            ctx.step(stage, message, 0.2 + 0.75 * position / total)
            tick = time.perf_counter()
            if detector is cross_slide_findings:
                found = dedupe(
                    cross_slide_findings(deck, facts, include_verified=True, notices=cutoffs)
                )
            else:
                found = dedupe(detector(deck, facts))
            checks = [f for f in found if f.verdict is Verdict.VERIFIED]
            verifications.extend(checks)
            findings.extend(f for f in found if f.verdict is not Verdict.VERIFIED)
            detail = counted(len(found) - len(checks), "finding")
            if checks:
                detail += f", {len(checks)} checks matched"
            if stage == "pptx.citations" and len(found) == CITATION_LIMIT:
                cutoffs.append(f"{stage} reached the limit of {len(found)} distinct labels.")
            if len(found) == DECK_EQUATION_LIMIT and stage in {
                "pptx.proportion",
                "pptx.change",
                "pptx.arithmetic",
            }:
                cutoffs.append(f"{stage} reached the limit of {len(found)} distinct checks.")
            records.append(
                StageRecord(
                    name=stage,
                    status=StageStatus.RAN,
                    detail=detail,
                    duration_ms=round((time.perf_counter() - tick) * 1000, 2),
                )
            )
        labels = (ReportLabel.FINANCIAL_DECK,) if is_financial(deck) else ()
        skip_reason = "incomplete PDF text" if incomplete_pdf else ""
        if pdf is None:
            # Notes, dates and printed numbers cannot stand in for text inside an image.
            image_only = [
                slide.index
                for slide in deck.slides
                if slide.pictures and not any(b.text.strip() for b in slide.content_blocks)
            ]
            if image_only:
                skip_reason = "image-only slides require visual confirmation"
            notices = [inventory(deck), fact_summary(facts)]
            notices.extend(metadata_notices(deck, ctx.clock.today()))
            notices.extend(_coverage(deck, image_only))
            notices.extend(_axis_notices(deck))
        else:
            findings = [pdf.locate(f) for f in findings]
            verifications = [pdf.locate(f) for f in verifications]
            notices = [
                (
                    f"Read text on {pdf.readable_pages} of {pdf.source.page_count} PDF pages "
                    "for pitch deck checks. "
                    "Only selectable text is available. Images, speaker notes, hidden slides and "
                    "embedded workbooks were not checked. Use the original PPTX for those checks."
                ),
                f"Read {len(facts.facts)} figures from PDF text."
                + (" The figure limit was reached." if facts.truncated else ""),
            ]
        notices.extend(cutoffs)
        notices.extend(deck.problems)
        return EngineResult(
            title=deck.title or name,
            findings=dedupe(findings),
            verifications=dedupe(verifications),
            labels=labels,
            notices=tuple(notices),
            stages=tuple(records),
            target_sha256=deck.sha256,
            target_size=deck.size,
            material=material(deck, facts, pdf=pdf),
            review_skip_reason=skip_reason,
        )


def is_financial(deck: Deck) -> bool:
    """True when the deck talks money: at least two distinct financial terms appear."""
    corpus = fold("\n".join(f"{s.text}\n{s.notes_text}" for s in deck.slides))
    hits = set()
    for term in FINANCIAL_TERMS:
        if _ASCII_TERM.match(term):
            if re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", corpus):
                hits.add(term)
        elif term in corpus:
            hits.add(term)
    return len(hits) >= 2


def inventory(deck: Deck) -> str:
    hidden = sum(1 for s in deck.slides if s.hidden)
    notes = sum(1 for s in deck.slides if s.notes_text.strip())
    comments = sum(len(s.comments) for s in deck.slides) + len(deck.orphan_comments)
    charts = sum(len(s.charts) for s in deck.slides)
    crops = sum(1 for s in deck.slides for p in s.pictures if p.crop is not None)
    parts = [
        f"{len(deck.slides)} slides ({hidden} hidden)",
        f"{notes} with speaker notes",
        f"{comments} comments",
        f"{charts} charts",
        f"{len(deck.embeddings)} embedded files",
        f"{crops} cropped pictures",
    ]
    revision = deck.core.get("revision")
    if revision:
        parts.append(f"revision {revision}")
    return "Inspected " + ", ".join(parts) + "."


def fact_summary(facts: FactTable) -> str:
    shown = sum(1 for f in facts.facts if f.shown)
    text = (
        f"Read {len(facts.facts)} figures ({shown} shown on slides, tables or charts; "
        f"{len(facts.facts) - shown} only in notes, comments or embedded workbooks)."
    )
    if facts.truncated:
        text += " The figure limit was reached; later figures were not compared."
    return text


def material(deck: Deck, facts: FactTable, *, pdf: PdfDeck | None = None) -> AuditMaterial:
    documents: list[AuditDocument] = []
    for slide in deck.slides:
        if pdf is not None:
            # Keep the same page-local offsets as PdfDeck.anchor, including printed numbers.
            text = "\n".join(pdf.source.lines[slide.index - 1])
            if text.strip():
                documents.append(AuditDocument(f"page-{slide.index}", f"Page {slide.index}", text))
            continue
        hidden = " (hidden)" if slide.hidden else ""
        if slide.text.strip():
            documents.append(
                AuditDocument(
                    f"slide-{slide.index}",
                    f"Slide {slide.index}{hidden}",
                    slide.text,
                    hidden=slide.hidden,
                )
            )
        if slide.notes_text.strip():
            documents.append(
                AuditDocument(
                    f"notes-{slide.index}", f"Speaker notes, slide {slide.index}", slide.notes_text
                )
            )
    comments = [
        f"[slide {c.slide_index or '?'}] {c.author or 'unknown'}: {c.text}"
        for s in deck.slides
        for c in s.comments
    ] + [f"[unattached] {c.author or 'unknown'}: {c.text}" for c in deck.orphan_comments]
    if comments:
        documents.append(AuditDocument("comments", "Reviewer comments", "\n".join(comments)))
    if facts.facts:
        documents.append(
            AuditDocument("facts", "Extracted facts", facts.document(), quotable=False)
        )
    return AuditMaterial(
        persona="vc_due_diligence",
        page_count=pdf.source.page_count if pdf else len(deck.slides),
        documents=tuple(documents),
        focus=(
            "Compare figures, measurement windows and benchmarks in the visible PDF text."
            if pdf
            else "Compare what the slides claim with the speaker notes and comments; look for "
            "numbers that change between slides, short sampling windows and inflated benchmarks."
        ),
    )


_MAX_AXIS_NOTICES: Final = 8


def _axis_notices(deck: Deck) -> list[str]:
    """Show each chart part once, even if the presentation reuses it on other slides."""
    notices: list[str] = []
    seen: set[str] = set()
    for slide in deck.slides:
        if slide.hidden:
            continue
        for ref in slide.charts:
            if ref.data is None or ref.chart_part in seen:
                continue
            seen.add(ref.chart_part)
            for item in ref.data.axis_outliers:
                if len(notices) >= _MAX_AXIS_NOTICES:
                    notices.append(f"Only the first {_MAX_AXIS_NOTICES} axis notices are shown.")
                    return notices
                relation, side = ("below", "minimum") if item.minimum else ("above", "maximum")
                notices.append(
                    f"Slide {slide.index} ({ref.chart_part}) has a cached value of "
                    f"{item.point.raw} ({item.point.xpath}) {relation} the explicit value-axis "
                    f"{side} {item.bound} ({item.xpath}). "
                    "Review the rendered chart and source data."
                )
    return notices


def _coverage(deck: Deck, image_only: list[int]) -> list[str]:
    notices = []
    if image_only:
        notices.append(
            "Image-only slides "
            + ", ".join(map(str, image_only[:20]))
            + " have no readable slide text. Use OCR before relying on the results."
        )
    jumps = []
    for first, second in zip(deck.slides, deck.slides[1:], strict=False):
        left, right = first.printed_number, second.printed_number
        if (
            left
            and right
            and left.source == right.source == "field_cache"
            and right.value > left.value + 1
        ):
            jumps.append(f"slides {first.index}–{second.index} ({left.value} → {right.value})")
    if jumps:
        notices.append(
            "Cached slide-number fields jump at "
            + ", ".join(jumps[:20])
            + ". PowerPoint can recalculate these fields. Check the source version "
            "before assuming that any pages are missing."
        )
    return notices
