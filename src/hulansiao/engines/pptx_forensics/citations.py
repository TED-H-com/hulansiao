"""Check bracketed report citations against a single explicit numbered list.

Matching a label checks the internal link only. Absence is actionable only when
the list is complete, unambiguous and sequential in the available document.
"""

from __future__ import annotations

import re
from typing import Final

from hulansiao.core.models import Basis, EngineId, Finding, ImpactTier, SlideAnchor, Verdict
from hulansiao.core.numbers import normalize_width
from hulansiao.engines.base import make_finding
from hulansiao.engines.citation_labels import numbered_markers
from hulansiao.engines.pptx_forensics.deck import Deck, Paragraph, Slide

CITATION_LIMIT: Final = 64
_MAX_ENTRIES: Final = 512
_HEADING = re.compile(
    r"(?:參考文獻|參考資料|資料來源|引註來源|引用來源|文獻來源|來源清單|references|"
    r"sources|bibliography|works cited)\s*:?",
    re.IGNORECASE,
)
_ENTRY = re.compile(
    r"(?:\[(?P<bracket>[1-9][0-9]{0,2})\]|(?P<plain>[1-9][0-9]{0,2})[.、])\s*(?P<name>.+)"
)
_OTHER = re.compile(
    r"(?:\[|表|圖|章節|附錄|範圍|區間|區段|序號|索引|陣列|矩陣|公式|步驟|頁碼|題號|"
    r"(?:table|fig(?:ure)?|appendix|ci|range|array|index)\.?)\s*(?:[:=]|of|is|為|为)?\s*$",
    re.IGNORECASE,
)
_BRACKETS = str.maketrans("【】", "[]")


def _location(slide: Slide, p: Paragraph) -> SlideAnchor:
    return SlideAnchor(
        slide_index=slide.index,
        part=slide.part,
        xpath=p.xpath,
        quote=p.text,
        printed_number=slide.printed_number.raw if slide.printed_number else None,
    )


def _labels(text: str) -> set[int]:
    labels: set[int] = set()
    for match, values in numbered_markers(text):
        before = text[: match.start()].strip()
        if len(before) < 2 or not any(ch.isalpha() for ch in before) or _OTHER.search(before):
            continue
        if re.match(r"\s*(?:\(|%|[a-zA-Z0-9人件天歲公斤元])", text[match.end() :]):
            continue
        labels.update(n for n in values if n <= _MAX_ENTRIES)
    return labels


def citation_findings(deck: Deck) -> list[Finding]:
    heading = False
    citations: dict[int, SlideAnchor] = {}
    entries: dict[int, SlideAnchor] = {}
    names: dict[int, str] = {}
    collisions: dict[int, SlideAnchor] = {}
    styles: set[str] = set()
    complete = not deck.problems
    for slide in deck.slides:
        if slide.hidden:
            complete = False
            continue
        if heading and (slide.pictures or not slide.text.strip()):
            complete = False
        for block in slide.content_blocks:
            if block.table:
                if heading:
                    complete = False
                continue
            for p in block.paragraphs:
                if not p.text.strip():
                    continue
                if len(p.text) > 1024:
                    if heading:
                        complete = False
                    continue
                text = normalize_width(p.text).strip().translate(_BRACKETS)
                if _HEADING.fullmatch(text):
                    if heading:
                        return []
                    heading = True
                    if slide.pictures:
                        complete = False
                    continue
                if not heading:
                    if "[" in text:
                        for label in sorted(_labels(text)):
                            if label not in citations:
                                citations[label] = _location(slide, p)
                    continue
                match = _ENTRY.fullmatch(text)
                if (
                    not match
                    or len(match["name"]) < 3
                    or not any(c.isalpha() for c in match["name"])
                ):
                    complete = False
                    continue
                # A PDF can flatten several entries into one line. Their
                # boundaries are uncertain, so do not infer a missing label.
                if re.search(r"\[[1-9][0-9]{0,2}\]|\s[1-9][0-9]{0,2}(?:\.\s|、)", match["name"]):
                    complete = False
                    continue
                label = int(match["bracket"] or match["plain"])
                if label > _MAX_ENTRIES:
                    return []
                styles.add("bracket" if match["bracket"] else "plain")
                anchor = _location(slide, p)
                entries.setdefault(label, anchor)
                name = re.sub(r"\s*([,:。.;、])\s*", r"\1", " ".join(match["name"].split()))
                name = re.sub(r"(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])", "", name)
                if names.setdefault(label, name) != name:
                    collisions.setdefault(label, anchor)
    if not heading or not entries or len(styles) != 1:
        return []
    # Gaps may reflect extraction loss or a list that continues in an image.
    complete = complete and len(entries) >= 2 and list(entries) == list(range(1, len(entries) + 1))
    findings: list[Finding] = []
    for label, other in collisions.items():
        findings.append(_link(label, entries[label], other, "duplicate"))
        if len(findings) == CITATION_LIMIT:
            return findings
    # One unresolvable range is one gap, even when it spans many labels.
    # Report gaps before matches so a long bibliography cannot hide one.
    if complete and not collisions:
        missing: dict[SlideAnchor, list[int]] = {}
        for label, claim in citations.items():
            if label not in entries:
                missing.setdefault(claim, []).append(label)
        for claim, labels in missing.items():
            findings.append(
                _link(labels[0], claim, entries[max(entries)], "missing", extra=labels[1:])
            )
            if len(findings) == CITATION_LIMIT:
                return findings
    for label, claim in citations.items():
        if label in entries and label not in collisions:
            findings.append(_link(label, claim, entries[label], "linked"))
        if len(findings) == CITATION_LIMIT:
            break
    return findings


def _link(
    label: int,
    first: SlideAnchor,
    second: SlideAnchor,
    status: str,
    *,
    extra: list[int] | None = None,
) -> Finding:
    if status == "duplicate":
        title = f"Reference [{label}] identifies two different entries"
        detail = "Check which entry a reader should use for this label."
    elif status == "linked":
        title = f"Citation [{label}] has a matching reference label"
        detail = "Only the label was matched. The cited source and its contents were not verified."
    else:
        title = (
            f"Citation [{label}] and {len(extra)} other labels have no matching entries"
            if extra
            else f"Citation [{label}] has no matching entry in the numbered list"
        )
        detail = "Check the numbering against the final listed source and supply the missing entry."
    return make_finding(
        engine=EngineId.PPTX,
        detector="pptx.citations",
        title=title,
        claim_text=first.quote,
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.VERIFIED if status == "linked" else Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.DETERMINISTIC,
        confidence=0.9,
        explanation=f"{title}. {detail}",
        evidence=[first, second],
        claim_anchors=[first],
        trace={
            "operation": "citation_label",
            "label": label,
            "status": status,
            "labels": [label, *(extra or ())],
        },
        key=f"{status}|{label}",
    )
