"""Persist the TOC tree: pack -> section -> document. Deterministic node ids (uuid5) so re-running the
stage on the same input keeps ids stable for downstream payloads (Qdrant, references)."""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from eidos.db.models import TocNode
from eidos.toc.config import TocConfig
from eidos.toc.ranges import PackMap

GENERATED_SOURCES = ("printed_toc", "derived")
_NS = uuid.UUID("6f1d0c1e-8a43-4c1e-9a55-3b1f3c7e0d11")


@dataclass
class DocSpec:
    title: str
    source: str
    doc_number: str | None = None
    doc_number_normalized: str | None = None
    revision: str | None = None
    title_normalized: str | None = None
    doc_kind: str | None = None
    discipline: str | None = None
    section_key: str = "other"
    section_title: str = "Other"
    pack_start: int | None = None
    pack_end: int | None = None
    start_page: int | None = None
    end_page: int | None = None
    in_file: bool = False
    toc_page_number: int | None = None
    toc_bbox_normalized: dict | None = None
    confidence: float | None = None
    metadata: dict = field(default_factory=dict)
    node_type: str = "document"


def _nid(version_id, *parts) -> uuid.UUID:
    return uuid.uuid5(_NS, "|".join(str(p) for p in (version_id, *parts)))


def clear_generated(s: Session, version_id) -> int:
    """Delete this version's generated nodes (printed/derived); manual nodes are kept (re-parented to
    the root level). pages.toc_node_id is SET NULL by FK; toc_assign re-links."""
    gen_ids = select(TocNode.id).where(TocNode.document_version_id == version_id,
                                       TocNode.source.in_(GENERATED_SOURCES))
    s.execute(update(TocNode).where(TocNode.document_version_id == version_id, TocNode.source == "manual",
                                    TocNode.parent_id.in_(gen_ids)).values(parent_id=None)
              .execution_options(synchronize_session=False))
    res = s.execute(delete(TocNode).where(TocNode.document_version_id == version_id,
                                          TocNode.source.in_(GENERATED_SOURCES))
                    .execution_options(synchronize_session=False))
    s.flush()
    return res.rowcount or 0


def persist_tree(s: Session, version_id, pack_title: str, specs: list[DocSpec], pmap: PackMap, cfg: TocConfig,
                 source: str, run_id=None, root_meta: dict | None = None) -> dict:
    clear_generated(s, version_id)
    root = TocNode(
        id=_nid(version_id, source, "pack"), document_version_id=version_id, parent_id=None, node_type="pack",
        order_index=0, depth=0, title=pack_title, title_normalized=(pack_title or "").lower(), source=source,
        start_page=1 if pmap.n_file_pages else None, end_page=pmap.n_file_pages or None,
        pack_start_page=pmap.pack_min, pack_end_page=max(pmap.pack_total, pmap.pack_max or 0) or None,
        in_file=bool(pmap.n_file_pages), confidence=None, extraction_run_id=run_id,
        verification_status="unverified", metadata_={**(root_meta or {})},
    )
    s.add(root)
    s.flush()
    # sections in order of first appearance (front matter first)
    fm = cfg.p("front_matter_section", "front_matter")
    sec_order: list[str] = []
    sec_title: dict[str, str] = {}
    for sp in specs:
        if sp.section_key not in sec_title:
            sec_order.append(sp.section_key)
            sec_title[sp.section_key] = sp.section_title
    first_seen = {k: i for i, k in enumerate(sec_order)}
    sec_order = sorted(sec_order, key=lambda k: (k != fm, first_seen[k]))
    sec_nodes: dict[str, TocNode] = {}
    for i, key in enumerate(sec_order):
        members = [sp for sp in specs if sp.section_key == key]
        files = [p for sp in members if sp.in_file for p in (sp.start_page, sp.end_page) if p is not None]
        packs = [p for sp in members for p in (sp.pack_start, sp.pack_end) if p is not None]
        n = TocNode(
            id=_nid(version_id, source, "section", key), document_version_id=version_id, parent_id=root.id,
            node_type="section", order_index=i, depth=1, title=sec_title[key],
            title_normalized=sec_title[key].lower(), section_key=key, source=source,
            start_page=min(files) if files else None, end_page=max(files) if files else None,
            pack_start_page=min(packs) if packs else None, pack_end_page=max(packs) if packs else None,
            in_file=bool(files), extraction_run_id=run_id,
            metadata_={"n_documents": len(members), "span_is_envelope": True},
        )
        s.add(n)
        sec_nodes[key] = n
    s.flush()
    seen: Counter = Counter()
    counts = Counter()
    order_in_sec: Counter = Counter()
    for sp in specs:
        k = (sp.doc_number_normalized or sp.title_normalized or sp.title, sp.pack_start, sp.start_page)
        seen[k] += 1
        parent = sec_nodes[sp.section_key]
        n = TocNode(
            id=_nid(version_id, source, "doc", *k, seen[k]), document_version_id=version_id,
            parent_id=parent.id, node_type=sp.node_type, order_index=order_in_sec[sp.section_key], depth=2,
            doc_number=(sp.doc_number or None) and sp.doc_number[:128],
            doc_number_normalized=(sp.doc_number_normalized or None) and sp.doc_number_normalized[:128],
            revision=(sp.revision or None) and sp.revision[:32], title=sp.title or "",
            title_normalized=sp.title_normalized, doc_kind=sp.doc_kind, discipline=sp.discipline,
            section_key=sp.section_key, start_page=sp.start_page, end_page=sp.end_page,
            pack_start_page=sp.pack_start, pack_end_page=sp.pack_end, in_file=sp.in_file, source=sp.source,
            toc_page_number=sp.toc_page_number, toc_bbox_normalized=sp.toc_bbox_normalized,
            confidence=sp.confidence, verification_status="unverified", verification={},
            extraction_run_id=run_id, metadata_=sp.metadata,
        )
        order_in_sec[sp.section_key] += 1
        s.add(n)
        counts["documents"] += 1
        counts["in_file"] += int(sp.in_file)
        counts["deleted"] += int(bool(sp.metadata.get("deleted")))
    s.flush()
    return {"root_id": str(root.id), "sections": len(sec_nodes), **counts}
