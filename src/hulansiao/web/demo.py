"""Standalone excerpt-only API for the public demo, run via python -m hulansiao.web.demo."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import suppress
from dataclasses import asdict
from typing import Final

import uvicorn
from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from hulansiao.core.ports import CancelToken
from hulansiao.service.demo import DemoError, DemoService

_MAX_BYTES: Final = 12_288
_HEADERS: Final = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _peer(request: Request, origin: str, *, required: bool = True) -> str:
    origins = request.headers.getlist("origin")
    if (required or origins) and origins != [origin]:
        raise DemoError(403, "origin_denied")
    if request.scope.get("query_string") or "cookie" in request.headers:
        raise DemoError(400, "invalid_request")
    return request.client.host if request.client else "unknown"


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    body = dict(pairs)
    if len(body) != len(pairs):
        raise DemoError(400, "invalid_request")
    return body


async def json_object(request: Request) -> dict[str, object]:
    """Read one bounded JSON object with no duplicate fields or content encodings."""
    mime = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if mime != "application/json" or "content-encoding" in request.headers:
        raise DemoError(415, "json_required")
    data = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(data) + len(chunk) > _MAX_BYTES:
                    raise DemoError(413, "too_large")
                data.extend(chunk)
        body = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except TimeoutError:
        raise DemoError(504, "timeout") from None
    except (ValueError, RecursionError, ClientDisconnect):
        raise DemoError(400, "invalid_request") from None
    if not isinstance(body, dict):
        raise DemoError(400, "invalid_request")
    return body


async def _disconnect(request: Request, token: CancelToken) -> None:
    # The body has been fully consumed. ASGI's next message signals the peer is gone.
    if (await request.receive())["type"] == "http.disconnect":
        token.cancel()


def create_demo(service: DemoService | None = None) -> FastAPI:
    """Expose only two demo endpoints. No upload, saved audit, admin or provider interface."""
    demo = service or DemoService.from_env(os.environ)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[demo.origin],
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
        allow_credentials=False,
    )

    @app.exception_handler(DemoError)
    async def error(request: Request, exc: DemoError) -> JSONResponse:
        del request
        return JSONResponse({"error": exc.code}, status_code=exc.status, headers=_HEADERS)

    @app.get("/v1/demo/status")
    async def status(request: Request) -> JSONResponse:
        peer = _peer(request, demo.origin, required=False)
        state = await run_in_threadpool(demo.status, peer)
        return JSONResponse(asdict(state), headers=_HEADERS)

    @app.post("/v1/demo/review")
    async def review(request: Request) -> JSONResponse:
        peer = _peer(request, demo.origin)
        body = await json_object(request)
        if body.keys() != {"text"} or not isinstance(body["text"], str):
            raise DemoError(400, "invalid_request")
        text = body["text"]
        token = CancelToken()
        watcher = asyncio.create_task(_disconnect(request, token))
        try:
            state, result = await run_in_threadpool(demo.review, peer, text, token)
        finally:
            token.cancel()
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
        return JSONResponse({**asdict(state), **asdict(result)}, headers=_HEADERS)

    return app


if __name__ == "__main__":
    uvicorn.run(
        create_demo(),
        host="127.0.0.1",
        port=8792,
        proxy_headers=False,
        limit_concurrency=16,
        access_log=False,
    )
