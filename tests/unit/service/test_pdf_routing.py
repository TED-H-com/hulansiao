"""PDF checks follow the content, without fetching or decoding the file twice."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from pypdf import PdfReader

from hulansiao.core.errors import AuditCancelledError, LimitExceededError
from hulansiao.core.ids import sha256_hex
from hulansiao.core.limits import Limits
from hulansiao.core.models import EngineId, TargetKind, TextSpanAnchor
from hulansiao.core.ports import CancelToken, FixedClock
from hulansiao.core.router import route
from hulansiao.engines import pdf
from hulansiao.service.audit import Adapters, AuditService
from hulansiao_testkit.pdfs import (
    AUDIT_TIME,
    MockUpstreamFetcher,
    citation_fixture_paper,
    pitch_deck_pdf,
    scholarly_options,
)

URL = "https://documents.example.org/Investor%20Presentation.PDF?download=1"


def test_pdf_deck_uses_the_deck_persona_and_keeps_the_original_bytes(tmp_path: Path) -> None:
    data = pitch_deck_pdf()
    path = tmp_path / "paper.txt"
    path.write_bytes(data)
    outcome = AuditService().audit_outcome(route(str(path)))
    report = outcome.report
    assert report.target.kind is TargetKind.PPTX
    assert report.engine is EngineId.PPTX
    assert report.target.sha256 == sha256_hex(data)
    assert report.target.size_bytes == len(data)
    assert report.target.display_name == path.name
    assert outcome.material is not None
    assert outcome.material.persona == "vc_due_diligence"
    assert not any(stage.name.startswith("paper.") for stage in report.stages)
    gap = next(f for f in report.findings if f.detector == "pptx.pagination")
    assert [a.page for a in gap.evidence if isinstance(a, TextSpanAnchor)] == [3, 4]


@pytest.mark.parametrize("is_deck", [True, False])
def test_pdf_url_fetches_untrusted_once_and_only_papers_use_indexes(is_deck: bool) -> None:
    clock = FixedClock(AUDIT_TIME)
    data = pitch_deck_pdf() if is_deck else citation_fixture_paper()
    fetcher = MockUpstreamFetcher(clock, files={URL: data})
    service = AuditService(
        clock=clock, adapters=Adapters(fetcher=fetcher), options=scholarly_options()
    )
    with patch.object(pdf, "PdfReader", wraps=PdfReader) as reader:
        report = service.audit(URL)
    reader.assert_called_once()
    assert [call.url for call in fetcher.calls if not call.trusted] == [URL]
    assert report.stages[0].detail == "PDF via url"
    if is_deck:
        assert len(fetcher.calls) == 1
        assert report.engine is EngineId.PPTX
        assert any(f.detector == "pptx.pagination" for f in report.findings)
    else:
        assert report.engine is EngineId.PAPER
        assert any(call.trusted for call in fetcher.calls)
        assert any(f.detector == "paper.reference_existence" for f in report.findings)


def test_pdf_routing_obeys_limits_and_cancellation_before_classification() -> None:
    clock = FixedClock(AUDIT_TIME)
    fetcher = MockUpstreamFetcher(clock, files={URL: pitch_deck_pdf()})
    service = AuditService(
        clock=clock, adapters=Adapters(fetcher=fetcher), limits=Limits(max_input_bytes=32)
    )
    token = CancelToken()
    token.cancel("user")
    with pytest.raises(AuditCancelledError):
        service.audit(URL, cancel=token)
    assert not fetcher.calls
    with pytest.raises(LimitExceededError):
        service.audit(URL)
    assert len(fetcher.calls) == 1
