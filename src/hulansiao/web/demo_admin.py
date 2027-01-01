"""Standalone loopback operator console. Never mount in the public demo app."""

from __future__ import annotations

import os
from dataclasses import asdict
from importlib.resources import files
from typing import Final

import uvicorn
from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response

from hulansiao.core.errors import ConfigError
from hulansiao.service.demo import DemoError
from hulansiao.service.demo_admin import DemoAdmin
from hulansiao.web.demo import json_object

_PORT: Final = 8793
_HEADERS: Final = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def _local(request: Request, port: int) -> None:
    host = f"127.0.0.1:{port}"
    origins = request.headers.getlist("origin")
    if (
        not request.client
        or request.client.host != "127.0.0.1"
        or request.headers.getlist("host") != [host]
        or ((request.method != "GET" or origins) and origins != [f"http://{host}"])
        or request.scope.get("query_string")
        or any(
            name in {"cookie", "forwarded", "x-real-ip"} or name.startswith("x-forwarded-")
            for name in request.headers
        )
    ):
        raise DemoError(403, "access_denied")


def create_admin(admin: DemoAdmin, *, port: int = _PORT) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    assets = files("hulansiao.web").joinpath("operator")
    resources = {
        "/": ("index.html", "text/html"),
        "/operator.js": ("operator.js", "text/javascript"),
        "/operator.css": ("operator.css", "text/css"),
    }

    @app.exception_handler(DemoError)
    async def error(request: Request, exc: DemoError) -> JSONResponse:
        del request
        return JSONResponse({"error": exc.code}, status_code=exc.status, headers=_HEADERS)

    @app.get("/")
    @app.get("/operator.js")
    @app.get("/operator.css")
    async def resource(request: Request) -> Response:
        _local(request, port)
        filename, mime = resources[request.scope["path"]]
        return Response(assets.joinpath(filename).read_bytes(), media_type=mime, headers=_HEADERS)

    @app.post("/quota")
    async def quota(request: Request) -> JSONResponse:
        _local(request, port)
        credentials = request.headers.getlist("authorization")
        admin.authenticate(credentials[0] if len(credentials) == 1 else "")
        result = await run_in_threadpool(admin.execute, await json_object(request))
        return JSONResponse(asdict(result), headers=_HEADERS)

    return app


if __name__ == "__main__":
    try:
        operator = DemoAdmin.from_env(os.environ)
    except ConfigError as exc:
        raise SystemExit(exc.message) from None
    uvicorn.run(
        create_admin(operator),
        host="127.0.0.1",
        port=_PORT,
        proxy_headers=False,
        limit_concurrency=8,
        access_log=False,
    )
