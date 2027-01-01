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


@pytest.mark.parametrize(
    "limits",
    [Limits(repo_max_files=2), Limits(repo_max_file_bytes=50), Limits(max_input_bytes=58)],
    ids=["file-count", "file-size", "total-read-budget"],
)
def test_incomplete_repository_keeps_only_local_code_checks(tmp_path: Path, limits: Limits) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("# Harbor tools\n", encoding="utf-8")
    (root / "harbor.py").write_text("def forecast(rows):\n    pass\n", encoding="utf-8")
    (root / "test_harbor.py").write_text(
        "from harbor import forecast\n\ndef test_forecast():\n    assert forecast([]) == 0\n",
        encoding="utf-8",
    )
    report = _partial(root, limits, "incomplete repository inventory")
    assert {f.detector for f in report.findings} == {"repo.code.stub"}
    assert {s.name for s in report.stages if s.status is StageStatus.SKIPPED} >= {
        "repo.reach",
        "repo.ci",
        "repo.claims",
        "repo.hygiene",
    }
