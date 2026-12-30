"""Wire contracts for the four in-process scholarly services."""

from __future__ import annotations

import hashlib
import json
from importlib.resources import files
from typing import Any

import pytest
from lxml import etree
from starlette.applications import Starlette
from starlette.testclient import TestClient

from hulansiao.core.xmlsafe import parse_xml
from hulansiao.mock_upstream import scholarly
from hulansiao.mock_upstream.scholarly import routes

client = TestClient(Starlette(routes=routes()))

_CR = "/crossref/works"
_OA = "/openalex/works"
_S2 = "/semantic_scholar/graph/v1/paper"
_GATED = "10.99999/flrt.2021.0014"
_RETRACTED = "10.99999/jnsm.2018.0107"
_NOTICE = "10.99999/jnsm.2020.0201"
_DATACITE = "10.48550/arXiv.1706.03762"
_ATTENTION = "Attention Is All You Need"
_PAPER_ID = "204e3073870fae3d05bcbc2f6a8e263d9b72e776"
_ABSTRACT = (
    "We report that synthetic data augmentation improves translation quality on every one of "
    "twelve tiny corpora, with gains between 3 and 7 BLEU."
)
_ATOM = "{http://www.w3.org/2005/Atom}"
_OS = "{http://a9.com/-/spec/opensearch/1.1/}"
_AX = "{http://arxiv.org/schemas/atom}"


def _json(path: str, status: int = 200, /, **params: str) -> dict[str, Any]:
    response = client.get(path, params=params)
    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert isinstance(body, dict)
    return body


def _feed(status: int = 200, **params: str) -> etree._Element:
    response = client.get("/arxiv/api/query", params=params)
    assert response.status_code == status
    assert response.headers["content-type"] == "application/atom+xml; charset=utf-8"
    assert response.content.startswith(b"<?xml")
    feed = parse_xml(response.content)
    assert feed.tag == _ATOM + "feed"
    return feed


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("fictional", 1, "fictional"),
        ("authors", [{"given": "Example", "family": None}], "family"),
        ("indexed_in", ["unknown"], "indexed_in"),
        ("openalex_id", None, "openalex"),
        ("published", "2026-02-30", "day"),
        ("arxiv", {"id": "1706.03762", "version": True}, "version"),
        ("update_to", [{"doi": 123}], "doi"),
    ],
)
def test_invalid_record(key: str, value: object, message: str) -> None:
    path = files("hulansiao.mock_upstream") / "data" / "scholarly" / "works.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["works"][0][key] = value
    with pytest.raises(ValueError, match=rf"works\[0\].*{message}"):
        scholarly._parse_works(json.dumps(payload))


def test_crossref_work_and_notice() -> None:
    relation = {
        "type": "retraction",
        "label": "Retraction",
        "source": "publisher",
        "updated": {"date-parts": [[2020, 3, 2]], "date-time": "2020-03-02T00:00:00Z"},
    }
    assert _json(f"{_CR}/{_RETRACTED.upper()}") == {
        "status": "ok",
        "message-type": "work",
        "message-version": "1.0.0",
        "message": {
            "DOI": _RETRACTED,
            "URL": f"https://doi.org/{_RETRACTED}",
            "title": ["Deterministic Gains from Synthetic Data Augmentation in Tiny Corpora"],
            "author": [
                {"given": "Petra", "family": "Holmgaard", "sequence": "first", "affiliation": []},
                {
                    "given": "Jonas",
                    "family": "Wrexley",
                    "sequence": "additional",
                    "affiliation": [],
                },
            ],
            "published": {"date-parts": [[2018, 5, 2]]},
            "issued": {"date-parts": [[2018, 5, 2]]},
            "container-title": ["Journal of Neural Sequence Modeling"],
            "publisher": "Fictional Academic Publishing",
            "type": "journal-article",
            "abstract": f"<jats:p>{_ABSTRACT}</jats:p>",
            "is-referenced-by-count": 0,
            "score": 1.0,
            "updated-by": [{"DOI": _NOTICE, **relation}],
        },
    }
    notice = _json(f"{_CR}/{_NOTICE}")["message"]
    assert notice["update-to"] == [{"DOI": _RETRACTED, **relation}]
    assert notice["author"] == []
    assert "updated-by" not in notice


@pytest.mark.parametrize("doi", ["10.99999/missing", _DATACITE])
def test_crossref_not_found(doi: str) -> None:
    response = client.get(f"{_CR}/{doi}")
    assert response.status_code == 404
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.text == "Resource not found."


def test_crossref_ranking_and_select() -> None:
    query = "Holmgaard 2018 neural corpora other words"
    result = _json(_CR, **{"query.bibliographic": query}, select="DOI,score,unknown")
    assert result == {
        "status": "ok",
        "message-type": "work-list",
        "message-version": "1.0.0",
        "message": {
            "facets": {},
            "total-results": 3,
            "items-per-page": 20,
            "query": {"start-index": 0, "search-terms": query},
            "items": [
                {"DOI": _RETRACTED, "score": 4.0},
                {"DOI": _NOTICE, "score": 2.0},
                {"DOI": _GATED, "score": 1.0},
            ],
        },
    }
    page = _json(_CR, **{"query.title": "synthetic"}, offset="1", rows="1", select="DOI")
    assert page["message"]["total-results"] == 2
    assert page["message"]["items"] == [{"DOI": _NOTICE}]
    assert _json(_CR, query="gated", rows="-1")["message"]["items"] == []


def test_crossref_filters() -> None:
    updates = _json(_CR, filter=f"updates:{_RETRACTED.upper()}", select="DOI")["message"]
    assert updates["items"] == [{"DOI": _NOTICE}]
    assert updates["query"] == {"start-index": 0, "search-terms": None}
    found = _json(_CR, filter=f"doi:{_GATED}", select="DOI", rows="1001")["message"]
    assert found["items"] == [{"DOI": _GATED}]
    assert found["items-per-page"] == 1000
    assert _json(_CR, filter=f"doi:{_DATACITE}")["message"]["total-results"] == 0
    assert _json(_CR, 400, filter="wrong:123") == {
        "status": "failed",
        "message-type": "validation-failure",
        "message": [
            {
                "type": "filter-not-available",
                "value": "wrong",
                "message": "Filter wrong specified but there is no such filter for this route.",
            }
        ],
    }


def test_openalex_lookup_and_abstract() -> None:
    work = _json(f"{_OA}/doi:{_RETRACTED.upper()}")
    assert work == _json(f"{_OA}/https://openalex.org/W0000000102")
    assert work["is_retracted"] is True
    assert work["publication_year"] == 2018
    assert work["publication_date"] == "2018-05-02"
    assert work["type"] == "article"
    assert work["title"] == work["display_name"]
    assert work["primary_location"] == {
        "landing_page_url": f"https://doi.org/{_RETRACTED}",
        "source": {"display_name": "Journal of Neural Sequence Modeling"},
    }
    assert [a["author_position"] for a in work["authorships"]] == ["first", "last"]
    words = [
        (i, word) for word, positions in work["abstract_inverted_index"].items() for i in positions
    ]
    assert sorted(words) == list(enumerate(_ABSTRACT.split(" ")))
    assert _json(f"{_OA}/W0000000101")["is_retracted"] is False
    assert _json(f"{_OA}/W0000000103")["is_retracted"] is False


def test_openalex_preprint_and_missing() -> None:
    work = _json(f"{_OA}/https://doi.org/{_DATACITE}")
    assert work["type"] == "preprint"
    assert work["ids"] == {
        "openalex": "https://openalex.org/W2626778328",
        "arxiv": "https://arxiv.org/abs/1706.03762",
        "doi": f"https://doi.org/{_DATACITE.lower()}",
    }
    assert work["authorships"][1]["author_position"] == "middle"
    assert work["primary_location"]["source"] is None
    assert _json(f"{_OA}/W999", 404) == {"error": "Not Found", "message": "Work W999 not found"}


def test_openalex_search_threshold_and_paging() -> None:
    query = "gated recurrent seeds absent gibberish absent"
    result = _json(_OA, search=query, select="id", per_page="500")
    assert result == {
        "meta": {
            "count": 1,
            "db_response_time_ms": 1,
            "page": 1,
            "per_page": 200,
            "groups_count": None,
        },
        "results": [{"id": "https://openalex.org/W0000000101"}],
        "group_by": [],
    }
    assert _json(_OA, search=query + " extra")["meta"]["count"] == 0
    assert _json(_OA, search="nonsense quux")["meta"]["count"] == 0
    page = _json(_OA, search="translation", per_page="0", page="2", select="doi")
    assert page["meta"]["count"] == 3
    assert page["results"] == [{"doi": f"https://doi.org/{_RETRACTED}"}]


def test_openalex_filters() -> None:
    clause = "title.search:tiny synthetic,is_retracted:true"
    assert _json(_OA, filter=clause, select="doi")["results"] == [
        {"doi": f"https://doi.org/{_RETRACTED}"}
    ]
    clause = f"doi:https://doi.org/{_NOTICE.upper()},is_retracted:false"
    assert _json(_OA, filter=clause, select="is_retracted")["results"] == [{"is_retracted": False}]
    assert _json(_OA, filter=f"doi:{_NOTICE},is_retracted:true")["results"] == []
    assert _json(_OA, filter="title.search:gated tiny")["results"] == []
    error = _json(_OA, 400, filter="missing:x")
    assert error["error"] == "Invalid query parameters error."
    assert error["message"].startswith("missing is not a valid field.")


def test_semantic_scholar_lookup_and_fields() -> None:
    paper = _json(f"{_S2}/dOi:{_DATACITE.upper()}")
    assert paper == _json(f"{_S2}/{_PAPER_ID}") == {"paperId": _PAPER_ID, "title": _ATTENTION}
    details = _json(f"{_S2}/ARXIV:1706.03762", fields="externalIds,isOpenAccess,venue,year")
    assert details == {
        "paperId": _PAPER_ID,
        "externalIds": {"DOI": _DATACITE, "ArXiv": "1706.03762"},
        "isOpenAccess": True,
        "venue": "",
        "year": 2017,
    }
    fields = "authors,abstract,publicationDate,publicationTypes,isOpenAccess,url"
    journal = _json(f"{_S2}/DOI:{_RETRACTED}", fields=fields)
    assert journal["authors"][0] == {"authorId": None, "name": "Petra Holmgaard"}
    assert journal["abstract"] == _ABSTRACT
    assert journal["publicationDate"] == "2018-05-02"
    assert journal["publicationTypes"] == ["JournalArticle"]
    assert journal["isOpenAccess"] is False
    assert journal["url"] == "https://www.semanticscholar.org/paper/" + journal["paperId"]
    assert _json(f"{_S2}/DOI:{_GATED}", fields=fields)["publicationTypes"] == ["Conference"]


def test_semantic_scholar_errors() -> None:
    assert _json(f"{_S2}/{_PAPER_ID}", 400, fields="year,nope") == {
        "error": "Unrecognized or unsupported fields: [nope]"
    }
    assert _json(f"{_S2}/DOI:{_NOTICE}", 404) == {"error": f"Paper with id DOI:{_NOTICE} not found"}
    assert _json(f"{_S2}/search", 400) == {"error": "Missing required parameter: 'query'"}


def test_semantic_scholar_search() -> None:
    path = f"{_S2}/search"
    first = _json(path, query="translation", limit="2", fields="year")
    assert first["total"] == 3
    assert first["offset"] == 0
    assert first["next"] == 2
    assert [p["year"] for p in first["data"]] == [2018, 2017]
    assert first["data"][1] == {"paperId": _PAPER_ID, "year": 2017}
    last = _json(path, query="translation", offset="2", fields="year")
    assert last["data"][0]["year"] == 2021
    assert "next" not in last
    query = "attention recurrent convolutions missing absent"
    assert _json(path, query=query)["data"] == [{"paperId": _PAPER_ID, "title": _ATTENTION}]
    assert _json(path, query=query + " extra")["total"] == 0


def test_arxiv_feed_and_entry() -> None:
    feed = _feed(id_list="1706.03762")
    assert [child.tag for child in feed] == [
        _ATOM + "id",
        _ATOM + "title",
        _ATOM + "updated",
        _OS + "itemsPerPage",
        _OS + "totalResults",
        _OS + "startIndex",
        _ATOM + "entry",
    ]
    criteria = "search_query=&id_list=1706.03762&start=0&max_results=10"
    digest = hashlib.sha1(criteria.encode(), usedforsecurity=False).hexdigest()
    assert feed.findtext(_ATOM + "id") == "https://arxiv.org/api/" + digest
    assert feed.findtext(_ATOM + "title") == "arXiv Query: " + criteria
    assert feed.findtext(_ATOM + "updated") == "2026-12-30T00:00:00Z"
    assert feed.findtext(_OS + "totalResults") == "1"
    assert feed.findtext(_OS + "itemsPerPage") == "10"
    entry = feed.find(_ATOM + "entry")
    assert entry is not None
    assert entry.findtext(_ATOM + "id") == "http://arxiv.org/abs/1706.03762v7"
    assert entry.findtext(_ATOM + "title") == _ATTENTION
    assert entry.findtext(_ATOM + "updated") == "2023-08-02T00:41:18Z"
    assert entry.findtext(_ATOM + "published") == "2017-06-12T17:57:34Z"
    assert (
        entry.findtext(_ATOM + "summary")
        == _json(f"{_S2}/{_PAPER_ID}", fields="abstract")["abstract"]
    )
    assert [a.findtext(_ATOM + "name") for a in entry.findall(_ATOM + "author")] == [
        "Ashish Vaswani",
        "Noam Shazeer",
        "Niki Parmar",
        "Jakob Uszkoreit",
        "Llion Jones",
        "Aidan N. Gomez",
        "Lukasz Kaiser",
        "Illia Polosukhin",
    ]
    assert [dict(link.attrib) for link in entry.findall(_ATOM + "link")] == [
        {"rel": "alternate", "type": "text/html", "href": "https://arxiv.org/abs/1706.03762v7"},
        {
            "rel": "related",
            "type": "application/pdf",
            "title": "pdf",
            "href": "https://arxiv.org/pdf/1706.03762v7",
        },
    ]
    assert [node.get("term") for node in entry.findall(_ATOM + "category")] == ["cs.CL", "cs.LG"]
    assert entry.find(_AX + "primary_category[@term='cs.CL']") is not None
    assert entry.findtext(_AX + "comment") == "15 pages, 5 figures"
    assert entry.find(_AX + "doi") is None


def test_arxiv_version_and_paging() -> None:
    ids = "hep-th/9901001,1706.03762v1,2210.0001"
    feed = _feed(id_list=ids)
    assert feed.findtext(_OS + "totalResults") == "1"
    assert feed.findtext(f"{_ATOM}entry/{_ATOM}id") == "http://arxiv.org/abs/1706.03762v7"
    page = _feed(id_list=ids, start="1", max_results="2")
    assert page.findtext(_OS + "totalResults") == "1"
    assert page.findtext(_OS + "itemsPerPage") == "2"
    assert page.findtext(_OS + "startIndex") == "1"
    assert page.find(_ATOM + "entry") is None
    assert _feed(id_list=ids, max_results="0").find(_ATOM + "entry") is None


@pytest.mark.parametrize("identifier", ["hep-th/9901001v2", "2210.0001", "9999.99999"])
def test_arxiv_unknown(identifier: str) -> None:
    feed = _feed(id_list=identifier)
    assert feed.findtext(_OS + "totalResults") == "0"
    assert feed.find(_ATOM + "entry") is None


def test_arxiv_malformed() -> None:
    feed = _feed(400, id_list="1706.03762,bad&id", start="5")
    assert feed.findtext(_ATOM + "title") == "arXiv Search Results"
    assert feed.findtext(_OS + "totalResults") == "1"
    assert feed.findtext(_OS + "itemsPerPage") == "1"
    assert feed.findtext(_OS + "startIndex") == "0"
    (entry,) = feed.findall(_ATOM + "entry")
    assert (
        entry.findtext(_ATOM + "id")
        == "https://arxiv.org/api/errors#incorrect_id_format_for_bad&id"
    )
    assert entry.findtext(_ATOM + "title") == "Error"
    assert entry.findtext(_ATOM + "summary") == "incorrect id format for bad&id"
    assert entry.findtext(f"{_ATOM}author/{_ATOM}name") == "arXiv api core"


@pytest.mark.parametrize(
    ("query", "count"),
    [
        ('ti:"Attention Is All You Need"', 1),
        ('ti:"Need attention"', 0),
        ("ti:need attention", 1),
        ("au:vaswani", 1),
        ("au:Ashish", 0),
        ("ti:attention AND au:Jones AND abs:Transformer", 1),
        ("all:Ashish", 1),
        ("ti:attention AND abs:giraffe", 0),
        ("unknown:attention", 0),
    ],
)
def test_arxiv_search(query: str, count: int) -> None:
    feed = _feed(search_query=query)
    assert feed.findtext(_OS + "totalResults") == str(count)
    assert len(feed.findall(_ATOM + "entry")) == count


def test_arxiv_query_intersects_ids() -> None:
    assert _feed(id_list="1706.03762", search_query="au:Kaiser").find(_ATOM + "entry") is not None
    assert _feed(id_list="1706.03762", search_query="au:Quennell").find(_ATOM + "entry") is None
    assert (
        _feed(id_list="hep-th/9901001", search_query="ti:attention").find(_ATOM + "entry") is None
    )
