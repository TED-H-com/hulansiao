"""Local Mock Upstream: the fact-check services the news engine reads.

Wire-compatible subsets of four services, answered from fictional records in
data/factcheck/ (no real fact-check data is bundled):

* Cofacts, mounted at /cofacts: POST /graphql runs ListArticles with a moreLikeThis filter
  and requires an x-app-secret or x-app-id header;
  other root fields are rejected the way a GraphQL server rejects an unknown field.
  GET /article/{id} is the public page of a message.
* Google Fact Check Tools, at /google_factcheck: GET /v1alpha1/claims:search
  searches the same fictional TFC reports and links to their mock pages.
* Taiwan FactCheck Center (WordPress), at /tfc: GET /wp-json/wp/v2/fact-check-reports
  (search, per_page, page, _fields), GET /?s=...&feed=rss2 (search feed, no rating: a
  custom taxonomy is not part of a WordPress feed) and GET /fact-check-reports/{slug}/.
* MyGoPen (Blogger), at /mygopen: GET /feeds/posts/summary and /feeds/posts/default with
  alt=json, q, max-results and start-index, and GET /{year}/{month}/{slug}.html.

Cofacts ranks messages by shared terms (CJK bigrams, words, numbers) and honours
minimumShouldMatch like Elasticsearch; the WordPress and Blogger searches require every
space-separated term, as those engines do.
"""

from __future__ import annotations

import html
import json
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from functools import cache
from importlib.resources import files
from typing import Final

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Mount, Route

DEFAULT_FIRST: Final = 10
MAX_FIRST: Final = 50
DEFAULT_MINIMUM_SHOULD_MATCH: Final = 0.3
BLOG_ID: Final = "7000000000000000001"
#: Classification taxonomy of the mock TFC site: slug -> (label, term id).
TFC_CLASSIFICATIONS: Final[dict[str, tuple[str, int]]] = {
    "incorrect": ("錯誤", 127),
    "partially-incorrect": ("部分錯誤", 128),
    "fact-clarification": ("事實釐清", 129),
    "correct": ("正確", 130),
    "evidence-insufficient": ("證據不足", 131),
}
REPLY_TYPES: Final[dict[str, str]] = {
    "RUMOR": "含有不實訊息",
    "NOT_RUMOR": "含有正確訊息",
    "OPINIONATED": "含有個人意見",
    "NOT_ARTICLE": "不在查證範圍",
}
_CJK_RUN: Final = re.compile(r"[㐀-䶿一-鿿豈-﫿]+")
_WORD: Final = re.compile(r"[a-z]+|[0-9]+(?:\.[0-9]+)?")
_TOKEN: Final = re.compile(
    r"""(?P<skip>[\s,]+|\#[^\n]*)
      |(?P<punct>\.\.\.|[{}()\[\]:!$=@|&])
      |(?P<name>[_A-Za-z][_0-9A-Za-z]*)
      |(?P<number>-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)
      |(?P<string>"(?:[^"\\\n]|\\.)*")""",
    re.VERBOSE,
)


# --------------------------------------------------------------------------- records


@dataclass(frozen=True)
class CofactsReply:
    reply_id: str
    reply_type: str
    status: str
    text: str
    reference: str
    created_at: str

    def node(self) -> dict[str, object]:
        return {
            "__typename": "ArticleReply",
            "replyId": self.reply_id,
            "replyType": self.reply_type,
            "status": self.status,
            "createdAt": self.created_at,
            "reply": {
                "__typename": "Reply",
                "id": self.reply_id,
                "type": self.reply_type,
                "status": self.status,
                "text": self.text,
                "reference": self.reference,
                "createdAt": self.created_at,
            },
        }


@dataclass(frozen=True)
class CofactsArticle:
    article_id: str
    text: str
    created_at: str
    replies: tuple[CofactsReply, ...]

    def node(self) -> dict[str, object]:
        normal = [r for r in self.replies if r.status == "NORMAL"]
        return {
            "__typename": "Article",
            "id": self.article_id,
            "text": self.text,
            "createdAt": self.created_at,
            "updatedAt": max([self.created_at, *(r.created_at for r in self.replies)]),
            "replyCount": len(normal),
            "articleReplies": [r.node() for r in self.replies],
        }


@dataclass(frozen=True)
class TfcReport:
    report_id: int
    slug: str
    date: str
    date_gmt: str
    title: str
    excerpt: str
    content: str
    classification: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class BlogPost:
    post_id: str
    path: str
    published: str
    title: str
    summary: str
    content: str
    labels: tuple[str, ...]


@dataclass(frozen=True)
class FactCheckData:
    articles: tuple[CofactsArticle, ...]
    reports: tuple[TfcReport, ...]
    posts: tuple[BlogPost, ...]


def _load(name: str) -> Mapping[str, object]:
    raw = files("hulansiao.mock_upstream").joinpath("data", "factcheck", name).read_text("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError(f"mock data {name}: expected a JSON object")
    return data


def _objects(node: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    value = node.get(key)
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise TypeError(f"mock data field {key!r}: expected a list of objects")
    return list(value)


def _str(node: Mapping[str, object], key: str) -> str:
    value = node.get(key)
    if not isinstance(value, str):
        raise TypeError(f"mock data field {key!r}: expected a string")
    return value


def _strings(node: Mapping[str, object], key: str) -> tuple[str, ...]:
    value = node.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise TypeError(f"mock data field {key!r}: expected a list of strings")
    return tuple(value)


@cache
def fact_check_data() -> FactCheckData:
    """The packaged fictional records (validated once, then cached)."""
    articles = tuple(
        CofactsArticle(
            article_id=_str(a, "id"),
            text=_str(a, "text"),
            created_at=_str(a, "createdAt"),
            replies=tuple(
                CofactsReply(
                    reply_id=_str(r, "replyId"),
                    reply_type=_str(r, "replyType"),
                    status=_str(r, "status"),
                    text=_str(r, "text"),
                    reference=_str(r, "reference"),
                    created_at=_str(r, "createdAt"),
                )
                for r in _objects(a, "articleReplies")
            ),
        )
        for a in _objects(_load("cofacts.json"), "articles")
    )
    reports: list[TfcReport] = []
    for r in _objects(_load("tfc.json"), "reports"):
        report_id = r.get("id")
        classification = _str(r, "classification")
        if not isinstance(report_id, int) or classification not in TFC_CLASSIFICATIONS:
            raise TypeError(f"mock TFC report {r.get('slug')!r}: bad id or classification")
        reports.append(
            TfcReport(
                report_id=report_id,
                slug=_str(r, "slug"),
                date=_str(r, "date"),
                date_gmt=_str(r, "date_gmt"),
                title=_str(r, "title"),
                excerpt=_str(r, "excerpt"),
                content=_str(r, "content"),
                classification=classification,
                tags=_strings(r, "tags"),
            )
        )
    posts = tuple(
        BlogPost(
            post_id=_str(p, "id"),
            path=_str(p, "path"),
            published=_str(p, "published"),
            title=_str(p, "title"),
            summary=_str(p, "summary"),
            content=_str(p, "content"),
            labels=_strings(p, "labels"),
        )
        for p in _objects(_load("mygopen.json"), "posts")
    )
    return FactCheckData(articles, tuple(reports), posts)


# --------------------------------------------------------------------------- search


def terms(text: str) -> set[str]:
    """Search terms: CJK bigrams (a lone CJK character stays whole), words and numbers."""
    norm = unicodedata.normalize("NFKC", text).lower()
    found: set[str] = set()
    for run in _CJK_RUN.findall(norm):
        if len(run) == 1:
            found.add(run)
        found.update(run[i : i + 2] for i in range(len(run) - 1))
    found.update(word for word in _WORD.findall(norm) if len(word) > 1 or word.isdigit())
    return found


def minimum_should_match(value: object, count: int) -> int:
    """Terms a match needs, Elasticsearch style: "30%" (rounded down), "-25%", 3 or -1."""
    if value is None:
        need = math.floor(count * DEFAULT_MINIMUM_SHOULD_MATCH)
    else:
        text = str(value).strip()
        percent = re.fullmatch(r"(-?)([0-9]{1,3})%", text)
        if percent:
            share = math.floor(count * int(percent[2]) / 100)
            need = count - share if percent[1] else share
        elif re.fullmatch(r"-?[0-9]{1,6}", text):
            need = count + int(text) if text.startswith("-") else int(text)
        else:
            raise GraphQLError(f'minimumShouldMatch "{text}" is not a count or a percentage.')
    return max(1, min(count, need))


def rank_articles(
    like: str, articles: Sequence[CofactsArticle], minimum: object = None
) -> list[tuple[float, CofactsArticle]]:
    """Messages sharing enough terms with `like`, best first (score, then id)."""
    query = terms(like)
    if not query:
        return []
    need = minimum_should_match(minimum, len(query))
    ranked: list[tuple[float, CofactsArticle]] = []
    for article in articles:
        have = terms(article.text)
        shared = len(query & have)
        if have and shared >= need:
            score = 10 * shared * shared / (len(query) * math.sqrt(len(have)))
            ranked.append((round(score, 4), article))
    ranked.sort(key=lambda item: (-item[0], item[1].article_id))
    return ranked


def keyword_match(query: str, *fields: str) -> bool:
    """Every space-separated term occurs in one of the fields (case-insensitive)."""
    haystack = unicodedata.normalize("NFKC", " ".join(fields)).casefold()
    words = unicodedata.normalize("NFKC", query).casefold().split()
    return all(word in haystack for word in words)


def search_reports(query: str) -> list[TfcReport]:
    found = [
        r for r in fact_check_data().reports if keyword_match(query, r.title, r.excerpt, r.content)
    ]
    return sorted(found, key=lambda r: (r.date_gmt, r.report_id), reverse=True)


def search_posts(query: str) -> list[BlogPost]:
    found = [
        p
        for p in fact_check_data().posts
        if keyword_match(query, p.title, p.summary, p.content, " ".join(p.labels))
    ]
    return sorted(found, key=lambda p: (p.published, p.post_id), reverse=True)


# --------------------------------------------------------------------------- GraphQL


class GraphQLError(Exception):
    """A request the mock cannot answer. Status 400 for syntax and validation errors (no
    data), 200 for execution errors (the field becomes null), as GraphQL servers answer."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Selection:
    alias: str
    name: str
    arguments: Mapping[str, object]
    fields: tuple[Selection, ...]


def tokenize(source: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(source):
        match = _TOKEN.match(source, pos)
        if match is None:
            raise GraphQLError(f"Syntax Error: Unexpected character {source[pos]!r}.")
        pos = match.end()
        kind = match.lastgroup or "skip"
        if kind != "skip":
            tokens.append((kind, match.group()))
    return tokens


class QueryParser:
    """One query operation: variable definitions, fields, aliases, arguments, nested
    selections. Fragments, directives and several operations per document are refused."""

    def __init__(self, source: str, variables: Mapping[str, object]) -> None:
        self._tokens = tokenize(source)
        self._pos = 0
        self._variables: dict[str, object] = dict(variables)
        self._defined: set[str] = set()

    def _peek(self) -> str:
        return self._tokens[self._pos][1] if self._pos < len(self._tokens) else ""

    def _next(self) -> tuple[str, str]:
        if self._pos >= len(self._tokens):
            raise GraphQLError("Syntax Error: Unexpected <EOF>.")
        token = self._tokens[self._pos]
        self._pos += 1
        return token

    def _expect(self, value: str) -> None:
        _, text = self._next()
        if text != value:
            raise GraphQLError(f'Syntax Error: Expected "{value}", found "{text}".')

    def _name(self) -> str:
        kind, text = self._next()
        if kind != "name":
            raise GraphQLError(f'Syntax Error: Expected Name, found "{text}".')
        return text

    def operation(self) -> tuple[Selection, ...]:
        head = self._peek()
        if head in {"mutation", "subscription"}:
            raise GraphQLError(f"The mock answers queries only, not {head} operations.")
        if head == "query":
            self._next()
            if self._peek() not in {"(", "{"}:
                self._name()
            if self._peek() == "(":
                self._variable_definitions()
        fields = self._selection_set()
        if self._pos != len(self._tokens):
            raise GraphQLError("The mock answers one operation per document, without fragments.")
        return fields

    def _variable_definitions(self) -> None:
        self._expect("(")
        while self._peek() != ")":
            self._expect("$")
            name = self._name()
            self._expect(":")
            required = self._type()
            self._defined.add(name)
            if self._peek() == "=":
                self._next()
                default = self._value()
                if self._variables.get(name) is None:
                    self._variables[name] = default
            if required and self._variables.get(name) is None:
                raise GraphQLError(f'Variable "${name}" of a non-null type was not provided.')
        self._expect(")")

    def _type(self) -> bool:
        """Skip a type reference; True when it is non-null (ends with "!")."""
        if self._peek() == "[":
            self._next()
            self._type()
            self._expect("]")
        else:
            self._name()
        if self._peek() == "!":
            self._next()
            return True
        return False

    def _selection_set(self) -> tuple[Selection, ...]:
        self._expect("{")
        fields: list[Selection] = []
        while self._peek() != "}":
            if self._peek() in {"...", "@"}:
                raise GraphQLError("Fragments and directives are not supported by the mock.")
            alias = name = self._name()
            if self._peek() == ":":
                self._next()
                name = self._name()
            arguments = self._arguments() if self._peek() == "(" else {}
            children = self._selection_set() if self._peek() == "{" else ()
            fields.append(Selection(alias, name, arguments, children))
        self._expect("}")
        return tuple(fields)

    def _arguments(self) -> dict[str, object]:
        self._expect("(")
        arguments: dict[str, object] = {}
        while self._peek() != ")":
            key = self._name()
            self._expect(":")
            arguments[key] = self._value()
        self._expect(")")
        return arguments

    def _value(self) -> object:
        kind, text = self._next()
        if text == "$":
            name = self._name()
            if name not in self._defined:
                raise GraphQLError(f'Variable "${name}" is not defined.')
            return self._variables.get(name)
        if kind == "string":
            return json.loads(text)
        if kind == "number":
            return float(text) if any(c in text for c in ".eE") else int(text)
        if text == "[":
            items: list[object] = []
            while self._peek() != "]":
                items.append(self._value())
            self._next()
            return items
        if text == "{":
            fields: dict[str, object] = {}
            while self._peek() != "}":
                key = self._name()
                self._expect(":")
                fields[key] = self._value()
            self._next()
            return fields
        if kind == "name":
            return {"true": True, "false": False, "null": None}.get(text, text)
        raise GraphQLError(f'Syntax Error: Unexpected "{text}".')


def project(value: object, fields: Sequence[Selection]) -> object:
    """Keep selected fields and apply the current statuses and legacy status filters."""
    if value is None:
        return None
    if isinstance(value, list):
        return [project(item, fields) for item in value]
    if not isinstance(value, dict):
        if fields:
            raise GraphQLError("A scalar field cannot have a selection of subfields.")
        return value
    type_name = str(value.get("__typename", "Object"))
    if not fields:
        raise GraphQLError(f'Field of type "{type_name}" must have a selection of subfields.')
    out: dict[str, object] = {}
    for field in fields:
        if field.name not in value:
            raise GraphQLError(f'Cannot query field "{field.name}" on type "{type_name}".')
        child = value[field.name]
        status = field.arguments.get("status")
        statuses = [status] if isinstance(status, str) else field.arguments.get("statuses")
        if isinstance(statuses, list) and isinstance(child, list):
            child = [i for i in child if isinstance(i, dict) and i.get("status") in statuses]
        out[field.alias] = project(child, field.fields)
    return out


def list_articles(arguments: Mapping[str, object], articles: Sequence[CofactsArticle]) -> object:
    """ListArticles(filter: {moreLikeThis: {like, minimumShouldMatch}}, first)."""
    raw_filter = arguments.get("filter")
    similar = raw_filter.get("moreLikeThis") if isinstance(raw_filter, dict) else None
    like = similar.get("like") if isinstance(similar, dict) else None
    if not isinstance(like, str) or not like.strip():
        raise GraphQLError(
            "The mock answers ListArticles with filter.moreLikeThis.like only.", status=200
        )
    first = arguments.get("first", DEFAULT_FIRST)
    if isinstance(first, bool) or not isinstance(first, int) or not 1 <= first <= MAX_FIRST:
        raise GraphQLError(f"first must be an integer from 1 to {MAX_FIRST}.", status=200)
    minimum = similar.get("minimumShouldMatch") if isinstance(similar, dict) else None
    try:
        ranked = rank_articles(like, articles, minimum)
    except GraphQLError as exc:
        raise GraphQLError(exc.message, status=200) from exc
    edges = [
        {
            "__typename": "ListArticleConnectionEdge",
            "score": score,
            "cursor": f"mock-{article.article_id}",
            "node": article.node(),
        }
        for score, article in ranked[:first]
    ]
    return {
        "__typename": "ListArticleConnection",
        "totalCount": len(ranked),
        "edges": edges,
        "pageInfo": {
            "__typename": "PageInfo",
            "firstCursor": edges[0]["cursor"] if edges else None,
            "lastCursor": edges[-1]["cursor"] if edges else None,
        },
    }


def execute(
    fields: Sequence[Selection], articles: Sequence[CofactsArticle]
) -> tuple[dict[str, object], list[str]]:
    """Run the root fields; execution errors null their field and are returned."""
    data: dict[str, object] = {}
    errors: list[str] = []
    for field in fields:
        if field.name == "__typename":
            data[field.alias] = "Query"
            continue
        if field.name != "ListArticles":
            raise GraphQLError(
                f'Cannot query field "{field.name}" on type "Query". '
                "The mock answers ListArticles only."
            )
        try:
            listing = list_articles(field.arguments, articles)
        except GraphQLError as exc:
            if exc.status != 200:
                raise
            data[field.alias] = None
            errors.append(exc.message)
            continue
        data[field.alias] = project(listing, field.fields)
    return data, errors


# --------------------------------------------------------------------------- HTTP


def mount_base(request: Request) -> str:
    """Absolute URL of the mount a request came through, e.g. http://host/cofacts."""
    root = str(request.scope.get("root_path", ""))
    return f"{request.url.scheme}://{request.url.netloc}{root}"


def _int_param(raw: str | None, *, default: int, low: int, high: int) -> int | None:
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if low <= value <= high else None


def page(title: str, body: str) -> str:
    """A small HTML page; `body` must already be escaped markup."""
    return (
        '<!doctype html>\n<html lang="zh-Hant-TW">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{html.escape(title)}</title>\n</head>\n<body>\n<main>\n"
        f"<h1>{html.escape(title)}</h1>\n{body}\n</main>\n"
        "<footer><p>Local Mock Upstream: fictional records for tests.</p></footer>\n"
        "</body>\n</html>\n"
    )


def not_found(what: str) -> HTMLResponse:
    return HTMLResponse(page("Not found", f"<p>{html.escape(what)}</p>"), status_code=404)


def _graphql_error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"errors": [{"message": message}]}, status_code=status)


async def cofacts_graphql(request: Request) -> Response:
    if not any(request.headers.get(name, "").strip() for name in ("x-app-id", "x-app-secret")):
        return _graphql_error("Missing x-app-id or x-app-secret header.", 400)
    try:
        payload = json.loads(await request.body())
    except ValueError:
        return _graphql_error("The POST body must be a JSON object with a query.", 400)
    query = payload.get("query") if isinstance(payload, dict) else None
    variables = payload.get("variables") if isinstance(payload, dict) else None
    if not isinstance(query, str) or not (variables is None or isinstance(variables, dict)):
        return _graphql_error("Must provide a query string and an optional variables object.", 400)
    try:
        fields = QueryParser(query, variables or {}).operation()
        data, errors = execute(fields, fact_check_data().articles)
    except GraphQLError as exc:
        return _graphql_error(exc.message, exc.status)
    body: dict[str, object] = {"data": data}
    if errors:
        body["errors"] = [{"message": message} for message in errors]
    return JSONResponse(body)


async def cofacts_article(request: Request) -> Response:
    article_id = str(request.path_params["article_id"])
    article = next((a for a in fact_check_data().articles if a.article_id == article_id), None)
    if article is None:
        return not_found(f"No Cofacts message {article_id}.")
    replies = "".join(
        f"<li><strong>{html.escape(REPLY_TYPES.get(r.reply_type, r.reply_type))}</strong>"
        f"<p>{html.escape(r.text)}</p><p>{html.escape(r.reference)}</p></li>"
        for r in article.replies
        if r.status == "NORMAL"
    )
    body = f"<blockquote>{html.escape(article.text)}</blockquote>\n<ul>{replies}</ul>"
    return HTMLResponse(page(f"Cofacts 訊息 {article_id}", body))


def wp_rendered(text: str) -> str:
    """Text as WordPress renders it: HTML-escaped, with curly quotes as numeric entities."""
    out: list[str] = []
    opening = True
    for char in html.escape(text, quote=False):
        if char == '"':
            out.append("&#8220;" if opening else "&#8221;")
            opening = not opening
        elif char == "'":
            out.append("&#8217;")
        else:
            out.append(char)
    return "".join(out)


def report_link(report: TfcReport, base: str) -> str:
    return f"{base}/fact-check-reports/{report.slug}/"


async def google_claims(request: Request) -> Response:
    """The first page of claims:search for the fictional TFC publisher."""
    if not request.headers.get("x-goog-api-key", "").strip():
        return JSONResponse({"error": {"code": 403, "message": "API key required"}}, 403)
    params = request.query_params
    query = params.get("query", "").strip()
    publisher = params.get("reviewPublisherSiteFilter", "")
    size = _int_param(params.get("pageSize"), default=10, low=1, high=100)
    if size is None or not (query or publisher):
        return JSONResponse({"error": {"code": 400, "message": "Invalid search"}}, 400)
    language = params.get("languageCode", "zh").lower().split("-", 1)[0]
    if publisher not in {"", "tfc-taiwan.org.tw"} or language != "zh":
        return JSONResponse({})
    base = mount_base(request).removesuffix("/google_factcheck") + "/tfc"
    claims = [
        {
            "text": report.title.removeprefix("網傳").removesuffix("？"),
            "claimReview": [
                {
                    "publisher": {"name": "台灣事實查核中心（模擬）", "site": "tfc-taiwan.org.tw"},
                    "url": report_link(report, base),
                    "title": report.title,
                    "reviewDate": f"{report.date_gmt}Z",
                    "textualRating": TFC_CLASSIFICATIONS[report.classification][0],
                    "languageCode": "zh-TW",
                }
            ],
        }
        for report in search_reports(query)[:size]
    ]
    return JSONResponse({"claims": claims} if claims else {})


def report_item(report: TfcReport, base: str) -> dict[str, object]:
    """A fact-check-report as /wp-json/wp/v2/fact-check-reports returns it."""
    label, term_id = TFC_CLASSIFICATIONS[report.classification]
    return {
        "id": report.report_id,
        "date": report.date,
        "date_gmt": report.date_gmt,
        "slug": report.slug,
        "status": "publish",
        "type": "fact-check-report",
        "link": report_link(report, base),
        "title": {"rendered": wp_rendered(report.title)},
        "excerpt": {"rendered": f"<p>{wp_rendered(report.excerpt)}</p>\n", "protected": False},
        "fact-check-report-classification": [term_id],
        "class_list": [
            f"post-{report.report_id}",
            "fact-check-report",
            "type-fact-check-report",
            "status-publish",
            "hentry",
            f"fact-check-report-classification-{report.classification}",
            *(f"tag-{tag}" for tag in report.tags),
        ],
        "taxonomy_info": {"fact-check-report-classification": [{"value": term_id, "label": label}]},
    }


async def tfc_reports(request: Request) -> Response:
    params = request.query_params
    per_page = _int_param(params.get("per_page"), default=10, low=1, high=100)
    number = _int_param(params.get("page"), default=1, low=1, high=100_000)
    if per_page is None or number is None:
        return JSONResponse(
            {
                "code": "rest_invalid_param",
                "message": "Invalid parameter(s): per_page, page",
                "data": {"status": 400},
            },
            status_code=400,
        )
    matches = search_reports(params.get("search", ""))
    pages = math.ceil(len(matches) / per_page)
    if number > max(pages, 1):
        return JSONResponse(
            {
                "code": "rest_post_invalid_page_number",
                "message": "The page number requested is larger than the number of pages.",
                "data": {"status": 400},
            },
            status_code=400,
        )
    base = mount_base(request)
    items = [report_item(r, base) for r in matches[(number - 1) * per_page : number * per_page]]
    wanted = {f.strip().split(".", 1)[0] for f in params.get("_fields", "").split(",")} - {""}
    if wanted:
        items = [{k: v for k, v in item.items() if k in wanted} for item in items]
    headers = {"X-WP-Total": str(len(matches)), "X-WP-TotalPages": str(pages)}
    return JSONResponse(items, headers=headers)


def _rss_item(report: TfcReport, base: str) -> str:
    esc = html.escape
    published = datetime.fromisoformat(report.date_gmt).replace(tzinfo=UTC)
    parts = [
        f"<title>{esc(report.title)}</title>",
        f"<link>{esc(report_link(report, base))}</link>",
        f"<pubDate>{format_datetime(published)}</pubDate>",
        *(f"<category>{esc(tag)}</category>" for tag in report.tags),
        f'<guid isPermaLink="false">{esc(base)}/?p={report.report_id}</guid>',
        f"<description>{esc(report.excerpt)}</description>",
    ]
    return f"<item>{''.join(parts)}</item>\n"


def rss_feed(query: str, reports: Sequence[TfcReport], base: str) -> str:
    """WordPress search feed (RSS 2.0). Tags are categories; the classification is not."""
    esc = html.escape
    items = "".join(_rss_item(r, base) for r in reports)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0">\n<channel>\n'
        f"<title>搜尋結果「{esc(query)}」– 台灣事實查核中心（模擬）</title>\n"
        f"<link>{esc(base)}/</link>\n<description>Local Mock Upstream</description>\n"
        f"<language>zh-TW</language>\n{items}</channel>\n</rss>\n"
    )


def _report_list(reports: Sequence[TfcReport], base: str) -> str:
    rows = "".join(
        f'<li><a href="{html.escape(report_link(r, base))}">{html.escape(r.title)}</a></li>'
        for r in reports
    )
    return f"<ul>{rows}</ul>" if rows else "<p>沒有符合的查核報告。</p>"


async def tfc_root(request: Request) -> Response:
    params = request.query_params
    base = mount_base(request)
    query = params.get("s")
    if query is None:
        reports = search_reports("")[:10]
        return HTMLResponse(page("台灣事實查核中心（模擬）", _report_list(reports, base)))
    matches = search_reports(query)
    if params.get("feed") in {"rss2", "rss"}:
        return Response(
            rss_feed(query, matches[:10], base), media_type="application/rss+xml; charset=UTF-8"
        )
    return HTMLResponse(page(f"搜尋結果：{query}", _report_list(matches, base)))


async def tfc_report_page(request: Request) -> Response:
    slug = str(request.path_params["slug"])
    report = next((r for r in fact_check_data().reports if r.slug == slug), None)
    if report is None:
        return not_found(f"No fact-check report {slug}.")
    label, _ = TFC_CLASSIFICATIONS[report.classification]
    body = (
        f'<p class="classification">【{html.escape(label)}】</p>\n'
        f"<p>{html.escape(report.excerpt)}</p>\n<div>{html.escape(report.content)}</div>"
    )
    return HTMLResponse(page(report.title, body))


def post_url(post: BlogPost, base: str) -> str:
    return f"{base}/{post.path}"


def blogger_entry(post: BlogPost, base: str, *, summary: bool) -> dict[str, object]:
    url = post_url(post, base)
    self_url = f"{base}/feeds/posts/default/{post.post_id}"
    entry: dict[str, object] = {
        "id": {"$t": f"tag:blogger.com,1999:blog-{BLOG_ID}.post-{post.post_id}"},
        "published": {"$t": post.published},
        "updated": {"$t": post.published},
        "category": [
            {"scheme": "http://www.blogger.com/atom/ns#", "term": label} for label in post.labels
        ],
        "title": {"type": "text", "$t": post.title},
        "link": [
            {"rel": "replies", "type": "text/html", "href": f"{url}#comment-form"},
            {"rel": "self", "type": "application/atom+xml", "href": self_url},
            {"rel": "alternate", "type": "text/html", "href": url, "title": post.title},
        ],
        "author": [{"name": {"$t": "MyGoPen"}}],
    }
    if summary:
        entry["summary"] = {"type": "text", "$t": post.summary}
    else:
        entry["content"] = {"type": "html", "$t": f"<p>{html.escape(post.content)}</p>"}
    return entry


async def blogger_feed(request: Request) -> Response:
    kind = str(request.path_params["kind"])
    if kind not in {"summary", "default"}:
        return not_found(f"No feed {kind}.")
    params = request.query_params
    if params.get("alt", "atom") != "json":
        return PlainTextResponse("The mock serves alt=json only.", status_code=400)
    limit = _int_param(params.get("max-results"), default=25, low=1, high=500)
    start = _int_param(params.get("start-index"), default=1, low=1, high=100_000)
    if limit is None or start is None:
        return PlainTextResponse("Invalid max-results or start-index.", status_code=400)
    base = mount_base(request)
    matches = search_posts(params.get("q", ""))
    window = matches[start - 1 : start - 1 + limit]
    feed: dict[str, object] = {
        "xmlns": "http://www.w3.org/2005/Atom",
        "id": {"$t": f"tag:blogger.com,1999:blog-{BLOG_ID}"},
        "updated": {"$t": max((p.published for p in fact_check_data().posts), default="")},
        "title": {"type": "text", "$t": "MyGoPen（模擬）"},
        "link": [{"rel": "alternate", "type": "text/html", "href": f"{base}/"}],
        "openSearch$totalResults": {"$t": str(len(matches))},
        "openSearch$startIndex": {"$t": str(start)},
        "openSearch$itemsPerPage": {"$t": str(limit)},
    }
    if window:
        feed["entry"] = [blogger_entry(p, base, summary=kind == "summary") for p in window]
    return JSONResponse({"version": "1.0", "encoding": "UTF-8", "feed": feed})


async def blogger_post(request: Request) -> Response:
    path = (
        f"{int(request.path_params['year']):04d}/{int(request.path_params['month']):02d}/"
        f"{request.path_params['slug']}.html"
    )
    post = next((p for p in fact_check_data().posts if p.path == path), None)
    if post is None:
        return not_found(f"No post {path}.")
    labels = "、".join(post.labels)
    body = (
        f'<p class="labels">{html.escape(labels)}</p>\n<p>{html.escape(post.summary)}</p>\n'
        f"<div>{html.escape(post.content)}</div>"
    )
    return HTMLResponse(page(post.title, body))


def routes() -> list[BaseRoute]:
    """Mounts for /cofacts, /google_factcheck, /tfc and /mygopen."""
    return [
        Mount(
            "/cofacts",
            routes=[
                Route("/graphql", cofacts_graphql, methods=["POST"]),
                Route("/article/{article_id}", cofacts_article),
            ],
        ),
        Mount(
            "/google_factcheck",
            routes=[Route("/v1alpha1/claims:search", google_claims)],
        ),
        Mount(
            "/tfc",
            routes=[
                Route("/", tfc_root),
                Route("/wp-json/wp/v2/fact-check-reports", tfc_reports),
                Route("/fact-check-reports/{slug}/", tfc_report_page),
            ],
        ),
        Mount(
            "/mygopen",
            routes=[
                Route("/feeds/posts/{kind}", blogger_feed),
                Route("/{year:int}/{month:int}/{slug}.html", blogger_post),
            ],
        ),
    ]
