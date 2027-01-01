"""Loading a post from a social media URL.

With a page capturer (a browser profile the user logged in with) the rendered text and a
screenshot are audited. Without one, the public link-preview metadata (og:/meta tags) is read
through the SSRF-guarded fetcher with trusted=False, because the URL came from the user.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Final
from urllib.parse import urlsplit

from lxml import etree
from lxml import html as lxml_html

from hulansiao.core.errors import HulansiaoError, InputError, UpstreamError
from hulansiao.core.ports import OcrToken
from hulansiao.core.router import Target
from hulansiao.engines.base import EngineContext
from hulansiao.engines.social_guru.bundle import Post, Still
from hulansiao.engines.social_guru.media import STILL_PREVIEW_EDGE, media_item, open_image

# Keys are compared in lower case: pages write both name="description" and "Description".
_TEXT_KEYS: Final = ("og:description", "twitter:description", "description")
_TITLE_KEYS: Final = ("og:title", "twitter:title")
_AUTHOR_KEYS: Final = ("article:author", "author", "twitter:creator")
_TIME_KEYS: Final = ("article:published_time", "og:published_time", "datepublished")
BROWSER_HINT: Final = (
    "Pass --browser-profile DIR (a Chromium profile you logged in with yourself) so the page "
    "can be captured, or save the post as a post.json bundle."
)
# libxml2's HTML parser reads tag soup; it never loads DTDs or anything else over the network.
_HTML_PARSER: Final = lxml_html.HTMLParser(
    encoding="utf-8", no_network=True, remove_comments=True, remove_pis=True
)


def read_meta(markup: str) -> tuple[dict[str, str], str]:
    """The page's <meta> property/name/itemprop -> content pairs and its <head> title.

    Keys are lower-cased and the first non-empty content of a key wins. A page with no
    markup at all yields nothing rather than an error.
    """
    if not markup.strip():
        return {}, ""
    try:
        root = lxml_html.document_fromstring(markup.encode("utf-8"), parser=_HTML_PARSER)
    except etree.ParserError:
        return {}, ""
    meta: dict[str, str] = {}
    for element in root.iter("meta"):
        key = element.get("property") or element.get("name") or element.get("itemprop") or ""
        content = (element.get("content") or "").strip()
        if key.strip() and content:
            meta.setdefault(key.strip().lower(), content)
    title = root.find("head/title")
    return meta, (title.text_content().strip() if title is not None else "")


def load_url(target: Target, ctx: EngineContext) -> Post:
    url = target.url or target.raw
    if ctx.capturer is not None:
        return _captured(url, ctx)
    if ctx.fetcher is not None:
        return _preview(url, ctx)
    raise InputError(f"{url} needs a browser capture or network access", hint=BROWSER_HINT)


def _captured(url: str, ctx: EngineContext) -> Post:
    if ctx.capturer is None:
        raise InputError(f"{url} needs a browser capture", hint=BROWSER_HINT)
    ctx.step("social.capture", f"capturing {url} with the configured browser profile")
    page = ctx.capturer.capture(url)
    captured = page.text.strip()
    truncated = page.text_truncated or len(captured) > ctx.limits.text_max_chars
    text = captured[: ctx.limits.text_max_chars]
    notices = [
        (
            f"Captured {page.url} through the configured browser profile at "
            f"{page.captured_at.isoformat()}."
        )
    ]
    if truncated:
        notices.append(
            f"Captured text reached the text limit. Only the first {len(text)} characters "
            "were checked. Supply the complete post for AI review."
        )
    stills: tuple[Still, ...] = ()
    if page.screenshot_png:
        image = open_image(page.screenshot_png, "page screenshot", ctx.limits)
        tokens: tuple[OcrToken, ...] | None = None
        if ctx.ocr is not None:
            ctx.step("social.ocr", f"reading text in the screenshot with {ctx.ocr.name}")
            try:
                tokens = tuple(t for t in ctx.ocr.read(page.screenshot_png) if t.text.strip())
            except HulansiaoError as exc:
                notices.append(f"OCR skipped for the page screenshot: {exc.message}")
        stills = (
            Still(
                image_id="image-1",
                name="page screenshot",
                width=image.width,
                height=image.height,
                alt="",
                caption="",
                tokens=tokens,
                media=media_item(
                    "image-1", image, caption=f"Screenshot of {page.url}", edge=STILL_PREVIEW_EDGE
                ),
            ),
        )
    if not text and not stills:
        raise UpstreamError(f"the capture of {url} contained no text", hint=BROWSER_HINT)
    return Post(
        text=text,
        source=f"browser capture of {page.url}",
        platform=_host(page.url),
        url=page.url,
        stills=stills,
        review_skip_reason="incomplete browser capture" if truncated else "",
        notices=tuple(notices),
    )


def _preview(url: str, ctx: EngineContext) -> Post:
    if ctx.fetcher is None:
        raise InputError(f"{url} needs network access", hint=BROWSER_HINT)
    ctx.step("social.fetch", f"reading the public link preview of {url}")
    result = ctx.fetcher.get(
        url, headers={"Accept": "text/html,application/xhtml+xml"}, trusted=False
    )
    if not result.ok:
        raise UpstreamError(f"{url} answered HTTP {result.status}", hint=BROWSER_HINT)
    meta, title = read_meta(result.text()[: ctx.limits.text_max_chars])
    text = next((meta[key] for key in _TEXT_KEYS if meta.get(key)), "")
    if not text:
        raise InputError(f"{url} shows no post text without logging in", hint=BROWSER_HINT)
    posted_at, posted_on = _published(next((meta[k] for k in _TIME_KEYS if meta.get(k)), ""))
    shown_title = next((meta[key] for key in _TITLE_KEYS if meta.get(key)), title)
    notices = [
        (
            f"Only the link-preview text that {_host(result.url)} publishes (og:description) was "
            f"available (HTTP {result.status}, retrieved {result.retrieved_at.isoformat()}); the "
            "full post may be longer."
        )
    ]
    if shown_title:
        notices.append(f"Page title: {shown_title[:200]}")
    return Post(
        text=text,
        source=f"link preview of {result.url}",
        author=next((meta[key] for key in _AUTHOR_KEYS if meta.get(key)), ""),
        platform=_host(result.url),
        posted_at=posted_at,
        posted_on=posted_on,
        url=result.url,
        review_skip_reason="only a link preview was available",
        notices=tuple(notices),
    )


def _published(value: str) -> tuple[datetime | None, date | None]:
    """A machine-readable publication time; anything unparseable counts as unknown."""
    if not value:
        return None, None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None, None
    return moment, moment.date()


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")
