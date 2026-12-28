"""Evidence RAG debug endpoints (package A): hybrid evidence search with per-channel traces, and evidence
coverage of a version. Read-only."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from eidos.api.common import uid

router = APIRouter(prefix="/api", tags=["evidence"])
CHANNELS = ("lexical", "text", "identifier", "visual")


class EvidenceSearch(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    version_ids: list[str] = Field(..., min_length=1, max_length=200)
    channels: list[str] | None = None
    top_k: int = Field(20, ge=1, le=200)
    filters: dict | None = None


@router.post("/evidence/search")
def evidence_search(body: EvidenceSearch) -> dict:
    from eidos.rag.retrieval_service import RetrievalService

    vids = [uid(v, "version id") for v in body.version_ids]
    channels = tuple(body.channels or CHANNELS)
    bad = sorted(set(channels) - set(CHANNELS))
    if bad:
        raise HTTPException(422, f"unknown channels {bad}; use {list(CHANNELS)}")
    svc = RetrievalService(vids)
    cands, trace = svc.hybrid(body.query, filters=body.filters, top_k=body.top_k, channels=channels)
    return {"results": [c.to_dict() for c in cands], "trace": trace}


@router.get("/versions/{version_id}/evidence-coverage")
def evidence_coverage(version_id: str, config_hash: str | None = Query(None, max_length=64),
                      max_list: int = Query(200, ge=0, le=5000)) -> dict:
    from eidos.rag.coverage import get_coverage

    if config_hash is None:  # default: the hash new visual units would get now -> stale units are reported
        from eidos.rag.visual_commands import current_config_hash

        config_hash = current_config_hash(version_id)
    return get_coverage(uid(version_id, "version id"), current_config_hash=config_hash, max_list=max_list)
