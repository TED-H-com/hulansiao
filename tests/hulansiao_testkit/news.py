"""News engine test helpers: the fixture article, engine options, an MBFC-style CSV writer
and a core.ports.Fetcher that serves the Local Mock Upstream in process (httpx.ASGITransport,
no sockets)."""

from __future__ import annotations

import asyncio
import csv
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast

import httpx
from starlette.applications import Starlette
from starlette.types import ASGIApp

from hulansiao.core.models import Finding
from hulansiao.core.options import COFACTS_APP_ID, MBFC_CSV, service_key
from hulansiao.core.ports import Clock, FetchResult, FixedClock
from hulansiao.engines.news_forensics.sites import FACTCHECK_SITES
from hulansiao.mock_upstream import factcheck, news

MOCK_BASE: Final = "http://mock-upstream.test"
AUDIT_CLOCK: Final = FixedClock(datetime(2026, 12, 30, 9, tzinfo=UTC))
FIXTURE: Final = Path(__file__).resolve().parents[1] / "fixtures" / "news_article" / "article.html"
ARTICLE_SLUG: Final = "wugang-energy-orders"
ARTICLE_URL: Final = f"{MOCK_BASE}/news/articles/{ARTICLE_SLUG}.html"
ENGLISH_URL: Final = f"{MOCK_BASE}/news/articles/lumen-harbor-ferries.html"
APP_ID: Final = "hulansiao-tests"
MBFC_HEADER: Final = (
    "source",
    "source_url",
    "factual_reporting",
    "mbfc_credibility_rating",
    "bias",
    "questionable",
    "mbfc_url",
    "last_updated",
)


def mock_app() -> Starlette:
    """The fact-check and news routes of the Local Mock Upstream."""
    return Starlette(routes=[*factcheck.routes(), *news.routes()])


@dataclass(frozen=True)
class Call:
    method: str
    url: str
    params: Mapping[str, str]
    headers: Mapping[str, str]
    trusted: bool
    json_body: object = None


class AsgiFetcher:
    """Fetcher over an in-process ASGI app; records every call with its trust flag."""

    def __init__(self, app: ASGIApp | None = None, *, clock: Clock = AUDIT_CLOCK) -> None:
        self._app = app if app is not None else mock_app()
        self._clock = clock
        self.calls: list[Call] = []

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        self.calls.append(Call("GET", url, dict(params or {}), dict(headers or {}), trusted))
        return asyncio.run(self._send("GET", url, params=params, headers=headers))

    def post(
        self,
        url: str,
        *,
        json_body: object,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        self.calls.append(Call("POST", url, {}, dict(headers or {}), trusted, json_body))
        return asyncio.run(self._send("POST", url, headers=headers, json_body=json_body))

    async def _send(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        json_body: object = None,
    ) -> FetchResult:
        transport = httpx.ASGITransport(app=self._app)
        async with httpx.AsyncClient(transport=transport) as client:
            response = await client.request(
                method, url, params=params, headers=headers, json=json_body
            )
        return FetchResult(
            url=str(response.url),
            status=response.status_code,
            headers={k.lower(): v for k, v in response.headers.items()},
            body=response.content,
            retrieved_at=self._clock.now(),
        )

    def urls(self, fragment: str) -> list[str]:
        return [c.url for c in self.calls if fragment in c.url]


def news_page(
    headline: str,
    paragraphs: Sequence[str],
    *,
    published: str = "2026-12-28T10:00:00+08:00",
    canonical: str = "https://wugang-evening.example/news/1",
    head: str = "",
) -> str:
    """A minimal article page: og:title, publication time, canonical URL, <article> body."""
    body = "\n".join(f"<p>{p}</p>" for p in paragraphs)
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{headline} | 霧港晚報</title>"
        f'<meta property="og:title" content="{headline}">'
        '<meta property="og:site_name" content="霧港晚報">'
        f'<meta property="article:published_time" content="{published}">'
        f'<link rel="canonical" href="{canonical}">{head}</head>'
        f"<body><nav><a href='/'>首頁</a></nav><article><h1>{headline}</h1>\n{body}\n"
        "</article><footer>© 2026 霧港晚報</footer></body></html>"
    )


def news_options(
    *,
    base: str = MOCK_BASE,
    app_id: str | None = APP_ID,
    sites: str = "tfc,mygopen",
    mbfc_csv: Path | None = None,
) -> dict[str, str]:
    """Engine options pointing every fact-check service at the mock under `base`."""
    options = {service_key(name): f"{base}/{name}" for name in ("cofacts", "tfc", "mygopen")}
    if app_id:
        options[COFACTS_APP_ID] = app_id
    if sites:
        options[FACTCHECK_SITES] = sites
    if mbfc_csv is not None:
        options[MBFC_CSV] = str(mbfc_csv)
    return options


def write_mbfc_csv(path: Path, rows: Sequence[Sequence[str]], *, delimiter: str = ",") -> Path:
    """A ratings file in the MBFC export layout (fictional rows only)."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=delimiter)
        writer.writerow(MBFC_HEADER)
        writer.writerows(rows)
    return path


def alignment(finding: Finding) -> list[dict[str, Any]]:
    """The alignment pairs a finding records in trace["alignment"], for assertions."""
    pairs = finding.trace.get("alignment")
    if not isinstance(pairs, list):
        return []
    return [cast("dict[str, Any]", pair) for pair in pairs if isinstance(pair, dict)]
