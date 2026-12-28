"""Serves the standalone web app (frontend/build, SvelteKit adapter-static) at / with an SPA fallback.

The build directory is read on every request (EIDOS_WEB_BUILD_DIR, default <project>/frontend/build), so a
`make web-build` is picked up without restarting the API. /api/*, /v1/* and the OpenAPI docs keep precedence
(this route is registered last and never answers them). Hashed assets under _app/immutable/ are cached for a
year, other files for an hour, HTML never."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from eidos.api.settings import get_api_settings

router = APIRouter(include_in_schema=False)
RESERVED = ("api/", "v1/", "docs", "redoc", "openapi.json")
NO_CACHE = {"Cache-Control": "no-cache"}


def _headers(rel: str) -> dict:
    if rel.endswith(".html"):
        return NO_CACHE
    if rel.startswith("_app/immutable/"):
        return {"Cache-Control": "public, max-age=31536000, immutable"}
    return {"Cache-Control": "public, max-age=3600"}


def _file(root: Path, rel: str) -> Path | None:
    for cand in (rel, f"{rel}.html", f"{rel.rstrip('/')}/index.html"):
        if not cand or cand.startswith("/"):
            continue
        p = (root / cand).resolve()
        if (root == p or root in p.parents) and p.is_file():
            return p
    return None


@router.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
def web_app(path: str, request: Request):
    rel = path.lstrip("/")
    if rel in ("api", "v1") or rel.startswith(RESERVED):
        raise HTTPException(404, "Not Found")  # unknown API paths stay plain 404s (any method)
    if request.method not in ("GET", "HEAD"):
        raise HTTPException(405, "Method Not Allowed")
    root = Path(get_api_settings().web_build_dir).resolve()
    index = root / "index.html"
    if not index.is_file():
        raise HTTPException(404, "Not Found (the web app is not built: run `make web-build`)")
    hit = _file(root, rel) if rel else None
    if hit is not None:
        return FileResponse(hit, headers=_headers(hit.relative_to(root).as_posix()))
    return FileResponse(index, headers=NO_CACHE, media_type="text/html")
