"""Compare a monthly revenue target with the store model named in the same table row."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

from hulansiao.core.models import (
    Basis,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    SlideAnchor,
    Verdict,
)
from hulansiao.core.numbers import normalize_width
from hulansiao.engines.base import make_finding
from hulansiao.engines.pptx_forensics.deck import Deck, Slide
from hulansiao.engines.pptx_forensics.facts import decimal_text, plain_number, rounded
from hulansiao.engines.pptx_forensics.lexicon import Cue, has_cue

# Only compare explicit monthly amounts expressed in the same unit. Avoid reading
# the first endpoint of a range or a foreign currency as a complete figure.
_AMOUNT = r"(?P<amount>[0-9]{1,9}(?:\.[0-9]{1,4})?)\s*萬(?:元)?"
_MONTHLY = re.compile(r"月(?:平均|均)?營收\s*(?:約為?|為)?\s*" + _AMOUNT + r"(?=\s*(?:$|[;,。]))")
_STORE = re.compile(r"([\w &.-]{2,40})\|([\w &.-]{1,40})")
_HEADER = re.compile(r"(?:門店|門市|店名|分店) (?:經營|營運)?模式 月營收目標")
_TARGET = re.compile(r"(?P<store>\S{1,32}) (?P<model>[\w &.-]{2,60}?)\s*模式 " + _AMOUNT)


@dataclass(frozen=True)
class _Figure:
    name: str
    amount: Decimal
    row: SlideAnchor
    heading: SlideAnchor


def _key(name: str) -> str:
    return "".join(name.casefold().split()).removesuffix("店")


def _lines(slide: Slide) -> Iterator[SlideAnchor]:
    for block in slide.content_blocks:
        if block.table:
            for index, row in enumerate(block.table.rows):
                if row:
                    yield SlideAnchor(
                        slide_index=slide.index,
                        part=slide.part,
                        xpath=row[0].xpath.rsplit("/", 1)[0],
                        quote=block.table.row_text(index),
                    )
        else:
            for p in block.paragraphs:
                if p.text.strip():
                    yield SlideAnchor(
                        slide_index=slide.index,
                        part=slide.part,
                        xpath=p.xpath,
                        quote=p.text,
                    )


def _figures(deck: Deck) -> tuple[dict[str, _Figure], list[tuple[str, _Figure]]]:
    refs: dict[str, _Figure] = {}
    targets: list[tuple[str, _Figure]] = []
    seen: set[str] = set()
    ambiguous: set[str] = set()
    for slide in deck.slides:
        if slide.hidden:
            continue
        planned = has_cue(slide.title, Cue.TARGET)
        heading: SlideAnchor | None = None
        store: tuple[str, str, SlideAnchor] | None = None
        distance = 0
        for line in _lines(slide):
            text = normalize_width(line.quote).strip()
            flat = " ".join(text.replace("|", " ").split())
            if _HEADER.fullmatch(flat):
                heading, store = line, None
                continue
            if heading:
                target = _TARGET.fullmatch(flat)
                if target:
                    figure = _Figure(target["store"], Decimal(target["amount"]), line, heading)
                    targets.append((_key(target["model"]), figure))
                # A table can contain rows with no cited model.
                if not re.search(r"\d\s*萬(?:元)?$", flat):
                    heading = None
                continue
            if planned:
                continue
            if "|" in text:
                name = _STORE.fullmatch(text)
                store = (name[1], name[2], line) if name else None
                if name:
                    aliases = {_key(name[1]), _key(name[1] + name[2])}
                    ambiguous.update(aliases & seen)
                    seen.update(aliases)
                distance = 0
            elif store and distance < 3:
                distance += 1
                if has_cue(text, Cue.TARGET) or re.search(
                    r"試算|損益兩平|假設|預算|預測|分店$|門市$|門店$", text
                ):
                    store = None
                    continue
                monthly = _MONTHLY.match(text)
                if monthly:
                    brand, branch, label = store
                    ref = _Figure(label.quote, Decimal(monthly["amount"]), line, label)
                    for alias in {_key(brand), _key(brand + branch)}:
                        # A brand can describe several branches. Never pick one by order.
                        refs[alias] = ref
                    store = None
    for alias in ambiguous:
        refs.pop(alias, None)
    return refs, targets


def model_findings(deck: Deck, *, detector: str, threshold: Decimal) -> list[Finding]:
    refs, targets = _figures(deck)
    findings = []
    for model, target in targets:
        ref = refs.get(model)
        if ref is None or ref.amount <= 0 or ref.row.slide_index == target.row.slide_index:
            continue
        ratio = target.amount / ref.amount
        if ratio < threshold:
            continue
        times = plain_number(ratio)
        index = target.row.slide_index
        findings.append(
            make_finding(
                engine=EngineId.PPTX,
                detector=detector,
                title=f"Slide {index} sets {target.name} a monthly revenue target of {times}x "
                f"the cited store's revenue",
                claim_text=target.row.quote,
                impact=ImpactTier.QUANTITATIVE_METRIC,
                verdict=Verdict.UNVERIFIED_BOAST,
                basis=Basis.DETERMINISTIC,
                confidence=0.8,
                explanation=(
                    f"The target row names the operating model of {ref.name} on slide "
                    f"{ref.row.slide_index}. The monthly target is {target.amount} 萬 compared "
                    f"with {ref.amount} 萬 for the reference store ({times}x). Locations "
                    "may perform differently. Check expected volume, prices and capacity."
                ),
                evidence=[target.row, target.heading, ref.heading, ref.row],
                claim_anchors=[target.row],
                tags=[FindingTag.BENCHMARK_INFLATION],
                trace={
                    "metric": "revenue",
                    "target": decimal_text(target.amount * 10000),
                    "reference": decimal_text(ref.amount * 10000),
                    "ratio": float(rounded(ratio, 2)),
                },
                key=f"model|{index}|{target.row.xpath}|{model}",
            )
        )
    return findings
