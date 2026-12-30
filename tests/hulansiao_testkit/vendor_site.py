"""Stand-ins for the vendor pages the bundled AI tool registry quotes, so `registry verify`
runs end to end (open_runtime's fetcher, SSRF guard and body caps) without the network.

`VendorSite.of("jules")` serves one page per source URL of those tools, each quoting its facts
in <p> elements; `serve(monkeypatch)` hands it to every fetcher open_runtime builds, with a
resolver that answers a public address for every host.
"""

from __future__ import annotations

import html
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from typing import Any

import httpx
import pytest

from hulansiao.engines.social_guru.registry import load_registry
from hulansiao.engines.social_guru.registry_facts import FactRef, sourced_facts
from hulansiao.net.guard import DestinationGuard, IPAddress
from hulansiao.net.http import HttpFetcher, RetryPolicy
from hulansiao.service import compose

#: A public address (the one example.com had), so the guard lets the request through.
PUBLIC_ADDRESS = IPv4Address("93.184.216.34")


class PublicResolver:
    def resolve(self, host: str, port: int) -> Sequence[IPAddress]:
        return [PUBLIC_ADDRESS]


def facts_of(*ids: str) -> list[FactRef]:
    registry = load_registry()
    return [ref for entry_id in ids for ref in sourced_facts(registry.get(entry_id))]


@dataclass
class VendorSite:
    """Source pages by URL; any other URL answers 404, and `statuses` overrides an answer."""

    pages: dict[str, str]
    statuses: dict[str, int] = field(default_factory=dict)
    #: Seconds each answer takes.
    delay_s: float = 0.0
    #: The URLs requested, in order, as the vendor sees them (host name, not address).
    requested: list[str] = field(default_factory=list)
    #: The headers of every request.
    headers: list[httpx.Headers] = field(default_factory=list)

    @classmethod
    def of(cls, *ids: str) -> VendorSite:
        quotes: dict[str, list[str]] = {}
        for ref in facts_of(*ids):
            quotes.setdefault(ref.fact.source_url, []).append(ref.fact.quote)
        return cls({url: _page(texts) for url, texts in quotes.items()})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url.copy_with(host=request.headers["host"]))
        self.requested.append(url)
        self.headers.append(request.headers)
        if self.delay_s:
            time.sleep(self.delay_s)
        status = self.statuses.get(url, 200 if url in self.pages else 404)
        body = self.pages[url] if status == 200 else f"<h1>HTTP {status}</h1>"
        return httpx.Response(
            status, headers={"content-type": "text/html; charset=utf-8"}, text=body
        )

    def serve(self, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
        """Route every fetcher open_runtime builds to this site; returns the keyword arguments
        each one was built with."""
        built: list[dict[str, Any]] = []

        def fetcher(**kwargs: Any) -> HttpFetcher:
            built.append(kwargs)
            return HttpFetcher(
                **kwargs,
                guard=DestinationGuard(resolver=PublicResolver()),
                retry=RetryPolicy(max_attempts=1),
                transport=httpx.MockTransport(self),
            )

        monkeypatch.setattr(compose, "HttpFetcher", fetcher)
        return built


def _page(quotes: Sequence[str]) -> str:
    paragraphs = "".join(f"<p>{html.escape(quote)}</p>" for quote in dict.fromkeys(quotes))
    return f"<!doctype html><html><body><main>{paragraphs}</main></body></html>"
