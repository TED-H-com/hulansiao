"""Keep uncertain OCR excerpts out of the audited text, findings and fact-check requests."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace

from hulansiao.core.models import StageRecord, StageStatus
from hulansiao.core.ports import PageReading
from hulansiao.engines.base import AuditMaterial, EngineResult
from hulansiao.engines.equations import Equation
from hulansiao.engines.proportions import proportion_equations


def _calculations(text: str) -> Iterator[Equation]:
    # Import only when a native scan needs it. No evidence or Finding is ever fabricated
    # for OCR text, even when the detected figures would agree at the printed precision.
    from hulansiao.engines.pptx_forensics.arithmetic import arithmetic_equations

    for line in text.splitlines():
        for *_, equation in arithmetic_equations(line):
            yield equation
        for *_, equation in proportion_equations(line):
            yield equation


def _leads(reading: PageReading) -> Iterator[str]:
    seen: set[str] = set()
    for calculation in _calculations(reading.text):
        formula = calculation.formula
        if formula in seen:
            continue
        seen.add(formula)
        computed = calculation.trace()["computed"]
        yield (
            f"PDF page {reading.page}, unscored OCR lead. If those figures are correct, "
            f"{formula} ≈ {computed}{calculation.unit}. Compare the original page with "
            f"the recognised value {calculation.stated}{calculation.unit}."
        )
        if len(seen) == 3:
            break


@dataclass(frozen=True)
class ScanReview:
    page_count: int
    candidates: tuple[int, ...]
    readings: tuple[PageReading, ...]

    def attach(self, result: EngineResult, persona: str) -> EngineResult:
        if not self.readings:
            detail = (
                f"{len(self.candidates)} PDF page(s) have little or no usable text. "
                "Local OCR is unavailable. Export selectable text or install hulansiao[ocr] "
                "for the native app."
            )
            return replace(
                result,
                stages=(
                    *result.stages,
                    StageRecord(name="pdf.ocr", status=StageStatus.SKIPPED, detail=detail),
                ),
                notices=(*result.notices, detail),
                review_skip_reason="PDF pages require visual confirmation",
            )
        received = [r for r in self.readings if r.text]
        stages = [
            StageRecord(
                name="pdf.ocr",
                status=StageStatus.RAN if received else StageStatus.FAILED,
                detail=f"Local OCR recovered unverified excerpts on {len(received)} of "
                f"{len(self.candidates)} pages without usable selectable text.",
            )
        ]
        notices = [
            stages[0].detail
            + " Check each excerpt against the original PDF. OCR is excluded from scoring, "
            "automated verification, external searches and AI review."
        ]
        for reading in self.readings:
            if not reading.text:
                notices.append(f"PDF page {reading.page}: {reading.note}. Check it manually.")
                continue
            stages.append(
                StageRecord(
                    name=f"pdf.ocr.page.{reading.page}",
                    status=StageStatus.RAN,
                    detail=reading.text,
                )
            )
            note = f", {reading.note}" if reading.note else ""
            notices.append(
                f"Unverified OCR, PDF page {reading.page} (lowest retained line confidence "
                f"{reading.minimum_confidence:.0%}{note}): {reading.text}"
            )
            notices.extend(_leads(reading))
        remaining = self.candidates[len(self.readings) :]
        if remaining:
            notices.append(
                f"OCR page limit reached. {len(remaining)} more pages starting at PDF page "
                f"{remaining[0]} need manual review."
            )
        material = result.material
        if material is None and len(self.candidates) == self.page_count:
            # Preserve the true coverage denominator without exposing guessed source text.
            material = AuditMaterial(persona=persona, documents=(), page_count=self.page_count)
        return replace(
            result,
            notices=(*result.notices, *notices),
            stages=(*result.stages, *stages),
            material=material,
            review_skip_reason="PDF pages require visual confirmation",
        )
