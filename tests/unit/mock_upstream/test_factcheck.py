"""Local Mock Upstream: Cofacts GraphQL subset, TFC (WordPress), MyGoPen (Blogger) and the
synthetic news articles, served in process (no sockets)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from hulansiao.core.xmlsafe import parse_xml
from hulansiao.mock_upstream import factcheck, news
from hulansiao.mock_upstream.factcheck import (
    GraphQLError,
    fact_check_data,
    minimum_should_match,
    rank_articles,
    terms,
    wp_rendered,
)
from hulansiao.mock_upstream.news import article_bytes, article_slugs

MOCK_BASE = "http://mock-upstream.test"
SUBSIDY = "霧港市政府明年起將補助每戶購買家用儲能設備5萬元"
APP: dict[str, str] = {"x-app-id": "mock-upstream-tests"}
#: The query shape a Cofacts API client sends (the news engine sends this one).
QUERY = """query ($text: String!, $first: Int!) {
  ListArticles(
    filter: {moreLikeThis: {like: $text, minimumShouldMatch: "10%"}}
    orderBy: [{_score: DESC}]
    first: $first
  ) {
    edges {
      score
      node {
        id
        text
        articleReplies(status: NORMAL) {
          replyType
          reply { id type text reference }
        }
      }
    }
  }
}"""


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = Starlette(routes=[*factcheck.routes(), *news.routes()])
    with TestClient(app, base_url=MOCK_BASE) as test_client:
        yield test_client


def _graphql(client: TestClient, query: str, variables: object = None) -> tuple[int, object]:
    body: dict[str, object] = {"query": query}
    if variables is not None:
        body["variables"] = variables
    response = client.post("/cofacts/graphql", json=body, headers=APP)
    return response.status_code, response.json()


# --------------------------------------------------------------------------- data


def test_data_is_fictional_and_loads() -> None:
    data = fact_check_data()
    assert len(data.articles) == 5
    assert len(data.reports) == 4
    assert len(data.posts) == 3
    references = [r.reference for a in data.articles for r in a.replies if r.reference]
    assert references
    assert all(".example" in reference for reference in references)


def test_terms_and_minimum_should_match() -> None:
    assert terms("霧港 Ferry 5萬") >= {"霧港", "ferry", "5", "萬"}
    assert minimum_should_match("30%", 10) == 3
    assert minimum_should_match("-25%", 8) == 6
    assert minimum_should_match(3, 10) == 3
    assert minimum_should_match(-1, 10) == 9
    assert minimum_should_match(None, 2) == 1
    assert minimum_should_match("400%", 5) == 5
    with pytest.raises(GraphQLError):
        minimum_should_match("most", 5)


def test_rank_articles_best_first() -> None:
    ranked = rank_articles(SUBSIDY, fact_check_data().articles)
    assert ranked[0][1].article_id == "mk7e2qz0a1b3c"
    assert [score for score, _ in ranked] == sorted((score for score, _ in ranked), reverse=True)
    assert rank_articles("", fact_check_data().articles) == []


def test_wp_rendered() -> None:
    assert (
        wp_rendered('市府說"沒有"補助 & it\'s') == "市府說&#8220;沒有&#8221;補助 &amp; it&#8217;s"
    )


# --------------------------------------------------------------------------- Cofacts


def test_graphql_answers_the_engine_query(client: TestClient) -> None:
    status, payload = _graphql(client, QUERY, {"text": SUBSIDY, "first": 5})
    assert status == 200
    assert isinstance(payload, dict)
    assert "errors" not in payload
    edges = payload["data"]["ListArticles"]["edges"]
    first = edges[0]["node"]
    assert first["id"] == "mk7e2qz0a1b3c"
    # articleReplies(status: NORMAL) leaves the deleted reply out.
    assert [r["replyType"] for r in first["articleReplies"]] == ["RUMOR"]
    assert set(first["articleReplies"][0]["reply"]) == {"id", "type", "text", "reference"}
    assert edges[0]["score"] > 0


def test_graphql_aliases_defaults_and_typename(client: TestClient) -> None:
    query = """query Search($like: String = "家用儲能設備夏天放在陽台", $n: Int) {
      __typename
      hits: ListArticles(filter: {moreLikeThis: {like: $like, minimumShouldMatch: "50%"}},
                         first: 1) {
        totalCount
        edges { node { messageId: id } }
      }
    }"""
    status, payload = _graphql(client, query, {"n": None})
    assert status == 200
    assert payload == {
        "data": {
            "__typename": "Query",
            # Two messages share half of the terms; first: 1 keeps the better one.
            "hits": {"totalCount": 2, "edges": [{"node": {"messageId": "mk7e2qz0a1b3d"}}]},
        }
    }


def test_graphql_execution_errors_null_the_field(client: TestClient) -> None:
    query = '{ ListArticles(first: 99, filter: {moreLikeThis: {like: "霧港"}}) { totalCount } }'
    status, payload = _graphql(client, query)
    assert status == 200
    assert payload == {
        "data": {"ListArticles": None},
        "errors": [{"message": "first must be an integer from 1 to 50."}],
    }
    status, payload = _graphql(client, "{ ListArticles(first: 1) { totalCount } }")
    assert status == 200
    assert isinstance(payload, dict)
    assert payload["data"] == {"ListArticles": None}


@pytest.mark.parametrize(
    ("query", "variables", "message"),
    [
        ("mutation { CreateArticle { id } }", None, "queries only"),
        ('{ GetArticle(id: "x") { id } }', None, 'Cannot query field "GetArticle"'),
        (
            '{ ListArticles(filter: {moreLikeThis: {like: "霧港"}}) { edges { node { nope } } } }',
            None,
            'Cannot query field "nope"',
        ),
        ("query ($text: String!) { ListArticles { totalCount } }", {}, '"$text" of a non-null'),
        ("{ ListArticles(first: $n) { totalCount } }", None, '"$n" is not defined'),
        ("{ ...Parts }", None, "Fragments"),
        ("{ ListArticles { totalCount } } { other }", None, "one operation"),
        ("{ ListArticles ^ }", None, "Unexpected character"),
        ("{ ListArticles", None, "Unexpected <EOF>"),
        ('{ ListArticles(filter: {moreLikeThis: {like: "霧"}}) }', None, "selection of"),
    ],
)
def test_graphql_validation_errors(
    client: TestClient, query: str, variables: object, message: str
) -> None:
    status, payload = _graphql(client, query, variables)
    assert status == 400
    assert isinstance(payload, dict)
    assert "data" not in payload
    assert message in payload["errors"][0]["message"]


def test_graphql_requires_an_app_id_and_a_json_body(client: TestClient) -> None:
    missing = client.post("/cofacts/graphql", json={"query": QUERY})
    assert missing.status_code == 400
    assert "x-app-id" in missing.json()["errors"][0]["message"]
    not_json = client.post("/cofacts/graphql", content=b"query", headers=APP)
    assert not_json.status_code == 400
    bad_variables = client.post(
        "/cofacts/graphql", json={"query": QUERY, "variables": [1]}, headers=APP
    )
    assert bad_variables.status_code == 400
    assert client.get("/cofacts/graphql").status_code == 405


def test_cofacts_article_page(client: TestClient) -> None:
    page = client.get("/cofacts/article/mk7e2qz0a1b3c")
    assert page.status_code == 200
    assert "含有不實訊息" in page.text
    assert "霧港市政府未公布此項補助" in page.text
    assert "已刪除" not in page.text
    assert client.get("/cofacts/article/unknown").status_code == 404


# --------------------------------------------------------------------------- TFC


def test_tfc_rest_search(client: TestClient) -> None:
    response = client.get(
        "/tfc/wp-json/wp/v2/fact-check-reports",
        params={"search": "霧港市政府 儲能設備", "per_page": "5"},
    )
    assert response.status_code == 200
    assert response.headers["x-wp-total"] == "1"
    assert response.headers["x-wp-totalpages"] == "1"
    (item,) = response.json()
    assert item["link"] == f"{MOCK_BASE}/tfc/fact-check-reports/wugang-home-storage-subsidy/"
    assert "fact-check-report-classification-incorrect" in item["class_list"]
    assert item["title"]["rendered"] == "網傳霧港市政府明年起補助每戶購買家用儲能設備5萬元？"
    assert "&#8220;" in item["excerpt"]["rendered"]
    assert item["taxonomy_info"]["fact-check-report-classification"] == [
        {"value": 127, "label": "錯誤"}
    ]


def test_tfc_rest_fields_paging_and_errors(client: TestClient) -> None:
    url = "/tfc/wp-json/wp/v2/fact-check-reports"
    items = client.get(url, params={"_fields": "id,link,title.rendered"}).json()
    assert len(items) == 4
    assert all(set(item) == {"id", "link", "title"} for item in items)
    paged = client.get(url, params={"per_page": "3", "page": "2"})
    assert len(paged.json()) == 1
    assert paged.headers["x-wp-totalpages"] == "2"
    invalid = client.get(url, params={"per_page": "0"})
    assert (invalid.status_code, invalid.json()["code"]) == (400, "rest_invalid_param")
    beyond = client.get(url, params={"page": "9"})
    assert (beyond.status_code, beyond.json()["code"]) == (400, "rest_post_invalid_page_number")
    assert client.get(url, params={"search": "不存在的關鍵字"}).json() == []


def test_tfc_search_feed_and_pages(client: TestClient) -> None:
    feed = client.get("/tfc/", params={"s": "霧港市政府 儲能設備", "feed": "rss2"})
    assert feed.headers["content-type"].startswith("application/rss+xml")
    (item,) = parse_xml(feed.content, part="feed").iter("item")
    assert item.findtext("link") == (
        f"{MOCK_BASE}/tfc/fact-check-reports/wugang-home-storage-subsidy/"
    )
    # Feeds carry tags as categories but never the classification.
    categories = [c.text for c in item.iter("category")]
    assert categories
    assert "錯誤" not in categories
    home = client.get("/tfc/")
    assert home.status_code == 200
    assert "fact-check-reports/wugang-ring-line-schedule/" in home.text
    search = client.get("/tfc/", params={"s": "不存在的關鍵字"})
    assert "沒有符合的查核報告" in search.text
    report = client.get("/tfc/fact-check-reports/wugang-home-storage-subsidy/")
    assert report.status_code == 200
    assert "【錯誤】" in report.text
    assert client.get("/tfc/fact-check-reports/unknown/").status_code == 404


# --------------------------------------------------------------------------- MyGoPen


def test_blogger_feed(client: TestClient) -> None:
    response = client.get(
        "/mygopen/feeds/posts/summary",
        params={"alt": "json", "q": "霧港市政府 儲能設備", "max-results": "5"},
    )
    assert response.status_code == 200
    feed = response.json()["feed"]
    assert feed["openSearch$totalResults"]["$t"] == "1"
    (entry,) = feed["entry"]
    links = {link["rel"]: link["href"] for link in entry["link"]}
    assert links["alternate"] == f"{MOCK_BASE}/mygopen/2026/12/wg5000.html"
    assert [c["term"] for c in entry["category"]] == ["錯誤", "謠言", "能源"]
    assert entry["title"]["$t"].startswith("【錯誤】")
    assert entry["summary"]["$t"]
    full = client.get("/mygopen/feeds/posts/default", params={"alt": "json"}).json()
    entries = full["feed"]["entry"]
    assert len(entries) == 3
    assert all("content" in entry and "summary" not in entry for entry in entries)
    later = client.get("/mygopen/feeds/posts/default", params={"alt": "json", "start-index": "9"})
    assert "entry" not in later.json()["feed"]


def test_blogger_errors_and_posts(client: TestClient) -> None:
    assert client.get("/mygopen/feeds/posts/summary").status_code == 400
    assert client.get("/mygopen/feeds/posts/comments", params={"alt": "json"}).status_code == 404
    invalid = client.get("/mygopen/feeds/posts/summary", params={"alt": "json", "max-results": "0"})
    assert invalid.status_code == 400
    post = client.get("/mygopen/2026/12/wg5000.html")
    assert post.status_code == 200
    assert "錯誤、謠言、能源" in post.text
    assert client.get("/mygopen/2026/12/unknown.html").status_code == 404


# --------------------------------------------------------------------------- news


def test_news_articles(client: TestClient) -> None:
    assert article_slugs() == ["lumen-harbor-ferries", "wugang-energy-orders"]
    index = client.get("/news/")
    assert index.status_code == 200
    assert 'href="articles/wugang-energy-orders.html"' in index.text
    assert "Lumen Harbor Ferries" in index.text
    page = client.get("/news/articles/wugang-energy-orders.html")
    assert page.headers["content-type"] == "text/html; charset=utf-8"
    # Pages are served exactly as stored.
    assert page.content == article_bytes("wugang-energy-orders")
    assert client.get("/news/articles/unknown.html").status_code == 404
    assert client.get("/news/articles/UPPER.html").status_code == 404
    assert article_bytes("../factcheck/cofacts") is None
