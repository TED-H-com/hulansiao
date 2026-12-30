"""Headless Chromium drives `hulansiao serve` behind the Local Mock Upstream: the user brings
their own LLM key in the key dialog, audits a deck with it and interrogates a finding in the
drawer (a streamed answer, then a slow one stopped), at desktop (1440 px) and phone (390 px)
widths, with no horizontal overflow and no console errors.

The key must stay in the browser's localStorage and the request headers: it never shows in
the page, a URL, the server log or the server's data files.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import Browser, ConsoleMessage, Page, Request, expect, sync_playwright

from hulansiao.mock_upstream.server import bind, bound_url
from hulansiao.mock_upstream.server import create_app as create_mock_upstream
from hulansiao_testkit.decks import claims_deck
from hulansiao_testkit.server import RunningServer, running_server

pytestmark = [pytest.mark.browser, pytest.mark.sockets]
WIDTHS = [(1440, 900), (390, 844)]
KEY = "byok-browser-key-fictional-3141"
QUESTION = "Which figures in this deck need a source?"
#: Counts the changes to the answer box, to tell a streamed answer from one written at once.
COUNT_CHANGES = """() => {
  window.answerChanges = 0;
  new MutationObserver((records) => { window.answerChanges += records.length; })
    .observe(document.getElementById("drawer-answer"), { childList: true, characterData: true });
}"""


@dataclass
class Visit:
    """One browser page and everything that went wrong or was requested while it was open."""

    page: Page
    problems: list[str]
    urls: list[str]


@pytest.fixture(scope="module")
def upstream() -> Iterator[str]:
    """The Local Mock Upstream on a free loopback port; mock-slow models wait 15 s."""
    sock = bind("127.0.0.1", 0)
    server = uvicorn.Server(
        uvicorn.Config(
            create_mock_upstream(slow_s=15.0),
            log_level="warning",
            lifespan="off",
            ws="none",
            timeout_graceful_shutdown=1,
        )
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            assert time.monotonic() < deadline, "the mock upstream did not start"
            time.sleep(0.01)
        yield bound_url(sock)
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        sock.close()


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory, upstream: str) -> Iterator[RunningServer]:
    env = {"HULANSIAO_MOCK_UPSTREAM": upstream, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
    with running_server(tmp_path_factory.mktemp("serve"), env=env) as running:
        yield running


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        yield chromium
        chromium.close()


def deck_file(directory: Path, width: int) -> Path:
    path = directory / f"lumen-deck-{width}.pptx"
    path.write_bytes(claims_deck())
    return path


def visit(browser: Browser, url: str, width: int, height: int) -> Visit:
    page = browser.new_page(viewport={"width": width, "height": height}, locale="en-US")
    seen = Visit(page, [], [])
    page.on("pageerror", lambda exc: seen.problems.append(f"pageerror: {exc}"))

    def console(message: ConsoleMessage) -> None:
        if message.type == "error":
            seen.problems.append(f"console: {message.text}")

    def request(sent: Request) -> None:
        seen.urls.append(sent.url)

    page.on("console", console)
    page.on("request", request)
    page.goto(url)
    return seen


def assert_no_horizontal_overflow(page: Page, width: int) -> None:
    scroll_width = page.evaluate("document.documentElement.scrollWidth")
    inner_width = page.evaluate("window.innerWidth")
    assert scroll_width <= inner_width <= width, f"page is {scroll_width}px wide in {inner_width}px"


def save_key(page: Page, width: int, *, model: str = "") -> None:
    page.click("#key-button")
    dialog = page.locator("#key-dialog")
    expect(dialog).to_be_visible()
    expect(page.locator("#key-provider")).to_be_focused()
    assert_no_horizontal_overflow(page, width)
    page.select_option("#key-provider", "openai")
    page.fill("#key-model", model)
    page.fill("#key-secret", KEY)
    page.click("#key-save")
    expect(dialog).to_be_hidden()
    expect(page.locator("#key-button")).to_be_focused()


def stored_key(page: Page) -> object:
    return page.evaluate("localStorage.getItem('hulansiao.byok.key')")


def interrogate_first_finding(page: Page, width: int) -> None:
    """Open the drawer on the first finding and ask; the answer streams in, then is done."""
    first = page.locator("#cards .card").first
    title = first.locator("h3").inner_text()
    first.locator(".interrogate").click()
    expect(page.locator("#drawer")).to_be_visible()
    expect(page.locator("#drawer-question")).to_be_focused()
    expect(page.locator("#drawer-title")).to_have_text(title)
    expect(page.locator("#drawer-evidence li").first).to_be_visible()
    expect(page.locator("#drawer-answer-label")).to_have_text(
        "LLM answer · probabilistic, needs human review"
    )
    assert_no_horizontal_overflow(page, width)
    page.evaluate(COUNT_CHANGES)
    page.fill("#drawer-question", QUESTION)
    page.click("#drawer-ask")
    status = page.locator("#drawer-status")
    expect(status).to_have_text(re.compile(r"^Answered by openai gpt-6-luna\."), timeout=30_000)
    answer = page.locator("#drawer-answer")
    expect(answer).to_contain_text("These statements need a source")
    expect(answer).to_contain_text('"Monthly orders grew 400% in 2026"')
    assert page.evaluate("window.answerChanges") > 1, "the answer arrived in one piece"
    expect(page.locator("#drawer-ask")).to_be_enabled()
    expect(page.locator("#drawer-stop")).to_be_disabled()
    assert_no_horizontal_overflow(page, width)


def stop_a_slow_answer(page: Page, width: int) -> None:
    """From inside the drawer, switch the saved key to the mock-slow model, ask, then Stop."""
    page.click("#drawer-key")
    expect(page.locator("#key-dialog")).to_be_visible()
    assert_no_horizontal_overflow(page, width)
    page.fill("#key-model", "mock-slow")
    page.click("#key-save")
    expect(page.locator("#key-dialog")).to_be_hidden()
    expect(page.locator("#drawer")).to_be_visible()
    expect(page.locator("#drawer-key")).to_be_focused()
    expect(page.locator("#llm-chip")).to_have_text("Your key: openai · mock-slow")
    page.click("#drawer-ask")
    status = page.locator("#drawer-status")
    expect(status).to_have_text("The LLM is answering…")
    expect(page.locator("#drawer-answer")).to_have_text("")
    expect(page.locator("#drawer-ask")).to_be_disabled()
    page.click("#drawer-stop")
    expect(status).to_have_text("Stopped. The answer above is incomplete.")
    expect(page.locator("#drawer-ask")).to_be_enabled()
    expect(page.locator("#drawer-stop")).to_be_disabled()
    expect(page.locator("#drawer-question")).to_be_focused()
    expect(page.locator("#drawer-error")).to_be_hidden()


@pytest.mark.parametrize(("width", "height"), WIDTHS)
def test_own_key_from_the_dialog_drives_the_audit(
    server: RunningServer, browser: Browser, tmp_path: Path, width: int, height: int
) -> None:
    seen = visit(browser, server.base_url, width, height)
    page = seen.page
    chip = page.locator("#llm-chip")
    expect(chip).to_have_text("LLM off")

    save_key(page, width)
    expect(chip).to_have_text("Your key: openai")
    assert stored_key(page) == KEY
    assert KEY not in page.content()
    page.click("#key-button")
    expect(page.locator("#key-secret")).to_have_value("")
    expect(page.locator("#key-secret-hint")).to_contain_text("A key for openai is saved")
    page.keyboard.press("Escape")
    expect(page.locator("#key-dialog")).to_be_hidden()

    page.set_input_files("#file", str(deck_file(tmp_path, width)))
    page.click("#submit")
    expect(page.locator("#result")).to_be_visible(timeout=60_000)
    expect(page.locator("#notices")).to_contain_text("LLM review (openai gpt-6-luna")
    assert_no_horizontal_overflow(page, width)

    interrogate_first_finding(page, width)
    stop_a_slow_answer(page, width)
    page.keyboard.press("Escape")
    expect(page.locator("#drawer")).to_be_hidden()
    expect(page.locator("#cards .card .interrogate").first).to_be_focused()

    page.click("#key-button")
    page.click("#key-forget")
    expect(chip).to_have_text("LLM off")
    assert stored_key(page) is None
    page.locator("#cards .card .interrogate").first.click()
    page.fill("#drawer-question", QUESTION)
    page.click("#drawer-ask")
    expect(page.locator("#drawer-error")).to_have_text(re.compile(r"^No LLM is set up\."))
    page.click("#drawer-close")
    expect(page.locator("#drawer")).to_be_hidden()

    assert not seen.problems, seen.problems
    assert not any(KEY in url for url in seen.urls)
    page.close()
    assert KEY not in server.log_path.read_text(encoding="utf-8", errors="replace")
    data = server.log_path.parent / ".xdg-data"
    assert not any(KEY.encode() in path.read_bytes() for path in data.rglob("*") if path.is_file())
