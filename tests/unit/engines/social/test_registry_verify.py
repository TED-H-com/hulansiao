"""`registry verify` checks: each quote looked for in the visible text of its source page."""

from __future__ import annotations

import codecs
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
import yaml

from hulansiao.core.errors import AuditCancelledError, HulansiaoError, NetworkError
from hulansiao.core.ports import CancelToken, FetchResult, FixedClock, ProgressEvent
from hulansiao.engines.social_guru.registry import Registry, parse_registry
from hulansiao.engines.social_guru.registry_verify import (
    ACCEPT,
    Outcome,
    RegistryVerification,
    decode,
    normalise,
    verify_registry,
    visible_text,
)

T0 = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
GUIDE = "https://vendor.example/tidewater/guide"
NEWS = "https://vendor.example/blog/tidewater-read-only"
ZH = "https://vendor.example/zh-tw/harbor"
BETA = "Tidewater’s public beta is open to everyone — no waitlist."
READ_ONLY = "Tidewater becomes read-only on November 1, 2026."
API = "The Tidewater API is in alpha."
RENAMED = "HarborLM 即日起更名為 Harbor Notes。"
CONFIRMED, NOT_FOUND, UNREACHABLE = Outcome.CONFIRMED, Outcome.QUOTE_NOT_FOUND, Outcome.UNREACHABLE


def sourced(url: str, quote: str) -> dict[str, Any]:
    return {"source_url": url, "quote": quote, "as_of": "2026-12-20"}


def registry() -> Registry:
    """Two fictional tools: six quoted facts on three pages, one of them in Chinese."""
    tidewater = {
        "id": "tidewater",
        "name": "Tidewater Agent",
        "vendor": "Example Labs",
        "category": "coding_agent",
        "aliases": ["Tidewater Agent", "Tidewater"],
        "launch_date": {"date": "2026-01-05", "label": "public beta", **sourced(GUIDE, BETA)},
        "sunset_or_readonly_date": {
            "date": "2026-11-01",
            "label": "read-only",
            **sourced(NEWS, READ_ONLY),
        },
        "status_timeline": [
            {"status": "beta", "effective": "2026-01-05", **sourced(GUIDE, BETA)},
            {"status": "read_only", "effective": "2026-11-01", **sourced(NEWS, READ_ONLY)},
        ],
        "has_public_autonomous_api": {"support": "partial", **sourced(GUIDE, API)},
    }
    harbor = {
        "id": "harbor_notes",
        "name": "Harbor Notes",
        "vendor": "Example Labs",
        "category": "research_assistant",
        "aliases": ["Harbor Notes", "HarborLM"],
        "status_timeline": [
            {
                "status": "renamed",
                "effective": "2026-07-01",
                "successor_name": "Harbor Notes",
                **sourced(ZH, RENAMED),
            }
        ],
    }
    data = {
        "format": "hulansiao.ai_tool_registry/1",
        "as_of": "2026-12-20",
        "entries": [tidewater, harbor],
    }
    return parse_registry(yaml.safe_dump(data, allow_unicode=True))


def html_page(*paragraphs: str) -> str:
    body = "".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)
    return (
        f"<!doctype html><html><head><title>Example Labs</title></head><body>{body}</body></html>"
    )


def page(
    url: str,
    body: str | bytes,
    *,
    status: int = 200,
    content_type: str = "text/html; charset=utf-8",
    final_url: str | None = None,
) -> FetchResult:
    data = body.encode("utf-8") if isinstance(body, str) else body
    headers = {"content-type": content_type} if content_type else {}
    return FetchResult(
        url=final_url or url, status=status, headers=headers, body=data, retrieved_at=T0
    )


def site(**overrides: FetchResult | HulansiaoError) -> dict[str, FetchResult | HulansiaoError]:
    """Every page quoting its facts, the way a reader sees them, with `overrides` by name."""
    pages: dict[str, FetchResult | HulansiaoError] = {
        "guide": page(
            GUIDE,
            html_page(
                "Tidewater's public beta is open to everyone - no waitlist.",
                "The Tidewater <b>API</b> is in alpha.",
            ),
        ),
        "news": page(NEWS, html_page(READ_ONLY)),
        "zh": page(ZH, html_page("HarborLM即日起更名為Harbor Notes。")),
    }
    pages.update(overrides)
    return {GUIDE: pages["guide"], NEWS: pages["news"], ZH: pages["zh"]}


@dataclass
class FakeFetcher:
    """core.ports.Fetcher over canned answers; records every request."""

    answers: Mapping[str, FetchResult | HulansiaoError]
    before: Callable[[str], None] | None = None
    calls: list[tuple[str, dict[str, str], bool]] = field(default_factory=list)

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        self.calls.append((url, dict(headers or {}), trusted))
        if self.before is not None:
            self.before(url)
        answer = self.answers[url]
        if isinstance(answer, HulansiaoError):
            raise answer
        return answer

    def post(
        self,
        url: str,
        *,
        json_body: object,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        raise AssertionError(f"registry verify only reads pages, it posted to {url}")


@dataclass
class Recorder:
    events: list[ProgressEvent] = field(default_factory=list)

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)


def run(
    fetcher: FakeFetcher, *, cancel: CancelToken | None = None, progress: Recorder | None = None
) -> RegistryVerification:
    tools = registry()
    return verify_registry(
        tools, tools.entries, fetcher, clock=FixedClock(T0), cancel=cancel, progress=progress
    )


def outcomes(result: RegistryVerification) -> list[tuple[str, Outcome]]:
    return [(check.path, check.outcome) for check in result.checks]


def test_quotes_on_their_pages_are_confirmed_and_each_page_is_fetched_once() -> None:
    fetcher, progress = FakeFetcher(site()), Recorder()
    result = run(fetcher, progress=progress)
    assert outcomes(result) == [
        ("tidewater.launch_date", CONFIRMED),
        ("tidewater.sunset_or_readonly_date", CONFIRMED),
        ("tidewater.status_timeline[0]", CONFIRMED),
        ("tidewater.status_timeline[1]", CONFIRMED),
        ("tidewater.has_public_autonomous_api", CONFIRMED),
        ("harbor_notes.status_timeline[0]", CONFIRMED),
    ]
    assert result.ok
    assert result.checks[0].detail == "quote found in the page text"
    assert fetcher.calls == [(url, {"accept": ACCEPT}, False) for url in (GUIDE, NEWS, ZH)]
    assert [(event.stage, event.message, event.fraction) for event in progress.events] == [
        ("registry.verify", f"page 1 of 3: {GUIDE}", 0.0),
        ("registry.verify", f"page 2 of 3: {NEWS}", 1 / 3),
        ("registry.verify", f"page 3 of 3: {ZH}", 2 / 3),
    ]
    assert (result.pages, result.checked_at, result.registry_as_of.isoformat()) == (
        3,
        T0,
        "2026-12-20",
    )
    assert result.totals() == {CONFIRMED: 6, NOT_FOUND: 0, UNREACHABLE: 0}


def test_a_reworded_page_is_reported_with_the_date_the_quote_was_checked() -> None:
    reworded = page(GUIDE, html_page("Tidewater's public beta has ended.", API))
    result = run(FakeFetcher(site(guide=reworded)))
    assert [outcome for _, outcome in outcomes(result)] == [
        NOT_FOUND,
        CONFIRMED,
        NOT_FOUND,
        CONFIRMED,
        CONFIRMED,
        CONFIRMED,
    ]
    assert result.checks[0].detail == (
        "the quote is not in the page text; the page may render its text with JavaScript, or "
        "it may have changed since the quote was checked on 2026-12-20"
    )
    assert not result.ok


def test_a_quote_only_in_a_script_is_not_in_the_visible_text() -> None:
    app_shell = (
        '<html><body><div id="app"></div>'
        f'<script>window.__DATA__ = {{"notice": "{READ_ONLY}"}};</script>'
        f"<noscript>{READ_ONLY}</noscript></body></html>"
    )
    result = run(FakeFetcher(site(news=page(NEWS, app_shell))))
    news = [check for check in result.checks if check.ref.fact.source_url == NEWS]
    assert [check.outcome for check in news] == [NOT_FOUND, NOT_FOUND]
    assert news[0].detail == (
        "the quote is only in the page's scripts or markup, not in its visible text; the page "
        "may render its text with JavaScript"
    )


def test_an_error_status_makes_every_fact_on_the_page_unreachable() -> None:
    result = run(FakeFetcher(site(news=page(NEWS, "<h1>Not found</h1>", status=404))))
    news = [check for check in result.checks if check.ref.fact.source_url == NEWS]
    assert [(check.outcome, check.detail, check.http_status) for check in news] == [
        (UNREACHABLE, "HTTP 404 Not Found", 404),
        (UNREACHABLE, "HTTP 404 Not Found", 404),
    ]
    unusual = run(FakeFetcher(site(zh=page(ZH, "", status=520))))
    assert unusual.checks[-1].detail == "HTTP 520"


def test_a_network_failure_is_one_line_without_a_traceback() -> None:
    refused = NetworkError(
        "the request to vendor.example failed after 4 attempts:\n  [Errno 111] Connection refused",
        hint="Check the network connection.",
    )
    long_error = NetworkError("the request to vendor.example failed: " + "x" * 400)
    result = run(FakeFetcher(site(guide=refused, zh=long_error)))
    guide, zh = result.checks[0], result.checks[-1]
    assert (guide.outcome, guide.http_status) == (UNREACHABLE, None)
    assert guide.detail == (
        "the request to vendor.example failed after 4 attempts: [Errno 111] Connection refused"
    )
    assert zh.outcome is UNREACHABLE
    assert len(zh.detail) == 240
    assert zh.detail.endswith("x…")


def test_pages_left_when_the_run_is_cancelled_are_not_fetched() -> None:
    token = CancelToken()

    def deadline(url: str) -> None:
        token.cancel("time limit of 5 s reached")

    stopped = AuditCancelledError("audit cancelled: time limit of 5 s reached")
    fetcher = FakeFetcher(site(guide=stopped), before=deadline)
    result = run(fetcher, cancel=token)
    assert [url for url, _, _ in fetcher.calls] == [GUIDE]
    assert {(check.outcome, check.detail) for check in result.checks} == {
        (UNREACHABLE, "not fetched: time limit of 5 s reached")
    }


def test_a_page_that_is_not_text_is_left_for_a_reader() -> None:
    pdf = page(GUIDE, b"%PDF-1.7 fictional", content_type="application/pdf")
    result = run(FakeFetcher(site(guide=pdf)))
    assert result.checks[0].outcome is NOT_FOUND
    assert result.checks[0].detail == (
        "the page is application/pdf, not HTML or text, so the quote was not looked for; "
        "compare it by hand"
    )


UNREADABLE = "the page could not be read as text; compare it by hand"
#: Charsets Python has a codec for that no page is written in. Python refuses to decode text
#: with its codecs for bytes and with rot13; idna and undefined refuse to replace bad bytes,
#: punycode takes time that grows with the square of the page's length, and UTF-7 and
#: Python's string escapes can give lone surrogates.
NOT_PAGE_CHARSETS = (
    "base64", "hex", "rot13", "zlib", "uu", "quopri", "bz2",
    "idna", "undefined", "punycode", "utf-7", "unicode_escape", "raw_unicode_escape",
)  # fmt: skip


def on_news(result: RegistryVerification) -> list[tuple[Outcome, str]]:
    news = [check for check in result.checks if check.ref.fact.source_url == NEWS]
    return [(check.outcome, check.detail) for check in news]


@pytest.mark.parametrize("charset", NOT_PAGE_CHARSETS)
def test_a_page_in_a_charset_that_is_no_text_encoding_is_left_for_a_reader(charset: str) -> None:
    markup = html_page(READ_ONLY)
    in_meta = markup.replace("<head>", f'<head><meta charset="{charset}">')
    for news in (
        page(NEWS, markup, content_type=f"text/html; charset={charset}"),
        page(NEWS, in_meta, content_type="text/html"),
        page(NEWS, READ_ONLY, content_type=f"text/plain; charset={charset}"),
    ):
        result = run(FakeFetcher(site(news=news)))
        assert on_news(result) == [(NOT_FOUND, UNREADABLE), (NOT_FOUND, UNREADABLE)]
        assert result.totals() == {CONFIRMED: 4, NOT_FOUND: 2, UNREACHABLE: 0}
        assert result.checks[1].http_status == 200


@pytest.mark.parametrize(
    "banner",
    [
        "\ufffe",
        "\uffff",
        "<b>Fictional Labs \uffff</b> news",
        "&#xFFFF;",
        "&#65535;",
        "&#xFFFE;",
        "&#x1;",
        "&#x1B;",
        "&#12;",
    ],
)
def test_text_with_characters_no_text_may_contain_is_left_for_a_reader(banner: str) -> None:
    """Noncharacters and control characters by reference in the text a reader sees."""
    news = page(NEWS, html_page(f"Fictional banner {banner}", READ_ONLY))
    result = run(FakeFetcher(site(news=news)))
    assert on_news(result) == [(NOT_FOUND, UNREADABLE), (NOT_FOUND, UNREADABLE)]
    assert result.totals() == {CONFIRMED: 4, NOT_FOUND: 2, UNREACHABLE: 0}


@pytest.mark.parametrize(
    "banner",
    [
        "\x01",
        "\x1b[31m",
        "\x00",
        "\x0b\x0c\x7f",
        "&#xD800;",
        "&#0;",
        "&#x7F;",
        "<script>var banner = '\uffff';</script>",
        "<style>p { quotes: '&#x1B;' }</style>",
    ],
)
def test_control_characters_in_the_markup_and_unseen_text_do_not_stop_the_check(
    banner: str,
) -> None:
    """Control characters typed into the markup read as spaces, references to surrogates
    and NUL as U+FFFD, and nothing in a script or a style is text a reader sees."""
    news = page(NEWS, html_page(f"Fictional banner {banner}", READ_ONLY))
    result = run(FakeFetcher(site(news=news)))
    assert result.ok


def test_a_page_its_markup_cannot_be_unescaped_from_is_left_for_a_reader() -> None:
    """A decimal character reference of 5000 digits is past what Python converts to a number."""
    news = page(NEWS, html_page(READ_ONLY, f"&#{'1' * 5000};"))
    result = run(FakeFetcher(site(news=news)))
    assert on_news(result) == [(NOT_FOUND, UNREADABLE), (NOT_FOUND, UNREADABLE)]
    assert result.totals() == {CONFIRMED: 4, NOT_FOUND: 2, UNREACHABLE: 0}


def test_decode_and_visible_text_refuse_what_cannot_be_text() -> None:
    with pytest.raises(LookupError):
        decode(page(NEWS, READ_ONLY, content_type="text/html; charset=base64"))
    with pytest.raises(LookupError, match="punycode"):
        decode(page(NEWS, f'<meta charset="punycode">{READ_ONLY}', content_type="text/html"))
    with pytest.raises(ValueError, match="no text may contain"):
        visible_text(html_page("Fictional banner &#xFFFF;"))


def test_plain_text_and_unlabelled_html_are_searched() -> None:
    plain = page(NEWS, f"Release notes\n\n{READ_ONLY}\n", content_type="text/plain")
    unlabelled = page(
        ZH, f"<!DOCTYPE html><html><body><p>{RENAMED}</p></body></html>", content_type=""
    )
    result = run(FakeFetcher(site(news=plain, zh=unlabelled)))
    assert result.ok


def test_a_redirect_is_named_when_the_quote_is_missing() -> None:
    moved = page(NEWS, html_page("This post has moved."), final_url="https://vendor.example/blog")
    result = run(FakeFetcher(site(news=moved)))
    check = result.checks[1]
    assert check.detail.endswith("; the URL now leads to https://vendor.example/blog")
    assert check.as_dict()["final_url"] == "https://vendor.example/blog"


def test_the_result_serialises_to_json() -> None:
    result = run(FakeFetcher(site(news=page(NEWS, "", status=410))))
    data = json.loads(json.dumps(result.as_dict()))
    assert (data["ok"], data["facts"], data["pages"], data["registry_as_of"]) == (
        False,
        6,
        3,
        "2026-12-20",
    )
    assert data["checked_at"] == "2026-12-30T09:00:00+00:00"
    assert data["totals"] == {"confirmed": 4, "quote_not_found": 0, "unreachable": 2}
    assert data["checks"][1] == {
        "id": "tidewater",
        "field": "sunset_or_readonly_date",
        "outcome": "unreachable",
        "detail": "HTTP 410 Gone",
        "source_url": NEWS,
        "quote": READ_ONLY,
        "published": None,
        "as_of": "2026-12-20",
        "http_status": 410,
        "final_url": NEWS,
    }


@pytest.mark.parametrize(
    ("on_page", "quoted"),
    [
        ("Tidewater’s beta — open to all", "Tidewater's beta - open to all"),
        ("Tidewater's beta - open to all", "Tidewater’s beta — open to all"),
        ("“Agents,” it said", '"Agents," it said'),
        ("Use `codex exec` to run Codex in scripts", "Use codex exec to run Codex in scripts"),
        (f"read{chr(0x2011)}only", "read-only"),
        (f"public{chr(0xA0)}beta", "public beta"),
        (f"Tide{chr(0x200B)}water{chr(0xAD)}", "Tidewater"),
        (f"ＡＰＩ{chr(0x3000)}ｉｓ ａｌｐｈａ", "API is alpha"),
        ("使用 Jules 的服務", "使用Jules的服務"),
        ("將於 2026 年 12 月 31 日停止服務", "將於2026年12月31日停止"),
        ("line one\n\n   line\ttwo", "line one line two"),
    ],
)
def test_typography_does_not_count_as_a_change(on_page: str, quoted: str) -> None:
    assert normalise(quoted) in normalise(on_page)


@pytest.mark.parametrize(
    ("on_page", "quoted"),
    [
        ("Tidewater became read-only.", "Tidewater becomes read-only."),
        ("public beta", "publicbeta"),
        ("使用 Jule 的服務", "使用Jules的服務"),
    ],
)
def test_a_reworded_sentence_still_counts_as_a_change(on_page: str, quoted: str) -> None:
    assert normalise(quoted) not in normalise(on_page)


def test_visible_text_skips_what_a_reader_never_sees_and_keeps_blocks_apart() -> None:
    markup = (
        "<?xml version='1.0' encoding='utf-8'?>"
        "<html><head><title>Example Labs</title><style>p { color: red }</style>"
        "<script>var hidden = 'script text';</script></head>"
        "<body><!-- a comment --><h1>Release notes</h1><p>Tide<b>water</b> is in beta.</p>"
        "<ul><li>one</li><li>two</li></ul><noscript>Turn on JavaScript</noscript>"
        "<template><p>template text</p></template>after<br>the break</body></html>"
    )
    assert normalise(visible_text(markup)) == (
        "Example Labs Release notes Tidewater is in beta. one two after the break"
    )
    assert visible_text("") == visible_text(" \n ") == ""


def test_the_body_is_decoded_as_a_browser_would() -> None:
    text = "HarborLM 即日起更名為 Harbor Notes。"
    big5 = text.encode("big5")
    assert decode(page(ZH, big5, content_type="text/html; charset=big5")) == text
    meta = b'<html><head><meta charset="big5"></head><body>' + big5 + b"</body></html>"
    assert text in decode(page(ZH, meta, content_type="text/html"))
    http_equiv = b'<meta http-equiv="Content-Type" content="text/html; charset=Big5">' + big5
    assert text in decode(page(ZH, http_equiv, content_type="text/html"))
    with_bom = codecs.BOM_UTF8 + text.encode("utf-8")
    assert decode(page(ZH, with_bom, content_type="text/html; charset=iso-8859-1")) == text
    utf16 = codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    assert decode(page(ZH, utf16, content_type="")) == text
    unknown = page(ZH, text.encode("utf-8"), content_type="text/html; charset=x-fictional")
    assert decode(unknown) == text
