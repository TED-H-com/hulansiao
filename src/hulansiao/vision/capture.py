"""Read rendered public pages through a profile the user has already set up."""

from __future__ import annotations

import importlib
import ipaddress
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from hulansiao.core.errors import (
    AuditTimeoutError,
    BlockedDestinationError,
    HulansiaoError,
    InputError,
    OptionalDependencyError,
    UpstreamError,
)
from hulansiao.core.ports import CapturedPage, Clock, SystemClock

_VIEWPORT_WIDTH = 1280


def _blocked(host: str) -> bool:
    """Check literal destinations without doing a DNS lookup or opening a socket.

    Refused: localhost names and every IP address that is not public unicast, including the
    shared 100.64.0.0/10 range (carrier-grade NAT, Tailscale) that is_private leaves out.
    """
    host = host.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return (
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _browser_error(url: str, message: str) -> HulansiaoError:
    if "Executable doesn't exist" in message:
        return OptionalDependencyError(
            "Chromium is missing for page capture", hint="uv run playwright install chromium"
        )
    if "ProcessSingleton" in message or "SingletonLock" in message:
        return InputError(
            "Chromium profile is already in use",
            hint="Close the browser that uses this profile or copy the profile directory.",
        )
    first_line = message.partition("\n")[0].rstrip("\r")
    return UpstreamError(
        f"browser capture of {url} failed: {first_line}",
        hint="Check the page in Chromium and retry.",
    )


class PlaywrightCapture:
    """Collect text and a screenshot without interacting with the page or handling credentials."""

    def __init__(
        self,
        profile_dir: Path,
        *,
        clock: Clock | None = None,
        timeout_s: float = 45.0,
        settle_s: float = 3.0,
        max_text_chars: int = 200_000,
        max_screenshot_height: int = 16_000,
        allow_private: bool = False,
        user_agent: str | None = None,
    ) -> None:
        """Keep capture policy and a clock so evidence can be timestamped reproducibly."""
        self._profile_dir = profile_dir
        self._clock = clock if clock is not None else SystemClock()
        self._timeout_s = timeout_s
        self._settle_s = settle_s
        self._max_text_chars = max_text_chars
        self._max_screenshot_height = max_screenshot_height
        self._allow_private = allow_private
        self._user_agent = user_agent

    def _validate_url(self, url: str) -> None:
        try:
            parsed = urlsplit(url)
            host = parsed.hostname
        except ValueError as exc:
            raise InputError(
                "invalid page URL", hint="Use an HTTP or HTTPS URL with a host."
            ) from exc
        if parsed.scheme not in {"http", "https"} or not host:
            raise InputError("invalid page URL", hint="Use an HTTP or HTTPS URL with a host.")
        if not self._allow_private and _blocked(host):
            raise BlockedDestinationError(
                f"blocked page destination: {host}", hint="hulansiao only captures public pages."
            )

    def _route(self, route: Any) -> None:
        if not self._allow_private and _blocked(urlsplit(route.request.url).hostname or ""):
            route.abort()
        else:
            route.continue_()

    def capture(self, url: str) -> CapturedPage:
        """Validate the destination and profile before loading the optional browser runtime."""
        self._validate_url(url)
        if not self._profile_dir.is_dir():
            raise InputError(
                f"browser profile directory not found: {self._profile_dir}",
                hint="Pass --browser-profile with a Chromium user-data directory that "
                "you logged in with yourself.",
            )
        try:
            api = importlib.import_module("playwright.sync_api")
        except ImportError as exc:
            raise OptionalDependencyError(
                "page capture needs the optional 'browser' extra (Playwright)",
                hint="uv sync --extra browser && uv run playwright install chromium",
            ) from exc

        options = {"user_agent": self._user_agent} if self._user_agent is not None else {}
        try:
            with api.sync_playwright() as playwright:
                context = playwright.chromium.launch_persistent_context(
                    str(self._profile_dir),
                    headless=True,
                    viewport={"width": _VIEWPORT_WIDTH, "height": 900},
                    accept_downloads=False,
                    **options,
                )
                try:
                    context.route("**/*", self._route)
                    return self._read_page(context.new_page(), url, api.TimeoutError)
                finally:
                    context.close()
        except api.TimeoutError as exc:
            raise AuditTimeoutError(
                f"browser capture of {url} timed out",
                hint="Retry or allow more time for navigation.",
            ) from exc
        except api.Error as exc:
            raise _browser_error(url, str(exc)) from exc

    def _read_page(self, page: Any, url: str, timeout_error: type[Exception]) -> CapturedPage:
        response = page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_s * 1000)
        # Busy pages can keep polling indefinitely after their content is visible.
        with suppress(timeout_error):
            page.wait_for_load_state("networkidle", timeout=self._settle_s * 1000)
        if response is not None and response.status >= 400:
            raise UpstreamError(
                f"{url} answered HTTP {response.status}", hint="Check the URL and page access."
            )
        # Route handlers see subresource requests, but a redirect of the page itself can still
        # end on a non-public host; nothing from such a page goes into a report.
        final_host = urlsplit(page.url).hostname or ""
        if not self._allow_private and _blocked(final_host):
            raise BlockedDestinationError(
                f"{url} redirected to a blocked destination: {final_host}",
                hint="hulansiao only captures public pages.",
            )
        title = page.title()
        text = page.inner_text("body")
        height = page.evaluate(
            "Math.max(document.documentElement.scrollHeight, document.body.scrollHeight)"
        )
        if height > self._max_screenshot_height:
            clip = {"x": 0, "y": 0, "width": _VIEWPORT_WIDTH, "height": self._max_screenshot_height}
            # Without full_page, Playwright trims the clip to the 900px viewport.
            screenshot = page.screenshot(full_page=True, type="png", clip=clip)
        else:
            screenshot = page.screenshot(full_page=True, type="png")
        return CapturedPage(
            url=page.url,
            title=title,
            text=text[: self._max_text_chars],
            text_truncated=len(text) > self._max_text_chars,
            screenshot_png=screenshot,
            captured_at=self._clock.now(),
        )
