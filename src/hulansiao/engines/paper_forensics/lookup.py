"""Scholarly indexes through ctx.fetcher: Crossref, OpenAlex, Semantic Scholar and arXiv.

Base URLs come from the engine options (`service.crossref`, ...); a service without a URL is
never called. Only those configured base URLs are requested, so calls use trusted=True;
identifiers taken from the audited paper are percent-encoded into the path or query and can
never choose the host. Every answer is classified as FOUND, NOT_FOUND or INCONCLUSIVE:
timeouts, rate limits (429), server errors and unreadable bodies are INCONCLUSIVE and never
count as "not found". The contact e-mail, when configured, travels only in the User-Agent
header, so it never appears in a request URL or an evidence anchor.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final
from urllib.parse import quote, urlencode

from lxml import etree

from hulansiao.core.errors import AuditCancelledError, AuditTimeoutError, HulansiaoError
from hulansiao.core.models import ExternalSourceAnchor
from hulansiao.core.options import CONTACT_EMAIL, USER_AGENT, service_url
from hulansiao.core.ports import FetchResult
from hulansiao.core.xmlsafe import parse_xml
from hulansiao.engines.base import EngineContext

CACHE_TTL_S: Final = 86_400
#: Requests per audit across all services; later lookups are reported as not checked.
MAX_REQUESTS: Final = 600
#: Consecutive failures (429, 5xx, network errors) after which a service is skipped.
MAX_FAILURES: Final = 3
SEARCH_ROWS: Final = 5
ARXIV_BATCH: Final = 20
MAX_TITLE_CHARS: Final = 500
MAX_ABSTRACT_CHARS: Final = 20_000
MAX_ABSTRACT_WORDS: Final = 5_000
MAX_AUTHORS: Final = 100
S2_FIELDS: Final = "title,year,authors,externalIds,venue,abstract,url"
#: DOI prefixes registered with DataCite, not Crossref: a Crossref 404 says nothing about them.
DATACITE_PREFIXES: Final = frozenset(
    {"10.48550", "10.5281", "10.6084", "10.5061", "10.17605", "10.31219", "10.7910"}
)
RETRACTION_TYPES: Final = frozenset({"retraction", "withdrawal", "removal"})

_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"
_ARXIV_ID = re.compile(
    r"^(?:\d{2}(?:0[1-9]|1[0-2])\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?$"
)
_ARXIV_ABS = re.compile(r"arxiv\.org/abs/([^\s?#]+?)(v\d+)?$", re.IGNORECASE)
_VERSION = re.compile(r"v\d+$")
_EMAIL = re.compile(r"^[^@\s<>()\",;]+@[^@\s<>()\",;]+\.[A-Za-z]{2,}$")
_TAG = re.compile(r"<[^>]{0,200}>")
_DOT_SEGMENT = re.compile(r"(?:^|/)\.{1,2}(?:/|$)")
_SEARCH_NOISE = re.compile(r"[\"'():\[\]{}*?!^~\\]+")


class Service(StrEnum):
    CROSSREF = "crossref"
    OPENALEX = "openalex"
    SEMANTIC_SCHOLAR = "semantic_scholar"
    ARXIV = "arxiv"

    @property
    def label(self) -> str:
        return _LABELS[self]


_LABELS: Final = {
    Service.CROSSREF: "Crossref",
    Service.OPENALEX: "OpenAlex",
    Service.SEMANTIC_SCHOLAR: "Semantic Scholar",
    Service.ARXIV: "arXiv",
}
DOI_SERVICES: Final = (Service.CROSSREF, Service.OPENALEX, Service.SEMANTIC_SCHOLAR)
SEARCH_SERVICES: Final = (Service.CROSSREF, Service.OPENALEX, Service.SEMANTIC_SCHOLAR)


class Outcome(StrEnum):
    FOUND = "found"
    NOT_FOUND = "not_found"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class Retraction:
    kind: str
    notice_doi: str | None = None
    date: str | None = None


@dataclass(frozen=True)
class Work:
    """One record from an index, reduced to the fields the checks compare."""

    service: Service
    title: str
    authors: tuple[str, ...]
    year: int | None
    doi: str | None
    arxiv_id: str | None
    venue: str | None
    abstract: str | None
    landing_url: str | None
    retraction: Retraction | None = None

    @property
    def page_url(self) -> str | None:
        """Where a reader sees this work and its abstract."""
        if self.landing_url:
            return self.landing_url
        if self.doi:
            return f"https://doi.org/{self.doi}"
        return None

    @property
    def first_author(self) -> str:
        if not self.authors:
            return "unknown authors"
        family, _, given = self.authors[0].partition(",")
        name = family.strip() if given else self.authors[0].split()[-1]
        return name + (" et al." if len(self.authors) > 1 else "")


@dataclass(frozen=True)
class Lookup:
    """One request to one service and what it showed."""

    service: Service
    url: str
    outcome: Outcome
    status: int | None = None
    retrieved_at: datetime | None = None
    works: tuple[Work, ...] = ()
    reason: str = ""

    @property
    def answered(self) -> bool:
        return self.outcome is not Outcome.INCONCLUSIVE

    def anchor(self, quote: str | None = None) -> ExternalSourceAnchor:
        return ExternalSourceAnchor(
            url=self.url,
            source=self.service.value,
            retrieved_at=self.retrieved_at,
            status=self.status,
            quote=quote,
        )


Parser = Callable[[FetchResult], list[Work]]


class ScholarlyClient:
    """Lookups with memoisation, a request budget and a per-service failure breaker."""

    def __init__(self, ctx: EngineContext) -> None:
        self._ctx = ctx
        self._bases: dict[Service, str] = {}
        if ctx.fetcher is not None:
            for service in Service:
                base = service_url(ctx.options, service.value)
                if base:
                    self._bases[service] = base
        agent = ctx.options.get(USER_AGENT, "").strip() or "hulansiao"
        email = ctx.options.get(CONTACT_EMAIL, "").strip()
        if _EMAIL.match(email):
            agent = f"{agent} (mailto:{email})"
        self._headers = {"User-Agent": agent}
        self._memo: dict[str, Lookup] = {}
        self._failures: dict[Service, int] = dict.fromkeys(Service, 0)
        self._gaps: dict[Service, dict[str, None]] = {}
        self.requests = 0

    @property
    def services(self) -> tuple[Service, ...]:
        return tuple(self._bases)

    def has(self, service: Service) -> bool:
        return service in self._bases

    def gaps(self) -> dict[Service, list[str]]:
        """Why lookups went unanswered, per service, in the order first seen."""
        return {service: list(reasons) for service, reasons in self._gaps.items()}

    # ------------------------------------------------------------------ public lookups

    def doi(self, service: Service, doi: str) -> Lookup:
        """Look a DOI up in Crossref, OpenAlex or Semantic Scholar."""
        if _DOT_SEGMENT.search(doi):
            return Lookup(service, f"doi:{doi}", Outcome.INCONCLUSIVE, reason="malformed DOI")
        encoded = quote(doi, safe="/:;()")
        if service is Service.CROSSREF:
            return self._call(service, f"/works/{encoded}", {}, _crossref_work)
        if service is Service.OPENALEX:
            return self._call(service, f"/works/doi:{encoded}", {}, _openalex_work)
        if service is Service.SEMANTIC_SCHOLAR:
            path = f"/graph/v1/paper/DOI:{encoded}"
            return self._call(service, path, {"fields": S2_FIELDS}, _s2_paper)
        raise ValueError(f"{service.label} has no DOI lookup")

    def semantic_scholar_arxiv(self, identifier: str) -> Lookup:
        """Semantic Scholar's record for an arXiv id (it resolves ARXIV:<id> directly)."""
        bare = base_arxiv_id(identifier)
        if not _ARXIV_ID.match(bare):
            service = Service.SEMANTIC_SCHOLAR
            return Lookup(service, f"ARXIV:{bare}", Outcome.INCONCLUSIVE, reason="malformed id")
        path = f"/graph/v1/paper/ARXIV:{quote(bare, safe='/')}"
        return self._call(Service.SEMANTIC_SCHOLAR, path, {"fields": S2_FIELDS}, _s2_paper)

    def search(self, service: Service, *, title: str, bibliographic: str) -> Lookup:
        """Search by title (Crossref: the whole reference text, its bibliographic matcher)."""
        clean = " ".join(_SEARCH_NOISE.sub(" ", title).split())[:300]
        if service is Service.CROSSREF:
            query = " ".join(bibliographic.split())[:300]
            params = {"query.bibliographic": query, "rows": str(SEARCH_ROWS)}
            return self._call(service, "/works", params, _crossref_list)
        if service is Service.OPENALEX:
            params = {"search": clean, "per_page": str(SEARCH_ROWS)}
            return self._call(service, "/works", params, _openalex_list)
        if service is Service.SEMANTIC_SCHOLAR:
            params = {"query": clean, "limit": str(SEARCH_ROWS), "fields": S2_FIELDS}
            return self._call(service, "/graph/v1/paper/search", params, _s2_list)
        params = {"search_query": f'ti:"{clean}"', "max_results": str(SEARCH_ROWS)}
        return self._call(service, "/api/query", params, _arxiv_feed)

    def arxiv(self, identifiers: Sequence[str]) -> dict[str, Lookup]:
        """arXiv ids (with or without version) -> lookup; well-formed ids are batched."""
        unique = list(dict.fromkeys(identifiers))
        valid = [i for i in unique if _ARXIV_ID.match(i)]
        out: dict[str, Lookup] = {}
        for start in range(0, len(valid), ARXIV_BATCH):
            batch = valid[start : start + ARXIV_BATCH]
            params = {"id_list": ",".join(batch), "max_results": str(len(batch))}
            lookup = self._call(Service.ARXIV, "/api/query", params, _arxiv_feed)
            for identifier in batch:
                out[identifier] = _pick_arxiv(lookup, identifier)
        for identifier in unique:
            if identifier not in out:
                params = {"id_list": identifier, "max_results": "1"}
                lookup = self._call(Service.ARXIV, "/api/query", params, _arxiv_feed)
                out[identifier] = _pick_arxiv(lookup, identifier)
        return out

    # ------------------------------------------------------------------ transport

    def _call(
        self, service: Service, path: str, params: Mapping[str, str], parse: Parser
    ) -> Lookup:
        lookup = self._request(service, path, params, parse)
        if not lookup.answered:
            self._gaps.setdefault(service, {})[lookup.reason or "no answer"] = None
        return lookup

    def _request(
        self, service: Service, path: str, params: Mapping[str, str], parse: Parser
    ) -> Lookup:
        base = self._bases.get(service)
        display = (base or service.value) + path + ("?" + urlencode(params) if params else "")
        if display in self._memo:
            return self._memo[display]
        fetcher = self._ctx.fetcher
        if base is None or fetcher is None:
            return Lookup(service, display, Outcome.INCONCLUSIVE, reason="not configured")
        if self._failures[service] >= MAX_FAILURES:
            reason = f"skipped after {MAX_FAILURES} failed requests to {service.label}"
            return Lookup(service, display, Outcome.INCONCLUSIVE, reason=reason)
        if self.requests >= MAX_REQUESTS:
            reason = f"request budget of {MAX_REQUESTS} lookups reached"
            return Lookup(service, display, Outcome.INCONCLUSIVE, reason=reason)
        self._ctx.cancel.raise_if_cancelled()
        self.requests += 1
        try:
            result = fetcher.get(
                base + path,
                params=dict(params) or None,
                headers=self._headers,
                cache_ttl_s=CACHE_TTL_S,
                trusted=True,
            )
        except (AuditCancelledError, AuditTimeoutError):
            raise
        except (HulansiaoError, OSError) as exc:
            self._failures[service] += 1
            reason = f"{type(exc).__name__}: {exc}"[:200]
            return self._remember(Lookup(service, display, Outcome.INCONCLUSIVE, reason=reason))
        return self._remember(self._interpret(service, display, result, parse))

    def _interpret(
        self, service: Service, display: str, result: FetchResult, parse: Parser
    ) -> Lookup:
        status = result.status

        def answer(outcome: Outcome, works: Sequence[Work] = (), reason: str = "") -> Lookup:
            return Lookup(
                service, display, outcome, status, result.retrieved_at, tuple(works), reason
            )

        if status in (404, 410):
            self._failures[service] = 0
            return answer(Outcome.NOT_FOUND)
        if service is Service.ARXIV and status == 400 and _arxiv_error(result):
            self._failures[service] = 0
            return answer(Outcome.NOT_FOUND, reason="arXiv rejected the identifier as malformed")
        if not result.ok:
            if status == 429 or status >= 500 or status in (401, 403):
                self._failures[service] += 1
            return answer(Outcome.INCONCLUSIVE, reason=f"HTTP {status}")
        try:
            works = parse(result)
        except (ValueError, TypeError, KeyError, HulansiaoError) as exc:
            reason = f"unreadable {service.label} response ({type(exc).__name__})"
            return answer(Outcome.INCONCLUSIVE, reason=reason)
        self._failures[service] = 0
        return answer(Outcome.FOUND if works else Outcome.NOT_FOUND, works)

    def _remember(self, lookup: Lookup) -> Lookup:
        self._memo[lookup.url] = lookup
        return lookup


def is_datacite(doi: str) -> bool:
    return doi.split("/", 1)[0] in DATACITE_PREFIXES


def base_arxiv_id(identifier: str) -> str:
    return _VERSION.sub("", identifier)


def _pick_arxiv(lookup: Lookup, identifier: str) -> Lookup:
    """The part of a batched arXiv answer that concerns one identifier."""
    if lookup.outcome is Outcome.INCONCLUSIVE:
        return lookup
    wanted = base_arxiv_id(identifier)
    works = tuple(w for w in lookup.works if w.arxiv_id == wanted)
    outcome = Outcome.FOUND if works else Outcome.NOT_FOUND
    return Lookup(
        lookup.service,
        lookup.url,
        outcome,
        status=lookup.status,
        retrieved_at=lookup.retrieved_at,
        works=works,
        reason=lookup.reason,
    )


# --------------------------------------------------------------------------- parsing helpers


def _json(result: FetchResult) -> object:
    return json.loads(result.body)


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, dict) else {}


def _items(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _text(value: object, limit: int = MAX_TITLE_CHARS) -> str | None:
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, str) and v.strip()), None)
    if not isinstance(value, str):
        return None
    text = " ".join(html.unescape(_TAG.sub(" ", value)).split())
    return text[:limit] or None


def _year(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 1000 <= value <= 9999:
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}", value[:4]):
        return int(value[:4])
    return None


def _doi(value: object) -> str | None:
    text = _text(value)
    if text is None:
        return None
    text = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", text, flags=re.IGNORECASE)
    return text if text.startswith("10.") else None


def _abstract(value: object) -> str | None:
    text = _text(value, MAX_ABSTRACT_CHARS)
    if text is None:
        return None
    return re.sub(r"^abstract[\s.:]+", "", text, flags=re.IGNORECASE) or None


# --------------------------------------------------------------------------- Crossref


def _crossref_work(result: FetchResult) -> list[Work]:
    work = _crossref_item(_mapping(_mapping(_json(result)).get("message")))
    return [work] if work else []


def _crossref_list(result: FetchResult) -> list[Work]:
    message = _mapping(_mapping(_json(result)).get("message"))
    return [w for item in _items(message.get("items")) if (w := _crossref_item(_mapping(item)))]


def _crossref_item(item: Mapping[str, object]) -> Work | None:
    title = _text(item.get("title"))
    if title is None:
        return None
    authors: list[str] = []
    for entry in _items(item.get("author"))[:MAX_AUTHORS]:
        person = _mapping(entry)
        family, given = _text(person.get("family")), _text(person.get("given"))
        name = f"{family}, {given}" if family and given else family or _text(person.get("name"))
        if name:
            authors.append(name)
    year = None
    for key in ("issued", "published", "published-print", "published-online", "created"):
        parts = _items(_mapping(item.get(key)).get("date-parts"))
        first = _items(parts[0]) if parts else []
        year = _year(first[0]) if first else None
        if year:
            break
    doi = _doi(item.get("DOI"))
    retraction = None
    for update in _items(item.get("updated-by")):
        notice = _mapping(update)
        kind = _text(notice.get("type"))
        if kind and kind.lower() in RETRACTION_TYPES:
            stamp = _items(_mapping(notice.get("updated")).get("date-parts"))
            parts = [p for p in (_items(stamp[0]) if stamp else []) if isinstance(p, int)]
            date = "-".join(f"{p:02d}" for p in parts) or None
            retraction = Retraction(kind.lower(), _doi(notice.get("DOI")), date)
            break
    if retraction is None and re.match(r"^\s*retracted\b", title, re.IGNORECASE):
        retraction = Retraction("retraction")
    return Work(
        service=Service.CROSSREF,
        title=title,
        authors=tuple(authors),
        year=year,
        doi=doi,
        arxiv_id=None,
        venue=_text(item.get("container-title")),
        abstract=_abstract(item.get("abstract")),
        landing_url=_text(item.get("URL")) or (f"https://doi.org/{doi}" if doi else None),
        retraction=retraction,
    )


# --------------------------------------------------------------------------- OpenAlex


def _openalex_work(result: FetchResult) -> list[Work]:
    work = _openalex_item(_mapping(_json(result)))
    return [work] if work else []


def _openalex_list(result: FetchResult) -> list[Work]:
    body = _mapping(_json(result))
    return [w for item in _items(body.get("results")) if (w := _openalex_item(_mapping(item)))]


def _inverted_abstract(index: object) -> str | None:
    positions: dict[int, str] = {}
    for word, places in _mapping(index).items():
        for place in _items(places):
            if isinstance(place, int) and 0 <= place < MAX_ABSTRACT_WORDS:
                positions[place] = word
    if not positions:
        return None
    return _abstract(" ".join(positions[i] for i in sorted(positions)))


def _openalex_item(item: Mapping[str, object]) -> Work | None:
    title = _text(item.get("title")) or _text(item.get("display_name"))
    if title is None:
        return None
    authors = [
        name
        for entry in _items(item.get("authorships"))[:MAX_AUTHORS]
        if (name := _text(_mapping(_mapping(entry).get("author")).get("display_name")))
    ]
    ids = _mapping(item.get("ids"))
    arxiv = _text(ids.get("arxiv"))
    arxiv_match = _ARXIV_ABS.search(arxiv) if arxiv else None
    location = _mapping(item.get("primary_location"))
    doi = _doi(item.get("doi"))
    retracted = item.get("is_retracted") is True
    return Work(
        service=Service.OPENALEX,
        title=title,
        authors=tuple(authors),
        year=_year(item.get("publication_year")),
        doi=doi,
        arxiv_id=arxiv_match.group(1) if arxiv_match else None,
        venue=_text(_mapping(location.get("source")).get("display_name")),
        abstract=_inverted_abstract(item.get("abstract_inverted_index")),
        landing_url=_text(location.get("landing_page_url"))
        or (f"https://doi.org/{doi}" if doi else _text(item.get("id"))),
        retraction=Retraction("retraction") if retracted else None,
    )


# --------------------------------------------------------------------------- Semantic Scholar


def _s2_paper(result: FetchResult) -> list[Work]:
    work = _s2_item(_mapping(_json(result)))
    return [work] if work else []


def _s2_list(result: FetchResult) -> list[Work]:
    body = _mapping(_json(result))
    return [w for item in _items(body.get("data")) if (w := _s2_item(_mapping(item)))]


def _s2_item(item: Mapping[str, object]) -> Work | None:
    title = _text(item.get("title"))
    if title is None:
        return None
    authors = [
        name
        for entry in _items(item.get("authors"))[:MAX_AUTHORS]
        if (name := _text(_mapping(entry).get("name")))
    ]
    ids = _mapping(item.get("externalIds"))
    arxiv = _text(ids.get("ArXiv"))
    return Work(
        service=Service.SEMANTIC_SCHOLAR,
        title=title,
        authors=tuple(authors),
        year=_year(item.get("year")),
        doi=_doi(ids.get("DOI")),
        arxiv_id=base_arxiv_id(arxiv) if arxiv else None,
        venue=_text(item.get("venue")),
        abstract=_abstract(item.get("abstract")),
        landing_url=_text(item.get("url")),
    )


# --------------------------------------------------------------------------- arXiv


def _arxiv_error(result: FetchResult) -> bool:
    try:
        feed = parse_xml(result.body, part="arXiv feed")
    except HulansiaoError:
        return False
    return any(
        "/api/errors" in (e.findtext(_ATOM + "id") or "") for e in feed.iter(_ATOM + "entry")
    )


def _arxiv_feed(result: FetchResult) -> list[Work]:
    feed = parse_xml(result.body, part="arXiv feed")
    if feed.tag != _ATOM + "feed":
        raise ValueError("not an Atom feed")
    return [w for entry in feed.iter(_ATOM + "entry") if (w := _arxiv_entry(entry))]


def _arxiv_entry(entry: etree._Element) -> Work | None:
    match = _ARXIV_ABS.search((entry.findtext(_ATOM + "id") or "").strip())
    title = _text(entry.findtext(_ATOM + "title"))
    if match is None or title is None:
        return None
    identifier = match.group(1)
    authors = [
        name
        for author in entry.findall(_ATOM + "author")[:MAX_AUTHORS]
        if (name := _text(author.findtext(_ATOM + "name")))
    ]
    landing = next(
        (
            link.get("href")
            for link in entry.findall(_ATOM + "link")
            if link.get("rel") == "alternate" and link.get("href")
        ),
        None,
    )
    comment = _text(entry.findtext(_ARXIV_NS + "comment")) or ""
    withdrawn = re.search(r"\b(?:withdrawn|retracted)\b", comment, re.IGNORECASE)
    return Work(
        service=Service.ARXIV,
        title=title,
        authors=tuple(authors),
        year=_year(entry.findtext(_ATOM + "published") or ""),
        doi=_doi(entry.findtext(_ARXIV_NS + "doi")),
        arxiv_id=identifier,
        venue=_text(entry.findtext(_ARXIV_NS + "journal_ref")) or "arXiv",
        abstract=_abstract(entry.findtext(_ATOM + "summary")),
        landing_url=landing or f"https://arxiv.org/abs/{identifier}",
        retraction=Retraction("withdrawal") if withdrawn else None,
    )
