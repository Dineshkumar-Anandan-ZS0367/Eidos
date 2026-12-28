"""FastAPI application factory: routers, CORS on /api/* only, JSON errors as {"detail": "..."}."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from eidos.api import webapp
from eidos.api.routers import admin as admin_router
from eidos.api.routers import chats, documents, graph, jobs, meta, openai_compat, pages
from eidos.api.routers import graph_classified as graph_classified_router
from eidos.api.routers import projects as projects_router
from eidos.api.routers import runs as runs_router
from eidos.api.routers import usage as usage_router
from eidos.api.settings import get_api_settings

log = logging.getLogger("eidos.api")


class ApiPathCORS:
    """CORS for the browser-facing /api/* routes only (/v1/* is called server-side by Open WebUI)."""

    def __init__(self, app: ASGIApp, prefix: str = "/api/", **cors) -> None:
        self.app = app
        self.prefix = prefix
        self.cors = CORSMiddleware(app, **cors)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path", "").startswith(self.prefix):
            await self.cors(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def create_app() -> FastAPI:
    s = get_api_settings()
    app = FastAPI(title="Eidos API", version="1", description="Eidos document cognition engine: API v1")
    for r in (meta, documents, jobs, pages, graph, chats, openai_compat):
        app.include_router(r.router)
    app.include_router(runs_router.router)  # background runs (eidos.runs)
    app.include_router(projects_router.router)  # workspace projects (Agent P)
    app.include_router(admin_router.router)  # Admin: model roles + processing settings (Agent P)
    app.include_router(graph_classified_router.router)  # classified graph (Agent G)
    app.include_router(usage_router.router)  # usage dashboard (read-only, docs/USAGE_CONTRACTS.md)
    import importlib

    for mod in ("eidos.api.routers.evidence", "eidos.api.routers.copilot", "eidos.api.routers.memory"):  # optional routers (skipped until built)
        try:
            app.include_router(importlib.import_module(mod).router)
        except ModuleNotFoundError as e:
            if not (e.name and (mod == e.name or mod.startswith(e.name + "."))):
                raise
    app.include_router(webapp.router)  # last: the standalone app + SPA fallback at /

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse({"detail": f"internal error: {type(exc).__name__}"}, status_code=500)

    app.add_middleware(ApiPathCORS, allow_origins=s.cors_origins, allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Eidos-Placeholder"])
    return app
