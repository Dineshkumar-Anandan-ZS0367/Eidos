"""Knowledge graph: thin wrappers over eidos.ui_data.kg (click-to-expand) and graph_explorer. Never the whole graph.

Nodes and evidence get image_url / crop_url so the frontend can show the page crop of anything with a bbox."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from eidos.api.common import crop_url, image_url, uid, with_urls
from eidos.ui_data import graph_explorer as gx
from eidos.ui_data import kg

router = APIRouter(prefix="/api/graph", tags=["graph"])
KINDS = {"toc_node", "page", "region", "object", "entity", "table", "table_group", "row", "cell",
         "document_version"}


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise HTTPException(422, f"unknown node kind {kind!r}")
    return kind


def _graph(out: dict) -> dict:
    return {"nodes": [with_urls(n) for n in out.get("nodes", [])], "edges": out.get("edges", []),
            "more": out.get("more", [])}


@router.get("/families")
def families() -> dict:
    return gx.edge_families()


@router.get("/edge/{edge_id}")
def edge(edge_id: str) -> dict:
    d = gx.edge_detail(uid(edge_id, "edge id"))
    if d is None:
        raise HTTPException(404, "edge not found")
    d["evidence"] = [{**{k: v for k, v in e.items() if k != "image_uri"},
                      "image_url": image_url(e.get("page_id")),
                      "crop_url": crop_url(e.get("page_id"), e.get("bbox_normalized"))} for e in d["evidence"]]
    d["src"], d["tgt"] = with_urls(d["src"]), with_urls(d["tgt"])
    return d


@router.get("/{vid}/start")
def start(vid: str) -> dict:
    return _graph(kg.start_nodes(uid(vid, "version id")))


@router.get("/{vid}/search")
def search(vid: str, q: str = Query("", max_length=200), limit: int | None = Query(None, ge=1, le=200)) -> list[dict]:
    return gx.search_nodes(uid(vid, "version id"), q, limit)


class ExpandBody(BaseModel):
    node_id: str
    kind: str
    mode: Literal["primary", "group"] = "primary"
    rel_type: str | None = None
    dir: Literal["in", "out"] | None = None
    limit: int = Field(12, ge=1, le=200)
    offset: int = Field(0, ge=0)
    families: list[str] | None = None


@router.post("/{vid}/expand")
def expand(vid: str, body: ExpandBody) -> dict:
    vid = uid(vid, "version id")
    nid = uid(body.node_id, "node id")
    kind = _kind(body.kind)
    if body.mode == "group":
        if not body.rel_type or not body.dir:
            raise HTTPException(422, "mode 'group' needs rel_type and dir")
        out = kg.expand(vid, nid, groups=[(body.rel_type, body.dir)], limit=body.limit,
                        offsets={f"{body.rel_type}|{body.dir}": body.offset})
    else:
        groups = kg.primary_groups(vid, kind, nid, body.families)
        out = kg.expand(vid, nid, groups=groups, limit=body.limit) if groups else {}
    return _graph(out)


@router.get("/{vid}/node/{kind}/{node_id}")
def node(vid: str, kind: str, node_id: str) -> dict:
    card = kg.node_card(uid(vid, "version id"), _kind(kind), uid(node_id, "node id"))
    card.pop("image_uri", None)
    return with_urls(card)
