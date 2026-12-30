"""Closed loop through the real entry points, keyless and without leaving this machine.

`python -m hulansiao.mock_upstream` serves every mocked API on a free loopback port, and
`python -m hulansiao check` runs against it with HULANSIAO_MOCK_UPSTREAM. Every call crosses a
real socket through the product's own fetcher (SSRF guard, response cache) and LLM adapter:
scholarly lookups for the paper fixture, Cofacts and the opt-in site searches for the news
fixture, and the adversarial LLM review of both.
"""

from __future__ import annotations

import select
import shutil
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path

import httpx
import pytest

from hulansiao.core.models import (
    AuditReport,
    Basis,
    ExternalSourceAnchor,
    Finding,
    FindingTag,
    ReportLabel,
    StageStatus,
    Verdict,
)
from hulansiao.engines.adversarial import MAX_CONFIDENCE, STAGE
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.news import FIXTURE as NEWS_FIXTURE
from hulansiao_testkit.pdfs import FIXTURE_PATH as PAPER_FIXTURE
from hulansiao_testkit.server import isolated_env

pytestmark = pytest.mark.sockets

BANNER = "hulansiao mock upstream listening on "


@pytest.fixture(scope="module")
def mock_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    workdir = tmp_path_factory.mktemp("mock-upstream")
    with (
        (workdir / "stderr.log").open("w", encoding="utf-8") as stderr,
        subprocess.Popen(
            [sys.executable, "-m", "hulansiao.mock_upstream", "--port", "0"],
            cwd=workdir,
            env=isolated_env(workdir),
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
        ) as process,
    ):
        try:
            assert process.stdout is not None
            ready, _, _ = select.select([process.stdout], [], [], 30)
            line = process.stdout.readline() if ready else ""
            assert line.startswith(BANNER), (workdir / "stderr.log").read_text("utf-8")
            url = line.removeprefix(BANNER).strip()
            assert httpx.get(f"{url}/health", timeout=10).json()["status"] == "ok"
            yield url
        finally:
            process.terminate()
            process.wait(timeout=15)


def check(
    workdir: Path, mock_url: str, target: str, extra: Mapping[str, str], *options: str
) -> AuditReport:
    env = isolated_env(
        workdir, {"HULANSIAO_MOCK_UPSTREAM": mock_url, "HULANSIAO_LLM": "openai", **extra}
    )
    command = ["check", target, "-q", "-f", "json", "-o", "out", *options]
    result = subprocess.run(
        [sys.executable, "-m", "hulansiao", *command],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return AuditReport.model_validate_json(
        (workdir / "out" / "hulan-report.json").read_text("utf-8")
    )


def external_urls(finding: Finding) -> list[str]:
    return [a.url for a in finding.evidence if isinstance(a, ExternalSourceAnchor)]


def assert_reviewed_by_the_llm(report: AuditReport, *, adds_findings: bool) -> None:
    """The review ran over the socket; what it added is probabilistic, capped and floor-free."""
    (stage,) = [record for record in report.stages if record.name == STAGE]
    assert stage.status is StageStatus.RAN, stage.detail
    assert stage.detail.startswith("openai ")
    reviewed = [f for f in report.findings if FindingTag.LLM_FINDING in f.tags]
    for finding in reviewed:
        assert finding.basis is Basis.PROBABILISTIC
        assert finding.confidence <= MAX_CONFIDENCE
        assert all(finding.id not in floor.triggered_by for floor in report.score.floors)
    if adds_findings:
        assert reviewed, report.notices
    else:  # every answer quoted what a deterministic finding already reports
        assert not reviewed
        assert any(
            "dropped: already covered by a deterministic finding" in n for n in report.notices
        )


def test_paper_with_scholarly_lookups_and_an_llm_review(mock_url: str, tmp_path: Path) -> None:
    shutil.copyfile(PAPER_FIXTURE, tmp_path / "paper.pdf")
    report = check(tmp_path, mock_url, "paper.pdf", {})
    assert report.labels == (ReportLabel.HALLUCINATED_CITATIONS,)
    found = {f.detector: f for f in report.findings}
    assert found["paper.reference_existence"].verdict is Verdict.FABRICATED_OR_ANACHRONISM
    assert found["paper.citation_laundering"].verdict is Verdict.CONTRADICTED_BY_SOURCE
    looked_up = [url for f in report.findings for url in external_urls(f)]
    assert looked_up
    assert all(url.startswith(f"{mock_url}/") for url in looked_up)
    assert_reviewed_by_the_llm(report, adds_findings=True)


def test_llm_options_choose_the_review_for_one_run(mock_url: str, tmp_path: Path) -> None:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(3)))
    env = {"HULANSIAO_LLM": "gemini"}
    chosen = check(tmp_path, mock_url, "deck.pptx", env, "--llm", "openai", "--model", "mock-model")
    (stage,) = [record for record in chosen.stages if record.name == STAGE]
    assert stage.status is StageStatus.RAN, stage.detail
    assert stage.detail.startswith("openai mock-model as ")
    off = check(tmp_path, mock_url, "deck.pptx", {}, "--llm", "none")  # HULANSIAO_LLM=openai
    (stage,) = [record for record in off.stages if record.name == STAGE]
    assert stage.status is StageStatus.SKIPPED
    assert stage.detail == "no LLM provider configured"


def test_news_with_fact_checks_and_an_llm_review(mock_url: str, tmp_path: Path) -> None:
    shutil.copyfile(NEWS_FIXTURE, tmp_path / "article.html")
    opt_in = {"COFACTS_APP_ID": "hulansiao-e2e", "HULANSIAO_FACTCHECK_SITES": "tfc,mygopen"}
    report = check(tmp_path, mock_url, "article.html", opt_in)
    (checked,) = [f for f in report.findings if f.detector == "news.fact_check"]
    assert checked.verdict is Verdict.CONTRADICTED_BY_SOURCE
    assert external_urls(checked) == [
        f"{mock_url}/cofacts/article/mk7e2qz0a1b3c",
        f"{mock_url}/tfc/fact-check-reports/wugang-home-storage-subsidy/",
        f"{mock_url}/mygopen/2026/12/wg5000.html",
    ]
    stages = {record.name: record.status for record in report.stages}
    for name in ("news.cofacts", "news.tfc", "news.mygopen"):
        assert stages[name] is StageStatus.RAN
    assert_reviewed_by_the_llm(report, adds_findings=False)
