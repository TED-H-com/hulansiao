"""Investment presentation PDFs. Preserve page breaks, printed numbers and text offsets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import islice, pairwise
from typing import ClassVar

from hulansiao.core.errors import InputError, LimitExceededError
from hulansiao.core.models import EvidenceAnchor, Finding, SlideAnchor, TextSpanAnchor
from hulansiao.engines.pdf import PdfPages, page_list
from hulansiao.engines.pptx_forensics.deck import (
    Deck,
    Paragraph,
    PrintedNumber,
    Slide,
    TextBlock,
    printed_page_value,
)

_PITCH = re.compile(
    r"\b(?:pitch\s*deck|investor\s+(?:presentation|deck|briefing|update)|investment\s+"
    r"(?:proposal|presentation|deck)|fundraising\s+deck)\b"
    r"|投資(?:簡報|提案|計畫書|說明會)|募資(?:簡報|計畫|提案)|商業計[畫劃]書|營運計畫書|"
    r"融资路演|商业计划书|投资简报|投資人簡報|法說會",
    re.IGNORECASE,
)
_PLAN = re.compile(r"\b(?:business plan|use of funds)\b", re.IGNORECASE)
_SCHOLARLY = re.compile(
    r"^(?:abstract|摘要)(?:\s*[:.\-–—]|$)"
    r"|^arxiv\s*:",
    re.IGNORECASE,
)
_METRICS = (
    re.compile(
        r"營收|營業額|營業收入|营收|交易額|交易额|\b(?:revenue|sales|GMV|ARR|MRR)\b", re.IGNORECASE
    ),
    re.compile(
        r"毛利|淨利|利潤|獲利|損益|利润|现金流|現金流|\b(?:margin|EBITDA|profit|cash flow)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"估值|募資|融資|融资|增資|出資|股權|資金用途|"
        r"\b(?:valuation|fundraising|funding|equity|series [A-D])\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"門市|門店|加盟|展店|來客數|用戶數|市佔率|\b(?:stores?|users|customers|market share)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"成長|年增|年減|增长|年化|目標|\b(?:growth|target|forecast|year[ -]over[ -]year|YoY)\b",
        re.IGNORECASE,
    ),
)


_ACADEMIC = re.compile(
    r"^(?:(?:[0-9]+[. ]+)?(?:methods|methodology|materials and methods|related work|"
    r"literature review|研究方法|文獻回顧)\b"
    r"|(?:doi\s*:|https?://doi\.org/|keywords?\s*:|關鍵詞[：:]))",
    re.IGNORECASE,
)
_REFERENCES = re.compile(
    r"^(?:[0-9]+[. ]+)?(?:references|bibliography|works cited|參考文獻|参考文献)\b",
    re.IGNORECASE,
)
_REPORT_HEADING = re.compile(
    r"年報|月報|季報|週報|營運|結算|收支|報表|帳單|請款|發票|採購|盤點|績效|"
    r"(?:年度|季度|業務|銷售|財務|營業|進度)報告|"
    r"\b(?:annual|quarterly|monthly|weekly|operations?|operating|business|performance|"
    r"financial|sales) (?:reports?|results?|summar(?:y|ies)|statements?|review|figures|update)\b|"
    r"\b(?:invoices?|receipts?|balance sheet|order book|expense report|reconciliation)\b",
    re.IGNORECASE,
)
# Short portrait summaries can lack a report heading. Look for a rate
# or billing relationship in the measured passage, not just in the title.
_OPERATING_RATE = re.compile(r"(?:率|年度|本[季月期週]|年[增減]|\brates?\b)", re.IGNORECASE)
_BILLING = re.compile(
    r"單價|合計|總額|計費|\b(?:paid|charged?|costs?|fees?|total(?:ed)?|per|each)\b", re.IGNORECASE
)
# Enter each run of digits only once, even when a unit is absent. A PDF
# extractor may flatten an entire column of identifiers into one long line.
_FIGURE = r"(?<![0-9])(?<![0-9][,.])[0-9]++(?:[,.][0-9]++)*+"
_MEASURED = re.compile(
    rf"{_FIGURE}\s*(?:[%％]|家|輛|人|台|位|名|筆|件|冊|間|份|戶|張|個|元|萬|億|小時|盞)"
    rf"|[$£€]\s*[0-9]|\b{_FIGURE}\s+[a-z]{{2,}}\b",
    re.IGNORECASE,
)


def _operating_report(lines: list[str], head: str, *, brief: bool, landscape: bool) -> bool:
    """Keep dated or quantified operational reports out of scholarly lookups."""
    has_heading = _REPORT_HEADING.search(head) is not None
    if not (brief or has_heading):
        return False
    for line in lines:
        if not (has_heading or landscape):
            rate = "%" in line and _OPERATING_RATE.search(line)
            billed = any(c in line for c in "$£€元") and _BILLING.search(line)
            if not (rate or billed):
                continue
        if not _MEASURED.search(line):
            continue
        # A date or page number alone is a weak signal. Look for two
        # quantities in one passage or a distinct amount under a report heading.
        values = [m[0] for m in islice(re.finditer(_FIGURE, line), 2)]
        if len(values) >= 2 or (
            has_heading and values and not re.fullmatch(r"(?:19|20)[0-9]{2}", values[0])
        ):
            return True
    return False


class NoReadableTextError(InputError):
    code: ClassVar[str] = "no_readable_text"


def is_pdf_deck(pages: PdfPages) -> bool:
    """Route explicit pitches and financial slides, retaining scholarly papers by default."""
    lines = [line for page in pages.lines for line in page]
    if pages.encrypted or not lines:
        return False
    head = "\n".join([pages.title or "", *lines[:8]])
    if _PITCH.search(lines[0]) or _PITCH.search(pages.title or ""):
        return True
    if any(_SCHOLARLY.match(line) for line in lines):
        return False
    if _PITCH.search(head) or _PLAN.search(head):
        return True
    if any(_ACADEMIC.match(line.strip()) for line in lines):
        return False
    text = "\n".join(lines)
    if not re.search(r"\d", text):
        return False
    finance = [bool(pattern.search(text)) for pattern in _METRICS]
    brief = len(text) <= 1000 * len(pages.lines)
    landscape = pages.landscape_pages * 2 > len(pages.lines)
    # Real decks can have a references slide. Require several financial signals
    # before overriding that clue, even on a short landscape document.
    financial = any(finance[:3])
    count = sum(finance)
    if (not financial or count < 2) and any(_REFERENCES.match(s) for s in lines):
        return False
    if financial and ((brief and (landscape or count >= 2)) or count >= 3):
        return True
    return _operating_report(lines, head, brief=brief, landscape=landscape)


@dataclass(frozen=True)
class PdfDeck:
    deck: Deck
    source: PdfPages
    offsets: dict[tuple[int, str], int]
    readable_pages: int

    def anchor(self, anchor: EvidenceAnchor) -> EvidenceAnchor:
        """Use physical PDF page and character offsets in the normalized page text."""
        if not isinstance(anchor, SlideAnchor):
            return anchor
        page = anchor.slide_index
        lines = self.source.lines[page - 1]
        start = self.offsets[page, anchor.xpath or ""]
        text = "\n".join(lines)
        quote = anchor.quote
        if not text.startswith(quote, start):
            # A detector may quote only one clause, or truncate with an ellipsis.
            line = text[start:].partition("\n")[0]
            offset = line.find(quote)
            if offset >= 0 and quote:
                start += offset
            else:
                quote = line
        return TextSpanAnchor(
            document=self.source.name, page=page, start=start, end=start + len(quote), quote=quote
        )

    def locate(self, finding: Finding) -> Finding:
        claim = finding.claim.model_copy(
            update={"anchors": tuple(self.anchor(a) for a in finding.claim.anchors)}
        )
        return finding.model_copy(
            update={"claim": claim, "evidence": tuple(self.anchor(a) for a in finding.evidence)}
        )


def read_pdf_deck(pages: PdfPages) -> PdfDeck:
    if pages.encrypted:
        raise InputError(pages.notices[0])
    slides: list[Slide] = []
    offsets: dict[tuple[int, str], int] = {}
    blank: list[int] = []
    inferred = _inferred_edge(pages.lines)
    for index, lines in enumerate(pages.lines, 1):
        blocks: list[TextBlock] = []
        offset = 0
        for position, line in enumerate(lines):
            if len(offsets) >= 50_000:
                raise LimitExceededError("This PDF has more than 50,000 lines of slide text.")
            key = str(position)
            offsets[index, key] = offset
            offset += len(line) + 1
            blocks.append(TextBlock(key, "", None, line, key, paragraphs=(Paragraph(line, key),)))
        number = _number(blocks, inferred)
        slide = Slide(index, f"page:{index}", False, tuple(blocks), printed_number=number)
        if not any(ch.isalpha() for ch in slide.text):
            blank.append(index)
        slides.append(slide)
    if len(blank) == len(slides):
        raise NoReadableTextError(
            "No readable text was found in this PDF.",
            hint="Run OCR or export a PDF with selectable text.",
        )
    notices = [*pages.notices]
    if blank:
        advice = "Check the original pages." if pages.scan else "Run OCR to check them."
        notices.append(f"No readable text on PDF pages {page_list(blank)}. {advice}")
    deck = Deck(
        slides=tuple(slides),
        slide_width=0,
        slide_height=0,
        core={"title": pages.title} if pages.title else {},
        sha256=pages.sha256,
        size=pages.size,
        problems=tuple(notices),
    )
    return PdfDeck(deck, pages, offsets, len(slides) - len(blank))


def _inferred_edge(pages: tuple[tuple[str, ...], ...]) -> int | None:
    """Infer a running page number only from an established sequence at one edge.

    Bare numbers also occur as KPIs. Require an initial sequence matching physical
    positions, or a consistent total. A final jump need not have a following page.
    """
    for edge in (-1, 0):
        candidates = [
            (index, n, page[edge])
            for index, page in enumerate(pages, 1)
            if page and (n := printed_page_value(page[edge])) is not None
        ]
        if len(candidates) < 2 or len(candidates) * 2 < len(pages):
            continue
        if any(b[1] - a[1] < b[0] - a[0] for a, b in pairwise(candidates)):
            continue
        totals = [
            re.search(r"(?:/|of )\s*(\d{1,3})$", line, re.IGNORECASE) for _, _, line in candidates
        ]
        if all(totals) and len({m[1] for m in totals if m}) == 1:
            return edge
        if (
            len(candidates) >= 3
            and all(i == n for i, n, _ in candidates[:3])
            and candidates[-1][1] <= max(2 * len(pages), len(pages) + 5)
        ):
            return edge
    return None


def _number(blocks: list[TextBlock], inferred: int | None) -> PrintedNumber | None:
    for block in blocks[-1:] + blocks[:1]:
        value = printed_page_value(block.text, explicit=True)
        if value is not None:
            return PrintedNumber(value, block.text, block, "static_text")
    if blocks and inferred is not None:
        block = blocks[inferred]
        value = printed_page_value(block.text)
        if value is not None:
            return PrintedNumber(value, block.text, block, "static_text")
    return None
