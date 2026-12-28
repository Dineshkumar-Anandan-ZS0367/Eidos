"""Evidence references and candidates (Evidence RAG, package A).

The canonical evidence record is the existing row, addressed as (kind, id) - the same kinds and ids as the graph
nodes, so every graph node is already an evidence id. `resolve()` turns references into `Candidate`s carrying the
exact location: version, page (physical / pack / printed label), region, bbox (norm_tl), section path, TOC
document and an image URL (whole page or bbox crop) for the UI and vision models.

A bbox is never invented: when the stored row has none, `bbox` is None and "bbox" is listed in
`Candidate.missing` (a page or TOC document reference is whole-page evidence and has no bbox by design).

Resolution reuses query.retrieval: hydrate (objects, table rows, entities, tables), _region_results (regions),
page_results / page_section_paths (pages) and toc_node_results (TOC documents)."""

from __future__ import annotations

import uuid
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from eidos.api.common import crop_url, image_url
from eidos.query.retrieval import (
    Hit,
    _region_results,
    hydrate,
    page_results,
    page_section_paths,
    section_label,
    toc_node_results,
)

KINDS = ("object", "row", "entity", "page", "region", "toc_node", "table")
STATUSES = ("observed", "normalized", "inferred", "needs_review")
ORIGINS = ("direct", "graph_expanded", "visual", "visual_grounded", "vision_observation")
_ALIASES = {"obj": "object", "ent": "entity", "information_object": "object", "table_row": "row", "toc": "toc_node"}


@dataclass(frozen=True)
class EvidenceRef:
    kind: str  # object | row | entity | page | region | toc_node | table
    id: uuid.UUID

    def __post_init__(self):
        kind = _ALIASES.get(self.kind, self.kind)
        if kind not in KINDS:
            raise ValueError(f"unknown evidence kind {self.kind!r} (use one of {', '.join(KINDS)})")
        object.__setattr__(self, "kind", kind)
        if not isinstance(self.id, uuid.UUID):
            object.__setattr__(self, "id", uuid.UUID(str(self.id)))

    def __str__(self) -> str:
        return f"{self.kind}:{self.id}"

    def key(self) -> tuple[str, str]:
        return (self.kind, str(self.id))

    def to_dict(self) -> dict:
        return {"kind": self.kind, "id": str(self.id)}

    @classmethod
    def parse(cls, value: Any) -> EvidenceRef:
        """EvidenceRef | "kind:id" | (kind, id) | {"kind", "id"} -> EvidenceRef."""
        if isinstance(value, EvidenceRef):
            return value
        if isinstance(value, str):
            kind, _, ident = value.partition(":")
            return cls(kind, ident)
        if isinstance(value, dict):
            return cls(value["kind"], value["id"])
        kind, ident = value
        return cls(kind, ident)


@dataclass
class Candidate:
    ref: EvidenceRef
    document_id: str | None
    document_version_id: str
    doc_number: str | None
    document_title: str | None
    page_id: str | None
    page_number: int | None
    pack_page_number: int | None
    printed_label: str | None
    region_id: str | None
    bbox: dict | None
    coordinate_system: str = "norm_tl"
    section_path: list[str] = field(default_factory=list)
    object_type: str | None = None
    title: str | None = None
    text: str = ""
    evidence_ref: str | None = None  # object_evidence id / asset uri
    origin: str = "direct"  # direct | graph_expanded | visual | visual_grounded | vision_observation
    via: list[dict] = field(default_factory=list)  # graph edge path [{edge_id, rel_type, tier, status, method}]
    channels: dict = field(default_factory=dict)  # {channel: {"rank": int, "raw": float}}
    fused_score: float = 0.0
    status: str = "observed"  # observed | normalized | inferred | needs_review
    uncertain: bool = False
    models: dict = field(default_factory=dict)  # {text_model, visual_model}
    image_url: str | None = None  # /api/pages/{id}/image or /api/pages/{id}/crop?...
    # ---- additions (backward compatible): what could not be located, extra ids, the hydrate-shaped row
    missing: list[str] = field(default_factory=list)  # e.g. ["bbox"] - reported, never invented
    extra: dict = field(default_factory=dict)  # object_id, entity_id, table_row_id, view, toc_node, locations...
    result: dict = field(default_factory=dict, repr=False, compare=False)

    def key(self) -> tuple[str, str]:
        return self.ref.key()

    def to_dict(self, with_result: bool = False) -> dict:
        d = asdict(self)
        d["ref"] = self.ref.to_dict()
        d["key"] = f"{self.ref.kind}:{self.ref.id}"
        if not with_result:
            d.pop("result", None)
        return d

    def to_result(self) -> dict:
        """The hydrate()-shaped result dict (query.answer.evidence_block / _citation compatible) with this
        candidate's fused score, channels, uncertainty and graph path."""
        r = dict(self.result)
        r["score"] = round(float(self.fused_score), 4)
        r["signals"] = {**(r.get("signals") or {}),
                        **{k: {"rank": v.get("rank"), "score": v.get("raw")} for k, v in self.channels.items()}}
        r["uncertain"] = bool(self.uncertain)
        r["evidence_kind"] = self.ref.kind
        r["evidence_ref"] = self.key()
        r["origin"] = self.origin
        r["image_url"] = self.image_url
        if self.via:
            r["graph"] = {**(r.get("graph") or {}), "via": self.via, "uncertain": bool(self.uncertain)}
        return r


# ------------------------------------------------------------------------------------------------ resolve
def _uuid(v) -> uuid.UUID | None:
    if v is None:
        return None
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


def _result_key(r: dict) -> tuple:
    if r.get("object_type") == "entity":
        return ("ent", r.get("entity_id"))
    if r.get("table_row_id"):
        return ("row", r.get("table_row_id"))
    return ("obj", r.get("object_id"))


def _status(raw: str | None) -> str:
    if raw in STATUSES:
        return raw
    return "needs_review" if raw == "rejected" else "observed"


def _path_strings(path: list[dict]) -> list[str]:
    out = []
    for n in path or []:
        label = f"{n.get('doc_number') or ''} {n.get('title') or ''}".strip()
        if label:
            out.append(label)
    return out


def _doc_node(path: list[dict], toc_node: dict | None) -> dict | None:
    for n in reversed(path or []):
        if n.get("doc_number"):
            return n
    return toc_node


def _hydrated(s: Session, refs: list[EvidenceRef], snippet_chars: int, view_types) -> dict[EvidenceRef, dict]:
    """object / row / entity / table refs -> hydrate() results."""
    hits: list[tuple[EvidenceRef, Hit]] = []
    by = defaultdict(list)
    for r in refs:
        by[r.kind].append(r)
    for r in by["object"]:
        hits.append((r, Hit(("obj", str(r.id)), r.id)))
    if by["row"]:
        rows = dict(s.execute(text("SELECT r.id, t.information_object_id FROM table_rows r "
                                   "JOIN extracted_tables t ON t.id = r.table_id WHERE r.id = ANY(:ids)"),
                              {"ids": [r.id for r in by["row"]]}).all())
        for r in by["row"]:
            if r.id in rows:
                hits.append((r, Hit(("row", str(r.id)), rows[r.id], table_row_id=r.id)))
    if by["entity"]:
        occ = dict(s.execute(text("""
            SELECT DISTINCT ON (entity_id) entity_id, information_object_id FROM object_entities
            WHERE entity_id = ANY(:ids)
            ORDER BY entity_id, (association_type = 'depicts') DESC, information_object_id"""),
            {"ids": [r.id for r in by["entity"]]}).all())
        for r in by["entity"]:
            hits.append((r, Hit(("ent", str(r.id)), occ.get(r.id), r.id)))
    if by["table"]:
        tabs = dict(s.execute(text("SELECT id, information_object_id FROM extracted_tables WHERE id = ANY(:ids)"),
                              {"ids": [r.id for r in by["table"]]}).all())
        for r in by["table"]:
            if r.id in tabs:
                hits.append((r, Hit(("obj", str(tabs[r.id])), tabs[r.id])))
    if not hits:
        return {}
    queue: dict[tuple, deque] = defaultdict(deque)
    for ref, h in hits:
        k = h.key if h.key[0] != "ent" else ("ent", str(h.entity_id))
        queue[(k[0], str(k[1]))].append(ref)
    out: dict[EvidenceRef, dict] = {}
    # hydrate keeps the input order and only drops stale hits, so results map back through the key queues
    for res in hydrate(s, [{"hit": h, "score": 0.0, "signals": {}} for _, h in hits], snippet_chars, view_types):
        k = _result_key(res)
        q = queue.get((k[0], str(k[1])))
        if q:
            out[q.popleft()] = res
    return out


def resolve(s: Session, refs: list, *, snippet_chars: int = 500, view_types=None) -> list[Candidate]:
    """References -> Candidates in input order (duplicates collapsed; refs whose row no longer exists are
    dropped). Accepts EvidenceRef, "kind:id", (kind, id) or {"kind", "id"}."""
    refs = list(dict.fromkeys(EvidenceRef.parse(r) for r in refs))
    if not refs:
        return []
    results: dict[EvidenceRef, dict] = _hydrated(
        s, [r for r in refs if r.kind in ("object", "row", "entity", "table")], snippet_chars, view_types)
    regions = [r for r in refs if r.kind == "region"]
    if regions:
        reg = _region_results(s, [r.id for r in regions])
        paths = page_section_paths(s, {uuid.UUID(x["evidence"]["page_id"]) for x in reg.values()})
        for r in regions:
            res = reg.get(r.id)
            if res is not None:
                path = paths.get(uuid.UUID(res["evidence"]["page_id"])) or []
                res["section_path"], res["section"] = path, section_label(path) or None
                res["evidence"]["section"] = res["section"]
                results[r] = res
    pages = [r for r in refs if r.kind == "page"]
    if pages:
        pres = page_results(s, [r.id for r in pages], snippet_chars)
        for r in pages:
            if r.id in pres:
                results[r] = pres[r.id]
    tocs = [r for r in refs if r.kind == "toc_node"]
    if tocs:
        for res in toc_node_results(s, [str(r.id) for r in tocs], {}):
            results[EvidenceRef("toc_node", res["toc_node"]["id"])] = res

    # per-row facts hydrate does not return: object status / title / first evidence id, entity names, documents
    oids = {_uuid(res.get("object_id")) for res in results.values() if res.get("object_id")}
    objs = {}
    if oids:
        for oid, status, title, ev_id in s.execute(text("""
                SELECT o.id, o.status, o.title, (SELECT e.id FROM object_evidence e WHERE e.information_object_id = o.id
                                                 ORDER BY e.created_at, e.id LIMIT 1)
                FROM information_objects o WHERE o.id = ANY(:ids)"""), {"ids": list(oids)}):
            objs[oid] = (status, title, ev_id)
    eids = [r.id for r in results if r.kind == "entity"]
    ents = {}
    if eids:
        for eid, ident, name, vid in s.execute(text("SELECT id, canonical_identifier, canonical_name, "
                                                    "document_version_id FROM entities WHERE id = ANY(:ids)"),
                                               {"ids": eids}):
            ents[eid] = (ident, name, vid)
    vids = {_uuid(res.get("document_version_id")) for res in results.values() if res.get("document_version_id")}
    vids |= {e[2] for e in ents.values() if e[2]}
    docs = {}
    if vids:
        for vid, did, title, fname in s.execute(text("""
                SELECT v.id, d.id, d.title, d.filename FROM document_versions v JOIN documents d ON d.id = v.document_id
                WHERE v.id = ANY(:ids)"""), {"ids": list(vids)}):
            docs[vid] = (did, title or fname)

    out = []
    for ref in refs:
        res = results.get(ref)
        if res is None:
            continue
        out.append(_candidate(ref, res, objs, ents, docs))
    return out


def _candidate(ref: EvidenceRef, res: dict, objs: dict, ents: dict, docs: dict) -> Candidate:
    ev = res.get("evidence") or {}
    page_id = ev.get("page_id")
    region = ev.get("region") or {}
    vid = res.get("document_version_id")
    if vid is None and ref.kind == "entity" and ents.get(ref.id, (None, None, None))[2]:
        vid = str(ents[ref.id][2])
    did, dtitle = docs.get(_uuid(vid), (None, None)) if vid else (None, None)
    path = res.get("section_path") or []
    dnode = _doc_node(path, res.get("toc_node"))
    oid = _uuid(res.get("object_id"))
    ostatus, otitle, ev_id = objs.get(oid, (None, None, None)) if oid else (None, None, None)
    missing: list[str] = []
    extra: dict = {"object_id": res.get("object_id"), "entity_id": res.get("entity_id"),
                   "table_row_id": res.get("table_row_id"), "view": res.get("view"), "toc_node": res.get("toc_node"),
                   "section": res.get("section"), "evidence_type": ev.get("evidence_type")}
    if ref.kind == "toc_node":
        # the stored bbox of a TOC entry lies on the TOC listing page, not on the document's first page
        bbox = None
        extra["toc_entry"] = {"toc_page_number": ev.get("toc_page_number"), "bbox": ev.get("bbox_normalized"),
                              "start_page": ev.get("start_page"), "end_page": ev.get("end_page")}
        title = (res.get("toc_node") or {}).get("title")
        status, evidence_ref = "observed", None
    elif ref.kind == "page":
        bbox, title, status = None, res.get("printed_label") or f"Page {res.get('page_number')}", "observed"
        evidence_ref = ev.get("image_uri")
    elif ref.kind == "region":
        bbox = res.get("bbox")
        title = (res.get("view") or {}).get("label") or region.get("label") or region.get("type")
        status, evidence_ref = "observed", ev.get("crop_uri")
    elif ref.kind == "entity":
        ident, name, _ = ents.get(ref.id, (None, None, None))
        bbox, title, status = res.get("bbox"), ident or name, "normalized"
        evidence_ref = str(ev_id) if ev_id else None
        extra["occurrence_object_id"] = res.get("object_id")
    else:  # object / row / table
        bbox, title, status = res.get("bbox"), otitle, _status(ostatus)
        evidence_ref = str(ev_id) if ev_id else None
        if ev_id is None:
            missing.append("object_evidence")
    if page_id is None:
        missing.append("page")
    if bbox is None and ref.kind not in ("page", "toc_node"):
        missing.append("bbox")
    if ref.kind == "page":
        url = image_url(page_id)
    else:
        url = crop_url(page_id, bbox) or image_url(page_id)
    region_id = res.get("region_id") or region.get("id")
    return Candidate(
        ref=ref, document_id=str(did) if did else None, document_version_id=str(vid) if vid else "",
        doc_number=(dnode or {}).get("doc_number"), document_title=(dnode or {}).get("title") or dtitle,
        page_id=page_id, page_number=res.get("page_number"), pack_page_number=res.get("pack_page_number"),
        printed_label=res.get("printed_label"), region_id=str(region_id) if region_id else None, bbox=bbox,
        section_path=_path_strings(path), object_type=res.get("object_type"), title=title,
        text=res.get("text") or "", evidence_ref=evidence_ref, status=status,
        uncertain=bool(res.get("uncertain")) or status == "needs_review", image_url=url, missing=missing,
        extra={k: v for k, v in extra.items() if v is not None}, result=res)
