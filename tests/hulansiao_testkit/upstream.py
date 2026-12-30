"""The Local Mock Upstream in process: a respx side effect that answers from its ASGI app, so
the web app's own LLM clients reach it without a socket."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
from starlette.applications import Starlette


def asgi_handler(app: Starlette) -> Callable[[httpx.Request], httpx.Response]:
    """Answer a mocked request from `app`. Safe in worker threads (each call runs its own event
    loop); the whole answer is read before it is returned, as the mock sends it at once."""
    transport = httpx.ASGITransport(app=app)

    def handle(request: httpx.Request) -> httpx.Response:
        forwarded = httpx.Request(
            request.method, request.url, headers=request.headers, content=request.read()
        )

        async def send() -> httpx.Response:
            response = await transport.handle_async_request(forwarded)
            content = await response.aread()
            return httpx.Response(response.status_code, headers=response.headers, content=content)

        return asyncio.run(send())

    return handle
