"""Scholarly part of the Local Mock Upstream: Crossref, OpenAlex, Semantic Scholar, arXiv.

Each service is a wire-compatible subset of the real API, mounted under its service name so
`service.<name>` options can point at it (`{mock}/crossref`, `{mock}/openalex`, ...):

- Crossref REST: `/crossref/works/{doi}`, `/crossref/works?query.bibliographic=...&filter=...`
- OpenAlex: `/openalex/works/doi:{doi}`, `/openalex/works?search=...&filter=...`
- Semantic Scholar Graph: `/semantic_scholar/graph/v1/paper/{DOI:..|ARXIV:..|paperId}`,
  `/semantic_scholar/graph/v1/paper/search?query=...`
- arXiv Atom API: `/arxiv/api/query?id_list=...&search_query=...`

Records live in `data/scholarly/works.json`; a service only answers for the works whose
`indexed_in` names it. Unknown identifiers get the real services' not-found shapes (Crossref
plain-text 404, OpenAlex and Semantic Scholar JSON 404, arXiv empty feed or HTTP 400 error feed).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from functools import cache
from importlib.resources import files
from typing import NamedTuple
from xml.sax.saxutils import escape

from lxml import etree
from starlette.datastructures import QueryParams
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Mount, Route

_DOI = "https://doi.org/"
_OA = "https://openalex.org/"
_ABS = "https://arxiv.org/abs/"
_ARXIV_ID = re.compile(r"(?:[0-9]{4}\.[0-9]{4,5}|[a-zA-Z][a-zA-Z.-]*/[0-9]{7})")
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_SERVICES = {"crossref", "openalex", "semantic_scholar", "arxiv"}
type _Object = dict[str, object]


class _Update(NamedTuple):
    doi: str
    kind: str
    label: str
    when: date


class _Arxiv(NamedTuple):
    id: str
    version: int
    published: str
    updated: str
    primary: str
    categories: tuple[str, ...]
    comment: str | None


@dataclass(frozen=True, slots=True)
class _Work:
    title: str
    authors: tuple[tuple[str, str], ...]
    published: date
    kind: str
    venue: str | None
    publisher: str | None
    abstract: str | None
    doi: str | None
    arxiv: _Arxiv | None
    openalex_id: str | None
    paper_id: str | None
    indexed_in: frozenset[str]
    update_to: tuple[_Update, ...]


def _object(value: object) -> _Object:
    if not isinstance(value, dict):
        raise TypeError("expected a JSON object")
    return value


def _array(row: _Object, key: str) -> list[object]:
    value = row[key]
    if not isinstance(value, list):
        raise TypeError(f"{key} must be an array")
    return value


def _string(value: object, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a nonempty string")
    if _INVALID_XML.search(value):
        raise ValueError(f"{key} contains invalid XML characters")
    return value


def _text(row: _Object, key: str) -> str:
    return _string(row[key], key)


def _optional(row: _Object, key: str) -> str | None:
    return None if row[key] is None else _text(row, key)


def _date(row: _Object, key: str) -> date:
    value = _text(row, key)
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError(f"{key} must be YYYY-MM-DD")
    return parsed


def _read_arxiv(value: object) -> _Arxiv | None:
    if value is None:
        return None
    row = _object(value)
    identifier, version = _text(row, "id"), row["version"]
    if not _ARXIV_ID.fullmatch(identifier):
        raise ValueError("invalid arxiv.id")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError("arxiv.version must be a positive integer")
    published, updated = _text(row, "published"), _text(row, "updated")
    for stamp in (published, updated):
        if not stamp.endswith("Z") or not datetime.fromisoformat(stamp).tzinfo:
            raise ValueError("expected a UTC arXiv timestamp")
    primary = _text(row, "primary_category")
    categories = tuple(_string(c, "category") for c in _array(row, "categories"))
    if primary not in categories:
        raise ValueError("arxiv.categories must include primary_category")
    return _Arxiv(
        identifier, version, published, updated, primary, categories, _optional(row, "comment")
    )


def _read_work(row: _Object) -> _Work:
    _text(row, "key")
    _text(row, "provenance")
    if not isinstance(row["fictional"], bool):
        raise TypeError("fictional must be a boolean")
    services = frozenset(_string(s, "indexed_in") for s in _array(row, "indexed_in"))
    if not services <= _SERVICES:
        raise ValueError(f"unknown services in indexed_in: {sorted(services - _SERVICES)}")
    doi = _optional(row, "doi")
    arxiv = _read_arxiv(row["arxiv"])
    oa, paper = _optional(row, "openalex_id"), _optional(row, "s2_paper_id")
    if oa and not re.fullmatch(r"W[0-9]+", oa):
        raise ValueError("invalid openalex_id")
    if paper and not re.fullmatch(r"[0-9a-fA-F]{40}", paper):
        raise ValueError("invalid s2_paper_id")
    ids = {"crossref": doi, "arxiv": arxiv, "openalex": oa, "semantic_scholar": paper}
    for service, service_id in ids.items():
        if service in services and service_id is None:
            raise ValueError(f"missing identifier for {service}")
    authors = tuple(
        (_text(a, "given"), _text(a, "family")) for a in map(_object, _array(row, "authors"))
    )
    updates = tuple(
        _Update(_text(u, "doi"), _text(u, "type"), _text(u, "label"), _date(u, "date"))
        for u in map(_object, _array(row, "update_to"))
    )
    for identifier in (doi, *(u.doi for u in updates)):
        if identifier and not re.fullmatch(r"10\.[0-9]{4,9}/\S+", identifier):
            raise ValueError(f"invalid DOI {identifier!r}")
    return _Work(
        _text(row, "title"),
        authors,
        _date(row, "published"),
        _text(row, "type"),
        _optional(row, "venue"),
        _optional(row, "publisher"),
        _optional(row, "abstract"),
        doi,
        arxiv,
        oa,
        paper,
        services,
        updates,
    )


def _parse_works(text: str) -> tuple[_Work, ...]:
    """Validate works.json text; errors name the record that failed."""
    location = "works.json"
    records: list[_Work] = []
    try:
        root = _object(json.loads(text))
        _text(root, "about")
        for index, item in enumerate(_array(root, "works")):
            location = f"works.json works[{index}]"
            records.append(_read_work(_object(item)))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{location}: invalid or missing field: {exc}") from exc
    return tuple(records)


@cache
def _works() -> tuple[_Work, ...]:
    path = files("hulansiao.mock_upstream") / "data" / "scholarly" / "works.json"
    return _parse_works(path.read_text(encoding="utf-8"))


def _visible(service: str) -> list[_Work]:
    return [w for w in _works() if service in w.indexed_in]


def _doi(value: str | None) -> str:
    return (value or "").lower().removeprefix(_DOI)


def _incoming(work: _Work) -> list[tuple[_Work, _Update]]:
    return [
        (notice, update)
        for notice in _works()
        if notice is not work
        for update in notice.update_to
        if _doi(update.doi) == _doi(work.doi)
    ]


def _number(
    params: QueryParams, key: str, default: int, low: int = 0, high: int | None = None
) -> int:
    try:
        value = max(low, int(params.get(key, str(default))))
    except ValueError:
        return default
    return min(high, value) if high is not None else value


def _select(item: _Object, fields: str | None) -> _Object:
    if fields is None:
        return item
    return {key: item[key] for key in fields.split(",") if key in item}


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]{3,}", text.lower()))


def _rank(works: list[_Work], query: str | None, service: str) -> list[tuple[_Work, float]]:
    if query is None:
        return [(w, 1.0) for w in works]
    terms = _tokens(query)
    ranked: list[tuple[_Work, float]] = []
    for w in works:
        if service == "crossref":
            families = " ".join(family for _, family in w.authors)
            text = f"{w.title} {families} {w.published.year} {w.venue or ''}"
        else:
            text = f"{w.title} {w.abstract or ''}"
        score = len(terms & _tokens(text))
        if score and (service == "crossref" or score >= 0.6 * len(terms)):
            ranked.append((w, float(score)))

    def ordering(pair: tuple[_Work, float]) -> tuple[float, str]:
        work, overlap = pair
        ids = {
            "crossref": _doi(work.doi),
            "openalex": work.openalex_id,
            "semantic_scholar": work.paper_id,
        }
        return -overlap, ids[service] or ""

    return sorted(ranked, key=ordering)


def _parts(day: date) -> list[list[int]]:
    return [[day.year, day.month, day.day]]


def _relation(update: _Update, doi: str | None) -> _Object:
    return {
        "DOI": doi,
        "type": update.kind,
        "label": update.label,
        "source": "publisher",
        "updated": {"date-parts": _parts(update.when), "date-time": f"{update.when}T00:00:00Z"},
    }


def _crossref_work(w: _Work, score: float = 1.0) -> _Object:
    item: _Object = {
        "DOI": w.doi,
        "URL": f"{_DOI}{w.doi}",
        "title": [w.title],
        "author": [
            {"given": g, "family": f, "sequence": "additional" if i else "first", "affiliation": []}
            for i, (g, f) in enumerate(w.authors)
        ],
        "published": {"date-parts": _parts(w.published)},
        "issued": {"date-parts": _parts(w.published)},
        "container-title": [w.venue] if w.venue else [],
        "type": w.kind,
        "is-referenced-by-count": 0,
        "score": score,
    }
    if w.publisher:
        item["publisher"] = w.publisher
    if w.abstract is not None:
        item["abstract"] = f"<jats:p>{escape(w.abstract)}</jats:p>"
    if w.update_to:
        item["update-to"] = [_relation(u, u.doi) for u in w.update_to]
    incoming = [_relation(u, n.doi) for n, u in _incoming(w) if "crossref" in n.indexed_in]
    if incoming:
        item["updated-by"] = incoming
    return item


def _crossref_response(kind: str, message: _Object) -> JSONResponse:
    return JSONResponse(
        {"status": "ok", "message-type": kind, "message-version": "1.0.0", "message": message}
    )


async def _crossref_lookup(request: Request) -> Response:
    doi = _doi(request.path_params["doi"])
    for w in _visible("crossref"):
        if _doi(w.doi) == doi:
            return _crossref_response("work", _crossref_work(w))
    return PlainTextResponse("Resource not found.", status_code=404)


async def _crossref_list(request: Request) -> JSONResponse:
    params = request.query_params
    works = _visible("crossref")
    if "filter" in params:
        name, _, value = params["filter"].partition(":")
        doi = _doi(value)
        if name == "updates":
            works = [w for w in works if any(_doi(u.doi) == doi for u in w.update_to)]
        elif name == "doi":
            works = [w for w in works if _doi(w.doi) == doi]
        else:
            return JSONResponse(
                {
                    "status": "failed",
                    "message-type": "validation-failure",
                    "message": [
                        {
                            "type": "filter-not-available",
                            "value": name,
                            "message": f"Filter {name} specified but there is no such "
                            "filter for this route.",
                        }
                    ],
                },
                status_code=400,
            )
    query = next(
        (params[k] for k in ("query.bibliographic", "query.title", "query") if k in params), None
    )
    ranked = _rank(works, query, "crossref")
    rows, offset = _number(params, "rows", 20, high=1000), _number(params, "offset", 0)
    items = [
        _select(_crossref_work(w, score), params.get("select"))
        for w, score in ranked[offset : offset + rows]
    ]
    return _crossref_response(
        "work-list",
        {
            "facets": {},
            "total-results": len(ranked),
            "items": items,
            "items-per-page": rows,
            "query": {"start-index": offset, "search-terms": query},
        },
    )


def _inverted(abstract: str | None) -> dict[str, list[int]] | None:
    if abstract is None:
        return None
    index: dict[str, list[int]] = {}
    for position, word in enumerate(abstract.split(" ")):
        index.setdefault(word, []).append(position)
    return index


def _is_retracted(w: _Work) -> bool:
    return any(u.kind in {"retraction", "withdrawal", "removal"} for _, u in _incoming(w))


def _openalex_work(w: _Work) -> _Object:
    identifier = f"{_OA}{w.openalex_id}"
    doi = _DOI + _doi(w.doi) if w.doi else None
    ids = {"openalex": identifier}
    if doi:
        ids["doi"] = doi
    if w.arxiv:
        ids["arxiv"] = _ABS + w.arxiv.id
    authorships: list[_Object] = []
    for i, (given, family) in enumerate(w.authors):
        name = f"{given} {family}"
        position = "first" if i == 0 else "last" if i == len(w.authors) - 1 else "middle"
        authorships.append(
            {
                "author_position": position,
                "author": {"id": None, "display_name": name},
                "raw_author_name": name,
                "institutions": [],
            }
        )
    return {
        "id": identifier,
        "doi": doi,
        "title": w.title,
        "display_name": w.title,
        "publication_year": w.published.year,
        "publication_date": w.published.isoformat(),
        "type": "preprint" if w.kind == "posted-content" else "article",
        "is_retracted": _is_retracted(w),
        "authorships": authorships,
        "primary_location": {
            "landing_page_url": doi or ids.get("arxiv"),
            "source": {"display_name": w.venue} if w.venue else None,
        },
        "ids": ids,
        "abstract_inverted_index": _inverted(w.abstract),
        "cited_by_count": 0,
    }


async def _openalex_lookup(request: Request) -> JSONResponse:
    key: str = request.path_params["work_id"]
    for w in _visible("openalex"):
        if key.lower().startswith(("doi:", _DOI)):
            match = w.doi is not None and _doi(key.lower().removeprefix("doi:")) == _doi(w.doi)
        else:
            match = key.removeprefix(_OA) == w.openalex_id
        if match:
            return JSONResponse(_openalex_work(w))
    return JSONResponse({"error": "Not Found", "message": f"Work {key} not found"}, status_code=404)


async def _openalex_list(request: Request) -> JSONResponse:
    params = request.query_params
    works = _visible("openalex")
    for clause in params.get("filter", "").split(","):
        if not clause:
            continue
        name, _, value = clause.partition(":")
        if name == "doi":
            works = [w for w in works if w.doi and _doi(w.doi) == _doi(value)]
        elif name == "title.search":
            terms = _tokens(value)
            works = [w for w in works if terms <= _tokens(w.title)]
        elif name == "is_retracted":
            expected = {"true": True, "false": False}.get(value)
            works = [w for w in works if _is_retracted(w) is expected]
        else:
            return JSONResponse(
                {
                    "error": "Invalid query parameters error.",
                    "message": f"{name} is not a valid field. "
                    "Valid fields are doi, title.search, is_retracted.",
                },
                status_code=400,
            )
    ranked = _rank(works, params.get("search"), "openalex")
    size, page = _number(params, "per_page", 25, 1, 200), _number(params, "page", 1, 1)
    results = [
        _select(_openalex_work(w), params.get("select"))
        for w, _ in ranked[(page - 1) * size : page * size]
    ]
    return JSONResponse(
        {
            "meta": {
                "count": len(ranked),
                "db_response_time_ms": 1,
                "page": page,
                "per_page": size,
                "groups_count": None,
            },
            "results": results,
            "group_by": [],
        }
    )


_PAPER_FIELDS = {
    "paperId",
    "title",
    "abstract",
    "year",
    "venue",
    "publicationDate",
    "url",
    "authors",
    "externalIds",
    "isOpenAccess",
    "publicationTypes",
}


def _paper(w: _Work, fields: str) -> _Object:
    ids: dict[str, str] = {}
    if w.doi:
        ids["DOI"] = w.doi
    if w.arxiv:
        ids["ArXiv"] = w.arxiv.id
    types = {"journal-article": ["JournalArticle"], "proceedings-article": ["Conference"]}
    return _select(
        {
            "paperId": w.paper_id,
            "title": w.title,
            "abstract": w.abstract,
            "year": w.published.year,
            "venue": w.venue or "",
            "publicationDate": w.published.isoformat(),
            "url": f"https://www.semanticscholar.org/paper/{w.paper_id}",
            "authors": [{"authorId": None, "name": f"{g} {f}"} for g, f in w.authors],
            "externalIds": ids,
            "isOpenAccess": w.arxiv is not None,
            "publicationTypes": types.get(w.kind),
        },
        "paperId," + fields,
    )


async def _semantic_scholar(request: Request) -> JSONResponse:
    params = request.query_params
    key: str | None = request.path_params.get("paper_id")
    if key is None and "query" not in params:
        return JSONResponse({"error": "Missing required parameter: 'query'"}, status_code=400)
    fields = params.get("fields", "title")
    unknown = [field for field in fields.split(",") if field not in _PAPER_FIELDS]
    if unknown:
        return JSONResponse(
            {"error": f"Unrecognized or unsupported fields: [{', '.join(unknown)}]"},
            status_code=400,
        )
    works = _visible("semantic_scholar")
    if key is not None:
        prefix, _, value = key.partition(":")
        for w in works:
            if prefix.lower() == "doi":
                match = w.doi is not None and _doi(value) == _doi(w.doi)
            elif prefix.lower() == "arxiv":
                match = w.arxiv is not None and value == w.arxiv.id
            else:
                match = key.lower() == (w.paper_id or "").lower()
            if match:
                return JSONResponse(_paper(w, fields))
        return JSONResponse({"error": f"Paper with id {key} not found"}, status_code=404)
    ranked = _rank(works, params["query"], "semantic_scholar")
    limit, offset = _number(params, "limit", 10, 1, 100), _number(params, "offset", 0)
    data = [_paper(w, fields) for w, _ in ranked[offset : offset + limit]]
    result: _Object = {"total": len(ranked), "offset": offset, "data": data}
    if offset + len(data) < len(ranked):
        result["next"] = offset + len(data)
    return JSONResponse(result)


_ATOM = "http://www.w3.org/2005/Atom"
_OS = "http://a9.com/-/spec/opensearch/1.1/"
_ARXIV = "http://arxiv.org/schemas/atom"


def _matches(w: _Work, query: str) -> bool:
    families = " ".join(f for _, f in w.authors)
    authors = " ".join(f"{g} {f}" for g, f in w.authors)
    fields = {
        "ti": w.title,
        "au": families,
        "abs": w.abstract or "",
        "all": f"{w.title} {w.abstract or ''} {authors}",
    }
    for term in query.split(" AND "):
        prefix, _, value = term.partition(":")
        if prefix not in fields:
            return False
        words = re.findall(r"[^\W_]+", fields[prefix].lower())
        tokens = re.findall(r"[^\W_]+", value.lower())
        if not tokens:
            return False
        if value.startswith('"') and value.endswith('"'):
            # Consuming the iterator preserves order while allowing intervening words.
            remaining = iter(words)
            if not all(token in remaining for token in tokens):
                return False
        elif not set(tokens).issubset(words):
            return False
    return True


def _child(
    parent: etree._Element, tag: str, text: str | None = None, **attrs: str
) -> etree._Element:
    node = etree.SubElement(parent, tag, attrib=attrs)
    node.text = _INVALID_XML.sub("\ufffd", text) if text is not None else None
    return node


def _entry(feed: etree._Element, w: _Work, arxiv: _Arxiv) -> None:
    identifier = f"{arxiv.id}v{arxiv.version}"
    entry = _child(feed, "entry")
    _child(entry, "id", f"http://arxiv.org/abs/{identifier}")
    _child(entry, "title", w.title)
    _child(entry, "updated", arxiv.updated)
    _child(entry, "link", rel="alternate", type="text/html", href=_ABS + identifier)
    _child(
        entry,
        "link",
        rel="related",
        type="application/pdf",
        title="pdf",
        href=f"https://arxiv.org/pdf/{identifier}",
    )
    _child(entry, "summary", w.abstract)
    for category in arxiv.categories:
        _child(entry, "category", term=category, scheme=_ARXIV)
    _child(entry, "published", arxiv.published)
    if arxiv.comment:
        _child(entry, f"{{{_ARXIV}}}comment", arxiv.comment)
    _child(entry, f"{{{_ARXIV}}}primary_category", term=arxiv.primary)
    for given, family in w.authors:
        _child(_child(entry, "author"), "name", f"{given} {family}")
    if w.doi and not w.doi.lower().startswith("10.48550/arxiv."):
        _child(entry, f"{{{_ARXIV}}}doi", w.doi)


async def _arxiv_query(request: Request) -> Response:
    params = request.query_params
    query, id_list = params.get("search_query", ""), params.get("id_list", "")
    start, size = _number(params, "start", 0), _number(params, "max_results", 10)
    criteria = f"search_query={query}&id_list={id_list}&start={start}&max_results={size}"
    digest = hashlib.sha1(criteria.encode(), usedforsecurity=False).hexdigest()
    ids: set[str] = set()
    error = None
    for raw in id_list.split(",") if id_list else []:
        identifier = re.sub(r"v[0-9]+$", "", raw.strip())
        if not _ARXIV_ID.fullmatch(identifier):
            error = raw
            break
        ids.add(identifier)
    matches = [
        (w, w.arxiv)
        for w in _visible("arxiv")
        if w.arxiv and (not ids or w.arxiv.id in ids) and (not query or _matches(w, query))
    ]
    title = f"arXiv Query: {criteria}"
    if error is not None:
        start, size, title = 0, 1, "arXiv Search Results"
    feed = etree.Element("feed", nsmap={None: _ATOM, "opensearch": _OS, "arxiv": _ARXIV})
    _child(feed, "id", "https://arxiv.org/api/" + digest)
    _child(feed, "title", title)
    _child(feed, "updated", "2026-12-30T00:00:00Z")
    _child(feed, f"{{{_OS}}}itemsPerPage", str(size))
    _child(feed, f"{{{_OS}}}totalResults", "1" if error is not None else str(len(matches)))
    _child(feed, f"{{{_OS}}}startIndex", str(start))
    if error is not None:
        entry = _child(feed, "entry")
        _child(entry, "id", f"https://arxiv.org/api/errors#incorrect_id_format_for_{error}")
        _child(entry, "title", "Error")
        _child(entry, "summary", f"incorrect id format for {error}")
        _child(_child(entry, "author"), "name", "arXiv api core")
    else:
        for work, arxiv in matches[start : start + size]:
            _entry(feed, work, arxiv)
    return Response(
        etree.tostring(feed, pretty_print=True, xml_declaration=True, encoding="UTF-8"),
        status_code=400 if error is not None else 200,
        media_type="application/atom+xml; charset=utf-8",
    )


def routes() -> list[BaseRoute]:
    """Mounts for /crossref, /openalex, /semantic_scholar and /arxiv."""
    return [
        Mount(
            "/crossref",
            routes=[
                Route("/works/{doi:path}", _crossref_lookup),
                Route("/works", _crossref_list),
            ],
        ),
        Mount(
            "/openalex",
            routes=[
                Route("/works/{work_id:path}", _openalex_lookup),
                Route("/works", _openalex_list),
            ],
        ),
        Mount(
            "/semantic_scholar",
            routes=[
                Route("/graph/v1/paper/search", _semantic_scholar),
                Route("/graph/v1/paper/{paper_id:path}", _semantic_scholar),
            ],
        ),
        Mount("/arxiv", routes=[Route("/api/query", _arxiv_query)]),
    ]
