"""Store status conflicts: operating on one slide, closing or closed on another."""

from __future__ import annotations

from datetime import date

from hulansiao.core.models import Basis, Finding, FindingTag, ImpactTier, Verdict
from hulansiao.engines.pptx_forensics.deck import read_deck
from hulansiao.engines.pptx_forensics.facts import extract_facts
from hulansiao.engines.pptx_forensics.status import STATUS, status_findings
from hulansiao_testkit.decks import SlideSpec, build_deck

OPERATING = SlideSpec("營運現況", body="營運中門市 2 家：松丘本店、河灣店")


def _audit(*specs: SlideSpec) -> list[Finding]:
    deck = read_deck(build_deck(list(specs)))
    facts = extract_facts(deck, today=date(2026, 12, 30))
    return status_findings(deck, facts)


def _stores(status: str) -> SlideSpec:
    return SlideSpec(
        "附錄：門市明細",
        table=(("門市", "狀態"), ("松丘本店", "營運中"), ("河灣店", status)),
    )


def test_store_planned_for_closure_is_counted_in_the_plan() -> None:
    (finding,) = _audit(
        OPERATING,
        SlideSpec("2027 展店計畫", body="2027 年預計新開 4 家門市\n2027 年底門市達 6 家"),
        _stores("預計 2026/03 關閉"),
    )
    assert finding.detector == STATUS
    assert finding.title == (
        "河灣店 is counted as operating on slide 1 but listed as planned for closure on slide 3"
    )
    assert (finding.verdict, finding.basis, finding.confidence) == (
        Verdict.CHERRY_PICKED,
        Basis.DETERMINISTIC,
        0.85,
    )
    assert finding.claim.impact is ImpactTier.QUANTITATIVE_METRIC
    assert finding.tags == (FindingTag.STATUS_CONFLICT,)
    assert finding.trace["operating"] == "2"
    assert finding.trace["openings"] == "4"
    assert finding.trace["planned_total"] == "6"
    assert "equals the 2 stores counted as operating plus 4 new openings" in finding.explanation
    assert len(finding.evidence) == 4


def test_closed_store_counted_as_operating_is_a_contradiction() -> None:
    (finding,) = _audit(OPERATING, _stores("已關閉"))
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.title.endswith("listed as closed on slide 2")
    assert "planned_total" not in finding.trace
    assert finding.explanation.endswith("Ask which stores are operating and which are closing.")


def test_no_conflict_within_one_row_or_without_a_closure() -> None:
    assert not _audit(
        SlideSpec(
            "附錄：門市明細",
            table=(("門市", "狀態", "備註"), ("河灣店", "營運中", "預計 2026/03 關閉")),
        )
    )
    assert not _audit(OPERATING, _stores("營運中"))
