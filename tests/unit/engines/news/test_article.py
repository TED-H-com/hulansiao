"""News page extraction: metadata, container choice, furniture, paragraphs, quotes, links."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta, timezone

import pytest

from hulansiao.engines.news_forensics.article import (
    decode_html,
    extract_article,
    looks_like_html,
    normalize_speaker,
    parse_datetime,
    speaker_near,
)
from hulansiao.mock_upstream.news import article_bytes
from hulansiao_testkit.news import FIXTURE, news_page

LIMIT = 200_000


def test_fixture_metadata_and_body() -> None:
    article = extract_article(decode_html(FIXTURE.read_bytes()), max_chars=LIMIT)
    assert article.headline == "霧港新能源訂單暴增3倍 明年登陸歐洲"
    assert article.headline_source == "og:title"
    assert article.site_name == "霧港晚報"
    assert article.byline == "林子晴"
    assert article.dek.startswith("儲能設備商霧港新能源召開法人說明會")
    assert article.published == datetime(2026, 12, 28, 14, 30, tzinfo=timezone(timedelta(hours=8)))
    assert article.modified is not None
    assert article.modified.hour == 16
    assert article.canonical_url == "https://wugang-evening.example/news/20261228/energy-orders"
    assert article.language == "zh"
    assert article.container == "itemprop=articleBody"
    assert len(article.paragraphs) == 7
    assert article.hidden_blocks == 1
    # Navigation, the ad slot, the hidden newsletter box, tags and footer are not body text.
    for furniture in ("即時", "廣告", "訂閱霧港晚報", "法說會", "相關新聞", "All rights reserved"):
        assert furniture not in article.body
    first = article.paragraphs[0]
    assert article.body[first.start : first.end] == first.text
    assert first.source_line is not None
    assert [link.href for link in article.links] == [
        "https://wugang-evening.example/tag/home-storage"
    ]
    assert not article.links[0].external


def test_sentences_and_quotes_keep_offsets() -> None:
    article = extract_article(decode_html(FIXTURE.read_bytes()), max_chars=LIMIT)
    for sentence in article.sentences:
        assert article.body[sentence.start : sentence.end] == sentence.text
    speakers = {(q.text, q.speaker) for q in article.quotes}
    assert ("我們不會為了衝規模而犧牲品質", "宋柏翰") in speakers
    assert ("訂單能見度已看到明年第二季", "宋柏翰") in speakers
    quote = article.quotes[0]
    assert article.body[quote.start : quote.end] == quote.text
    located = article.sentence_at(quote.start)
    assert located is not None
    assert located.paragraph == 2
    assert article.sentence_at(len(article.body) + 5) is None


def test_english_page_drops_byline_and_timestamp_blocks() -> None:
    data = article_bytes("lumen-harbor-ferries")
    assert data is not None
    article = extract_article(decode_html(data), max_chars=LIMIT)
    assert article.language == "en"
    assert article.byline == "Theo Brandt"
    assert article.container == "article"
    assert article.paragraphs[0].text.startswith("LUMEN HARBOR — Ridership")
    assert "By Theo Brandt" not in article.body
    assert "July 21, 2026" not in article.body
    assert "cookies" not in article.body
    assert "Advertisement" not in article.body
    assert [(q.text, q.speaker) for q in article.quotes] == [
        ("We are not going to promise what we cannot fund,", "Quill")
    ]


def test_headline_falls_back_to_json_ld_then_h1_then_title() -> None:
    ld = (
        '<script type="application/ld+json">{"@type": "NewsArticle", '
        '"headline": "霧港新港區啟用"}</script>'
    )
    body = "<p>" + "霧港新港區今日正式啟用，首批貨櫃輪靠港作業順利完成。" * 4 + "</p>"
    from_ld = f"<html><head>{ld}<title>其他標題 | 霧港晚報</title></head><body>{body}</body></html>"
    assert extract_article(from_ld, max_chars=LIMIT).headline == "霧港新港區啟用"
    from_title = f"<html><head><title>港區啟用 | 霧港晚報</title></head><body>{body}</body></html>"
    article = extract_article(from_title, max_chars=LIMIT)
    assert article.headline == "港區啟用"
    assert article.headline_source == "title"


@pytest.mark.parametrize(
    "unreadable",
    [
        '{"@type": "NewsArticle", "headline": "假標題", "wordCount": ' + "9" * 5_000 + "}",
        '{"@type": "NewsArticle", "headline": "假標題", "about": ' + "[" * 100_000 + "]" * 100_000,
        '{"@type": "NewsArticle", "headline": "假標題"',
    ],
    ids=["integer-over-4300-digits", "nested-past-the-recursion-limit", "truncated"],
)
def test_unreadable_json_ld_block_is_skipped(unreadable: str) -> None:
    # A JSON-LD block Python cannot read is no metadata, not a failed audit; the next block
    # on the page is still read.
    readable = '{"@type": "NewsArticle", "headline": "霧港新港區啟用"}'
    scripts = "".join(
        f'<script type="application/ld+json">{data}</script>' for data in (unreadable, readable)
    )
    body = "<p>" + "霧港新港區今日正式啟用，首批貨櫃輪靠港作業順利完成。" * 4 + "</p>"
    page = f"<html><head>{scripts}<title>港區啟用</title></head><body>{body}</body></html>"
    article = extract_article(page, max_chars=LIMIT)
    assert (article.headline, article.headline_source) == ("霧港新港區啟用", "json-ld")


def test_text_density_fallback_without_semantic_markup() -> None:
    prose = "".join(
        f"<p>第{i}段：霧港市議會今日審查港區預算，議員針對碼頭擴建的財務規劃提出多項質詢。</p>"
        for i in range(1, 6)
    )
    page = (
        "<html><head><title>港區預算審查</title></head><body>"
        "<div class='top'><a href='/'>首頁</a> <a href='/news'>新聞</a></div>"
        f"<div class='x1'><div class='x2'>{prose}</div></div>"
        "<div class='bottom'>聯絡我們</div></body></html>"
    )
    article = extract_article(page, max_chars=LIMIT)
    assert article.container == "text-density"
    assert len(article.paragraphs) == 5
    assert "聯絡我們" not in article.body


def test_body_is_truncated_at_the_limit() -> None:
    paragraphs = [
        f"霧港市第{i}期都市更新計畫今日公告，涵蓋港區周邊的老舊街廓與公共設施。" for i in range(40)
    ]
    article = extract_article(news_page("都市更新公告", paragraphs), max_chars=300)
    assert article.truncated
    assert len(article.body) <= 300


def test_duplicate_blocks_are_read_once() -> None:
    text = "霧港市政府今日宣布，港區輕軌延伸線將於明年動工，總經費約新台幣120億元。"
    article = extract_article(
        news_page("輕軌延伸線明年動工", [text, text, text + "另"]), max_chars=LIMIT
    )
    assert [p.text for p in article.paragraphs].count(text) == 1


def test_decode_html_charsets() -> None:
    page = "<html><head><meta charset='big5'><title>霧港</title></head><body>測試</body></html>"
    assert "霧港" in decode_html(page.encode("cp950"))
    assert "霧港" in decode_html(page.encode("cp950"), "text/html; charset=big5")
    assert decode_html(b"\xef\xbb\xbf<p>\xe9\x9c\xa7</p>") == "<p>霧</p>"
    assert "霧" in decode_html("<p>霧</p>".encode(), "text/html; charset=nonsense")


@pytest.mark.parametrize(
    "charset",
    [
        "base64",
        "zlib",
        "hex",
        "rot13",
        "idna",
        "undefined",
        "punycode",
        "utf-7",
        "unicode_escape",
        "raw_unicode_escape",
    ],
)
def test_decode_html_ignores_codecs_no_page_is_written_in(charset: str) -> None:
    page = "<html><body><p>霧港 +ADw-script+AD4- \\ud800 ok</p></body></html>".encode()
    expected = page.decode("utf-8")
    assert decode_html(page, f"text/html; charset={charset}") == expected
    meta = f"<meta charset='{charset}'><p>霧港 \\ud800 ok</p>".encode()
    assert decode_html(meta) == meta.decode("utf-8")
    # The HTTP header names a codec for bytes; the page's own <meta charset> is used instead.
    big5 = "<meta charset='big5'><p>霧港</p>".encode("cp950")
    assert "霧港" in decode_html(big5, f"text/html; charset={charset}")


def test_decode_html_with_a_punycode_charset_takes_linear_time() -> None:
    # 200 KB like this took 27 s to decode as punycode, and the time grows with its square.
    page = b"<p>x-" + b"b" * 200_000 + b"</p>"
    started = time.perf_counter()
    assert decode_html(page, "text/html; charset=punycode") == page.decode("ascii")
    assert time.perf_counter() - started < 2.0


def test_looks_like_html() -> None:
    assert looks_like_html("<!doctype html><html><body>x</body></html>")
    assert looks_like_html("  <p>hello</p>")
    assert not looks_like_html("plain text without markup")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-28T14:30:00+08:00", datetime(2026, 12, 28, 6, 30, tzinfo=UTC)),
        ("2026-12-28T06:30:00Z", datetime(2026, 12, 28, 6, 30, tzinfo=UTC)),
        ("2026/12/28 14:30", None),
    ],
)
def test_parse_datetime(raw: str, expected: datetime | None) -> None:
    parsed = parse_datetime(raw)
    if expected is None:
        assert parsed is not None
        assert (parsed.year, parsed.month, parsed.day) == (2026, 12, 28)
    else:
        assert parsed == expected
    assert parse_datetime("not a date") is None


def test_speakers() -> None:
    text = "董事長宋柏翰表示：「訂單穩定成長」。"
    start = text.index("「")
    assert speaker_near(text, start, text.index("」") + 1) == "宋柏翰"
    after = "「我們會再評估」，財務長周品妤說。"
    assert speaker_near(after, 0, after.index("」") + 1) == "周品妤"
    english = '"We will review it," Mara Quill said.'
    assert speaker_near(english, 0, english.index('"', 1) + 1) == "Mara Quill"
    assert speaker_near("「沒有人說話」。", 0, 7) is None
    assert normalize_speaker("董事長宋柏翰") == "宋柏翰"
    assert normalize_speaker("Chief executive Mara Quill") == "Mara Quill"
