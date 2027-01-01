"""Partial input keeps local checks, but cannot earn a complete double review."""

from dataclasses import replace
from pathlib import Path

import pytest
import respx

from hulansiao.core.errors import LLMError
from hulansiao.core.limits import Limits
from hulansiao.core.models import AuditReport, ReviewStatus, StageStatus
from hulansiao.engines.adversarial import CHALLENGE_STAGE, STAGE
from hulansiao.service.compose import open_runtime
from hulansiao.service.config import load_settings
from hulansiao_testkit.pdfs import text_pdf


def _partial(path: Path, limits: Limits, reason: str) -> AuditReport:
    settings = load_settings(
        env={
            "HULANSIAO_HOME": str(path.parent / "history"),
            "HULANSIAO_OPENAI_BASE_URL": "https://llm.example.org",
            "HULANSIAO_LLM": "openai",
            "OPENAI_API_KEY": "fictional",
            "HULANSIAO_REQUIRE_REVIEW": "1",
        }
    )
    with respx.mock() as router, open_runtime(settings) as runtime:
        service = replace(runtime.service, limits=limits)
        with pytest.raises(LLMError, match="Double review incomplete"):
            service.audit(str(path))
        assert runtime.store
        assert not runtime.store.list_reports()
        report = replace(service, require_review=False).audit(str(path))
        assert not router.calls
    assert report.review_status is ReviewStatus.PRELIMINARY
    (review,) = [s for s in report.stages if s.name in (STAGE, CHALLENGE_STAGE)]
    assert review.status is StageStatus.SKIPPED
    assert review.detail == reason
    return report


@pytest.mark.parametrize(
    ("limit", "second"),
    [
        (56, "Later text never read."),
        (85, "This paragraph is only partially read, despite both pages carrying text."),
        (500, "1045 900 1077"),
    ],
    ids=["missing-page", "truncated-last-page", "unreadable-page"],
)
def test_incomplete_pdf_deck_keeps_local_findings_only(
    tmp_path: Path, limit: int, second: str
) -> None:
    path = tmp_path / "deck.pdf"
    first = "Investor presentation. 12 of 50 participants (60%). Pilot programme details."
    path.write_bytes(text_pdf([[first], [second]]))
    report = _partial(path, Limits(text_max_chars=limit), "incomplete PDF text")
    assert any(f.detector == "pptx.proportion" for f in report.findings)
