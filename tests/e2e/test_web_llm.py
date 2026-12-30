"""Headless Chromium drives `hulansiao serve` behind the Local Mock Upstream: the user brings
their own LLM key in the key dialog and audits a deck with it, at desktop (1440 px) and phone
(390 px) widths, with no horizontal overflow and no console errors.

The key must stay in the browser's localStorage and the request headers: it never shows in
the page, a URL, the server log or the server's data files.
"""

from __future__ import annotations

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
from hulansiao_testkit.decks import SlideSpec, build_deck
from hulansiao_testkit.server import RunningServer, running_server

pytestmark = [pytest.mark.browser, pytest.mark.sockets]
WIDTHS = [(1440, 900), (390, 844)]
KEY = "byok-browser-key-fictional-3141"
SLIDES = (
    SlideSpec("Lumen Pastry Robotics", body="Robotic lamination for small bakeries", printed="1"),
    SlideSpec(
        "Traction",
        body="Monthly orders grew 400% in 2026\nWe are the fastest-growing bakery robot maker",
        printed="2",
    ),
    SlideSpec("Team", body="Founded in 2025 by two pastry engineers", printed="5"),
)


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
    path.write_bytes(build_deck(SLIDES, title="Lumen Pastry Robotics seed deck"))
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

    page.click("#key-button")
    page.click("#key-forget")
    expect(chip).to_have_text("LLM off")
    assert stored_key(page) is None

    assert not seen.problems, seen.problems
    assert not any(KEY in url for url in seen.urls)
    page.close()
    assert KEY not in server.log_path.read_text(encoding="utf-8", errors="replace")
    data = server.log_path.parent / ".xdg-data"
    assert not any(KEY.encode() in path.read_bytes() for path in data.rglob("*") if path.is_file())
