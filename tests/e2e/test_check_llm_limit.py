"""`hulansiao check --timeout` with an LLM provider that takes the request and never answers:
the time limit ends the request in flight, and the report keeps its deterministic findings."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from hulansiao.core.models import AuditReport, StageStatus
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.llm_server import LoopbackProvider
from hulansiao_testkit.server import isolated_env

pytestmark = [pytest.mark.sockets, pytest.mark.slow]

#: Above the 5 s an LLM request needs to be started, with room for the deterministic checks.
LIMIT_S = 9


def test_the_time_limit_ends_a_request_the_llm_never_answers(tmp_path: Path) -> None:
    (tmp_path / "deck.pptx").write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    command = [sys.executable, "-m", "hulansiao", "check", "deck.pptx", "--llm", "ollama"]
    options = ["--model", "fictional-thinker-1", "--timeout", str(LIMIT_S)]
    with LoopbackProvider() as provider:
        env = isolated_env(tmp_path, {"HULANSIAO_OLLAMA_BASE_URL": provider.url})
        tick = time.monotonic()
        result = subprocess.run(
            [*command, *options, "-q", "-f", "json", "-o", "out"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        took = time.monotonic() - tick
        assert provider.requested.is_set(), "the audit never reached its LLM stage"
        assert provider.hung_up.wait(5), "the provider's connection stayed open"
    assert result.returncode == 0, result.stderr
    assert took < LIMIT_S + 30
    assert "Traceback" not in result.stderr
    report = AuditReport.model_validate_json((tmp_path / "out" / "hulan-report.json").read_text())
    (stage,) = [stage for stage in report.stages if stage.name == "adversarial_llm"]
    assert (stage.status, stage.detail) == (
        StageStatus.FAILED,
        f"stopped at the {LIMIT_S} s time limit",
    )
    assert [finding.detector for finding in report.findings] == ["pptx.pagination"]
