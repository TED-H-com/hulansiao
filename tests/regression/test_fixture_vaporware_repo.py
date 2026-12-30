"""Fixture 3: a vaporware repository and its honest twin, audited through the service.

The vaporware Ozzlewick's README promises an enterprise multi-agent engine. Behind it: stub
orchestrator methods that no entry point reaches, market analysis that returns hard-coded
records, an engine that sleeps and returns a fixed result, a test of a mock, a test that asserts
True, CI that only echoes or ignores test failures, static badges, no licence, no lockfile and
three commits over four days. The honest twin keeps the README sentences and backs them with
working, tested code, so every repository detector must fire on the first and stay silent on
the second.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import pytest

from hulansiao.core.models import (
    AuditReport,
    Basis,
    EvidenceAnchor,
    FileLinesAnchor,
    Finding,
    FindingTag,
    ReportLabel,
    ScoreBand,
    TargetKind,
    Verdict,
    VetoFloorRule,
)
from hulansiao.core.ports import FixedClock
from hulansiao.service.audit import AuditService
from hulansiao_testkit.repos import git, git_available, ozzlewick_repo

pytestmark = pytest.mark.skipif(not git_available(), reason="git is not installed")

CLOCK: Final = FixedClock(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
CI: Final = ".github/workflows/ci.yml"
ORCHESTRATOR: Final = "ozzlewick/agents/orchestrator.py"
TITLE: Final = "Ozzlewick: Enterprise Multi-Agent Engine"

UNBACKED: Final = Verdict.UNVERIFIED_BOAST
FABRICATED: Final = Verdict.FABRICATED_OR_ANACHRONISM
VERIFIED: Final = Verdict.VERIFIED

#: (detector, verdict, first evidence anchor) of every finding on the vaporware Ozzlewick.
VAPORWARE_FINDINGS: Final = [
    ("repo.claims.readme", FABRICATED, "README.md:11"),
    ("repo.claims.readme", UNBACKED, "README.md:1"),
    ("repo.claims.readme", UNBACKED, "README.md:6-7"),
    ("repo.claims.readme", UNBACKED, "README.md:12"),
    ("repo.claims.vaporware", UNBACKED, "README.md:1"),
    ("repo.claims.badge", UNBACKED, "README.md:3"),
    ("repo.claims.badge", UNBACKED, "README.md:4"),
    ("repo.code.stub", UNBACKED, f"{ORCHESTRATOR}:8-9"),
    ("repo.code.stub", UNBACKED, f"{ORCHESTRATOR}:11-12"),
    ("repo.code.fake_data", UNBACKED, "ozzlewick/market.py:4"),
    ("repo.code.simulated_work", UNBACKED, "ozzlewick/engine.py:7-10"),
    ("repo.tests.mocked_unit", UNBACKED, "tests/test_engine.py:6"),
    ("repo.tests.constant_assertion", UNBACKED, "tests/test_engine.py:12"),
    ("repo.reach.dead_module", UNBACKED, f"{ORCHESTRATOR}:4"),
    ("repo.ci.echo_only", UNBACKED, f"{CI}:6"),
    ("repo.ci.ignored_tests", UNBACKED, f"{CI}:21"),
    ("repo.hygiene.licence", UNBACKED, "text_span"),
    ("repo.hygiene.lockfile", UNBACKED, "pyproject.toml:7"),
    ("repo.hygiene.history", UNBACKED, "text_span"),
    ("repo.hygiene.ci", VERIFIED, f"{CI}:1"),
    ("repo.hygiene.readme", VERIFIED, "README.md:15"),
    ("repo.hygiene.tests", VERIFIED, "tests/test_engine.py:7"),
]
#: The same for the honest twin: everything the README says is matched to working code.
HONEST_FINDINGS: Final = [
    ("repo.claims.readme", VERIFIED, "README.md:1"),
    ("repo.claims.readme", VERIFIED, "README.md:6-7"),
    ("repo.claims.readme", VERIFIED, "README.md:11"),
    ("repo.ci.tests", VERIFIED, f"{CI}:12"),
    ("repo.hygiene.licence", VERIFIED, "LICENSE:1"),
    ("repo.hygiene.lockfile", VERIFIED, "uv.lock:1"),
    ("repo.hygiene.history", VERIFIED, "text_span"),
    ("repo.hygiene.ci", VERIFIED, f"{CI}:1"),
    ("repo.hygiene.readme", VERIFIED, "README.md:15"),
    ("repo.hygiene.tests", VERIFIED, "tests/test_engine.py:6"),
]
#: Tags that describe a problem; none may appear on the honest twin.
PROBLEM_TAGS: Final = frozenset(
    {
        FindingTag.CAPABILITY_MISMATCH,
        FindingTag.SELF_INCRIMINATING_BADGE,
        FindingTag.STUB_CODE,
        FindingTag.FAKE_DATA,
        FindingTag.SIMULATED_WORK,
        FindingTag.DEAD_MODULE,
        FindingTag.NOOP_HANDLER,
        FindingTag.MOCKED_UNIT_UNDER_TEST,
        FindingTag.DUMMY_CI,
        FindingTag.VAPORWARE,
    }
)
#: Words that would accuse or attribute intent instead of describing the evidence.
_ACCUSING: Final = re.compile(
    r"\b(fraud\w*|scam\w*|lying|liars?|cheat\w*|deceiv\w*|decept\w*|dishonest\w*|"
    r"fake[sd]?|bogus|sham|intentional\w*|deliberate\w*|on purpose)\b",
    re.IGNORECASE,
)

type Audited = tuple[Path, AuditReport]


@pytest.fixture(scope="module")
def vaporware(tmp_path_factory: pytest.TempPathFactory) -> Audited:
    root = ozzlewick_repo(tmp_path_factory.mktemp("vaporware") / "ozzlewick")
    return root, AuditService(clock=CLOCK).audit(str(root))


@pytest.fixture(scope="module")
def honest(tmp_path_factory: pytest.TempPathFactory) -> Audited:
    root = ozzlewick_repo(tmp_path_factory.mktemp("honest") / "ozzlewick", honest=True)
    return root, AuditService(clock=CLOCK).audit(str(root))


def _where(anchor: EvidenceAnchor) -> str:
    if not isinstance(anchor, FileLinesAnchor):
        return anchor.kind
    if anchor.line_start == anchor.line_end:
        return f"{anchor.path}:{anchor.line_start}"
    return f"{anchor.path}:{anchor.line_start}-{anchor.line_end}"


def _summary(findings: Iterable[Finding]) -> list[tuple[str, Verdict, str]]:
    return sorted((f.detector, f.verdict, _where(f.evidence[0])) for f in findings)


def _spans(anchors: Iterable[EvidenceAnchor]) -> list[tuple[str, int, int]]:
    return [(a.path, a.line_start, a.line_end) for a in anchors if isinstance(a, FileLinesAnchor)]


def _fabricated(report: AuditReport) -> Finding:
    [finding] = [f for f in report.findings if f.verdict is FABRICATED]
    return finding


def test_every_vaporware_detector_fires_on_its_lines(vaporware: Audited) -> None:
    _, report = vaporware
    assert report.target.kind is TargetKind.REPO
    assert report.title == TITLE
    assert _summary(report.findings) == sorted(VAPORWARE_FINDINGS)


def test_vaporware_report_is_labelled_and_held_at_the_fabrication_floor(
    vaporware: Audited,
) -> None:
    _, report = vaporware
    assert report.labels == (ReportLabel.VAPORWARE,)
    [floor] = report.score.floors
    assert floor.rule is VetoFloorRule.FABRICATION_FLOOR
    assert floor.triggered_by == (_fabricated(report).id,)
    assert report.score.raw < floor.floor == report.score.value == 70.0
    assert report.score.band is ScoreBand.HYPE


def test_the_fabricated_claim_is_the_stub_the_readme_names(vaporware: Audited) -> None:
    _, report = vaporware
    finding = _fabricated(report)
    assert finding.title == "README credits Orchestrator.dispatch(), which is not implemented"
    assert (finding.basis, finding.confidence) == (Basis.DETERMINISTIC, 0.9)
    assert _spans(finding.claim.anchors) == [("README.md", 11, 11)]
    assert (ORCHESTRATOR, 8, 9) in _spans(finding.evidence)
    assert {FindingTag.CAPABILITY_MISMATCH, FindingTag.STUB_CODE} <= set(finding.tags)


def test_the_vaporware_summary_cites_both_headline_claims(vaporware: Audited) -> None:
    _, report = vaporware
    [summary] = [f for f in report.findings if f.detector == "repo.claims.vaporware"]
    assert FindingTag.VAPORWARE in summary.tags
    assert (summary.basis, summary.confidence) == (Basis.PROBABILISTIC, 0.8)
    assert _spans(summary.evidence)[:2] == [("README.md", 1, 1), ("README.md", 6, 7)]
    assert summary.explanation.startswith(
        "As of 2026-12-30, none of the 2 headline claims checked in README.md is backed by "
        "working code:"
    )
    assert "None of the 2 feature claims checked is backed either." in summary.explanation


def test_heuristic_findings_cannot_confirm_or_trigger_a_floor(vaporware: Audited) -> None:
    _, report = vaporware
    probabilistic = [f for f in report.findings if f.basis is Basis.PROBABILISTIC]
    assert {f.detector for f in probabilistic} == {
        "repo.claims.readme",
        "repo.claims.vaporware",
        "repo.reach.dead_module",
    }
    assert all(f.confidence <= 0.85 for f in probabilistic)
    triggering = {i for floor in report.score.floors for i in floor.triggered_by}
    assert not triggering & {f.id for f in probabilistic}


def test_wording_describes_evidence_and_asks_for_review(vaporware: Audited) -> None:
    _, report = vaporware
    for finding in report.findings:
        text = " ".join((finding.title, finding.claim.text, finding.explanation))
        assert _ACCUSING.search(text) is None, (finding.detector, text)
        if finding.verdict is not VERIFIED and not finding.detector.startswith("repo.hygiene."):
            assert "for human review" in finding.explanation, finding.detector


def test_file_anchors_quote_the_committed_lines(vaporware: Audited, honest: Audited) -> None:
    for root, report in (vaporware, honest):
        head = git(root, "rev-parse", "HEAD")
        for finding in report.findings:
            for anchor in (*finding.evidence, *finding.claim.anchors):
                if not isinstance(anchor, FileLinesAnchor):
                    continue
                lines = (root / anchor.path).read_text(encoding="utf-8").splitlines()
                assert anchor.line_end <= len(lines), (finding.detector, anchor)
                quoted = "\n".join(lines[anchor.line_start - 1 : anchor.line_end]).strip()
                assert anchor.quote is not None
                assert anchor.quote.removesuffix("…").rstrip() in quoted, (finding.detector, anchor)
                assert anchor.commit == head, (finding.detector, anchor)


def test_the_honest_twin_has_no_label_floor_or_problem(honest: Audited) -> None:
    _, report = honest
    assert report.title == TITLE
    assert _summary(report.findings) == sorted(HONEST_FINDINGS)
    assert report.labels == ()
    assert not report.score.floors
    assert (report.score.value, report.score.band) == (0.0, ScoreBand.SOLID)
    assert not {tag for f in report.findings for tag in f.tags} & PROBLEM_TAGS


def test_the_twins_differ_in_code_not_in_what_the_readme_says(
    vaporware: Audited, honest: Audited
) -> None:
    readmes = [(root / "README.md").read_text(encoding="utf-8") for root, _ in (vaporware, honest)]
    pairs = zip(readmes[0].splitlines(), readmes[1].splitlines(), strict=True)
    assert [n for n, (a, b) in enumerate(pairs, 1) if a != b] == [3, 4]

    def claims(report: AuditReport) -> dict[str, Verdict]:
        return {
            _where(f.evidence[0]): f.verdict
            for f in report.findings
            if f.detector == "repo.claims.readme"
        }

    assert claims(vaporware[1]) == {
        "README.md:1": UNBACKED,
        "README.md:6-7": UNBACKED,
        "README.md:11": FABRICATED,
        "README.md:12": UNBACKED,
    }
    assert claims(honest[1]) == {
        "README.md:1": VERIFIED,
        "README.md:6-7": VERIFIED,
        "README.md:11": VERIFIED,
    }
