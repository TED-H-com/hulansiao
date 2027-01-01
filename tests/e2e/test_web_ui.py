"""Headless Chromium drives the drop UI against a real `hulansiao serve` process.

Covers upload -> live progress -> score + evidence cards -> downloads, the language toggle,
drag-and-drop and screenshot paste, the `/<target_url>` route, the saved-history panel of a
server that keeps no history, and no horizontal overflow at desktop (1440 px) and phone
(390 px) widths.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Browser, ConsoleMessage, Page, expect, sync_playwright

from hulansiao.service.config import load_settings
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.pdfs import pitch_deck_pdf
from hulansiao_testkit.server import RunningServer, running_server

pytestmark = [pytest.mark.browser, pytest.mark.sockets]
WIDTHS = [(1440, 900), (390, 844)]
DROP_SCRIPT = """
([name, type]) => {
  const transfer = new DataTransfer();
  transfer.items.add(new File([new Uint8Array([137, 80, 78, 71])], name, { type }));
  document.dispatchEvent(new DragEvent("drop", { dataTransfer: transfer, bubbles: true }));
}
"""
PASTE_SCRIPT = """
() => {
  const transfer = new DataTransfer();
  const png = new Uint8Array([137, 80, 78, 71]);
  transfer.items.add(new File([png], "image.png", { type: "image/png" }));
  document.dispatchEvent(new ClipboardEvent("paste", { clipboardData: transfer, bubbles: true }));
}
"""


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RunningServer]:
    with running_server(tmp_path_factory.mktemp("serve")) as running:
        yield running


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture(scope="module")
def deck(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("deck") / "bakery-deck.pptx"
    path.write_bytes(build_deck(numbered(20, skip=range(16, 20)), title="Fixture bakery deck"))
    return path


def open_page(browser: Browser, url: str, width: int, height: int) -> tuple[Page, list[str]]:
    page = browser.new_page(viewport={"width": width, "height": height}, locale="en-US")
    problems: list[str] = []
    page.on("pageerror", lambda exc: problems.append(f"pageerror: {exc}"))

    def console(message: ConsoleMessage) -> None:
        if message.type == "error":
            problems.append(f"console: {message.text}")

    page.on("console", console)
    page.goto(url)
    return page, problems


def assert_no_horizontal_overflow(page: Page, width: int) -> None:
    scroll_width = page.evaluate("document.documentElement.scrollWidth")
    assert scroll_width <= width, f"page is {scroll_width}px wide in a {width}px viewport"


@pytest.mark.parametrize(("width", "height"), WIDTHS)
def test_upload_shows_score_evidence_and_downloads(
    browser: Browser, server: RunningServer, deck: Path, width: int, height: int
) -> None:
    page, problems = open_page(browser, f"{server.base_url}/", width, height)
    expect(page.locator("h1")).to_have_text("Drop anything. Get evidence, not vibes.")
    assert_no_horizontal_overflow(page, width)

    page.set_input_files("#file", str(deck))
    expect(page.locator("#file-name")).to_contain_text("bakery-deck.pptx")
    page.click("#submit")
    expect(page.locator("#result")).to_be_visible(timeout=60_000)
    expect(page.locator("#result-title")).to_have_text("Fixture bakery deck")
    expect(page.locator("#result-band")).to_contain_text("Hype")
    expect(page.locator("#gauge svg text").first).to_have_text("75")
    cards = page.locator("#cards .card")
    expect(cards).to_have_count(1)
    expect(cards.first.locator("h3")).to_contain_text("pages 16–19 missing")
    expect(cards.first.locator(".evidence li").first).to_be_visible()
    expect(page.locator("#progress")).to_be_hidden()
    expect(page.locator("#session-list li").first).to_contain_text("bakery-deck.pptx")
    assert_no_horizontal_overflow(page, width)

    for link, kind in (("#dl-html", "text/html"), ("#dl-png", "image/png"), ("#dl-json", "json")):
        href = page.get_attribute(link, "href")
        assert href is not None
        response = page.request.get(f"{server.base_url}{href}")
        assert response.ok, link
        assert kind in response.headers["content-type"], link

    page.click("#lang-toggle")
    expect(page.locator("h1")).to_have_text("丟進來就好。給你證據，不給感覺。")
    expect(page.locator("#lang-toggle")).to_have_text("English")
    assert_no_horizontal_overflow(page, width)
    page.click("#lang-toggle")
    expect(page.locator("h1")).to_have_text("Drop anything. Get evidence, not vibes.")
    assert problems == []
    page.close()


def test_drop_and_paste_attach_files(browser: Browser, server: RunningServer) -> None:
    page, problems = open_page(browser, f"{server.base_url}/", 1440, 900)
    page.evaluate(DROP_SCRIPT, ["dropped-deck.pptx", "application/octet-stream"])
    expect(page.locator("#file-name")).to_contain_text("dropped-deck.pptx")
    page.click("#file-clear")
    expect(page.locator("#file-chip")).to_be_hidden()
    page.evaluate(PASTE_SCRIPT)
    expect(page.locator("#file-name")).to_contain_text("screenshot.png")
    page.click("#submit")
    expect(page.locator("#form-error, #result, #progress").first).to_be_visible()
    page.close()
    assert [p for p in problems if "status of 4" not in p and "status of 5" not in p] == []


def test_insufficient_evidence_hides_the_score_in_results_and_history(
    browser: Browser, server: RunningServer, tmp_path: Path
) -> None:
    deck = tmp_path / "plain.pptx"
    deck.write_bytes(build_deck(numbered(3), title="Quillmere Bakery"))
    page, problems = open_page(browser, f"{server.base_url}/", 390, 844)
    page.set_input_files("#file", str(deck))
    page.click("#submit")
    expect(page.locator("#result")).to_be_visible(timeout=60_000)
    expect(page.locator("#gauge")).to_have_attribute("aria-label", "Insufficient evidence")
    expect(page.locator("#gauge svg text").first).to_have_text("—")
    expect(page.locator("#gauge [stroke-dasharray]")).to_have_count(0)
    for panel in ("session-list", "saved-list"):
        row = page.locator(f"#{panel} li").filter(has_text="plain.pptx")
        expect(row).to_contain_text("Insufficient evidence")
        expect(row).not_to_contain_text("0 · Insufficient evidence")
    page.click("#lang-toggle")
    expect(page.locator("#gauge")).to_have_attribute("aria-label", "證據不足")
    assert_no_horizontal_overflow(page, 390)
    assert problems == []
    page.close()


def test_empty_submit_explains_what_to_do(browser: Browser, server: RunningServer) -> None:
    page, problems = open_page(browser, f"{server.base_url}/", 390, 844)
    page.click("#submit")
    expect(page.locator("#form-error")).to_have_text("Paste something or drop a file first.")
    assert problems == []
    page.close()


def test_target_url_in_the_path_is_audited(browser: Browser, server: RunningServer) -> None:
    target = "https://example.com/fictional-guru-post"
    page, _ = open_page(browser, f"{server.base_url}/{target}", 1440, 900)
    expect(page.locator("#target")).to_have_value(target)
    expect(page).to_have_url(f"{server.base_url}/")
    expect(page.locator("#progress, #form-error, #result").first).to_be_visible()
    with httpx.Client(base_url=server.base_url, trust_env=False, timeout=10) as http:
        audits = http.get("/api/audits").json()["audits"]
    assert any("example.com" in audit["display"] for audit in audits)
    page.close()


#: History state -> (English label, part of the note, Traditional Chinese label).
SAVED_STATES = {
    "off": ("History off", "started with --no-history", "歷史紀錄：關閉"),
    "unavailable": ("History unavailable", "could not be opened", "歷史紀錄：無法使用"),
}


@pytest.mark.parametrize("state", sorted(SAVED_STATES))
def test_saved_panel_says_why_no_report_is_kept(
    browser: Browser, tmp_path: Path, state: str
) -> None:
    label, note, chinese = SAVED_STATES[state]
    args: tuple[str, ...] = ("--no-history",) if state == "off" else ()
    if state == "unavailable":
        store = load_settings(env={"XDG_DATA_HOME": str(tmp_path / ".xdg-data")}).db_path
        store.parent.mkdir(parents=True)
        store.write_bytes(b"fictional bytes that are not SQLite " * 8)
    with running_server(tmp_path, *args) as server:
        page, problems = open_page(browser, server.base_url, 390, 844)
        expect(page.locator("#saved-state")).to_have_text(label)
        expect(page.locator("#saved-note")).to_contain_text(note)
        expect(page.locator("#saved-search")).to_be_hidden()
        expect(page.locator("#saved-list > li")).to_have_count(0)
        expect(page.locator("#saved-empty")).to_be_hidden()
        page.click("#lang-toggle")
        expect(page.locator("#saved-state")).to_have_text(chinese)
        expect(page.locator("#saved-title")).to_have_text("已儲存的報告（查核歷史）")
        assert_no_horizontal_overflow(page, 390)
        fetched: list[str] = page.evaluate(
            "performance.getEntriesByType('resource').map((entry) => entry.name)"
        )
        page.close()
    assert not problems, problems
    assert any(url.endswith("/api/health") for url in fetched)
    assert not any("/api/history" in url for url in fetched)


@pytest.mark.ocr
def test_scan_excerpt_requires_manual_resubmission(
    browser: Browser, server: RunningServer, tmp_path: Path
) -> None:
    from PIL import Image, ImageDraw, ImageFont

    pytest.importorskip("rapidocr")
    path = tmp_path / "orchard.pdf"
    scan = Image.new("RGB", (900, 180), "white")
    ImageDraw.Draw(scan).text(
        (40, 40), "Orchard sales 2026", font=ImageFont.load_default(size=62), fill="black"
    )
    scan.save(path, format="PDF", resolution=144)
    page, problems = open_page(browser, f"{server.base_url}/", 390, 844)
    submitted: list[str] = []
    page.on(
        "request",
        lambda request: submitted.append(request.url) if request.method == "POST" else None,
    )
    page.set_input_files("#file", str(path))
    page.click("#submit")
    button = page.locator("button.ocr-review")
    expect(button).to_be_visible(timeout=60_000)
    button.click()
    field = page.locator("#target")
    assert "orchard" in field.input_value().lower()
    assert field.input_value().startswith("[OCR excerpt page 1]")
    expect(page.locator("#file-chip")).to_be_hidden()
    assert len(submitted) == 1
    field.fill(
        "[OCR excerpt page 1]\n"
        "We bought 12 chairs at $19 each for a total price of $250.\n"
        "購買3張票，每張80元，總價共計240元。"
    )
    page.click("#submit")
    expect(page.locator("#cards .card h3")).to_contain_text("228$")
    expect(page.locator("#cards details p")).to_contain_text("3 × 80")
    assert len(submitted) == 2
    assert_no_horizontal_overflow(page, 390)
    assert not problems
    page.close()


def test_official_data_opt_in_is_per_audit_and_separate_from_ai(
    browser: Browser, server: RunningServer
) -> None:
    page, problems = open_page(browser, f"{server.base_url}/", 390, 844)
    try:
        box = page.locator("#official-data")
        note = page.locator("#official-hint")
        expect(box).to_be_enabled()
        expect(box).not_to_be_checked()
        expect(page.locator("#pdf-hint")).to_contain_text("scholarly indexes")
        expect(note).to_contain_text("without sending the file or quoted statements")
        box.check()
        page.click("#lang-toggle")
        expect(note).to_contain_text("不會傳送檔案或原文引句")
        expect(box).to_be_checked()
        assert_no_horizontal_overflow(page, 390)
        page.fill("#target", "A fictional group met in the orchard this afternoon.")
        for requested in (True, False):
            with page.expect_response(
                lambda response: (
                    response.url.endswith("/api/audits") and response.request.method == "POST"
                )
            ) as started:
                page.click("#submit")
            job = started.value.json()
            assert job["official_data"] is requested
            assert job["require_review"] is False
            expect(box).not_to_be_checked()
            expect(page.locator("#submit")).to_be_enabled(timeout=30_000)
        assert not problems
    finally:
        page.close()


@pytest.mark.parametrize("offline", [True, False])
def test_server_official_data_mode_is_visible_and_locked(
    tmp_path: Path,
    browser: Browser,
    *,
    offline: bool,
) -> None:
    settings = {"HULANSIAO_OFFICIAL_DATA": "1", "HULANSIAO_OFFLINE": "1" if offline else "0"}
    with running_server(tmp_path, env=settings) as running:
        page, problems = open_page(browser, f"{running.base_url}/", 1440, 900)
        try:
            box = page.locator("#official-data")
            note = page.locator("#official-hint")
            if offline:
                expect(note).to_contain_text("Offline and mock")
                expect(box).not_to_be_checked()
            else:
                expect(note).to_contain_text("Enabled by this server")
                expect(box).to_be_checked()
            expect(box).to_be_disabled()
            assert not problems
        finally:
            page.close()


def test_manual_pdf_checks_use_the_selected_engine(browser: Browser, tmp_path: Path) -> None:
    path = tmp_path / "bakery.pdf"
    path.write_bytes(pitch_deck_pdf())
    with running_server(tmp_path, env={"HULANSIAO_OFFLINE": "1"}) as running:
        page, problems = open_page(browser, f"{running.base_url}/", 390, 844)
        try:
            mode = page.locator("#pdf-mode")
            expect(mode).to_have_value("auto")
            expect(page.locator("#pdf-hint")).to_contain_text("scholarly lookups are disabled")
            page.set_input_files("#file", str(path))
            mode.select_option("paper")
            page.click("#lang-toggle")
            expect(mode).to_have_value("paper")
            expect(mode.locator("option:checked")).to_contain_text("論文")
            expect(page.locator("#pdf-hint")).to_contain_text("學術資料庫查詢已停用")
            assert_no_horizontal_overflow(page, 390)
            for requested, engine in (("paper", "paper_forensics"), ("auto", "pptx_forensics")):
                with page.expect_response(
                    lambda response: (
                        response.url.endswith("/api/audits") and response.request.method == "POST"
                    )
                ) as started:
                    page.click("#submit")
                job = started.value.json()
                assert job["pdf_mode"] == requested
                expect(mode).to_have_value("auto")
                expect(page.locator("#submit")).to_be_enabled(timeout=30_000)
                view = page.request.get(running.base_url + job["links"]["view"]).json()
                assert view["engine"] == engine
            assert not problems
        finally:
            page.close()


def test_document_picker_explains_scope_before_submission(
    browser: Browser, server: RunningServer
) -> None:
    page, problems = open_page(browser, f"{server.base_url}/", 390, 844)
    picker = page.locator("#file")
    accepted = set((picker.get_attribute("accept") or "").split(","))
    assert {".docx", ".xlsx", ".csv", ".tsv", ".markdown"} <= accepted
    hint = page.locator("#document-scope")
    expect(hint).to_be_hidden()
    for name, note in (
        ("report.DOCX", "body paragraphs"),
        ("report.csv", "checked as text"),
        ("report.xlsx", "stored values"),
    ):
        picker.set_input_files(
            {"name": name, "mimeType": "application/octet-stream", "buffer": b"sample"}
        )
        expect(hint).to_contain_text(note)
        assert_no_horizontal_overflow(page, 390)
    page.click("#lang-toggle")
    expect(hint).to_contain_text("隱藏的列或欄")
    page.click("#file-clear")
    expect(hint).to_be_hidden()
    expect(hint).to_be_empty()
    assert not problems
    page.close()
