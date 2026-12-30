"""AuditService.audit_outcome / with_llm and service.interrogation.ask."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from hulansiao.core.errors import InputError, NotFoundError, NotReadyError
from hulansiao.core.ports import FixedClock, LLMRequest, LLMResponse
from hulansiao.core.router import Target, route
from hulansiao.service.audit import AuditOutcome, AuditService
from hulansiao.service.interrogation import MAX_QUESTION_CHARS, ask
from hulansiao_testkit.decks import build_deck, numbered

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


@dataclass
class Recording:
    """An LLM that streams a fixed answer and records what it was asked."""

    provider: str = "fake"
    model: str = "fake-1"
    requests: list[LLMRequest] = field(default_factory=list)

    def complete(self, request: LLMRequest) -> LLMResponse:
        raise AssertionError(f"a question is streamed, not completed ({request.max_tokens})")

    def stream(self, request: LLMRequest) -> Iterator[str]:
        self.requests.append(request)
        yield "The deck numbers "
        yield "jump from 15 to 20."


@pytest.fixture(scope="module")
def target(tmp_path_factory: pytest.TempPathFactory) -> Target:
    path = tmp_path_factory.mktemp("deck") / "fixture-deck.pptx"
    path.write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    return route(str(path))


@pytest.fixture(scope="module")
def outcome(target: Target) -> AuditOutcome:
    return AuditService(clock=FixedClock(AT)).audit_outcome(target)


def test_audit_outcome_keeps_the_material_and_audit_target_is_unchanged(
    target: Target, outcome: AuditOutcome
) -> None:
    assert outcome.material is not None
    assert any(document.text.strip() for document in outcome.material.documents)
    report = AuditService(clock=FixedClock(AT)).audit_target(target)
    assert [f.id for f in report.findings] == [f.id for f in outcome.report.findings]
    assert report.score == outcome.report.score


def test_with_llm_is_a_copy_that_uses_the_given_client() -> None:
    service = AuditService(clock=FixedClock(AT), timeout_s=30.0)
    llm = Recording()
    chosen = service.with_llm(llm)
    assert chosen.adapters.llm is llm
    assert service.adapters.llm is None
    assert (chosen.clock, chosen.timeout_s, chosen.limits) == (
        service.clock,
        service.timeout_s,
        service.limits,
    )


def test_ask_streams_the_answer_and_sends_nothing_before_it_is_read(
    outcome: AuditOutcome,
) -> None:
    llm = Recording()
    finding = outcome.report.findings[0]
    pieces = ask(outcome, finding.id, "  Which pages are missing?  ", llm)
    assert llm.requests == []
    assert "".join(pieces) == "The deck numbers jump from 15 to 20."
    (request,) = llm.requests
    prompt = request.messages[0].text
    assert finding.id in prompt
    assert prompt.endswith("The reader asks: Which pages are missing?")


def test_an_unknown_finding_is_not_found(outcome: AuditOutcome) -> None:
    llm = Recording()
    with pytest.raises(NotFoundError) as caught:
        ask(outcome, "pptx.unknown:000000000000", "Why?", llm)
    assert caught.value.http_status == 404
    assert "pptx.unknown" not in caught.value.message
    assert llm.requests == []


def test_a_report_without_material_cannot_be_asked_about(outcome: AuditOutcome) -> None:
    bare = AuditOutcome(outcome.report)
    with pytest.raises(NotReadyError) as caught:
        ask(bare, outcome.report.findings[0].id, "Why?", Recording())
    assert caught.value.http_status == 409


@pytest.mark.parametrize(
    ("question", "message"),
    [
        ("   ", "Ask a question about the finding."),
        ("x" * (MAX_QUESTION_CHARS + 1), f"the limit is {MAX_QUESTION_CHARS}"),
    ],
)
def test_empty_and_over_long_questions_are_refused_before_sending(
    outcome: AuditOutcome, question: str, message: str
) -> None:
    llm = Recording()
    with pytest.raises(InputError, match=message) as caught:
        ask(outcome, outcome.report.findings[0].id, question, llm)
    assert caught.value.http_status == 400
    assert llm.requests == []
