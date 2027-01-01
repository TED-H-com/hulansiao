"""Checks on the text inside post images: self-labelled demo dashboards and box-stuffed charts.

Badge detection is literal (the picture itself says 示意, Demo, Sample data ...); which KPI a
badge belongs to is decided geometrically from OCR boxes. Box-stuffing (塞格子) is a
heuristic over OCR boxes and is reported as probabilistic.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.numbers import QuantityUnit, parse_quantities
from hulansiao.core.ports import OcrToken
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.social_guru.lexicon import STAFF_ROLE, badge_kind, is_kpi_text
from hulansiao.engines.social_guru.registry import AI_CONTEXT, ToolEntry
from hulansiao.engines.social_guru.view import Picture, PostView, region

BADGE_DETECTOR: Final = "social.demo_badge"
BOX_DETECTOR: Final = "social.box_stuffing"
MIN_STUFFED_BOXES: Final = 4
_BRACKET_BADGE: Final = re.compile(
    r"[(（\[【]\s*(?:示意|示範|範例|樣本|測試資料|假資料|模擬資料|demo|mock|sample|placeholder)\s*"
    r"[)）\]】]",
    re.IGNORECASE,
)
_SEPARATOR: Final = re.compile(r"[:：→=＝]|由|交給|擔任|負責")
_MAX_BOX_ANCHORS: Final = 8


def gap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """Shortest distance between two boxes (0 when they touch or overlap)."""
    dx = max(0, max(a[0], b[0]) - min(a[0] + a[2], b[0] + b[2]))
    dy = max(0, max(a[1], b[1]) - min(a[1] + a[3], b[1] + b[3]))
    return math.hypot(dx, dy)


def _overlap(a0: int, a1: int, b0: int, b1: int) -> float:
    shared = min(a1, b1) - max(a0, b0)
    return max(0.0, shared / max(1, min(a1 - a0, b1 - b0)))


# --------------------------------------------------------------------------- badges


def badge_findings(view: PostView) -> list[Finding]:
    findings: list[Finding] = []
    for picture in view.pictures:
        badges = [t for t in picture.tokens if _badge_text(t.text)]
        kpis = [t for t in picture.tokens if t not in badges and is_kpi_text(t.text)]
        owner = _assign(kpis, badges)
        for badge in badges:
            if badge_kind(badge.text) == "lorem":
                findings.append(_lorem_finding(picture, badge))
                continue
            reach = max(3 * badge.bbox[3], 0.06 * max(picture.width, picture.height))
            near = sorted(
                (k for k in kpis if owner.get(id(k)) is badge and gap(k.bbox, badge.bbox) <= reach),
                key=lambda k: (gap(k.bbox, badge.bbox), k.bbox[1], k.bbox[0]),
            )
            if not near and is_kpi_text(_BRACKET_BADGE.sub(" ", badge.text)):
                near = [badge]  # OCR read the figure and its badge as one token
            if near:
                findings.append(_badge_finding(view, picture, badge, near[:3]))
    return findings


def _badge_text(text: str) -> bool:
    return badge_kind(text) is not None or _BRACKET_BADGE.search(text) is not None


def _label(text: str) -> str:
    """The badge wording: the whole token, or the bracketed part of a longer token."""
    if badge_kind(text) is not None:
        return text
    match = _BRACKET_BADGE.search(text)
    return match.group(0) if match else text


def _assign(kpis: Sequence[OcrToken], badges: Sequence[OcrToken]) -> dict[int, OcrToken]:
    """Each KPI token belongs to its nearest badge, so neighbouring widgets are not mixed."""
    owner: dict[int, OcrToken] = {}
    for kpi in kpis:
        if badges:
            owner[id(kpi)] = min(badges, key=lambda b: (gap(kpi.bbox, b.bbox), b.bbox))
    return owner


def _badge_finding(
    view: PostView, picture: Picture, badge: OcrToken, near: Sequence[OcrToken]
) -> Finding:
    kpi_text = " ".join(t.text for t in sorted(near, key=lambda t: (t.bbox[1], t.bbox[0])))
    label = _label(badge.text)
    repeated = _repeated_in_text(view, near)
    kpi_anchor = region(picture, near)
    regions: list[EvidenceAnchor] = list(dict.fromkeys([region(picture, [badge]), kpi_anchor]))
    score = min([badge.score, *(t.score for t in near)])
    trace = {"badge": label, "kpi": kpi_text, "image": picture.name}
    if repeated is not None:
        anchor, value = repeated
        return make_finding(
            engine=EngineId.SOCIAL,
            detector=BADGE_DETECTOR,
            title=f"Post states a figure its own image labels “{label}”",
            claim_text=truncate(anchor.quote, 300),
            impact=ImpactTier.QUANTITATIVE_METRIC,
            verdict=Verdict.INTERNAL_CONTRADICTION,
            basis=Basis.DETERMINISTIC,
            confidence=min(0.92, score),
            explanation=(
                f"The image {picture.name} labels the figure “{kpi_text}” with “{label}”, "
                "which marks it as illustrative rather than measured, yet the post states the "
                f"same figure ({value}) as a result: “{truncate(anchor.quote, 200)}”. Flag for "
                "human review: ask for the report the figure comes from."
            ),
            evidence=[*regions, anchor],
            claim_anchors=[anchor],
            tags=[FindingTag.SELF_INCRIMINATING_BADGE],
            trace={**trace, "repeated_value": value},
            key=f"{picture.image_id}|{badge.bbox}",
        )
    return make_finding(
        engine=EngineId.SOCIAL,
        detector=BADGE_DETECTOR,
        title=f"Dashboard figure labelled “{label}” in the image",
        claim_text=truncate(kpi_text, 300),
        impact=ImpactTier.QUANTITATIVE_METRIC,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.DETERMINISTIC,
        confidence=min(0.85, score),
        explanation=(
            f"The image {picture.name} shows the figure “{kpi_text}” next to the label "
            f"“{label}”, which marks it as illustrative rather than measured data. The "
            "post gives no source for it. Flag for human review."
        ),
        evidence=regions,
        claim_anchors=[kpi_anchor],
        tags=[FindingTag.SELF_INCRIMINATING_BADGE],
        trace=trace,
        key=f"{picture.image_id}|{badge.bbox}",
    )


def _repeated_in_text(
    view: PostView, near: Sequence[OcrToken]
) -> tuple[TextSpanAnchor, str] | None:
    """A post sentence that states one of the badged figures (same value and kind)."""
    wanted = {
        (q.value, q.unit)
        for token in near
        for q in parse_quantities(token.text)
        if q.unit is QuantityUnit.PERCENT or q.value >= Decimal(10)
    }
    for doc in view.docs:
        for sentence in view.sentences(doc):
            for quantity in parse_quantities(sentence.text):
                if (quantity.value, quantity.unit) in wanted:
                    return view.sentence_span(doc, sentence), quantity.raw
    return None


def _lorem_finding(picture: Picture, token: OcrToken) -> Finding:
    anchor = region(picture, [token])
    return make_finding(
        engine=EngineId.SOCIAL,
        detector=BADGE_DETECTOR,
        title="Placeholder text (lorem ipsum) in a post image",
        claim_text=truncate(token.text, 300),
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.PROBABILISTIC,
        confidence=min(0.7, token.score),
        explanation=(
            f"The image {picture.name} contains lorem ipsum filler text, which design mock-ups "
            "use before real content exists. Flag for human review: the picture may be a "
            "mock-up rather than a screenshot of a working system."
        ),
        evidence=[anchor],
        claim_anchors=[anchor],
        tags=[FindingTag.SELF_INCRIMINATING_BADGE],
        trace={"image": picture.name, "text": token.text},
        key=f"{picture.image_id}|lorem|{token.bbox}",
    )


# --------------------------------------------------------------------------- box-stuffing


@dataclass(frozen=True)
class StaffedBox:
    """A department or job title given to an AI product, in an image or a text line."""

    entry: ToolEntry
    label: str
    anchor: EvidenceAnchor


def staffed_boxes(view: PostView) -> list[StaffedBox]:
    boxes: list[StaffedBox] = []
    for picture in view.pictures:
        context = _image_has_ai_context(view, picture)
        for token in picture.tokens:
            for mention in view.matcher.find(token.text, context=context):
                rest = token.text[: mention.start] + " " + token.text[mention.end :]
                if STAFF_ROLE.search(rest):
                    boxes.append(StaffedBox(mention.entry, token.text, region(picture, [token])))
                    continue
                role = _role_neighbour(picture, token)
                if role is not None:
                    label = f"{role.text} {token.text}"
                    boxes.append(StaffedBox(mention.entry, label, region(picture, [role, token])))
    # In a post about AI staff every line counts; otherwise each line needs its own AI cue.
    line_context = True if _text_has_ai_context(view) else None
    for doc in view.docs:
        offset = 0
        for line in doc.text.splitlines(keepends=True):
            if not _SEPARATOR.search(line) or not STAFF_ROLE.search(line):
                offset += len(line)
                continue
            staffed: set[str] = set()
            for mention in view.matcher.find(line, context=line_context):
                if mention.entry_id in staffed:
                    continue
                rest = line[: mention.start] + " " + line[mention.end :]
                if STAFF_ROLE.search(rest) and _SEPARATOR.search(rest):
                    staffed.add(mention.entry_id)
                    text = line.strip()
                    start = offset + line.index(text)
                    boxes.append(
                        StaffedBox(mention.entry, text, view.span(doc, start, start + len(text)))
                    )
            offset += len(line)
    return boxes


def _image_has_ai_context(view: PostView, picture: Picture) -> bool:
    """Common-word tool names (Make, Cursor, Jules) count in an image with an AI cue."""
    text = "\n".join(t.text for t in picture.tokens)
    plain = {m.entry_id for m in view.matcher.find(text, context=False)}
    return len(plain) >= 2 or AI_CONTEXT.search(text) is not None


def _text_has_ai_context(view: PostView) -> bool:
    """Staffing lines ("客服部：Claude") name common-word tools in a post about AI staff."""
    if view.workforce:
        return True
    text = "\n".join(doc.text for doc in view.docs)
    return len({m.entry_id for m in view.matcher.find(text, context=False)}) >= 2


def _role_neighbour(picture: Picture, token: OcrToken) -> OcrToken | None:
    x, y, w, h = token.bbox
    best: tuple[float, OcrToken] | None = None
    for other in picture.tokens:
        if other is token or not STAFF_ROLE.search(other.text):
            continue
        ox, oy, ow, oh = other.bbox
        size = max(h, oh)
        stacked = (
            _overlap(x, x + w, ox, ox + ow) >= 0.3 and gap(token.bbox, other.bbox) <= 1.5 * size
        )
        same_row = (
            _overlap(y, y + h, oy, oy + oh) >= 0.5 and gap(token.bbox, other.bbox) <= 2 * size
        )
        if stacked or same_row:
            distance = gap(token.bbox, other.bbox)
            if best is None or distance < best[0]:
                best = (distance, other)
    return best[1] if best is not None else None


def box_stuffing_findings(view: PostView) -> list[Finding]:
    boxes = staffed_boxes(view)
    by_tool: dict[str, StaffedBox] = {}
    for box in boxes:
        by_tool.setdefault(box.entry.id, box)
    if len(by_tool) < MIN_STUFFED_BOXES or view.artifacts:
        return []
    chosen = list(by_tool.values())
    # One box can hold several products ("n8n · Make · Zapier"): count and cite it once.
    roles = list(dict.fromkeys((box.label, box.anchor) for box in chosen))
    anchors = list(dict.fromkeys(anchor for _, anchor in roles))[:_MAX_BOX_ANCHORS]
    names = ", ".join(box.entry.name for box in chosen)
    count = len(chosen)
    return [
        make_finding(
            engine=EngineId.SOCIAL,
            detector=BOX_DETECTOR,
            title=f"{len(roles)} org-chart roles filled with {count} AI products",
            claim_text=truncate("; ".join(label for label, _ in roles), 300),
            impact=ImpactTier.SUPPORTING_DETAIL,
            verdict=Verdict.UNVERIFIED_BOAST,
            basis=Basis.PROBABILISTIC,
            confidence=min(0.8, 0.6 + 0.03 * (count - MIN_STUFFED_BOXES)),
            explanation=(
                f"The post gives {len(roles)} departments or job titles to {count} AI products "
                f"({names}). It links no repository, demo, invoice or output that shows what "
                "these tools produce in those roles, so the chart lists product names rather "
                "than demonstrated work. Flag for human review."
            ),
            evidence=anchors,
            claim_anchors=anchors,
            tags=[FindingTag.BOX_STUFFING],
            trace={
                "tools": [box.entry.id for box in chosen],
                "labels": [label for label, _ in roles],
            },
            key="|".join(sorted(by_tool)),
        )
    ]
