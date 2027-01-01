"""Common presentation of checks on arithmetic printed in a document.

Agreement verifies only the equation at its displayed precision. It says nothing about
the source or accuracy of either input. An ambiguous or close result can be excluded by
the detector even when the displayed numbers do not agree exactly.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import Basis, EngineId, EvidenceAnchor, Finding, ImpactTier, Verdict
from hulansiao.engines.base import make_finding

#: Per detector. Keep both the result payload and the work done in a browser bounded.
DECK_EQUATION_LIMIT: Final = 256


def _printed(value: Decimal) -> str:
    text = f"{value:.6f}"
    return text.rstrip("0").rstrip(".")


@dataclass(frozen=True)
class Equation:
    operation: str
    formula: str
    computed: Decimal
    stated: Decimal
    unit: str

    @property
    def agrees(self) -> bool:
        # Don't call every near miss a success merely because it is inside a detector's
        # tolerance for raising a discrepancy. The printed number must round correctly.
        # Products of two large integers may not fit a Decimal quantized to six
        # decimal places. A gap of at least a whole unit is already conclusive.
        if abs(self.computed - self.stated) >= 1:
            return False
        return self.computed.quantize(self.stated, rounding=ROUND_HALF_UP) == self.stated

    def trace(self) -> dict[str, JsonValue]:
        return {
            "operation": self.operation,
            "formula": self.formula,
            "computed": _printed(self.computed),
            "stated": str(self.stated),
            "unit": self.unit,
        }

    def finding(
        self, engine: EngineId, detector: str, quote: str, anchor: EvidenceAnchor
    ) -> Finding:
        right = _printed(self.computed) + self.unit
        title = f"{self.formula} ≈ {right}"
        if self.agrees:
            verdict = Verdict.VERIFIED
            detail = (
                "This confirms the arithmetic at the precision shown. The inputs are unverified."
            )
        else:
            verdict = Verdict.INTERNAL_CONTRADICTION
            title += f", compared with the stated {self.stated}{self.unit}"
            detail = "Check the scope, units and figures in the original statement."
        return make_finding(
            engine=engine,
            detector=detector,
            title=title,
            claim_text=quote,
            impact=ImpactTier.QUANTITATIVE_METRIC,
            verdict=verdict,
            basis=Basis.DETERMINISTIC,
            confidence=0.9,
            explanation=f"{title}. {detail}",
            evidence=[anchor],
            claim_anchors=[anchor],
            trace=self.trace(),
        )
