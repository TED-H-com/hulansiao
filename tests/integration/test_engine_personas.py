"""Every engine names a reviewer persona the adversarial stage knows.

An unknown name would not fail an audit: the LLM review would fall back to a generic reviewer
and say so in a notice. This test catches the mismatch before a user sees that notice.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from hulansiao.core.models import StageStatus
from hulansiao.core.ports import LLMRequest, LLMResponse
from hulansiao.engines.adversarial import PERSONAS, STAGE
from hulansiao.service.audit import Adapters, AuditService
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.news import FIXTURE as NEWS_FIXTURE
from hulansiao_testkit.pdfs import FIXTURE_PATH as PAPER_FIXTURE
from hulansiao_testkit.repos import git_available, ozzlewick_repo

GURU_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "guru_25d_office"


@dataclass
class Recorder:
    """An LLM that finds nothing and remembers each system prompt."""

    provider: str = "recorder"
    model: str = "recorder-1"
    systems: list[str] = field(default_factory=list)

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.systems.append(request.system)
        return LLMResponse(
            text='{"issues": []}', provider=self.provider, model=self.model, finish_reason="stop"
        )

    def stream(self, request: LLMRequest) -> Iterator[str]:
        raise AssertionError(f"the review does not stream ({len(request.messages)} messages)")


@pytest.fixture
def deck(tmp_path: Path) -> Path:
    path = tmp_path / "deck.pptx"
    path.write_bytes(build_deck(numbered(4)))
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if not git_available():
        pytest.skip("git is not installed")
    return ozzlewick_repo(tmp_path / "ozzlewick")


@pytest.mark.parametrize(
    ("target", "persona"),
    [
        ("deck", "vc_due_diligence"),
        ("news", "investigative_journalist"),
        ("paper", "peer_reviewer"),
        ("guru", "social_guru_skeptic"),
        ("repo", "code_auditor"),
    ],
)
def test_each_engine_is_reviewed_by_its_own_persona(
    target: str, persona: str, request: pytest.FixtureRequest
) -> None:
    fixed = {"news": NEWS_FIXTURE, "paper": PAPER_FIXTURE, "guru": GURU_FIXTURE}
    path = fixed[target] if target in fixed else request.getfixturevalue(target)
    llm = Recorder()
    report = AuditService(adapters=Adapters(llm=llm)).audit(str(path))
    (stage,) = [record for record in report.stages if record.name == STAGE]
    assert stage.status is StageStatus.RAN
    assert llm.systems
    assert all(system.startswith(f"You are {PERSONAS[persona].title}.") for system in llm.systems)
    assert not any("has no persona named" in notice for notice in report.notices)
