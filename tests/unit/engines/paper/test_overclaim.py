"""Overclaims: strong wording about the paper's own results without the support it needs."""

from __future__ import annotations

from hulansiao.core.models import Basis, FindingTag, ImpactTier, TextSpanAnchor, Verdict
from hulansiao.engines.paper_forensics.engine import layout
from hulansiao.engines.paper_forensics.overclaim import (
    GAP_ABLATION,
    GAP_BASELINE,
    GAP_NO_TEST,
    GAP_P_WITHOUT_TEST,
    GAP_PRIORITY,
    GAP_SINGLE_RUN,
    GAP_VARIANCE,
    MAX_FINDINGS,
    Claim,
    Cue,
    find_claims,
    gaps,
    inventory,
    overclaim_findings,
)
from hulansiao.engines.paper_forensics.pdftext import PaperText
from hulansiao_testkit.pdfs import Block, Heading, PaperFactory


def _claims(paper: PaperText) -> list[Claim]:
    parts = layout(paper)
    found = inventory(parts.body, [s.name for s in parts.sections])
    return find_claims(paper, parts.body, found, parts.core_spans)


def test_fixture_overclaims(fixture_paper: PaperText) -> None:
    parts = layout(fixture_paper)
    found = inventory(parts.body, [s.name for s in parts.sections])
    assert not found.baseline
    assert not found.variance
    assert found.single_run is not None
    assert found.p_value is not None
    claims = find_claims(fixture_paper, parts.body, found, parts.core_spans)
    assert [(c.impact, c.confidence) for c in claims] == [
        (ImpactTier.CORE_THESIS, 0.75),
        (ImpactTier.QUANTITATIVE_METRIC, 0.75),
        (ImpactTier.QUANTITATIVE_METRIC, 0.7),
    ]
    abstract = claims[0]
    assert abstract.cues == {Cue.SUPERIORITY, Cue.SIGNIFICANCE}
    assert abstract.missing == (
        GAP_BASELINE,
        GAP_ABLATION,
        GAP_VARIANCE,
        GAP_SINGLE_RUN,
        GAP_P_WITHOUT_TEST,
    )
    findings = overclaim_findings(fixture_paper, claims, found)
    first = findings[0]
    assert first.verdict is Verdict.UNVERIFIED_BOAST
    assert first.basis is Basis.PROBABILISTIC
    assert first.tags == (FindingTag.OVERCLAIM,)
    assert first.title == (
        "Significance and superiority claim on page 1: no baseline, no ablation, no variance, "
        "single run, p-value without test"
    )
    quotes = [a.quote for a in first.evidence if isinstance(a, TextSpanAnchor)]
    assert quotes[0].startswith("SparseGate achieves state-of-the-art accuracy")
    assert "All numbers come from a single training run." in quotes
    assert "The improvement is significant (p < 0.05)." in quotes
    pages = [a.page for a in first.evidence if isinstance(a, TextSpanAnchor)]
    assert pages == [1, 2, 2]
    assert all(f.confidence <= 0.75 for f in findings)


def test_supported_claims_are_not_flagged(make_paper: PaperFactory) -> None:
    paper = make_paper(
        [
            Heading("2 Results"),
            (
                "Our model outperforms the strongest baseline by 2.1 BLEU (paired t-test, "
                "p < 0.01). Results are averaged over five random seeds and reported with "
                "standard deviations. An ablation that removes the gate loses 1.4 BLEU."
            ),
        ]
    )
    assert _claims(paper) == []


def test_negated_cited_and_third_party_statements_are_skipped(make_paper: PaperFactory) -> None:
    paper = make_paper(
        [
            Heading("2 Results"),
            (
                "The difference between our two variants is not significant. "
                "Gated units outperform attention models on tiny corpora [4]. "
                "Transformers are widely called state-of-the-art for translation."
            ),
        ]
    )
    assert _claims(paper) == []


def test_priority_claim_without_related_work(make_paper: PaperFactory) -> None:
    body: list[Block] = [
        Heading("1 Introduction"),
        "We are the first to apply gated units to fictional harbour logs.",
    ]
    (claim,) = _claims(make_paper(body))
    assert claim.cues == {Cue.PRIORITY}
    assert claim.missing == (GAP_PRIORITY,)
    assert claim.confidence == 0.35
    with_related = [*body, Heading("2 Related Work"), "Earlier work studies harbour logs."]
    assert _claims(make_paper(with_related)) == []


def test_hedged_claim_has_lower_confidence(make_paper: PaperFactory) -> None:
    plain = make_paper([Heading("2 Results"), "Our model outperforms all others on 3 corpora."])
    hedged = make_paper([Heading("2 Results"), "Our model may outperform all others on 3 corpora."])
    (strong,) = _claims(plain)
    (weak,) = _claims(hedged)
    assert strong.confidence == 0.7
    assert weak.confidence == 0.6


def test_findings_are_capped(make_paper: PaperFactory) -> None:
    sentences = " ".join(
        f"Our variant {n} outperforms all others on corpus {n}." for n in range(1, 12)
    )
    claims = _claims(make_paper([Heading("2 Results"), sentences]))
    assert len(claims) == MAX_FINDINGS


def test_gaps_for_significance_without_p_values() -> None:
    from hulansiao.engines.paper_forensics.overclaim import Inventory

    found = Inventory(
        baseline=True,
        variance=True,
        multi_run=False,
        single_run=None,
        ablation=True,
        test=False,
        p_value=None,
        related_work=True,
    )
    assert gaps({Cue.SIGNIFICANCE}, found) == [GAP_NO_TEST]
    assert gaps({Cue.SUPERIORITY}, found) == []
    assert gaps({Cue.PRIORITY}, found) == []


def test_p_bounds_alone_do_not_assert_significance(make_paper: PaperFactory) -> None:
    paper = make_paper(
        [
            Heading("2 Results"),
            "Our first sample gave p < .5. Our second sample gave p < 0.05.",
        ]
    )
    assert not _claims(paper)
    assert inventory(layout(paper).body, []).p_value is not None


def test_significance_claim_still_uses_reported_probability(make_paper: PaperFactory) -> None:
    paper = make_paper([Heading("2 Results"), "We observed a significant difference (p < .01)."])
    (claim,) = _claims(paper)
    assert claim.cues == {Cue.SIGNIFICANCE}
    assert GAP_P_WITHOUT_TEST in claim.missing
