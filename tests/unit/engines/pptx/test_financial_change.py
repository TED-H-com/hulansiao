"""A headline value can have multiple distinct, explicitly priced comparison periods."""

import pytest

from hulansiao.core.models import AuditReport, TextSpanAnchor
from hulansiao.service.audit import AuditService


def _report(text: str) -> AuditReport:
    report = AuditService().audit(text)
    for finding in (*report.verifications, *report.findings):
        assert finding.detector == "social.change"
        (anchor,) = finding.evidence
        assert isinstance(anchor, TextSpanAnchor)
        assert text[anchor.start : anchor.end] == anchor.quote == finding.claim.text
    return report


def test_independent_bases_in_one_reported_figure() -> None:
    first = (
        "Net revenue was NT$120 million, representing a 20% increase from NT$100 million in 2Q25"
    )
    second = " and a 75% increase from NT$80 million in 3Q24"
    report = _report("Update: " + first + second + ".")
    (good,) = report.verifications
    (bad,) = report.findings
    assert good.claim.text == first
    assert bad.claim.text == first + second
    assert bad.trace["computed"] == "50"
    assert good.trace["computed"] == "20"
    (item,) = report.inventory.entries
    assert item.status == "discrepancy"
    assert set(item.finding_ids) == {bad.id, good.id}


@pytest.mark.parametrize(
    "sentence",
    [
        "Sales were $120, a 20% increase from $100.",
        "Revenue stood at 1,500 million, a 50% increase from 1,000 million in Q1 2025.",
        "Gross profit was USD 8.00, a 20% decline from USD 10.00.",
        "Revenue was £1,535.80 billion, representing a 27.98% increase from £1,200 billion.",
    ],
)
def test_financial_comparisons_verified_at_printed_precision(sentence: str) -> None:
    report = _report(sentence)
    assert not report.findings
    assert len(report.verifications) == 1


@pytest.mark.parametrize(
    "sentence",
    [
        "Sales were 120, a 90% increase from 100.",
        "Revenue was $120 million, a 90% increase from $100 billion.",
        "Revenue was US$120, a 90% increase from NT$100.",
        "Adjusted revenue was $120, a 90% increase from $100.",
        "Revenue was $120, a 90% increase from $100 in constant currency.",
        "Revenue was $120, a 90% increase from $0.",
        "Revenue was $120, a 90% increase from 2Q24.",
        "Revenue was $120, profits saw a 90% increase from $100.",
        "Revenue was $120, a 90% increase from $100–110.",
        "Revenue was $120, a 90% increase from $100,00.",
        "Sales were $120, a 20.5% increase from $100.",
    ],
)
def test_ambiguous_bases_and_close_rounding_stay_unresolved(sentence: str) -> None:
    report = _report(sentence)
    assert not report.findings
    assert not report.verifications
