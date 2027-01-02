"""The project site in headless Chromium, served from a loopback HTTP server.

scripts/build_site.py builds the site (demo reports and perf.json, without the in-browser
checker) and the page is checked at desktop (1440 px) and phone (390 px) widths: no
horizontal overflow, every same-origin link and image answers 200 and other links are https,
the language toggle translates every data-i18n element, the demo cards come from
reports/index.json, and the console stays free of errors. The Try section's own refusals
(unsupported format, too large) are checked against a stand-in try.json, before any runtime loads.

Pages tests the built site using HULANSIAO_SITE_DIR. To build the checker locally,
set HULANSIAO_PYODIDE_DIR to a Pyodide 314.0.8
directory (for example node_modules/pyodide). Wheels it lacks (openpyxl, et-xmlfile and
pypdf, as pinned by uv.lock) are then downloaded and checked against their pinned digests.
"""

from __future__ import annotations

import contextlib
import csv
import functools
import http.server
import json
import os
import shutil
import threading
from base64 import b64decode
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from io import BytesIO, StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

import pytest
from openpyxl import Workbook
from playwright.sync_api import (
    Browser,
    BrowserContext,
    ConsoleMessage,
    Page,
    Request,
    Route,
    expect,
    sync_playwright,
)

from hulansiao import __version__
from hulansiao.browser import audit_pptx
from hulansiao_testkit.pdfs import image_only_pdf, pitch_deck_pdf, text_pdf
from hulansiao_testkit.pitch_deck import FIXTURE
from hulansiao_testkit.scripts import load_script

if TYPE_CHECKING:
    from scripts import build_site
else:
    build_site = load_script("build_site")

pytestmark = [pytest.mark.browser, pytest.mark.sockets]
WIDTHS = [(1440, 900), (390, 844)]
MB = 1024 * 1024
PYODIDE_ENV = "HULANSIAO_PYODIDE_DIR"
#: data-i18n keys whose text is the same in both languages (file types and product names).
LANGUAGE_NEUTRAL = {
    "catches.deck.meta",
    "try.dropHint",
    "install.dockerTitle",
    "try.downloadHtml",
    "try.downloadJson",
    "try.downloadMd",
}
COLLECT_LINKS = """
() => [
  ...[...document.querySelectorAll("a[href]")].map((node) => node.href),
  ...[...document.querySelectorAll("img[src]")].map((node) => node.src),
  ...[...document.querySelectorAll("link[href]")].map((node) => node.href),
  ...[...document.querySelectorAll("script[src]")].map((node) => node.src),
]
"""
I18N_TEXTS = """
() => [...document.querySelectorAll("[data-i18n]")].map((node) => [
  node.getAttribute("data-i18n"),
  node.textContent,
])
"""


#: The media types GitHub Pages sends for the checker's files (module scripts need one).
MEDIA_TYPES = {
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".json": "application/json",
    ".wasm": "application/wasm",
    ".whl": "application/octet-stream",
}


class _SiteHandler(http.server.SimpleHTTPRequestHandler):
    def guess_type(self, path: str | os.PathLike[str]) -> str:
        return MEDIA_TYPES.get(Path(path).suffix.lower()) or super().guess_type(path)

    def log_message(self, format: str, *args: Any) -> None:
        return


@contextlib.contextmanager
def serve(directory: Path) -> Iterator[str]:
    handler = functools.partial(_SiteHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@dataclass
class Visit:
    page: Page
    problems: list[str] = field(default_factory=list)
    requests: list[str] = field(default_factory=list)


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("site") / "out"
    return build_site.build(out, bench_runs=1, bench_warmup=0, browser_checker=False)


@pytest.fixture(scope="module")
def base_url(site: Path) -> Iterator[str]:
    with serve(site) as url:
        yield url


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture
def visit(browser: Browser) -> Iterator[Callable[..., Visit]]:
    contexts: list[BrowserContext] = []

    def open_page(
        url: str,
        width: int = 1440,
        height: int = 900,
        *,
        before: Callable[[Page], None] | None = None,
        allowed_post: str | None = None,
    ) -> Visit:
        context = browser.new_context(viewport={"width": width, "height": height}, locale="en-US")
        contexts.append(context)
        page = context.new_page()
        seen = Visit(page)

        def console(message: ConsoleMessage) -> None:
            if message.type == "error":
                seen.problems.append(f"console: {message.text}")

        def request(sent: Request) -> None:
            seen.requests.append(sent.url)
            if sent.method != "GET" and not (sent.method == "POST" and sent.url == allowed_post):
                seen.problems.append(f"unexpected {sent.method} to {sent.url}")

        page.on("console", console)
        page.on("pageerror", lambda error: seen.problems.append(f"pageerror: {error}"))
        context.on("request", request)
        if before is not None:
            before(page)
        page.goto(url)
        return seen

    yield open_page
    for context in contexts:
        context.close()


def index(site: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((site / "reports" / "index.json").read_text("utf-8"))
    return data


def wait_for_demos(page: Page, site: Path) -> None:
    expect(page.locator("#demos-grid .demo-card")).to_have_count(len(index(site)["reports"]))


def assert_fits(page: Page) -> None:
    width = page.evaluate("window.innerWidth")
    scroll_width = page.evaluate("document.documentElement.scrollWidth")
    assert scroll_width <= width, f"page is {scroll_width}px wide in a {width}px viewport"


def foreign(requests: list[str], base_url: str) -> list[str]:
    local = (base_url, "blob:", "data:", "about:")
    return [url for url in requests if not url.startswith(local)]


@pytest.mark.parametrize(("width", "height"), WIDTHS)
def test_page_fits_and_every_link_resolves(
    visit: Callable[..., Visit], site: Path, base_url: str, width: int, height: int
) -> None:
    seen = visit(base_url, width, height)
    page = seen.page
    wait_for_demos(page, site)
    expect(page.locator("#performance")).to_be_visible()
    expect(page.locator("#perf-tbody tr").first).to_be_visible()
    expect(page.locator("#try-unavailable")).to_be_visible()
    expect(page.locator("#try-file-input")).to_be_disabled()
    assert_fits(page)

    links: list[str] = page.evaluate(COLLECT_LINKS)
    assert len(links) > 20
    for link in sorted(set(links)):
        if not link.startswith(base_url):
            assert link.startswith("https://"), link
            continue
        target, _, fragment = link.partition("#")
        if fragment:
            assert page.locator(f"[id='{fragment}']").count() == 1, link
        response = page.request.get(target)
        assert response.status == 200, link

    page.locator("#lang-toggle").click()
    expect(page.locator("html")).to_have_attribute("lang", "zh-TW")
    assert_fits(page)
    assert foreign(seen.requests, base_url) == []
    assert seen.problems == []


def test_language_toggle_translates_every_element(
    visit: Callable[..., Visit], site: Path, base_url: str
) -> None:
    seen = visit(base_url)
    page = seen.page
    wait_for_demos(page, site)
    english: list[list[str]] = page.evaluate(I18N_TEXTS)
    aria = page.locator("#lang-toggle").get_attribute("aria-label")

    page.locator("#lang-toggle").click()
    expect(page.locator("html")).to_have_attribute("lang", "zh-TW")
    chinese: list[list[str]] = page.evaluate(I18N_TEXTS)
    assert len(english) == len(chinese) > 100
    unchanged = {key for (key, en), (_, zh) in zip(english, chinese, strict=True) if en == zh}
    assert unchanged <= LANGUAGE_NEUTRAL
    assert page.locator("#lang-toggle").get_attribute("aria-label") != aria
    entries = index(site)["reports"]
    titles = page.locator("#demos-grid .demo-title").all_text_contents()
    assert titles == [entry["title"]["zh-TW"] for entry in entries]
    assert "lang=zh-TW" in page.url

    page.reload()
    expect(page.locator("html")).to_have_attribute("lang", "zh-TW")
    page.locator("#lang-toggle").click()
    expect(page.locator("html")).to_have_attribute("lang", "en")
    wait_for_demos(page, site)
    assert page.evaluate(I18N_TEXTS) == english
    assert seen.problems == []


def test_demo_cards_render_from_the_index(
    visit: Callable[..., Visit], site: Path, base_url: str
) -> None:
    seen = visit(base_url)
    page = seen.page
    wait_for_demos(page, site)
    data = index(site)
    meta = page.locator("#demos-meta").inner_text()
    assert data["version"] in meta
    assert data["generated_at"] in meta
    cards = page.locator("#demos-grid .demo-card")
    for number, entry in enumerate(data["reports"]):
        card = cards.nth(number)
        assert card.get_attribute("data-demo") == entry["id"]
        assert card.locator(".demo-title").inner_text() == entry["title"]["en"]
        assert card.locator(".demo-summary").inner_text() == entry["summary"]["en"]
        assert card.locator(".score-badge").inner_text().startswith(f"{round(entry['score'])} · ")
        findings = entry["findings"]
        expected = "1 finding" if findings == 1 else f"{findings} findings"
        assert card.locator(".demo-findings").inner_text() == expected
        assert card.locator("img").get_attribute("src") == entry["card"]
        hrefs = [link.get_attribute("href") for link in card.locator(".demo-links a").all()]
        assert hrefs == [entry["report"], entry["json"], entry["markdown"]]
    assert seen.problems == []


def test_try_refuses_other_files_before_loading_the_checker(
    visit: Callable[..., Visit], base_url: str
) -> None:
    manifest = {
        "version": __version__,
        "included": True,
        "max_deck_bytes": MB,
        "download_bytes": 18 * MB,
        "pyodide": {"version": "314.0.8", "url": "pyodide/", "packages": ["micropip"]},
        "wheels": [
            {"name": "x.whl", "url": "wheels/x.whl", "bytes": 1, "integrity": "sha256-AA=="}
        ],
    }

    def stand_in(page: Page) -> None:
        page.route(
            "**/try.json",
            lambda route: route.fulfill(json=manifest, content_type="application/json"),
        )

    seen = visit(base_url, 390, 844, before=stand_in)
    page = seen.page
    expect(page.locator("#try-file-input")).to_be_enabled()
    accept = (page.locator("#try-file-input").get_attribute("accept") or "").split(",")
    assert {
        ".pptx",
        ".pdf",
        "application/pdf",
        ".docx",
        ".xlsx",
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".tsv",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
    } <= set(accept)
    expect(page.locator("#try-size")).to_contain_text("about 18 MB")
    expect(page.locator("#try-limit")).to_have_text("up to 1 MiB")
    expect(page.locator("#try-unavailable")).to_be_hidden()

    page.locator("#try-file-input").set_input_files(
        {"name": "notes.bin", "mimeType": "application/octet-stream", "buffer": b"fictional notes"}
    )
    error = page.locator("#try-error-text")
    expect(error).to_have_text(
        "Choose a supported document, text file or image, or paste the text."
    )
    page.locator("#lang-toggle").click()
    expect(error).to_have_text("請選擇上方列出的文件、文字檔或圖片，也可以直接貼上文字。")
    page.locator("#lang-toggle").click()

    page.locator("#try-text").fill("Draft for review")
    for bad, hint in (("old.ppt", "Save older PPT"), ("fake.jpg", "Cannot read this image")):
        page.locator("#try-file-input").set_input_files(
            {"name": bad, "mimeType": "application/octet-stream", "buffer": b"not a file"}
        )
        expect(error).to_contain_text(hint)
        expect(page.locator("#try-text")).to_have_value("Draft for review")
    page.locator("#try-file-input").set_input_files(
        {"name": "large.txt", "mimeType": "text/plain", "buffer": bytes(MB + 1)}
    )
    expect(error).to_contain_text("Text exceeds 1 MiB")

    for name in ("big.pdf", "big.pptx", "big.docx", "big.xlsx"):
        page.locator("#try-file-input").set_input_files(
            {"name": name, "mimeType": "application/octet-stream", "buffer": bytes(MB + 1)}
        )
        expect(error).to_contain_text("larger than 1 MB")
    expect(page.locator("#try-result")).to_be_hidden()
    assert_fits(page)
    loaded = [url for url in seen.requests if "/pyodide/" in url or "try-worker" in url]
    assert loaded == []
    assert seen.problems == []


def _checker_site(site: Path, tmp_path: Path) -> Path:
    built = os.environ.get("HULANSIAO_SITE_DIR")
    if built:
        return Path(built)
    pyodide_dir = os.environ.get(PYODIDE_ENV)
    if not pyodide_dir:
        pytest.skip(
            f"set {PYODIDE_ENV} to a local Pyodide {build_site.PYODIDE.version} directory "
            "(for example node_modules/pyodide) to run the in-browser audit"
        )
    checker_site = tmp_path / "site"
    shutil.copytree(site, checker_site)
    lock_text = (build_site.ROOT / "uv.lock").read_text(encoding="utf-8")
    build_site.write_browser_checker(
        checker_site,
        pyodide_dir=Path(pyodide_dir),
        wheel=None,
        pypi=build_site.pypi_artifacts(build_site.PYPI_WHEELS, lock_text),
    )

    return checker_site


def test_in_browser_audit_matches_the_native_facade(
    visit: Callable[..., Visit], site: Path, tmp_path: Path
) -> None:
    with serve(_checker_site(site, tmp_path)) as base_url:
        seen = visit(base_url)
        page = seen.page
        expect(page.locator("#try-size")).to_be_visible()
        assert_deck_report(page, FIXTURE)
        page.locator("#try-reset").click()
        expect(page.locator("#try-result")).to_be_hidden()

        # The PDF goes through the same browser worker. Every finding still needs evidence.
        page.set_viewport_size({"width": 390, "height": 844})
        pdf = tmp_path / "coppercloud.PDF"
        pdf.write_bytes(pitch_deck_pdf())
        assert_deck_report(page, pdf)
        page.locator("#lang-toggle").click()
        expect(page.locator("#try-coverage-heading")).to_have_text("檢驗範圍與限制")
        assert_fits(page)

        # A consistent report still offers local leads. Selecting one never sends anything.
        page.locator("#try-reset").click()
        statement = "The city government announced a subsidy for 900 people."
        page.locator("#try-file-input").set_input_files(
            {
                "name": "city.pdf",
                "mimeType": "application/pdf",
                "buffer": text_pdf([["Annual report"], ["Summary", statement]]),
            }
        )
        expect(page.locator("#try-findings-empty")).to_be_visible(timeout=30_000)
        expect(page.locator("#try-claims-title")).to_contain_text("2/2")
        page.locator("#try-claims summary").click()
        page.locator("#try-open").check()
        entry = page.locator("#try-statements button")
        expect(entry).to_contain_text("待查證")
        entry.click()
        expect(page.locator("#check-query")).to_have_value(statement)
        choice = page.locator("#check-choices button")
        expect(choice).to_contain_text("第 2 頁")
        expect(choice).to_contain_text(statement)
        choice.click()
        expect(page.locator("#check-tfc")).to_be_enabled()
        assert page.locator("#check-query").input_value()
        expect(page.locator("#check-status")).to_contain_text("尚未查詢")
        assert_fits(page)

        # A partly readable PDF needs a coverage warning, even when nothing was flagged.
        page.locator("#try-reset").click()
        page.locator("#try-file-input").set_input_files(
            {
                "name": "partial.pdf",
                "mimeType": "application/pdf",
                "buffer": text_pdf([["Coppercloud Bakery pitch deck"], []]),
            }
        )
        expect(page.locator("#try-findings-empty")).to_be_visible(timeout=30_000)
        expect(page.locator("#try-result-badge")).to_have_text("證據不足")
        expect(page.locator("#check-query")).to_have_value("")
        expect(page.locator("#check-choices button")).to_have_count(0)
        expect(page.locator("#try-coverage")).to_be_visible()
        expect(page.locator("#try-notices")).to_contain_text("OCR")

        # A scan with no text should explain the limitation, without showing a clean result.
        page.locator("#try-file-input").set_input_files(
            {"name": "scan.pdf", "mimeType": "application/pdf", "buffer": image_only_pdf()}
        )
        expect(page.locator("#try-error-text")).to_contain_text("文字辨識", timeout=30_000)
        expect(page.locator("#try-result")).to_be_hidden()
        page.locator("#lang-toggle").click()
        expect(page.locator("#try-error-text")).to_contain_text("No readable text")
        assert_fits(page)
        assert foreign(seen.requests, base_url) == []
        assert seen.problems == []


def assert_deck_report(page: Page, path: Path) -> None:
    native = json.loads(audit_pptx(path.read_bytes(), path.name)["json"])
    assert any(f["detector"] == "pptx.pagination" for f in native["findings"])
    page.locator("#try-file-input").set_input_files(str(path))
    expect(page.locator("#try-result")).to_be_visible(timeout=180_000)
    assert_fits(page)

    score = native["score"]
    badge = page.locator("#try-result-badge").inner_text()
    assert badge.startswith(f"{round(score['value'])} · ")
    titles = page.locator("#try-findings .finding-title").all_text_contents()
    assert titles == [finding["title"] for finding in native["findings"]]
    expect(page.locator("#try-coverage")).to_be_visible()
    assert page.locator("#try-notices li").all_text_contents() == native["notices"]
    frame = page.frame_locator("#try-iframe")
    expect(frame.locator("h1").first).to_have_text(native["title"])
    assert page.locator("#try-iframe").get_attribute("sandbox") == ""

    with page.expect_download() as download:
        page.locator("#try-download-json").click()
    browser_report = json.loads(Path(download.value.path()).read_text(encoding="utf-8"))
    assert download.value.suggested_filename == f"{path.stem}-hulan-report.json"
    for key in ("target", "title", "score", "findings", "labels", "notices"):
        assert browser_report[key] == native[key], key


def test_manual_fact_check_search_requires_click_and_limits_results(
    visit: Callable[..., Visit], base_url: str
) -> None:
    seen = visit(base_url, 390, 844)
    page = seen.page
    page.locator("#lang-toggle").click()
    tfc = "https://tfc-taiwan.org.tw"
    requests: list[Request] = []

    def search(route: Route) -> None:
        requests.append(route.request)
        rows: object = [
            {
                "title": {"rendered": "霧港補助 &amp; 申請資格"},
                "link": tfc + "/fact-check-reports/fog/?tracking=text",
                "class_list": ["fact-check-report-classification-incorrect"],
                "date": "2026-10-03T12:00:00",
            },
            {
                "title": {"rendered": "Invalid"},
                "link": "https://bad.example/fact-check-reports/invalid/",
            },
            {"title": {"rendered": "Invalid"}, "link": "javascript:void(0)"},
        ]
        if len(requests) == 2:
            rows = []
        if len(requests) == 3:
            rows = {"error": "private response"}
        route.fulfill(json=rows, headers={"access-control-allow-origin": "*"})

    page.route(tfc + "/**", search)
    field = page.locator("#check-query")
    submit = page.locator("#check-tfc")
    expect(submit).to_be_disabled()
    field.fill("霧港 補助")
    assert not requests
    submit.click()
    expect(page.locator("#check-records li")).to_have_count(1)
    expect(page.locator("#check-records a")).to_have_attribute(
        "href", tfc + "/fact-check-reports/fog/"
    )
    expect(page.locator("#check-records a")).to_have_text("霧港補助 & 申請資格")
    expect(page.locator("#check-records")).to_contain_text("2026-10-03 · 錯誤")
    assert "referer" not in requests[0].headers
    assert parse_qs(urlsplit(requests[0].url).query)["search"] == ["霧港 補助"]
    assert_fits(page)
    field.fill("虛構城市")
    expect(page.locator("#check-records li")).to_have_count(0)
    submit.click()
    expect(page.locator("#check-status")).to_contain_text("沒有找到")
    submit.click()
    expect(page.locator("#check-status")).to_contain_text("無法取得")
    expect(page.locator("#check-fallback")).to_be_visible()
    page.locator("#lang-toggle").click()
    expect(page.locator("#check-status")).to_contain_text("unavailable")
    assert len(requests) == 3
    assert seen.problems == []


def test_excerpt_demo_is_explicit_and_rejects_ungrounded_results(
    site: Path, tmp_path: Path, visit: Callable[..., Visit]
) -> None:
    out = tmp_path / "demo"
    shutil.copytree(site, out)
    gateway = "https://demo.example.org"
    build_site.configure_demo(out, gateway)
    calls: list[dict[str, str]] = []
    refresh = "mock"

    def mock(route: Route) -> None:
        request = route.request
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "content-type",
        }
        if request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        response: dict[str, Any] = {
            "demo": True,
            "mode": "mock",
            "remaining": 1,
            "model": "gemini-3.5-flash-lite",
            "resets_at": "2027-01-01T00:00:00Z",
        }
        if request.method == "POST":
            body = request.post_data_json
            assert isinstance(body, dict)
            calls.append(body)
            quote = "🌿<b>x</b>" if len(calls) == 1 else "fabricated"
            response.update(
                reviews=2,
                basis="PROBABILISTIC",
                disagreements=0,
                findings=[
                    {"quote": quote, "start": 0, "end": len(quote), "verdict": "UNVERIFIED_BOAST"}
                ],
            )
        elif refresh == "invalid":
            response = {"error": "unusable status"}
        else:
            response.update(mode=refresh, remaining=int(refresh == "mock"))
        route.fulfill(json=response, headers=headers)

    with serve(out) as url:
        seen = visit(
            url,
            width=390,
            height=844,
            allowed_post=gateway + "/v1/demo/review",
            before=lambda page: page.route(gateway + "/**", mock),
        )
        page = seen.page
        field = page.locator("#demo-text")
        field.fill("🌿<b>x</b>")
        assert not foreign(seen.requests, url)
        quota = page.locator("#demo-quota")
        quota.click()
        status = page.locator("#demo-status")
        expect(status).to_contain_text("Simulation only")
        assert not calls
        send = page.locator("#demo-review")
        send.click()
        evidence = page.locator("#demo-evidence")
        expect(evidence).to_contain_text("🌿<b>x</b>")
        assert page.locator("#demo-evidence b").count() == 0
        refresh = "live"
        quota.click()
        expect(status).to_contain_text("0 left")
        expect(status).to_contain_text("Last review · Simulation only")
        expect(evidence).to_contain_text("🌿<b>x</b>")
        expect(send).to_be_disabled()
        refresh = "invalid"
        quota.click()
        expect(status).to_contain_text("Could not refresh availability")
        expect(evidence).to_contain_text("🌿<b>x</b>")
        expect(send).to_be_disabled()
        refresh = "mock"
        quota.click()
        expect(status).to_contain_text("1 left")
        expect(evidence).to_contain_text("🌿<b>x</b>")
        expect(send).to_be_enabled()
        assert calls == [{"text": "🌿<b>x</b>"}]

        # Delay only the body of a single status response. An edit must abort it and a
        # late JSON decode must not restore the previous excerpt or obsolete quota.
        page.evaluate("""() => {
            const fetchOnce = window.fetch;
            window.fetch = async (url, options) => {
                window.fetch = fetchOnce;
                const response = await fetchOnce(url, options);
                const body = await response.json();
                return {ok: true, json: () => new Promise(resolve => {
                    window.finishRefresh = () => {
                        resolve({...body, remaining: 0});
                        return options.signal.aborted;
                    };
                    document.getElementById("demo-quota").dataset.pendingBody = "true";
                })};
            };
        }""")
        quota.click()
        expect(quota).to_have_attribute("data-pending-body", "true")
        expect(evidence).to_contain_text("🌿<b>x</b>")
        field.fill("Different claim")
        expect(evidence).to_be_empty()
        assert page.evaluate("window.finishRefresh()")
        expect(status).to_contain_text("Nothing has been sent")
        expect(send).to_be_enabled()
        send.click()
        expect(status).to_contain_text("incomplete")
        expect(evidence).to_be_empty()
        field.fill("x" * 1001)
        expect(send).to_be_disabled()
        page.locator("#demo-clear").click()
        expect(field).to_have_value("")
        assert_fits(page)
        assert not seen.problems


def _office_samples(text: str) -> dict[str, bytes]:
    word, sheet = BytesIO(), BytesIO()
    paragraphs = "".join(f"<w:p><w:r><w:t>{s}</w:t></w:r></w:p>" for s in text.splitlines())
    with ZipFile(word, "w") as doc:
        doc.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{paragraphs}</w:body></w:document>",
        )
    book = Workbook()
    for row in text.splitlines():
        book.worksheets[0].append([row])
    book.save(sheet)
    book.close()
    return {"post.docx": word.getvalue(), "post.xlsx": sheet.getvalue()}


def _check_text_report(page: Page, name: str, expected: set[str]) -> None:
    expect(page.locator("#try-result")).to_be_visible(timeout=180_000)
    expect(page.locator("#check-choices strong").first).to_contain_text("Text · character")
    claims = page.locator("#try-claims-title")
    expect(claims).to_contain_text("Candidate statements")
    expect(claims).not_to_contain_text("Readable pages")
    with page.expect_download() as download:
        page.locator("#try-download-json").click()
    report = json.loads(Path(download.value.path()).read_text(encoding="utf-8"))
    assert report["target"]["display_name"] == name
    assert expected == {item["detector"] for item in report["findings"]}
    assert all(item["evidence"] for item in report["findings"])
    if name.endswith((".docx", ".xlsx")):
        anchors = [a for f in report["findings"] for a in f["evidence"]]
        assert any("cell" in a or a.get("document", "").startswith("DOCX P") for a in anchors)
    assert_fits(page)


def test_in_browser_documents_and_pasted_text(
    visit: Callable[..., Visit], site: Path, tmp_path: Path
) -> None:
    text = (
        "12 of 50 participants (60%).\nJules 每天自動寫程式。\n"
        "本季營收為 4,800 萬元。\n本季營收為 3,900 萬元。"
    )
    expected = {"social.proportion", "social.retired_tool", "social.internal_contradiction"}
    with serve(_checker_site(site, tmp_path)) as base_url:
        seen = visit(base_url, 390, 844)
        page = seen.page
        editor = page.locator("#try-text")
        expect(editor).to_be_enabled()
        editor.fill(text)
        page.locator("#try-submit").click()
        _check_text_report(page, "pasted.txt", expected)
        editor.fill("Draft")
        expect(page.locator("#try-result")).to_be_hidden()
        expect(page.locator("#try-result-title")).to_be_empty()
        assert not page.locator("#try-download-json").get_attribute("download")
        export = StringIO(newline="")
        csv.writer(export).writerows([line] for line in text.splitlines())
        cases = {
            "post.TXT": text.encode("big5"),
            "post.md": text.encode("utf-8"),
            "post.markdown": text.encode("utf-8-sig"),
            "post.csv": export.getvalue().encode("utf-16"),
            "post.tsv": text.encode(),
            **_office_samples(text),
        }
        for name, content in cases.items():
            page.locator("#try-file-input").set_input_files(
                {"name": name, "mimeType": "application/octet-stream", "buffer": content}
            )
            _check_text_report(page, name, expected)
            expect(editor).to_have_value("")
            page.locator("#try-reset").click()
        assert not any("/ocr/" in url for url in seen.requests)
        assert not foreign(seen.requests, base_url)
        assert not seen.problems


@pytest.mark.skipif("HULANSIAO_SITE_DIR" not in os.environ, reason="requires built Pages assets")
def test_in_browser_ocr_requires_confirmation(visit: Callable[..., Visit]) -> None:
    with serve(Path(os.environ["HULANSIAO_SITE_DIR"])) as base_url:
        seen = visit(base_url, 390, 844)
        page = seen.page
        editor = page.locator("#try-text")
        expect(editor).to_be_enabled()
        png = page.evaluate("""() => {
            const canvas = document.createElement("canvas");
            canvas.width = 940; canvas.height = 120;
            const ctx = canvas.getContext("2d");
            ctx.fillStyle = "white"; ctx.fillRect(0, 0, 940, 120);
            ctx.fillStyle = "black"; ctx.font = "52px Arial, sans-serif";
            ctx.fillText("12 of 50 participants (60%)", 36, 80);
            return canvas.toDataURL().split(",")[1];
        }""")
        page.locator("#try-file-input").set_input_files(
            {"name": "survey.png", "mimeType": "image/png", "buffer": b64decode(png)}
        )
        expect(page.locator("#try-ocr-guide")).to_be_visible(timeout=60_000)
        expect(page.locator("#try-image")).to_be_visible()
        assert "12 of 50 participants (60%)" in editor.input_value()
        expect(page.locator("#try-result")).to_be_hidden()
        assert not any("try-worker" in url for url in seen.requests)
        editor.fill("12 of 50 participants (70%).")
        page.locator("#try-submit").click()
        _check_text_report(page, "confirmed-ocr.txt", {"social.proportion"})
        expect(page.locator("#check-choices")).to_contain_text("70%")
        page.locator("#try-clear").click()
        expect(editor).to_have_value("")
        expect(page.locator("#try-image")).to_be_hidden()
        assert page.locator("#try-image").evaluate("e => e.width") == 0
        expect(page.locator("#try-result")).to_be_hidden()
        assert not foreign(seen.requests, base_url)
        assert not seen.problems


def test_stalled_check_can_be_cancelled_and_times_out_with_the_draft_intact(
    visit: Callable[..., Visit], base_url: str
) -> None:
    def stalled(page: Page) -> None:
        page.route(
            "**/try.json",
            lambda route: route.fulfill(
                json={
                    "version": __version__,
                    "included": True,
                    "max_deck_bytes": MB,
                    "download_bytes": MB,
                    "pyodide": {"version": "314.0.8", "url": "pyodide/", "packages": ["micropip"]},
                    "wheels": [
                        {
                            "name": "x.whl",
                            "url": "wheels/x.whl",
                            "bytes": 1,
                            "integrity": "sha256-AA==",
                        }
                    ],
                }
            ),
        )

    seen = visit(base_url, before=stalled)
    page = seen.page
    # Instrument the main page only. The report iframe intentionally forbids scripts.
    page.evaluate("""() => {
        const schedule = window.setTimeout.bind(window);
        window.setTimeout = function (callback, delay, ...args) {
            if (delay === 180000) window.expireAudit = callback;
            return schedule(callback, delay, ...args);
        };
        window.stops = 0;
        window.Worker = class extends EventTarget {
            postMessage({id}) {
                this.dispatchEvent(new MessageEvent("message", {
                    data: {id, type: "progress", stage: "social.load"}
                }));
            }
            terminate() { window.stops++ }
        };
    }""")
    editor, submit = page.locator("#try-text"), page.locator("#try-submit")
    editor.fill("Review this draft")
    submit.click()
    expect(page.locator("#try-status")).to_contain_text("Running local checks")
    page.locator("#try-cancel").click()
    expect(submit).to_be_enabled()
    expect(editor).to_have_value("Review this draft")
    assert page.evaluate("window.stops") == 1
    submit.click()
    expect(page.locator("#try-status")).to_contain_text("Running local checks")
    page.evaluate("window.expireAudit()")
    expect(page.locator("#try-error")).to_contain_text("timed out")
    expect(page.locator("#try-cancel")).to_be_hidden()
    expect(submit).to_be_enabled()
    expect(editor).to_have_value("Review this draft")
    assert page.evaluate("window.stops") == 2
    assert not seen.problems
