"""GET /api/health, GET /api/config."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version

import httpx
from fastapi import APIRouter

from eidos.api.common import presets, stage_defs
from eidos.api.settings import UPLOAD_EXTENSIONS, get_api_settings

router = APIRouter(prefix="/api", tags=["meta"])
_TIMEOUT = 2.0


def _version() -> str:
    try:
        return pkg_version("eidos")
    except PackageNotFoundError:
        return "dev"


def _http_ok(url: str, headers: dict | None = None) -> bool:
    try:
        with httpx.Client(timeout=_TIMEOUT, headers=headers or {}) as c:
            return c.get(url).status_code == 200
    except httpx.HTTPError:
        return False


def _docling() -> dict:
    try:
        from eidos.docling.client import DoclingClient

        dc = DoclingClient()
        return {"url": dc.base_url, "ok": _http_ok(dc.base_url + "/health", dc.headers)}
    except Exception as e:  # noqa: BLE001 - health never raises
        return {"url": None, "ok": False, "error": str(e)[:200]}


@router.get("/health")
def health() -> dict:
    from eidos.settings import get_settings
    from eidos.ui_data.read import db_ok

    db, _ = db_ok()
    qdrant = _http_ok(get_settings().qdrant_url.rstrip("/") + "/readyz")
    return {"ok": db, "db": db, "qdrant": qdrant, "docling": _docling(), "version": _version()}


@router.get("/config")
def config() -> dict:
    s = get_api_settings()
    return {"streamlit_url": s.streamlit_url, "webui_url": s.webui_url,
            "stages": [{"name": d["name"], "order": d["order"], "label": d["label"]} for d in stage_defs()
                       if d["installed"]],
            "presets": presets(),
            "upload": {"accept": list(UPLOAD_EXTENSIONS), "max_mb": s.api_max_upload_mb},
            "assistant_name": _assistant_name()}


def _assistant_name() -> str:
    from eidos.api.persona import assistant_name

    return assistant_name()
