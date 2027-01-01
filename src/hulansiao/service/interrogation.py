"""Questions about one finding of a finished audit, answered by an LLM from the material the
audit's engine prepared (engines.adversarial.interrogate).

The material is held only by the AuditOutcome the caller keeps; a report read back from the
history has none, so its findings cannot be asked about without auditing the target again.

An answer streams for as long as the provider writes. Its reader reads the pieces inside
`stoppable(stop)`, so that cancelling `stop` also ends a wait for the provider in flight.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

from hulansiao.core.errors import InputError, NotFoundError, NotReadyError
from hulansiao.core.models import Finding
from hulansiao.core.ports import CancelToken, LLMClient
from hulansiao.engines import adversarial
from hulansiao.engines.base import AuditMaterial
from hulansiao.net.deadline import attempt_deadline
from hulansiao.service.audit import AuditOutcome
from hulansiao.service.evidence_tools import EvidenceResult, call_tool

MAX_QUESTION_CHARS: Final = adversarial.MAX_QUESTION_CHARS
RUN_AGAIN: Final = "Run the audit again to ask about its findings."


class NoLLMError(InputError):
    """No LLM can answer: the server has no provider and the request brought no key."""

    code = "no_llm"
    http_status = 409


def ask(outcome: AuditOutcome, finding_id: str, question: str, llm: LLMClient) -> Iterator[str]:
    """The answer's text as the LLM streams it; nothing is sent before the first piece is
    asked for. The answer is probabilistic and needs human review.

    Raises NotFoundError for a finding the report does not have, NotReadyError when the engine
    kept no material, and InputError for an empty or over-long question.
    """
    finding, material = _resolve(outcome, finding_id)
    return adversarial.interrogate(finding, question, material, llm)


def _resolve(outcome: AuditOutcome, finding_id: str) -> tuple[Finding, AuditMaterial]:
    finding = next((f for f in outcome.report.findings if f.id == finding_id), None)
    if finding is None:
        raise NotFoundError(
            "this report has no finding with that id",
            hint="Open the report again and ask from one of its finding cards.",
        )
    if outcome.material is None:
        raise NotReadyError(
            f"the {outcome.report.engine.value} engine keeps no material to answer questions from",
            hint="Read the finding's evidence anchors instead.",
        )
    return finding, outcome.material


def follow_up(
    outcome: AuditOutcome,
    finding_id: str,
    question: str,
    llm: LLMClient,
    *,
    history: tuple[tuple[str, str], ...] = (),
    tools: bool = False,
) -> Iterator[str | EvidenceResult]:
    """Validate before opening SSE. Both network calls run lazily inside the answer slot."""
    if not tools and not history:
        return ask(outcome, finding_id, question, llm)
    finding, material = _resolve(outcome, finding_id)
    asked = adversarial.checked_question(question)

    def stream() -> Iterator[str | EvidenceResult]:
        previous = [{"question": question, "answer": answer} for question, answer in history]
        lookup = None
        if tools:
            result = call_tool(finding, material, asked, llm)
            lookup = result.payload()
            yield result
        context = json.dumps({"previous": previous, "lookup": lookup}, ensure_ascii=False)
        yield from adversarial.interrogate(finding, asked, material, llm, context=context)

    return stream()


@contextmanager
def stoppable(stop: CancelToken) -> Iterator[None]:
    """Read an answer's pieces inside this block (on one thread) to have `stop` end a wait for
    the provider: once it is cancelled, the read in flight on a client built by
    service.adapters raises AuditCancelledError within net.deadline.CANCEL_POLL_S, and the
    provider's connection is closed."""
    with attempt_deadline(math.inf, stop):
        yield
