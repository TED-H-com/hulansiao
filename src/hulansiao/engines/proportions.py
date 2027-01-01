"""Recompute percentages printed immediately after an explicit part and whole.

Only unambiguous count syntax is eligible. A bare slash might be a date or score.
Keep the original offsets even when the claim uses fullwidth digits or punctuation.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from hulansiao.core.models import Basis, EngineId, EvidenceAnchor, Finding, ImpactTier, Verdict
from hulansiao.core.numbers import normalize_width
from hulansiao.engines.base import make_finding
from hulansiao.engines.equations import DECK_EQUATION_LIMIT, Equation

MAX_FINDINGS: Final = 5
TOLERANCE_POINTS: Final = 1
_COUNT = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3}|[0-9]{1,12})"
_SHARE = re.compile(
    rf"""
    (?<![a-z0-9./+~<>≤≥±–—-])
    (?:
        (?P<part>{_COUNT})[ ]+(?:out[ ]+)?of[ ]+(?P<whole>{_COUNT})
        (?:[ ]+(?:participants|respondents|patients|people|users|customers|stores|
                    cases|samples|trials|tests|students|employees|votes))?
      | (?P<total>{_COUNT})[ ]*(?P<unit>[人名位家間店件筆例份票次個])
        [ ]*(?:中|(?:,[ ]*)?其中)[ ]*(?:有[ ]*)?(?P<subset>{_COUNT})[ ]*(?P=unit)
    )
    [ ]*\([ ]*(?:[占佔][ ]*)?(?P<percent>[0-9]{{1,3}}(?:\.[0-9]{{1,6}})?)[ ]*%[ ]*\)
    """,
    re.IGNORECASE | re.ASCII | re.VERBOSE,
)
# A percentage may describe a reweighted or smaller population than the counts.
_QUALIFIED = re.compile(
    r"\b(?:(?:re|post)?weight(?:s|ed|ing)?|adjusted|standardi[sz]ed|normali[sz]ed|"
    r"estimated|CI|confidence interval|valid|eligible|effective|subset|subsample|"
    r"exclud(?:e[ds]?|ing)|exclusions?|non[- ]?missing|complete cases|respondents only)\b|"
    r"加權|加权|校正|調整|调整|估計|估计|信賴區間|置信区间|有效|排除|扣除|剔除|子集|符合資格",
    re.IGNORECASE | re.ASCII,
)
# A movement can be the parenthetical percentage in "grew in 3 of 5 stores (18%)".
_CHANGE = re.compile(
    r"\b(?:grew|growth|grown|grows?|rose|ris(?:e[sn]?|ing)|fell|falls?|fallen|"
    r"increas(?:e[ds]?|ing)|decreas(?:e[ds]?|ing)|declin(?:e[ds]?|ing)|"
    r"gain(?:s|ed)?|loss(?:es)?|drop(?:s|ped)?|chang(?:e[ds]?|ing)|reduction|"
    r"reduced|shrank|up|down|YoY|MoM)\b|成長|增長|增长|增加|減少|减少|上升|下降|"
    r"增幅|降幅|漲幅|跌幅|年增|年減",
    re.IGNORECASE | re.ASCII,
)
_ORDINAL = re.compile(
    r"\b(?:page|slide|rank|question|step|item|phase|stage|week|month|day|hour|year|"
    r"quarter|table|figure|fig\.?|tier|round|cohort|arm|trial|test|case|sample|"
    r"group|part|batch|chapter|section|position|session|visit|participant|episode|"
    r"version|level|cycle|iteration|wave|unit)(?:\s*(?:no\.?|#|:))?$",
    re.IGNORECASE | re.ASCII,
)
_PREFIX = re.compile(
    r"(?:\b(?:about|around|nearly|over|under|roughly|approximately|approx\.?|at least|"
    r"at most|more than|less than|fewer than|up to)|"
    r"約|约|超過|超过|至少|最多|逾|近|第|[+~<>≤≥±–—/-]|[0-9][ ]*(?:to|and|or|,|&|至|到)?)$",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True)
class ProportionSource:
    """One continuous text and its native evidence locator, optionally offset in a document."""

    text: str
    anchor: Callable[[int, int], EvidenceAnchor]
    offset: int = 0


def proportion_equations(raw: str) -> Iterator[tuple[int, int, int, int, Equation]]:
    """Parse explicit counts and shares without classifying the source."""
    if "%" not in raw and "％" not in raw:
        return
    text = normalize_width(raw)
    for match in _SHARE.finditer(text):
        start, end = match.span()
        if end - start > 200:
            continue
        left = max(0, start - 100)
        prefix = text[left:start].rstrip()
        if _PREFIX.search(prefix) or _ORDINAL.search(prefix):
            continue
        if _QUALIFIED.search(text, left, end + 100):
            continue
        before = re.split(r"[.!?;。；\n]", prefix)[-1]
        after = re.split(r"[.!?;。；\n]", text[end : end + 100], maxsplit=1)[0]
        if _CHANGE.search(before) or _CHANGE.search(after):
            continue
        part = int((match["part"] or match["subset"]).replace(",", ""))
        whole = int((match["whole"] or match["total"]).replace(",", ""))
        stated = Decimal(match["percent"])
        if whole == 0 or part > whole or stated > 100:
            continue
        computed = Decimal(100 * part) / whole
        equation = Equation("proportion", f"{part} ÷ {whole} × 100", computed, stated, "%")
        yield start, end, part, whole, equation


def proportion_findings(
    engine: EngineId, sources: Iterable[ProportionSource], *, include_verified: bool = False
) -> list[Finding]:
    """Report each distinct equation once, including across repeated captions."""
    limit = DECK_EQUATION_LIMIT if include_verified else MAX_FINDINGS
    findings: list[Finding] = []
    seen: set[tuple[int, int, Decimal]] = set()
    for source in sources:
        for start, end, part, whole, equation in proportion_equations(source.text):
            computed, stated = equation.computed, equation.stated
            key = (part, whole, stated)
            if key in seen:
                continue
            if abs(computed - stated) <= TOLERANCE_POINTS:
                if not include_verified or not equation.agrees:
                    continue
                seen.add(key)
                findings.append(
                    equation.finding(
                        engine,
                        f"{engine.name.lower()}.proportion",
                        source.text[start:end],
                        source.anchor(source.offset + start, source.offset + end),
                    )
                )
                if len(seen) == limit:
                    return findings
                continue
            seen.add(key)
            anchor = source.anchor(source.offset + start, source.offset + end)
            percent = f"{computed:.4f}".rstrip("0").rstrip(".")
            at_limit = len(seen) == limit
            limit_note = (
                f" The proportion check stopped at {limit} distinct discrepancies."
                if at_limit and not include_verified
                else ""
            )
            findings.append(
                make_finding(
                    engine=engine,
                    detector=f"{engine.name.lower()}.proportion",
                    title=f"{part} of {whole} gives {percent}%, compared with the stated {stated}%",
                    claim_text=source.text[start:end],
                    impact=ImpactTier.QUANTITATIVE_METRIC,
                    verdict=Verdict.INTERNAL_CONTRADICTION,
                    basis=Basis.DETERMINISTIC,
                    confidence=0.9,
                    explanation=(
                        f"The stated counts give {part} ÷ {whole} × 100 ≈ {percent}%. "
                        f"The accompanying {stated}% differs by more than one percentage point. "
                        "Check whether the percentage uses weights or a different denominator."
                        f"{limit_note}"
                    ),
                    evidence=[anchor],
                    claim_anchors=[anchor],
                    trace={
                        **equation.trace(),
                        "numerator": part,
                        "denominator": whole,
                        "stated_percent": str(stated),
                        "computed_percent": percent,
                        "tolerance_points": TOLERANCE_POINTS,
                        "limit_reached": at_limit,
                    },
                    key=f"{part}/{whole}/{stated.normalize()}",
                )
            )
            if at_limit:
                return findings
    return findings
