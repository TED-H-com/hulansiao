"""News article extraction from HTML with lxml: no network access and no JavaScript.

Metadata (Open Graph, JSON-LD, <meta>, <time>) is read before the page is cleaned, because
cleaning removes the <script> blocks that carry JSON-LD. The body is the text of the main
article container (itemprop=articleBody, <article>, <main>, a known content class) or, when
none holds enough prose, the densest group of paragraphs. Paragraphs are joined with a blank
line into one body string, so every sentence, quote and figure keeps character offsets that a
TextSpanAnchor(document="body") can point to; the headline is its own document ("headline").
"""

from __future__ import annotations

import codecs
import json
import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from urllib.parse import urljoin, urlsplit

import lxml.html
from lxml import etree

from hulansiao.core.errors import InputError
from hulansiao.core.text import fold, split_sentences
from hulansiao.engines.news_forensics.lexicon import SPEECH_EN, SPEECH_ZH, TITLES_EN, TITLES_ZH
from hulansiao.engines.news_forensics.similarity import cjk_ratio

ARTICLE_TYPES: Final = frozenset(
    {
        "NewsArticle",
        "Article",
        "ReportageNewsArticle",
        "AnalysisNewsArticle",
        "OpinionNewsArticle",
        "BackgroundNewsArticle",
        "ReviewNewsArticle",
        "BlogPosting",
        "LiveBlogPosting",
        "Report",
    }
)
#: Elements that never hold article prose.
_DROP_TAGS: Final = (
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "canvas",
    "iframe",
    "object",
    "embed",
    "button",
    "input",
    "select",
    "textarea",
    "nav",
    "aside",
    "footer",
    "figure",
    "figcaption",
    "video",
    "audio",
    "picture",
    "dialog",
)
#: class / id tokens of page furniture (ads, share bars, related links, comments ...).
_BOILERPLATE: Final = frozenset(
    {
        "ad",
        "ads",
        "advert",
        "advertisement",
        "adsbygoogle",
        "banner",
        "sponsor",
        "sponsored",
        "promo",
        "related",
        "recommend",
        "recommended",
        "share",
        "sharing",
        "social",
        "newsletter",
        "subscribe",
        "subscription",
        "comment",
        "comments",
        "cookie",
        "popup",
        "modal",
        "breadcrumb",
        "breadcrumbs",
        "navbar",
        "menu",
        "sidebar",
        "toolbar",
        "tags",
        "taglist",
        "outbrain",
        "taboola",
        "paywall",
    }
)
#: Article metadata blocks (byline, dateline, timestamp) that are not article text.
_META_TOKENS: Final = frozenset({"byline", "dateline", "timestamp", "meta", "credit", "credits"})
#: Parents inside which a <time> element is part of a sentence and must stay.
_INLINE_PARENTS: Final = frozenset(
    {"p", "li", "blockquote", "span", "a", "em", "strong", "b", "i", "td", "dd", "q", "cite"}
)
_CONTENT_HINTS: Final = (
    "articlebody",
    "article-body",
    "article_body",
    "articlecontent",
    "article-content",
    "article_content",
    "story-body",
    "storybody",
    "story-content",
    "post-content",
    "post-body",
    "entry-content",
    "news-content",
    "content-body",
    "main-content",
)
_BLOCK: Final = frozenset(
    {
        "address",
        "article",
        "blockquote",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "fieldset",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }
)
_HIDDEN_STYLE: Final = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:px|pt|em|rem|%)?\s*(?:;|$)",
    re.IGNORECASE,
)
_FURNITURE_LINE: Final = re.compile(
    r"^(?:延伸閱讀|相關新聞|相關報導|更多新聞|看更多|點我看|推薦閱讀|熱門新聞|責任編輯|"
    r"Related|Read more|Read also|Advertisement|Sponsored|Copyright|©)",
    re.IGNORECASE,
)
_CONTROL: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_XML_DECL: Final = re.compile(r"^\s*<\?xml[^>]*\?>", re.IGNORECASE)
_META_CHARSET: Final = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.IGNORECASE
)
_CODEC_ALIASES: Final = {"big5": "cp950", "gb2312": "gb18030", "gbk": "gb18030"}
#: Python text codecs no page is written in: idna refuses to replace bad bytes, undefined
#: decodes nothing, punycode takes time that grows with the square of the page's length, and
#: UTF-7 and Python's string escapes can give lone surrogates. Codecs for bytes (base64, zlib,
#: ...) and rot13 are refused by bytes.decode itself.
_NOT_PAGE_CODECS: Final = frozenset(
    {"idna", "undefined", "punycode", "utf-7", "unicode-escape", "raw-unicode-escape"}
)
_SEPARATORS: Final = ("|", "｜", " - ", " – ", " — ", "－", " :: ", "_")
_BYLINE_ZH: Final = re.compile(
    r"(?:記者|編輯|撰文|作者|文[／/]|圖文[／/])\s*([一-鿿]{2,4}(?:[、，,]\s*[一-鿿]{2,4})*)"
)
_BYLINE_EN: Final = re.compile(r"^By\s+([A-Z][\w.'’-]+(?:\s+[A-Z][\w.'’-]+){0,3})")
_QUOTE_PAIRS: Final = (("「", "」"), ("『", "』"), ("“", "”"), ('"', '"'))
_ABBREVIATIONS: Final = re.compile(
    r"(?:^|\s)(?:Mr|Mrs|Ms|Dr|Prof|St|Inc|Co|Ltd|Jr|Sr|Gen|Gov|Sen|Rep|No|U\.S|U\.K|vs)\.$"
)
_CLOSERS: Final = "」』”’）)]】\"'"
MAX_JSON_LD_CHARS: Final = 1_000_000
MIN_CONTAINER_CHARS: Final = 140
MIN_BLOCK_CHARS: Final = 2


@dataclass(frozen=True)
class Paragraph:
    index: int
    text: str
    start: int
    end: int
    source_line: int | None = None


@dataclass(frozen=True)
class BodySentence:
    index: int
    paragraph: int
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class Quote:
    """A quoted span; offsets are those of the text inside the quotation marks."""

    document: str
    text: str
    start: int
    end: int
    speaker: str | None


@dataclass(frozen=True)
class Link:
    text: str
    href: str
    external: bool


@dataclass(frozen=True)
class Article:
    headline: str
    headline_source: str
    headline_variants: tuple[tuple[str, str], ...]
    dek: str
    byline: str
    published: datetime | None
    published_raw: str
    modified: datetime | None
    canonical_url: str | None
    site_name: str
    language: str
    paragraphs: tuple[Paragraph, ...]
    body: str
    sentences: tuple[BodySentence, ...]
    quotes: tuple[Quote, ...]
    links: tuple[Link, ...]
    container: str
    hidden_blocks: int
    truncated: bool = False

    def sentence_at(self, offset: int) -> BodySentence | None:
        for sentence in self.sentences:
            if sentence.start <= offset < sentence.end:
                return sentence
        return None


# --------------------------------------------------------------------------- decoding


def decode_html(data: bytes, content_type: str | None = None) -> str:
    """Bytes -> text: BOM, then the HTTP charset, then <meta charset>, then UTF-8.

    A charset that names no text encoding pages are written in (base64, rot13, punycode, ...)
    counts as no charset: the page's own words decide what it says, not the codec it names.
    """
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8) :].decode("utf-8", errors="replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    header = None
    if content_type:
        for part in content_type.split(";"):
            key, _, value = part.strip().partition("=")
            if key.lower() == "charset" and value:
                header = value.strip("\"' ")
    meta = _META_CHARSET.search(data[:4096])
    for candidate in (header, meta.group(1).decode("ascii", "ignore") if meta else None):
        codec = _codec(candidate)
        if codec is None:
            continue
        try:
            return data.decode(codec, errors="replace")
        except LookupError:  # a codec for bytes (base64, zlib, ...) or rot13
            continue
    return data.decode("utf-8", errors="replace")


def _codec(name: str | None) -> str | None:
    if not name:
        return None
    name = _CODEC_ALIASES.get(name.strip().lower(), name.strip().lower())
    try:
        codec = codecs.lookup(name).name
    except LookupError:
        return None
    return None if codec in _NOT_PAGE_CODECS else codec


def looks_like_html(text: str) -> bool:
    head = text.lstrip()[:2048].lower()
    return head.startswith(("<!doctype html", "<html", "<?xml")) or bool(
        re.search(r"<(?:html|head|body|article|title|meta|p)[\s>]", head)
    )


# --------------------------------------------------------------------------- parsing


def parse_html(text: str) -> lxml.html.HtmlElement:
    """Parse untrusted HTML: comments and processing instructions dropped, no network."""
    text = _CONTROL.sub("", _XML_DECL.sub("", text, count=1))
    if not text.strip():
        raise InputError("the page is empty", hint="Check the file or URL; nothing to audit.")
    parser = lxml.html.HTMLParser(
        remove_comments=True, remove_pis=True, no_network=True, huge_tree=False, recover=True
    )
    try:
        return lxml.html.document_fromstring(text, parser=parser)
    except (etree.ParserError, ValueError) as exc:
        raise InputError(f"the page could not be parsed as HTML: {exc}") from exc


def extract_article(text: str, *, base_url: str | None = None, max_chars: int) -> Article:
    """Headline, metadata, body paragraphs, sentences, quotes and links of one news page."""
    root = parse_html(text)
    meta = _meta(root)
    ld = _article_node(_json_ld(root))
    site_name = _first(meta.get("og:site_name"), _ld_name(ld.get("publisher")), "")
    canonical = _canonical(root, meta, ld, base_url)
    title_el = root.find(".//title")
    title = _clean(title_el.text_content()) if title_el is not None else ""
    published_raw, published = _date(
        meta,
        ld,
        root,
        ("article:published_time", "og:published_time", "datepublished", "pubdate"),
        "datePublished",
    )
    _, modified = _date(
        meta,
        ld,
        root,
        ("article:modified_time", "og:updated_time", "datemodified", "lastmod"),
        "dateModified",
    )

    hidden = _drop_noise(root)
    body_root = root.find("body")
    scope = body_root if body_root is not None else root
    container, how = _container(scope)
    h1 = _first_text(container, "h1") or _first_text(scope, "h1")
    byline_dom = _byline_from_dom(scope)
    variants = [
        ("og:title", _strip_site(meta.get("og:title", ""), site_name)),
        ("json-ld", _clean(_ld_str(ld.get("headline")))),
        ("h1", h1),
        ("twitter:title", _strip_site(meta.get("twitter:title", ""), site_name)),
        ("title", _strip_site(title, site_name)),
    ]
    present = [(s, v) for s, v in variants if v and fold(v) != fold(site_name)]
    headline_source, headline = present[0] if present else ("none", "")
    dek = _first(
        _dek_from_dom(container),
        _clean(meta.get("og:description", "")),
        _clean(meta.get("description", "")),
        _clean(_ld_str(ld.get("description"))),
        "",
    )
    _drop_furniture(container)
    blocks = [
        (text, line)
        for text, line in _blocks(container)
        if fold(text) not in {fold(headline), fold(h1)} and not _is_furniture(text)
    ]
    paragraphs, body, truncated = _paragraphs(blocks, max_chars)
    sentences = _sentences(body, paragraphs)
    byline = _first(
        _ld_name(ld.get("author")),
        _clean(meta.get("author", "")) if "://" not in meta.get("author", "") else "",
        byline_dom,
        _byline_from_text(paragraphs),
        "",
    )
    language = "zh" if cjk_ratio(headline + body[:4000]) >= 0.3 else "en"
    return Article(
        headline=headline,
        headline_source=headline_source,
        headline_variants=tuple(dict.fromkeys(present)),
        dek=dek if fold(dek) != fold(headline) else "",
        byline=byline,
        published=published,
        published_raw=published_raw,
        modified=modified,
        canonical_url=canonical,
        site_name=site_name,
        language=language,
        paragraphs=paragraphs,
        body=body,
        sentences=sentences,
        quotes=(*find_quotes(headline, "headline"), *find_quotes(body, "body")),
        links=_links(container, canonical or base_url),
        container=how,
        hidden_blocks=hidden,
        truncated=truncated,
    )


# --------------------------------------------------------------------------- metadata


def _clean(value: str) -> str:
    return " ".join(value.split())


def _first(*values: str | None) -> str:
    for value in values:
        if value:
            return value
    return ""


def _meta(root: lxml.html.HtmlElement) -> dict[str, str]:
    out: dict[str, str] = {}
    for el in root.iter("meta"):
        key = (el.get("property") or el.get("name") or el.get("itemprop") or "").strip().lower()
        content = el.get("content")
        if key and content and content.strip() and key not in out:
            out[key] = content.strip()
    return out


def _json_ld(root: lxml.html.HtmlElement) -> list[dict[str, object]]:
    nodes: list[dict[str, object]] = []
    for script in root.iter("script"):
        if (script.get("type") or "").strip().lower() != "application/ld+json":
            continue
        raw = script.text or ""
        if not raw.strip() or len(raw) > MAX_JSON_LD_CHARS:
            continue
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            # Malformed JSON, an integer past Python's digit limit, or nesting past the
            # recursion limit: the block is no metadata.
            continue
        nodes.extend(_walk(data, 0))
    return nodes


def _walk(data: object, depth: int) -> Iterator[dict[str, object]]:
    if depth > 4:
        return
    if isinstance(data, list):
        for item in data:
            yield from _walk(item, depth + 1)
    elif isinstance(data, dict):
        node = {str(k): v for k, v in data.items()}
        yield node
        if "@graph" in node:
            yield from _walk(node["@graph"], depth + 1)


def _article_node(nodes: list[dict[str, object]]) -> dict[str, object]:
    for node in nodes:
        kind = node.get("@type")
        kinds = {kind} if isinstance(kind, str) else set(kind) if isinstance(kind, list) else set()
        if kinds & ARTICLE_TYPES:
            return node
    return {}


def _ld_str(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and isinstance(value[0], str):
        return value[0]
    return ""


def _ld_name(value: object) -> str:
    """Name(s) of a JSON-LD Person / Organization value (object, list or string)."""
    if isinstance(value, str):
        return "" if "://" in value else _clean(value)
    if isinstance(value, dict):
        name = value.get("name")
        return _clean(name) if isinstance(name, str) else ""
    if isinstance(value, list):
        names = [n for n in (_ld_name(v) for v in value) if n]
        return "、".join(dict.fromkeys(names))
    return ""


def _canonical(
    root: lxml.html.HtmlElement,
    meta: dict[str, str],
    ld: dict[str, object],
    base_url: str | None,
) -> str | None:
    candidates: list[str] = [
        el.get("href") or ""
        for el in root.iter("link")
        if "canonical" in (el.get("rel") or "").lower().split()
    ]
    candidates.append(meta.get("og:url", ""))
    candidates.append(_ld_str(ld.get("url")))
    entity = ld.get("mainEntityOfPage")
    if isinstance(entity, dict):
        candidates.append(_ld_str(entity.get("@id")))
    else:
        candidates.append(_ld_str(entity))
    for raw in candidates:
        candidate = raw.strip()
        if not candidate:
            continue
        absolute = urljoin(base_url, candidate) if base_url else candidate
        if urlsplit(absolute).scheme in {"http", "https"}:
            return absolute
    return None


_DATE_SPACE: Final = re.compile(r"^(\d{4})[/.](\d{1,2})[/.](\d{1,2})")
_OFFSET_NO_COLON: Final = re.compile(r"([+-]\d{2})(\d{2})$")


def parse_datetime(value: str) -> datetime | None:
    """ISO 8601 and common CMS variants (2026/12/28 09:30, +0800 offsets)."""
    raw = value.strip()
    if not raw:
        return None
    raw = _DATE_SPACE.sub(lambda m: f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}", raw)
    raw = _OFFSET_NO_COLON.sub(r"\1:\2", raw.replace("Z", "+00:00"))
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _date(
    meta: dict[str, str],
    ld: dict[str, object],
    root: lxml.html.HtmlElement,
    meta_keys: tuple[str, ...],
    ld_key: str,
) -> tuple[str, datetime | None]:
    candidates = [_ld_str(ld.get(ld_key))]
    candidates.extend(meta.get(key, "") for key in meta_keys)
    if ld_key == "datePublished":
        candidates.extend(
            el.get("datetime") or ""
            for el in root.iter("time")
            if (el.get("itemprop") or "").lower() in {"", "datepublished"}
        )
    for candidate in candidates:
        parsed = parse_datetime(candidate)
        if parsed is not None:
            return candidate.strip(), parsed
    return "", None


def _strip_site(title: str, site_name: str) -> str:
    """Remove a trailing " | Site" or " - Site" from a page or share title. Without a known
    site name only a short tail after a bar ("港區啟用 | 霧港晚報") is taken for the site."""
    title = _clean(title)
    if not title:
        return ""
    names = {fold(site_name)} if site_name else set()
    for separator in _SEPARATORS:
        head, sep, tail = title.rpartition(separator)
        if not sep or not head.strip():
            continue
        tail_key = fold(tail)
        named = tail_key in names or (
            tail_key and any(n and (n in tail_key or tail_key in n) for n in names)
        )
        unnamed = (
            not names
            and separator.strip() in {"|", "｜"}
            and 0 < len(tail.strip()) <= 24
            and len(head.strip()) >= 2
        )
        if named or unnamed:
            return head.strip(" |｜-–—_")
    return title


# --------------------------------------------------------------------------- cleaning


def _tokens(el: lxml.html.HtmlElement) -> set[str]:
    raw = f"{el.get('class') or ''} {el.get('id') or ''}".lower()
    return {token for token in re.split(r"[\s_\-]+", raw) if token}


def _is_hidden(el: lxml.html.HtmlElement) -> bool:
    if el.get("hidden") is not None or (el.get("aria-hidden") or "").lower() == "true":
        return True
    return bool(_HIDDEN_STYLE.search(el.get("style") or ""))


def _drop_noise(root: lxml.html.HtmlElement) -> int:
    """Remove scripts, media, forms and hidden elements; return how many hidden ones."""
    for el in list(root.iter(*_DROP_TAGS)):
        if el.getparent() is not None:
            el.drop_tree()
    hidden = [el for el in root.iter() if isinstance(el.tag, str) and _is_hidden(el)]
    count = 0
    for el in hidden:
        if el.getparent() is not None and el.tag not in {"html", "body"}:
            el.drop_tree()
            count += 1
    return count


def _drop_furniture(container: lxml.html.HtmlElement) -> None:
    """Drop ads, share bars, related-link boxes, bylines and standalone timestamps inside
    the article container (the byline and dates were read before this runs)."""
    total = len(_prose(container)) or 1
    for el in list(container.iter()):
        parent = el.getparent()
        if el is container or not isinstance(el.tag, str) or parent is None:
            continue
        standalone_time = el.tag == "time" and parent.tag not in _INLINE_PARENTS
        furniture = (
            el.tag == "header"
            or standalone_time
            or bool(_tokens(el) & (_BOILERPLATE | _META_TOKENS))
        )
        # Never drop a wrapper that holds most of the article text.
        if furniture and len(_prose(el)) < 0.5 * total:
            el.drop_tree()


def _prose(el: lxml.html.HtmlElement) -> str:
    return "".join(p.text_content() for p in el.iter("p")) or el.text_content()


def _content_hint(el: lxml.html.HtmlElement) -> bool:
    raw = f"{el.get('class') or ''} {el.get('id') or ''}".lower()
    return any(hint in raw for hint in _CONTENT_HINTS)


def _container(scope: lxml.html.HtmlElement) -> tuple[lxml.html.HtmlElement, str]:
    """Main article element: semantic markup first, paragraph density as the fallback."""
    tiers: list[tuple[str, list[lxml.html.HtmlElement]]] = [
        (
            "itemprop=articleBody",
            [
                el
                for el in scope.iter()
                if isinstance(el.tag, str) and (el.get("itemprop") or "").lower() == "articlebody"
            ],
        ),
        ("article", list(scope.iter("article"))),
        ("content-class", [el for el in scope.iter("div", "section") if _content_hint(el)]),
        (
            "main",
            [
                el
                for el in scope.iter()
                if el.tag == "main" or (el.get("role") or "").lower() == "main"
            ],
        ),
    ]
    for how, candidates in tiers:
        best = max(candidates, key=lambda el: len(_prose(el)), default=None)
        if best is not None and len(_prose(best).strip()) >= MIN_CONTAINER_CHARS:
            return best, how
    return _densest(scope), "text-density"


def _densest(scope: lxml.html.HtmlElement) -> lxml.html.HtmlElement:
    scores: dict[lxml.html.HtmlElement, float] = {}
    for p in scope.iter("p", "pre", "td", "div"):
        if p.tag == "div" and any(isinstance(c.tag, str) and c.tag in _BLOCK for c in p):
            continue
        text = _clean(p.text_content())
        if len(text) < 25:
            continue
        links = sum(len(a.text_content()) for a in p.iter("a"))
        weight = len(text) * (1.0 - min(1.0, links / max(1, len(text))))
        parent = p.getparent()
        if parent is None:
            continue
        scores[parent] = scores.get(parent, 0.0) + weight
        grand = parent.getparent()
        if grand is not None:
            scores[grand] = scores.get(grand, 0.0) + weight / 2
    if not scores:
        return scope
    return max(scores, key=lambda el: scores[el])


def _first_text(scope: lxml.html.HtmlElement, tag: str) -> str:
    for el in scope.iter(tag):
        text = _clean(el.text_content())
        if text:
            return text
    return ""


def _dek_from_dom(container: lxml.html.HtmlElement) -> str:
    for el in container.iter():
        if not isinstance(el.tag, str):
            continue
        tokens = _tokens(el)
        if tokens & {"dek", "deck", "standfirst", "subtitle", "subhead", "subheadline"}:
            text = _clean(el.text_content())
            if 8 <= len(text) <= 400:
                el.drop_tree()
                return text
    return ""


def _byline_from_dom(scope: lxml.html.HtmlElement) -> str:
    for el in scope.iter():
        if not isinstance(el.tag, str):
            continue
        rel = (el.get("rel") or "").lower()
        prop = (el.get("itemprop") or "").lower()
        if (
            rel == "author"
            or prop == "author"
            or _tokens(el) & {"byline", "author", "reporter", "writer"}
        ):
            text = _clean(el.text_content())
            if 2 <= len(text) <= 80:
                return text
    return ""


def _byline_from_text(paragraphs: tuple[Paragraph, ...]) -> str:
    for paragraph in paragraphs[:2]:
        match = _BYLINE_ZH.search(paragraph.text[:80]) or _BYLINE_EN.search(paragraph.text)
        if match:
            return match.group(1)
    return ""


def _is_furniture(text: str) -> bool:
    return len(text) < 60 and bool(_FURNITURE_LINE.match(text))


# --------------------------------------------------------------------------- body text


def _blocks(el: lxml.html.HtmlElement) -> Iterator[tuple[str, int | None]]:
    """Runs of inline content, split at block-level children and at <br>."""
    buffer: list[str] = [el.text or ""]
    for child in el:
        if not isinstance(child.tag, str):
            buffer.append(child.tail or "")
            continue
        if child.tag in _BLOCK:
            yield from _flush(buffer, el)
            buffer = []
            if child.tag != "h1":
                yield from _blocks(child)
        elif child.tag == "br":
            buffer.append("\n")
        else:
            buffer.append(_inline_text(child))
        buffer.append(child.tail or "")
    yield from _flush(buffer, el)


def _inline_text(el: lxml.html.HtmlElement) -> str:
    parts: list[str] = [el.text or ""]
    for child in el:
        if isinstance(child.tag, str):
            parts.append("\n" if child.tag == "br" else _inline_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _flush(buffer: list[str], el: lxml.html.HtmlElement) -> Iterator[tuple[str, int | None]]:
    for line in "".join(buffer).split("\n"):
        text = _clean(line)
        if len(text) >= MIN_BLOCK_CHARS:
            yield text, el.sourceline


def _paragraphs(
    blocks: list[tuple[str, int | None]], max_chars: int
) -> tuple[tuple[Paragraph, ...], str, bool]:
    paragraphs: list[Paragraph] = []
    seen: set[str] = set()
    pos = 0
    truncated = False
    for text, line in blocks:
        key = fold(text)
        if key in seen:
            continue
        seen.add(key)
        start = pos + (2 if paragraphs else 0)
        if start + len(text) > max_chars:
            truncated = True
            break
        paragraphs.append(Paragraph(len(paragraphs), text, start, start + len(text), line))
        pos = start + len(text)
    body = "\n\n".join(p.text for p in paragraphs)
    return tuple(paragraphs), body, truncated


def _sentences(body: str, paragraphs: tuple[Paragraph, ...]) -> tuple[BodySentence, ...]:
    """core.text.split_sentences, with closing quotes kept on their sentence and with
    abbreviations such as "Mr." not treated as sentence ends."""
    spans: list[tuple[int, int]] = []
    for sentence in split_sentences(body):
        start, end = sentence.start, sentence.end
        if spans:
            prev_start, prev_end = spans[-1]
            same_paragraph = "\n\n" not in body[prev_end:start]
            while start < end and body[start] in _CLOSERS and same_paragraph:
                start += 1
                prev_end = start
            while start < end and body[start].isspace():
                start += 1
            if same_paragraph and _ABBREVIATIONS.search(body[prev_start:prev_end]):
                spans[-1] = (prev_start, end)
                continue
            spans[-1] = (prev_start, prev_end)
        if start < end:
            spans.append((start, end))
    starts = [p.start for p in paragraphs]
    return tuple(
        BodySentence(i, max(0, bisect_right(starts, s) - 1), body[s:e], s, e)
        for i, (s, e) in enumerate(spans)
    )


def find_quotes(text: str, document: str) -> list[Quote]:
    """Quoted spans (「」 『』 “” and straight double quotes) with the speaker when the
    sentence names one next to a speech verb."""
    quotes: list[Quote] = []
    for opener, closer in _QUOTE_PAIRS:
        pos = 0
        while True:
            start = text.find(opener, pos)
            if start < 0:
                break
            end = text.find(closer, start + 1)
            if end < 0:
                break
            inner = text[start + 1 : end]
            pos = end + 1
            if len(inner.strip()) < 2 or "\n\n" in inner:
                continue
            quotes.append(
                Quote(document, inner, start + 1, end, speaker_near(text, start, end + 1))
            )
    quotes.sort(key=lambda q: q.start)
    return quotes


_ZH_BEFORE: Final = re.compile(
    rf"([一-鿿A-Za-z·．・]{{2,12}}?)\s*(?:今天|今日|昨天|昨日|也|則|更|還|受訪時)?"
    rf"{SPEECH_ZH}[，,：:\s]*$"
)
_ZH_AFTER: Final = re.compile(
    rf"^[，,]?\s*([一-鿿A-Za-z·．・]{{2,12}}?)\s*(?:今天|今日|也|則)?{SPEECH_ZH}"
)
_EN_AFTER: Final = re.compile(
    rf"^[,.]?\s*(?:{SPEECH_EN}\s+([A-Z][\w.'’-]+(?:\s+[A-Z][\w.'’-]+){{0,3}})"
    rf"|([A-Z][\w.'’-]+(?:\s+[A-Z][\w.'’-]+){{0,3}})\s+{SPEECH_EN})"
)
_EN_BEFORE: Final = re.compile(
    rf"([A-Z][\w.'’-]+(?:\s+[A-Z][\w.'’-]+){{0,3}})\s+{SPEECH_EN}[,:]?\s*$"
)
#: An attribution clause earlier in the same sentence: 「宋柏翰說，……，「……」。」
_ZH_CLAUSE: Final = re.compile(
    rf"(?:^|[，,；;])\s*([一-鿿A-Za-z·．・]{{2,12}}?)\s*(?:今天|今日|昨天|昨日|也|則|更|還)?"
    rf"{SPEECH_ZH}[，,：:]"
)


def speaker_near(text: str, start: int, end: int) -> str | None:
    """Speaker attributed right before or after the quote at text[start:end]."""
    line_start = max(text.rfind("\n", 0, start) + 1, start - 60)
    before = text[line_start:start]
    after = text[end : min(len(text), end + 60)].split("\n", 1)[0]
    for pattern, chunk in ((_ZH_BEFORE, before), (_EN_BEFORE, before)):
        match = pattern.search(chunk)
        if match:
            return normalize_speaker(match.group(1))
    for pattern, chunk in ((_ZH_AFTER, after), (_EN_AFTER, after)):
        match = pattern.search(chunk)
        if match:
            return normalize_speaker(next(g for g in match.groups() if g))
    sentence_start = max(text.rfind(c, 0, start) for c in "。！？!?\n") + 1
    match = _ZH_CLAUSE.search(text[sentence_start:start])
    return normalize_speaker(match.group(1)) if match else None


def normalize_speaker(raw: str) -> str:
    """Drop job titles and clause lead-ins.

    「董事長宋柏翰」 becomes 「宋柏翰」 and "CEO Jane Doe" becomes "Jane Doe".
    """
    name = raw.strip(" ，,：:")
    for _ in range(3):
        name = TITLES_EN.sub("", name).strip()
    if re.search(r"[一-鿿]", name):
        cut = 0
        for title in TITLES_ZH:
            index = name.rfind(title)
            if index >= 0:
                cut = max(cut, index + len(title))
        tail = name[cut:]
        name = tail if len(tail) >= 2 else name
        lead = re.match(r"^.*[的與及]", name)
        if lead and len(name) - lead.end() >= 2:
            name = name[lead.end() :]
    return name


def _links(container: lxml.html.HtmlElement, base: str | None) -> tuple[Link, ...]:
    host = (urlsplit(base).hostname or "").removeprefix("www.") if base else ""
    links: list[Link] = []
    for anchor in container.iter("a"):
        href = (anchor.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        absolute = urljoin(base, href) if base else href
        parts = urlsplit(absolute)
        if parts.scheme not in {"http", "https"}:
            continue
        other = (parts.hostname or "").removeprefix("www.")
        links.append(Link(_clean(anchor.text_content()), absolute, bool(other) and other != host))
    return tuple(dict.fromkeys(links))
