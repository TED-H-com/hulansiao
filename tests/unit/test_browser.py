"""The in-browser facade audits a deck held in memory exactly as the audit service does."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.browser import MAX_DECK_BYTES, RENDER_STAGE, audit_pptx
from hulansiao.core.models import AuditReport, StageStatus
from hulansiao.core.ports import FixedClock
from hulansiao.report.html import render_html
from hulansiao.report.markdown import render_markdown
from hulansiao.service.audit import AuditService
from hulansiao_testkit.pdfs import pitch_deck_pdf
from hulansiao_testkit.pitch_deck import FIXTURE

AUDIT_TIME = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)

#: Third-party modules the project site ships to Pyodide (scripts/build_site.py): the
#: Pyodide packages pydantic and lxml with their dependencies, and openpyxl and pypdf from PyPI.
SHIPPED_TO_BROWSER = frozenset(
    {
        "annotated_types",
        "et_xmlfile",
        "lxml",
        "openpyxl",
        "pypdf",
        "pydantic",
        "pydantic_core",
        "typing_extensions",
        "typing_inspection",
    }
)

#: Run in a fresh interpreter in which every other third-party module fails to import, as
#: in the browser. openpyxl uses Pillow only when it is installed, so the deck must still
#: be audited without it.
_BROWSER_LIKE = """
import importlib.abc, json, sys
from datetime import UTC, datetime

# What the interpreter loaded before this script ran is not the facade's: site, and the
# sitecustomize some systems install (Ubuntu's own Python has one).
STARTUP = set(sys.modules)
ALLOWED = set(json.loads(sys.argv[1]))

class NotShipped(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        top = name.partition(".")[0]
        if top.startswith("_") or top in sys.stdlib_module_names or top in ALLOWED:
            return None
        raise ModuleNotFoundError(f"{name} is not shipped to the browser", name=name)

sys.meta_path.insert(0, NotShipped())

from hulansiao.browser import audit_pptx
from hulansiao.core.ports import FixedClock

with open(sys.argv[2], "rb") as handle:
    data = handle.read()
clock = FixedClock(datetime(2026, 12, 30, 12, tzinfo=UTC))
out = audit_pptx(data, sys.argv[2], clock=clock)
# Cython-compiled extensions (lxml) register "cython_runtime" and "_cython_*" themselves.
loaded = set(sys.modules) - STARTUP
modules = {n.partition(".")[0] for n in loaded if not n.startswith("_")} - {"cython_runtime"}
print(json.dumps({
    "status": out["status"],
    "score": json.loads(out["json"])["score"]["value"] if out["status"] == "ok" else None,
    "third_party": sorted(modules - set(sys.stdlib_module_names) - {"hulansiao"}),
}))
"""


@pytest.fixture(scope="module")
def service_report() -> AuditReport:
    return AuditService(clock=FixedClock(AUDIT_TIME)).audit(str(FIXTURE))


@pytest.fixture(scope="module")
def browser_run() -> tuple[dict[str, str], list[tuple[str, float | None]]]:
    events: list[tuple[str, float | None]] = []
    out = audit_pptx(
        memoryview(FIXTURE.read_bytes()),
        FIXTURE.name,
        clock=FixedClock(AUDIT_TIME),
        progress=lambda stage, fraction: events.append((stage, fraction)),
    )
    return out, events


def test_same_findings_and_score_as_the_audit_service(
    service_report: AuditReport, browser_run: tuple[dict[str, str], list[tuple[str, float | None]]]
) -> None:
    out, _ = browser_run
    assert out["status"] == "ok"
    report = AuditReport.model_validate_json(out["json"])
    assert report.findings == service_report.findings
    assert report.score == service_report.score
    assert report.labels == service_report.labels
    assert report.title == service_report.title
    assert report.target.sha256 == service_report.target.sha256
    assert report.target.size_bytes == service_report.target.size_bytes
    assert report.started_at == report.finished_at == AUDIT_TIME
    assert len(report.findings) == 8


def test_stages_and_notices_say_what_ran_in_the_browser(
    service_report: AuditReport, browser_run: tuple[dict[str, str], list[tuple[str, float | None]]]
) -> None:
    report = AuditReport.model_validate_json(browser_run[0]["json"])
    assert [s.name for s in report.stages] == [
        s.name for s in service_report.stages if s.name != "route"
    ]
    assert report.stages[-1].status is StageStatus.SKIPPED
    engine_notices = [n for n in service_report.notices if "LLM" not in n]
    assert list(report.notices[: len(engine_notices)]) == engine_notices
    assert report.notices[-1].startswith("No adversarial LLM review: the in-browser checker")
    assert report.target.raw == report.target.display_name == FIXTURE.name


def test_html_and_markdown_are_the_renderers_output(
    browser_run: tuple[dict[str, str], list[tuple[str, float | None]]],
) -> None:
    out, _ = browser_run
    report = AuditReport.model_validate_json(out["json"])
    assert out["html"] == render_html(report)
    assert out["markdown"] == render_markdown(report)
    assert out["html"].startswith("<!doctype html>")
    assert "<script" not in out["html"]


def test_progress_runs_forward_and_ends_with_rendering(
    browser_run: tuple[dict[str, str], list[tuple[str, float | None]]],
) -> None:
    _, events = browser_run
    assert events[0][0] == "pptx.read"
    assert events[-1] == (RENDER_STAGE, None)
    fractions = [fraction for _, fraction in events if fraction is not None]
    assert fractions == sorted(fractions)
    assert fractions[0] > 0
    assert fractions[-1] <= 1


def test_a_file_that_is_not_a_deck_is_an_error_result() -> None:
    out = audit_pptx(b"%PDF-1.7 not a deck", "notes.pptx", clock=FixedClock(AUDIT_TIME))
    assert out["status"] == "error"
    assert out["code"] == "input_error"
    assert "not a readable PDF" in out["message"]
    assert set(out) == {"status", "code", "message", "hint"}


def test_a_deck_over_the_browser_limit_is_refused() -> None:
    out = audit_pptx(bytearray(MAX_DECK_BYTES + 1), "huge.pptx", clock=FixedClock(AUDIT_TIME))
    assert out["status"] == "error"
    assert out["code"] == "limit_exceeded"
    assert str(MAX_DECK_BYTES) in out["message"]


@pytest.mark.parametrize("pdf", [False, True])
def test_the_facade_needs_only_the_modules_shipped_to_the_browser(
    tmp_path: Path, pdf: bool
) -> None:
    path = FIXTURE
    if pdf:
        path = tmp_path / "pitch.pdf"
        path.write_bytes(pitch_deck_pdf())
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            _BROWSER_LIKE,
            json.dumps(sorted(SHIPPED_TO_BROWSER | {"hulansiao"})),
            str(path),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["status"] == "ok"
    assert summary["score"] == (75.0 if pdf else 80.0)
    assert set(summary["third_party"]) <= SHIPPED_TO_BROWSER
    assert "PIL" not in summary["third_party"]
