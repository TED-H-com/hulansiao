"""Check browser policy offline and opt in to rendering a loopback page separately."""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.abc import MetaPathFinder
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest

from hulansiao.core.errors import (
    AuditTimeoutError,
    BlockedDestinationError,
    HulansiaoError,
    InputError,
    OptionalDependencyError,
    UpstreamError,
)
from hulansiao.core.ports import CapturedPage, FixedClock
from hulansiao.vision.capture import PlaywrightCapture

_CLOCK = FixedClock(datetime(2026, 9, 12, 15, 30, tzinfo=UTC))
_URL = "https://fictional.example/update"


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "demo.LOCALHOST:8080",
        "localhost.",
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.1.1",
        "224.0.0.1",
        "240.0.0.1",
        "0.0.0.0",
        "[::1]",
        "[::]",
        "[fe80::1]",
        "[fc00::1]",
        "[::ffff:127.0.0.1]",
        "100.64.0.1",
        "100.100.100.100",
        "[::ffff:100.64.0.1]",
        "198.18.0.1",
    ],
)
def test_blocked_destination(tmp_path: Path, host: str) -> None:
    """Block non-public literals and localhost names before looking for the profile."""
    with pytest.raises(BlockedDestinationError) as caught:
        PlaywrightCapture(tmp_path / "absent").capture(f"http://{host}/")
    assert caught.value.hint == "hulansiao only captures public pages."


@pytest.mark.parametrize("url", ["ftp://fictional.example", "https:///demo", "http://[::1", "demo"])
def test_invalid_url(tmp_path: Path, url: str) -> None:
    """Require a web scheme and host before any navigation can start."""
    with pytest.raises(InputError, match="URL"):
        PlaywrightCapture(tmp_path).capture(url)


def test_missing_profile(tmp_path: Path) -> None:
    """Reject a missing profile instead of creating a fresh user-data directory."""
    path = tmp_path / "missing"
    with pytest.raises(InputError, match="directory not found") as caught:
        PlaywrightCapture(path).capture(_URL)
    assert "--browser-profile" in caught.value.hint
    assert not path.exists()


class _NoPlaywright(MetaPathFinder):
    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        """Hide the optional package to exercise its installation hint."""
        if fullname in {"playwright", "playwright.sync_api"}:
            raise ModuleNotFoundError(fullname)
        return None


def test_missing_playwright(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate an installation without the browser extra even when it is present."""
    for name in ("playwright", "playwright.sync_api"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(sys, "meta_path", [_NoPlaywright(), *sys.meta_path])
    with pytest.raises(OptionalDependencyError) as caught:
        PlaywrightCapture(tmp_path).capture(_URL)
    assert "uv sync --extra browser" in caught.value.hint
    assert isinstance(caught.value.__cause__, ModuleNotFoundError)


class _BrowserError(Exception):
    """Stand in for Playwright's base error to check exception translation."""


class _BrowserTimeoutError(_BrowserError):
    """Distinguish a navigation timeout from other browser failures."""


@pytest.fixture
def launch(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Expose the browser launch call for offline assertions without launching Chromium."""
    api = MagicMock(Error=_BrowserError, TimeoutError=_BrowserTimeoutError)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    chromium = api.sync_playwright.return_value.__enter__.return_value.chromium
    launch_context: MagicMock = chromium.launch_persistent_context
    page = launch_context.return_value.new_page.return_value
    page.goto.return_value.status = 200
    page.url = _URL + "/final"
    page.title.return_value = "Quarterly update"
    page.inner_text.return_value = "Fictional Corp quarterly update"
    page.evaluate.return_value = 900
    page.screenshot.return_value = b"page image"
    return launch_context


def test_read_only_capture_and_routing(tmp_path: Path, launch: MagicMock) -> None:
    """Keep the final URL and bounded evidence even when a page never goes idle."""
    context = launch.return_value
    page = context.new_page.return_value
    page.evaluate.return_value = 5000
    page.wait_for_load_state.side_effect = _BrowserTimeoutError("still busy")
    capture = PlaywrightCapture(
        tmp_path, clock=_CLOCK, max_text_chars=14, max_screenshot_height=1200, user_agent="Demo"
    )
    result = capture.capture(_URL)
    assert result == CapturedPage(
        _URL + "/final",
        "Quarterly update",
        "Fictional Corp",
        b"page image",
        _CLOCK.now(),
        text_truncated=True,
    )
    launch.assert_called_once_with(
        str(tmp_path),
        headless=True,
        viewport={"width": 1280, "height": 900},
        accept_downloads=False,
        user_agent="Demo",
    )
    page.goto.assert_called_once_with(_URL, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_load_state.assert_called_once_with("networkidle", timeout=3000)
    page.screenshot.assert_called_once_with(
        full_page=True, type="png", clip={"x": 0, "y": 0, "width": 1280, "height": 1200}
    )
    context.close.assert_called_once_with()
    pattern, handler = context.route.call_args.args
    assert pattern == "**/*"
    for url in ("http://localhost/", "http://192.168.0.1/", "http://[::1]/", "http://100.64.0.1/"):
        route = MagicMock()
        route.request.url = url
        handler(route)
        route.abort.assert_called_once_with()
        route.continue_.assert_not_called()
    public = MagicMock()
    public.request.url = _URL
    handler(public)
    public.continue_.assert_called_once_with()


def test_full_page_capture(tmp_path: Path, launch: MagicMock) -> None:
    """Use full-page PNGs for short pages and allow loopback only when opted in."""
    context = launch.return_value
    PlaywrightCapture(tmp_path, allow_private=True).capture("http://localhost/")
    assert "user_agent" not in launch.call_args.kwargs
    context.new_page.return_value.screenshot.assert_called_once_with(full_page=True, type="png")
    route = MagicMock()
    route.request.url = "http://127.0.0.1/"
    context.route.call_args.args[1](route)
    route.continue_.assert_called_once_with()


@pytest.mark.parametrize(
    ("error", "expected", "hint"),
    [
        (_BrowserTimeoutError("timed out"), AuditTimeoutError, "navigation"),
        (_BrowserError("Executable doesn't exist"), OptionalDependencyError, "install chromium"),
        (_BrowserError("failed ProcessSingleton"), InputError, "Close the browser"),
        (_BrowserError("SingletonLock in use"), InputError, "copy the profile"),
        (_BrowserError("page unavailable\nmore details"), UpstreamError, "retry"),
    ],
)
def test_browser_errors(
    tmp_path: Path,
    launch: MagicMock,
    error: _BrowserError,
    expected: type[HulansiaoError],
    hint: str,
) -> None:
    """Translate browser failures with their causes and release the profile on failure."""
    context = launch.return_value
    context.new_page.return_value.goto.side_effect = error
    with pytest.raises(expected) as caught:
        PlaywrightCapture(tmp_path).capture(_URL)
    assert caught.value.__cause__ is error
    assert hint in caught.value.hint
    assert "more details" not in caught.value.message
    context.close.assert_called_once_with()


def test_http_failure_closes_context(tmp_path: Path, launch: MagicMock) -> None:
    """Reject error pages before collecting any screenshot."""
    context = launch.return_value
    page = context.new_page.return_value
    page.goto.return_value.status = 404
    with pytest.raises(UpstreamError, match="answered HTTP 404"):
        PlaywrightCapture(tmp_path).capture(_URL)
    page.screenshot.assert_not_called()
    context.close.assert_called_once_with()


def test_redirect_to_private_host(tmp_path: Path, launch: MagicMock) -> None:
    """A page that ends on a non-public host after redirects is not captured."""
    context = launch.return_value
    page = context.new_page.return_value
    page.url = "http://127.0.0.1:8080/admin"
    with pytest.raises(BlockedDestinationError, match="redirected") as caught:
        PlaywrightCapture(tmp_path).capture(_URL)
    assert caught.value.hint == "hulansiao only captures public pages."
    page.inner_text.assert_not_called()
    page.screenshot.assert_not_called()
    context.close.assert_called_once_with()


class _PageHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        """Serve a deterministic document and an error path for browser checks."""
        if self.path != "/":
            self.send_error(404)
            return
        html = (
            b"<!doctype html><html><head><title>Fictional Corp</title>"
            b'<meta property="og:description" content="Quarterly report"></head>'
            b"<body>Fictional Corp quarterly update</body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        self.wfile.write(html)


@pytest.fixture
def local_page() -> Iterator[str]:
    """Keep the loopback server alive only for the duration of a browser test."""
    with ThreadingHTTPServer(("127.0.0.1", 0), _PageHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def _capture_local(tmp_path: Path, url: str) -> CapturedPage:
    profile = tmp_path / "profile"
    profile.mkdir()
    try:
        return PlaywrightCapture(profile, allow_private=True, clock=_CLOCK).capture(url)
    except OptionalDependencyError as exc:
        pytest.skip(exc.hint)


@pytest.mark.browser
@pytest.mark.sockets
def test_rendered_page(tmp_path: Path, local_page: str) -> None:
    """Check Chromium renders the page and stamps the screenshot with the injected clock."""
    result = _capture_local(tmp_path, local_page + "/")
    assert result.title == "Fictional Corp"
    assert result.text == "Fictional Corp quarterly update"
    assert result.screenshot_png is not None
    assert result.screenshot_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert result.captured_at == _CLOCK.now()


@pytest.mark.browser
@pytest.mark.sockets
def test_rendered_404(tmp_path: Path, local_page: str) -> None:
    """Expose a real HTTP 404 to the caller even if the browser renders its body."""
    with pytest.raises(UpstreamError, match="answered HTTP 404"):
        _capture_local(tmp_path, local_page + "/missing")
