"""Local Mock Upstream: synthetic news articles from fictional outlets, mounted at /news.

GET /news/ lists the articles; GET /news/articles/{slug}.html serves one page exactly as it
is stored in data/news/ (UTF-8 HTML with the usual furniture: navigation, scripts, ads,
JSON-LD), so a URL audit and a saved-file audit read the same bytes.
"""

from __future__ import annotations

import html
import re
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Final

from starlette.requests import Request
from starlette.responses import HTMLResponse, Response
from starlette.routing import BaseRoute, Mount, Route

SLUG: Final = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_TITLE: Final = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _directory() -> Traversable:
    return files("hulansiao.mock_upstream").joinpath("data", "news")


def article_slugs() -> list[str]:
    """Slugs of the packaged articles, sorted."""
    names = (entry.name for entry in _directory().iterdir() if entry.is_file())
    return sorted(
        name.removesuffix(".html")
        for name in names
        if name.endswith(".html") and SLUG.fullmatch(name.removesuffix(".html"))
    )


def article_bytes(slug: str) -> bytes | None:
    """The stored page for a slug, or None for an unknown or malformed slug."""
    if not SLUG.fullmatch(slug) or slug not in article_slugs():
        return None
    return _directory().joinpath(f"{slug}.html").read_bytes()


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{html.escape(title)}</title>\n</head>\n<body>\n<h1>{html.escape(title)}</h1>\n"
        f"{body}\n<p>Local Mock Upstream: fictional outlets for tests.</p>\n</body>\n</html>\n"
    )


async def index(request: Request) -> Response:
    """Links are relative (articles/{slug}.html), so the listing works under any mount."""
    rows: list[str] = []
    for slug in article_slugs():
        data = article_bytes(slug) or b""
        match = _TITLE.search(data.decode("utf-8", errors="replace"))
        title = html.unescape(match.group(1)).strip() if match else slug
        rows.append(f'<li><a href="articles/{slug}.html">{html.escape(title)}</a></li>')
    return HTMLResponse(_page("Synthetic news articles", f"<ul>{''.join(rows)}</ul>"))


async def article(request: Request) -> Response:
    slug = str(request.path_params["slug"])
    data = article_bytes(slug)
    if data is None:
        return HTMLResponse(_page("Not found", f"<p>No article {html.escape(slug)}.</p>"), 404)
    return Response(data, media_type="text/html; charset=utf-8")


def routes() -> list[BaseRoute]:
    """Mount for /news."""
    return [
        Mount(
            "/news",
            routes=[Route("/", index), Route("/articles/{slug}.html", article)],
        )
    ]
