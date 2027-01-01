"""The paper engine from the command line, and over real HTTP against the mock upstream."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette

from hulansiao.core.models import (
    AuditReport,
    EngineId,
    ExternalSourceAnchor,
    ReportLabel,
    Verdict,
)
from hulansiao.core.ports import Clock, FetchResult, FixedClock
from hulansiao.mock_upstream.scholarly import routes
from hulansiao.service.audit import Adapters, AuditService
from hulansiao_testkit.pdfs import (
    AUDIT_TIME,
    FIXTURE_PATH,
    HALLUCINATED_DOI,
    pitch_deck_pdf,
    scholarly_options,
)


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "NO_COLOR": "1",
        "COLUMNS": "120",
        "HULANSIAO_OFFLINE": "1",
        # Never pick up the developer's own ~/.config/hulansiao/.env or audit history.
        "XDG_CONFIG_HOME": str(cwd / ".xdg-config"),
        "XDG_DATA_HOME": str(cwd / ".xdg-data"),
    }
    return subprocess.run(
        [sys.executable, "-m", "hulansiao", "check", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_cli_audits_the_fixture_offline(tmp_path: Path) -> None:
    shutil.copyfile(FIXTURE_PATH, tmp_path / "paper.pdf")
    result = _run("paper.pdf", "-f", "json", "-o", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = AuditReport.model_validate_json((tmp_path / "out" / "hulan-report.json").read_text())
    assert report.engine is EngineId.PAPER
    assert report.findings
    assert {f.detector for f in report.findings} == {"paper.overclaim"}
    assert any(
        notice.startswith("Reference lookups and the citation check were skipped")
        for notice in report.notices
    )
    assert "Hulan Score" in result.stdout


def test_cli_routes_pdf_pitch_deck_by_content(tmp_path: Path) -> None:
    (tmp_path / "report.pdf").write_bytes(pitch_deck_pdf())
    result = _run("report.pdf", "-f", "json", "-o", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = AuditReport.model_validate_json((tmp_path / "out" / "hulan-report.json").read_bytes())
    assert report.engine is EngineId.PPTX
    assert any(finding.detector == "pptx.pagination" for finding in report.findings)


@pytest.mark.parametrize(
    ("mode", "expected"), [("report", EngineId.PPTX), ("paper", EngineId.PAPER)]
)
def test_cli_pdf_mode_overrides_content(tmp_path: Path, mode: str, expected: EngineId) -> None:
    data = FIXTURE_PATH.read_bytes() if mode == "report" else pitch_deck_pdf()
    (tmp_path / "sample.pdf").write_bytes(data)
    result = _run("sample.pdf", "--pdf-mode", mode, "-f", "json", "-o", "out", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = AuditReport.model_validate_json((tmp_path / "out" / "hulan-report.json").read_bytes())
    assert report.engine is expected


@pytest.mark.parametrize(
    ("mode", "message"), [("unknown", "Choose auto, report or paper"), ("paper", "Choose a PDF")]
)
def test_cli_rejects_invalid_pdf_mode(tmp_path: Path, mode: str, message: str) -> None:
    result = _run("A fictional social post.", "--pdf-mode", mode, cwd=tmp_path)
    assert result.returncode == 2, result.stderr
    assert message in " ".join(result.stderr.split())
    assert not (tmp_path / "hulansiao-out").exists()


def test_cli_identifier_offline_exits_with_a_hint(tmp_path: Path) -> None:
    result = _run(HALLUCINATED_DOI, cwd=tmp_path)
    assert result.returncode == 2
    stderr = " ".join(result.stderr.split())
    assert f"doi:{HALLUCINATED_DOI} can only be checked in scholarly indexes" in stderr
    assert "hint: Run without --offline" in stderr


@dataclass
class HttpFetcher:
    """core.ports.Fetcher over plain httpx, for the loopback mock upstream only."""

    clock: Clock
    client: httpx.Client
    urls: list[str] = field(default_factory=list)

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        response = self.client.get(url, params=dict(params or {}), headers=dict(headers or {}))
        self.urls.append(str(response.url))
        return FetchResult(
            str(response.url),
            response.status_code,
            dict(response.headers),
            response.content,
            self.clock.now(),
        )

    def post(
        self,
        url: str,
        *,
        json_body: object,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        response = self.client.post(url, json=json_body, headers=dict(headers or {}))
        self.urls.append(str(response.url))
        return FetchResult(
            str(response.url),
            response.status_code,
            dict(response.headers),
            response.content,
            self.clock.now(),
        )


@contextmanager
def serve(app: Starlette) -> Iterator[str]:
    """Run `app` with uvicorn on an ephemeral loopback port; yield its base URL."""
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="warning", lifespan="off", ws="none", http="h11"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("the mock upstream did not start")
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=15)


@pytest.mark.sockets
def test_fixture_against_the_mock_upstream_over_http() -> None:
    clock = FixedClock(AUDIT_TIME)
    with serve(Starlette(routes=routes())) as base, httpx.Client(timeout=10) as client:
        fetcher = HttpFetcher(clock, client)
        service = AuditService(
            clock=clock,
            options=scholarly_options(base=base),
            adapters=Adapters(fetcher=fetcher),
        )
        report = service.audit(str(FIXTURE_PATH))
    assert report.labels == (ReportLabel.HALLUCINATED_CITATIONS,)
    verdicts = {f.detector: f.verdict for f in report.findings}
    assert verdicts["paper.reference_existence"] is Verdict.FABRICATED_OR_ANACHRONISM
    assert verdicts["paper.citation_laundering"] is Verdict.CONTRADICTED_BY_SOURCE
    assert fetcher.urls
    assert all(url.startswith(base) for url in fetcher.urls)
    anchors = [
        anchor
        for finding in report.findings
        for anchor in finding.evidence
        if isinstance(anchor, ExternalSourceAnchor)
    ]
    assert anchors
    assert all(anchor.url.startswith(base) for anchor in anchors)
