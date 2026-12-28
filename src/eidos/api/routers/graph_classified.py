"""Classified knowledge graph (docs/WORKSPACE_CONTRACTS.md "Agent G"): thin wrappers over eidos.ui_data.classified.

    GET /api/graph/{vid}/outline[?node_id=]              document node + meta + TOC children (lazy per node)
    GET /api/graph/{vid}/toc/{node_id}/pages              pages of a TOC node (node_id = vid: all pages)
    GET /api/graph/page/{page_id}/tree                    classified page tree + links
    GET /api/graph/node/{kind}/{id}/info                  everything linked to one node

Anything with page_id + bbox gets a crop_url (and pages an image_url) for the frontend."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Response

from eidos.api.common import crop_url, image_url, uid
from eidos.ui_data import classified as cg

router = APIRouter(prefix="/api/graph", tags=["graph-classified"])
SYNTHETIC = {"category", "group", "field"}


def _crop(d: dict) -> dict:
    if d.get("page_id") and d.get("bbox"):
        d["crop_url"] = crop_url(d["page_id"], d["bbox"])
    return d


def _tree_urls(node: dict) -> None:
    _crop(node)
    for c in node.get("children") or []:
        _tree_urls(c)


@router.get("/{vid}/outline")
def outline(vid: str, node_id: str | None = None) -> dict:
    vid = uid(vid, "version id")
    out = cg.outline(vid, uid(node_id, "node id") if node_id else None)
    if out is None:
        raise HTTPException(404, "version or TOC node not found")
    return out


@router.get("/{vid}/toc/{node_id}/pages")
def toc_pages(vid: str, node_id: str, response: Response, offset: int = Query(0, ge=0),
              limit: int = Query(50, ge=1, le=500)) -> list[dict]:
    res = cg.toc_pages(uid(vid, "version id"), uid(node_id, "node id"), offset, limit)
    if res is None:
        raise HTTPException(404, "TOC node not found")
    rows, total = res
    response.headers["X-Total-Count"] = str(total)
    for r in rows:
        r["thumb_url"] = image_url(r["page_id"], 240)
    return rows


@router.get("/page/{page_id}/tree")
def page_tree(page_id: str, limit_per_group: int | None = Query(None, ge=1, le=1000)) -> dict:
    out = cg.page_tree(uid(page_id, "page id"), limit_per_group)
    if out is None:
        raise HTTPException(404, "page not found")
    _tree_urls(out["page"])
    out["page"]["image_url"] = image_url(out["page"]["id"])
    for lk in out["links"]:
        for k in ("outside_source", "outside_target"):
            if lk.get(k):
                _crop(lk[k])
    return out


@router.get("/node/{kind}/{node_id}/info")
def node_info(kind: str, node_id: str, limit: int = Query(50, ge=1, le=500)) -> dict:
    if kind not in cg.INFO_KINDS:
        raise HTTPException(422, f"unknown node kind {kind!r}")
    nid = node_id if kind in SYNTHETIC else uid(node_id, "node id")
    out = cg.node_info(kind, nid, limit)
    if out is None:
        raise HTTPException(404, f"{kind} not found")
    page_id = (out.get("page") or {}).get("id")
    out["image_url"] = image_url(page_id)
    out["crop_url"] = crop_url(page_id, out.get("bbox"))
    for e in out.get("evidence") or []:
        _crop(e)
    for g in out.get("children") or []:
        for it in g.get("items") or []:
            _crop(it)
    for g in out.get("relationships") or []:
        for it in g.get("items") or []:
            if isinstance(it.get("target"), dict):
                _crop(it["target"])
    return out
