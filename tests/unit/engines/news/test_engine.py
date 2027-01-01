"""NewsEngine end to end on one page: loading, errors, notices, stages and material."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from hulansiao.core.errors import (
    AuditCancelledError,
    InputError,
    LimitExceededError,
    UnsupportedTargetError,
    UpstreamError,
)
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.models import EngineId, StageStatus, TextSpanAnchor
from hulansiao.core.ports import CancelToken, ProgressEvent
from hulansiao.core.router import route
from hulansiao.engines.base import EngineContext, EngineResult
from hulansiao.engines.news_forensics import NewsEngine
from hulansiao.engines.news_forensics.article import extract_article
from hulansiao.engines.news_forensics.engine import Page, page_notices
from hulansiao.service.audit import engine_for
from hulansiao_testkit.news import AUDIT_CLOCK, FIXTURE, MOCK_BASE, AsgiFetcher, news_page

PAGE_URL = f"{MOCK_BASE}/page.html"


@dataclass
class Recorder:
    events: list[ProgressEvent] = field(default_factory=list)

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)


def _ctx(
    tmp_path: Path,
    *,
    fetcher: AsgiFetcher | None = None,
    limits: Limits = DEFAULT_LIMITS,
    progress: Recorder | None = None,
    cancel: CancelToken | None = None,
) -> EngineContext:
    return EngineContext(
        workdir=tmp_path,
        clock=AUDIT_CLOCK,
        limits=limits,
        progress=progress or Recorder(),
        cancel=cancel or CancelToken(),
        fetcher=fetcher,
    )


def _serve(body: bytes, *, status: int = 200, media_type: str = "text/html") -> AsgiFetcher:
    async def page(request: Request) -> Response:
        return Response(body, status_code=status, media_type=media_type)

    return AsgiFetcher(Starlette(routes=[Route("/page.html", page)]))


def _anchors_are_verbatim(result: EngineResult) -> None:
    assert result.material is not None
    documents = {doc.doc_id: doc.text for doc in result.material.documents}
    for finding in result.findings:
        assert finding.evidence
        for anchor in (*finding.evidence, *finding.claim.anchors):
            if isinstance(anchor, TextSpanAnchor):
                assert documents[anchor.document][anchor.start : anchor.end] == anchor.quote


def test_engine_for_news() -> None:
    engine = engine_for(EngineId.NEWS)
    assert isinstance(engine, NewsEngine)
    assert engine.engine_id is EngineId.NEWS


def test_saved_page_offline(tmp_path: Path) -> None:
    progress = Recorder()
    target = route(str(FIXTURE))
    result = NewsEngine().analyze(target, _ctx(tmp_path, progress=progress))
    assert result.title == "霧港新能源訂單暴增3倍 明年登陸歐洲"
    assert {f.detector for f in result.findings} == {
        "news.headline_number",
        "news.headline_hedge",
        "news.internal_contradiction",
    }
    assert result.target_sha256 == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert result.target_size == FIXTURE.stat().st_size
    _anchors_are_verbatim(result)
    stages = {stage.name: stage.status for stage in result.stages}
    assert stages == {
        "news.extract": StageStatus.RAN,
        "news.headline": StageStatus.RAN,
        "news.consistency": StageStatus.RAN,
        "news.proportion": StageStatus.RAN,
        "news.credibility": StageStatus.SKIPPED,
        "news.cofacts": StageStatus.SKIPPED,
        "news.tfc": StageStatus.SKIPPED,
        "news.mygopen": StageStatus.SKIPPED,
    }
    assert result.notices[0].startswith("Read 7 paragraphs")
    assert "Cofacts lookup skipped: offline or no Cofacts URL configured." in result.notices
    assert result.material is not None
    assert result.material.persona == "investigative_journalist"
    assert [e.stage for e in progress.events][:2] == ["news.load", "news.extract"]
    assert progress.events[-1].fraction == 1.0


def test_url_page_is_fetched_untrusted(tmp_path: Path) -> None:
    fetcher = _serve(FIXTURE.read_bytes(), media_type="text/html; charset=utf-8")
    result = NewsEngine().analyze(route(PAGE_URL), _ctx(tmp_path, fetcher=fetcher))
    (call,) = fetcher.calls
    assert (call.url, call.trusted) == (PAGE_URL, False)
    assert "news.headline_number" in {f.detector for f in result.findings}
    assert (
        "The page was fetched from mock-upstream.test but declares wugang-evening.example as "
        "its address." in result.notices
    )


def test_url_without_network_access(tmp_path: Path) -> None:
    with pytest.raises(InputError) as error:
        NewsEngine().analyze(route(PAGE_URL), _ctx(tmp_path))
    assert "network access" in error.value.message
    assert error.value.hint


def test_upstream_errors_and_limits(tmp_path: Path) -> None:
    with pytest.raises(UpstreamError, match="HTTP 404"):
        NewsEngine().analyze(route(PAGE_URL), _ctx(tmp_path, fetcher=_serve(b"", status=404)))
    big = _serve(FIXTURE.read_bytes())
    with pytest.raises(LimitExceededError):
        NewsEngine().analyze(
            route(PAGE_URL), _ctx(tmp_path, fetcher=big, limits=Limits(max_input_bytes=1000))
        )
    pdf = _serve(b"%PDF-1.7", media_type="application/pdf")
    with pytest.raises(UnsupportedTargetError, match="application/pdf"):
        NewsEngine().analyze(route(PAGE_URL), _ctx(tmp_path, fetcher=pdf))


def test_page_without_article_text(tmp_path: Path) -> None:
    empty = _serve(b"<html><head></head><body><nav>menu</nav></body></html>")
    with pytest.raises(InputError, match="no headline or article text"):
        NewsEngine().analyze(route(PAGE_URL), _ctx(tmp_path, fetcher=empty))


def test_cancellation_between_steps(tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel("stopped by the user")
    with pytest.raises(AuditCancelledError):
        NewsEngine().analyze(route(str(FIXTURE)), _ctx(tmp_path, cancel=token))


def test_page_notices(tmp_path: Path) -> None:
    head = '<meta property="og:title" content="霧港新能源股價狂飆 法人全面看好">'
    html = news_page("霧港新能源召開法說會", ["霧港新能源今日召開法人說明會，說明前三季營運成果。"])
    html = html.replace('<meta property="og:title" content="霧港新能源召開法說會">', head)
    article = extract_article(html, max_chars=10_000)
    page = Page(text=html, sha256="0" * 64, size=len(html), url=None, media_type="text/html")
    notices = page_notices(article, page, _ctx(tmp_path))
    assert any(n.startswith("The share title (og:title)") for n in notices)
    plain = "霧港新能源今日召開法人說明會。"
    text_page = Page(text=plain, sha256="0" * 64, size=1, url=None, media_type="text/plain")
    text_notices = page_notices(extract_article(plain, max_chars=10_000), text_page, _ctx(tmp_path))
    assert "The input does not look like HTML; it was read as plain text." in text_notices


def test_truncation_keeps_visible_conflicts_but_skips_headline_comparison(tmp_path: Path) -> None:
    article = extract_article(FIXTURE.read_text(), max_chars=10000)
    limit = article.paragraphs[3].end
    result = NewsEngine().analyze(
        route(str(FIXTURE)), _ctx(tmp_path, limits=Limits(text_max_chars=limit))
    )
    assert {f.detector for f in result.findings} == {"news.internal_contradiction"}
    assert any("Headline comparison skipped" in notice for notice in result.notices)
    assert {s.name: s.status for s in result.stages}["news.headline"] is StageStatus.SKIPPED
    assert result.material is None
