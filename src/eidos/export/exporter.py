"""`eidos export VERSION --out DIR`: the engine's required outputs for one document version.

    document_manifest.json      document, version, checksums, page count, printed-label range, profile, files
    toc_hierarchy.json          TOC nodes (exact titles / doc numbers, parent, span, method, verification, membership)
    page_manifest.jsonl         one record per physical page with processing and coverage state
    extraction_records.jsonl    every object: observed / normalised type, raw / normalised text, bbox, source, run
    nodes.jsonl                 every node of every kind with the common node fields
    edges.jsonl                 graph_edges_all rows (stored + FK-implied structural edges) with evidence refs
    evidence_ledger.jsonl       object_evidence + graph_edge_evidence + relationship_evidence
    coverage_report.json        page_coverage roll-up: states, metric distributions, failures, low confidence, review
    graph_validation_report.json  schema errors, dangling edges, kind violations, orphans, identity conflicts
    review_queue.jsonl          open review items
    graph.cypher                (optional) idempotent MERGE script for Neo4j

Streaming: every row-oriented file is read through a server-side cursor (stream_results + yield_per) and written
line by line; reports are SQL aggregates. A 10K-page pack never sits in memory. Output is deterministic: rows
are ordered by stable keys, JSON keys are sorted and no timestamps of the export itself are written, so two runs
over the same data produce identical bytes.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from eidos.db.session import get_engine, session_scope
from eidos.export import schemas
from eidos.export.cypher import CypherWriter
from eidos.graph.api import NODE_KINDS
from eidos.ids import stable_id

log = logging.getLogger(__name__)

SEVERITY_ORDER = "CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END"
STATES = ("complete", "partial", "failed", "skipped")


# ---------------------------------------------------------------------------------------------- helpers
def _default(v: Any) -> Any:
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (set, frozenset)):
        return sorted(v)
    return str(v)


def dumps(obj: Any, indent: int | None = None) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=_default, indent=indent,
                      separators=None if indent else (",", ":"))


def _s(v: Any) -> str | None:
    return None if v is None else str(v)


def _plain(v: Any) -> Any:
    """JSON round trip: UUIDs / datetimes -> str (what the schema validates)."""
    return json.loads(dumps(v))


class JsonlWriter:
    """Line-by-line JSONL writer; validates the first `sample` records against the file's JSON Schema."""

    def __init__(self, path: Path, schema_name: str | None, sample: int):
        self.path = path
        self.f = path.open("w", encoding="utf-8")
        self.schema = schema_name
        self.sample = sample
        self.count = 0
        self.validated = 0
        self.errors: list[dict] = []
        self.n_errors = 0

    def write(self, rec: dict) -> None:
        line = dumps(rec)
        self.f.write(line + "\n")
        if self.schema and self.validated < self.sample:
            self.validated += 1
            errs = schemas.errors(self.schema, json.loads(line))
            if errs:
                self.n_errors += 1
                if len(self.errors) < 20:
                    self.errors.append({"line": self.count + 1, "errors": errs})
        self.count += 1

    def close(self) -> None:
        self.f.close()

    def summary(self) -> dict:
        return {"records": self.count, "schema": f"{self.schema}.schema.json" if self.schema else None,
                "validated": self.validated, "schema_errors": self.n_errors}


def _stream(conn: Connection, sql: str, params: dict, batch: int) -> Iterator[dict]:
    """Server-side cursor: rows arrive in batches of `batch`, never all at once."""
    res = conn.execution_options(stream_results=True, yield_per=batch).execute(text(sql), params)
    try:
        for row in res.mappings():
            yield dict(row)
    finally:
        res.close()


def _all(conn: Connection, sql: str, params: dict) -> list[dict]:
    return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _settings(version_id: uuid.UUID, overrides: dict | None) -> dict:
    from eidos.index.config import area_settings

    with session_scope() as s:
        return area_settings("export", s, version_id=version_id, overrides=overrides)


def _edge_types() -> dict[str, dict]:
    from eidos.graph import edge_types

    try:
        with session_scope() as s:
            return dict(edge_types(s))
    except Exception as e:  # noqa: BLE001 - the report says the taxonomy is missing instead of failing
        log.warning("edge taxonomy unavailable: %s", e)
        return {}


# ---------------------------------------------------------------------------------------------- statuses
def _status_object(r: dict) -> str:
    if r.get("verification_status") == "rejected":
        return "rejected"
    st = r.get("status") or "observed"
    return st if st in ("observed", "normalized", "inferred", "needs_review", "rejected") else "observed"


def _status_toc(r: dict) -> str:
    vs = r.get("verification_status")
    if vs == "rejected":
        return "rejected"
    if vs == "needs_review":
        return "needs_review"
    return "inferred" if r.get("source") in ("derived", "headings", "nested_toc_inferred") else "observed"


def _status_generic(st: str | None) -> str:
    return {"needs_review": "needs_review", "rejected": "rejected", "candidate": "inferred", "ambiguous": "needs_review",
            "unresolved": "observed", "resolved": "normalized", "confirmed": "normalized",
            "open": "needs_review"}.get(st or "", "observed")


# ---------------------------------------------------------------------------------------------- nodes
def _node(kind: str, nid, *, typ: str | None, doc, ver, status: str, conf=None, refs=None, attrs=None,
          sv: str) -> dict:
    return {"id": str(nid), "kind": kind, "type": typ or kind, "document_id": _s(doc), "document_version_id": _s(ver),
            "source_refs": _plain(refs or []), "schema_version": sv, "status": status,
            "confidence": float(conf) if conf is not None else None, "attributes": _plain(attrs or {})}


def _ref(page_id=None, page_number=None, bbox=None, source_ref=None, region_id=None) -> dict:
    d = {"page_id": _s(page_id), "page_number": page_number, "bbox": bbox, "source_ref": source_ref,
         "region_id": _s(region_id)}
    return {k: v for k, v in d.items() if v is not None}


ENTITY_SCOPE = """
    ents AS (
      SELECT id FROM entities WHERE document_version_id = :v
      UNION SELECT oe.entity_id FROM object_entities oe JOIN information_objects o ON o.id = oe.information_object_id
            WHERE o.document_version_id = :v
      UNION SELECT source_entity_id FROM relationships WHERE document_version_id = :v
      UNION SELECT target_entity_id FROM relationships WHERE document_version_id = :v
      UNION SELECT src_id FROM graph_edges WHERE document_version_id = :v AND src_kind = 'entity'
      UNION SELECT tgt_id FROM graph_edges WHERE document_version_id = :v AND tgt_kind = 'entity')"""


def iter_nodes(conn: Connection, v: uuid.UUID, doc_id, cfg: dict) -> Iterator[dict]:
    sv, b, p = cfg["schema_version"], int(cfg["batch_size"]), {"v": v}
    for r in _stream(conn, """SELECT v.*, d.filename, d.checksum_sha256, pp.profile_key FROM document_versions v
                              JOIN documents d ON d.id = v.document_id
                              LEFT JOIN processing_profiles pp ON pp.id = v.processing_profile_id
                              WHERE v.id = :v""", p, b):
        yield _node("document_version", r["id"], typ="document_version", doc=r["document_id"], ver=r["id"],
                    status="observed", attrs={"version_label": r["version_label"], "revision": r["revision"],
                                              "checksum": r["checksum"], "source_uri": r["source_uri"],
                                              "page_offset": r["page_offset"], "filename": r["filename"],
                                              "profile": r["profile_key"], "status": r["status"]}, sv=sv)
    for r in _stream(conn, "SELECT * FROM toc_nodes WHERE document_version_id = :v ORDER BY depth, order_index, id",
                     p, b):
        refs = [_ref(page_number=r["toc_page_number"], bbox=r["toc_bbox_normalized"])] if r["toc_page_number"] else []
        yield _node("toc_node", r["id"], typ=r["node_type"], doc=doc_id, ver=v, status=_status_toc(r),
                    conf=r["confidence"], refs=refs, sv=sv, attrs={
                        "title": r["title"], "doc_number": r["doc_number"], "revision": r["revision"],
                        "doc_kind": r["doc_kind"], "discipline": r["discipline"], "parent_id": r["parent_id"],
                        "depth": r["depth"], "start_page": r["start_page"], "end_page": r["end_page"],
                        "pack_start_page": r["pack_start_page"], "pack_end_page": r["pack_end_page"],
                        "in_file": r["in_file"], "source": r["source"],
                        "verification_status": r["verification_status"]})
    for r in _stream(conn, """SELECT p.*, v.page_offset FROM pages p JOIN document_versions v
                              ON v.id = p.document_version_id WHERE p.document_version_id = :v
                              ORDER BY p.page_number""", p, b):
        yield _node("page", r["id"], typ="page", doc=r["document_id"], ver=v, status="observed",
                    refs=[_ref(r["id"], r["page_number"])], sv=sv, attrs={
                        "page_number": r["page_number"], "printed_label": r["printed_label"],
                        "pack_page_number": r["pack_page_number"] or (r["page_offset"] or 0) + r["page_number"],
                        "width": r["width"], "height": r["height"], "rotation": r["rotation"],
                        "page_family": r["page_family"], "text_layer": r["text_layer"], "image_uri": r["image_uri"],
                        "processing_status": r["processing_status"]})
    for r in _stream(conn, """SELECT r.*, p.page_number FROM regions r JOIN pages p ON p.id = r.page_id
                              WHERE r.document_version_id = :v ORDER BY p.page_number, r.id""", p, b):
        yield _node("region", r["id"], typ=r["region_type"], doc=doc_id, ver=v,
                    status="inferred" if str(r["detector"] or "").startswith(("vlm", "llm")) else "observed",
                    conf=r["confidence"], refs=[_ref(r["page_id"], r["page_number"], r["bbox_normalized"])], sv=sv,
                    attrs={"region_subtype": r["region_subtype"], "label": r["label"], "detector": r["detector"],
                           "parent_region_id": r["parent_region_id"], "route": r["route"], "crop_uri": r["crop_uri"],
                           "is_boilerplate": r["is_boilerplate"], "reading_order": r["reading_order"]})
    for r in _stream(conn, """SELECT o.*, p.page_number FROM information_objects o JOIN pages p ON p.id = o.page_id
                              WHERE o.document_version_id = :v ORDER BY p.page_number, o.id""", p, b):
        yield _node("object", r["id"], typ=r["normalized_type"] or r["object_type"], doc=r["document_id"], ver=v,
                    status=_status_object(r), conf=r["confidence"],
                    refs=[_ref(r["page_id"], r["page_number"], r["bbox_normalized"], r["source_ref"], r["region_id"])],
                    sv=sv, attrs={"object_type": r["object_type"], "observed_type": r["observed_type"],
                                  "object_subtype": r["object_subtype"], "title": r["title"],
                                  "text": r["content_text"], "extraction_method": r["extraction_method"],
                                  "verification_status": r["verification_status"]})
    for r in _stream(conn, """SELECT x.*, p.page_number FROM extracted_tables x
                              JOIN information_objects o ON o.id = x.information_object_id
                              JOIN pages p ON p.id = x.page_id WHERE o.document_version_id = :v
                              ORDER BY p.page_number, x.id""", p, b):
        yield _node("table", r["id"], typ="table_fragment" if r["table_group_id"] else "table", doc=doc_id, ver=v,
                    status="observed", refs=[_ref(r["page_id"], r["page_number"], region_id=r["region_id"])], sv=sv,
                    attrs={"title": r["title"], "n_rows": r["n_rows"], "n_cols": r["n_cols"],
                           "table_group_id": r["table_group_id"], "fragment_index": r["fragment_index"],
                           "repeated_header": r["repeated_header"], "information_object_id": r["information_object_id"]})
    for r in _stream(conn, "SELECT * FROM table_groups WHERE document_version_id = :v ORDER BY first_page, id", p, b):
        yield _node("table_group", r["id"], typ=r["table_kind"] or "table_group", doc=doc_id, ver=v,
                    status=_status_generic(r["status"]), conf=r["confidence"], sv=sv,
                    attrs={"title": r["title"], "n_fragments": r["n_fragments"], "first_page": r["first_page"],
                           "last_page": r["last_page"], "method": r["method"], "status": r["status"]})
    for r in _stream(conn, """SELECT r.id, r.table_id, r.row_index, r.row_type, r.row_data, r.normalized_bbox,
                                     x.page_id, p.page_number
                              FROM table_rows r JOIN extracted_tables x ON x.id = r.table_id
                              JOIN information_objects o ON o.id = x.information_object_id
                              JOIN pages p ON p.id = x.page_id WHERE o.document_version_id = :v
                              ORDER BY p.page_number, r.table_id, r.row_index, r.id""", p, b):
        yield _node("row", r["id"], typ=r["row_type"] or "row", doc=doc_id, ver=v, status="observed",
                    refs=[_ref(r["page_id"], r["page_number"], r["normalized_bbox"])], sv=sv,
                    attrs={"table_id": r["table_id"], "row_index": r["row_index"], "row_data": r["row_data"]})
    if cfg.get("include_cells", True):
        for r in _stream(conn, """SELECT c.*, x.page_id, p.page_number FROM table_cells c
                                  JOIN extracted_tables x ON x.id = c.table_id
                                  JOIN information_objects o ON o.id = x.information_object_id
                                  JOIN pages p ON p.id = x.page_id WHERE o.document_version_id = :v
                                  ORDER BY p.page_number, c.table_id, c.row_index, c.column_index, c.id""", p, b):
            yield _node("cell", r["id"], typ=r["cell_type"] or "cell", doc=doc_id, ver=v,
                        status="normalized" if r["value_normalized"] else "observed",
                        refs=[_ref(r["page_id"], r["page_number"], r["bbox_normalized"])], sv=sv,
                        attrs={"row_id": r["table_row_id"], "table_id": r["table_id"], "row_index": r["row_index"],
                               "column_index": r["column_index"], "row_span": r["row_span"],
                               "col_span": r["col_span"], "header_path": r["header_path"],
                               "value_raw": r["value_raw"], "value_normalized": r["value_normalized"],
                               "unit": r["unit"]})
    for r in _stream(conn, """SELECT f.*, o.page_id, p.page_number FROM formulas f
                              JOIN information_objects o ON o.id = f.information_object_id
                              JOIN pages p ON p.id = o.page_id WHERE o.document_version_id = :v
                              ORDER BY p.page_number, f.id""", p, b):
        yield _node("formula", r["id"], typ="formula", doc=doc_id, ver=v, status="observed",
                    refs=[_ref(r["page_id"], r["page_number"])], sv=sv,
                    attrs={"formula_text": r["formula_text"], "normalized_formula": r["normalized_formula"],
                           "variables": r["variables"], "units": r["units"],
                           "information_object_id": r["information_object_id"]})
    for r in _stream(conn, f"WITH {ENTITY_SCOPE} SELECT e.* FROM entities e JOIN ents ON ents.id = e.id "
                           "ORDER BY e.entity_type, e.canonical_identifier NULLS LAST, e.id", p, b):
        yield _node("entity", r["id"], typ=r["entity_type"], doc=doc_id, ver=r["document_version_id"],
                    status=_status_generic(r["resolution_status"]), sv=sv,
                    attrs={"canonical_name": r["canonical_name"], "canonical_identifier": r["canonical_identifier"],
                           "entity_subtype": r["entity_subtype"], "discipline": r["discipline"],
                           "description": r["description"], "attributes": r["attributes"],
                           "occurrence_count": r["occurrence_count"], "resolution_status": r["resolution_status"]})
    for r in _stream(conn, """SELECT d.*, p.page_number FROM document_references d JOIN pages p ON p.id = d.source_page_id
                              WHERE p.document_version_id = :v ORDER BY p.page_number, d.id""", p, b):
        yield _node("reference", r["id"], typ=r["reference_type"], doc=doc_id, ver=v,
                    status=_status_generic(r["resolution_status"]),
                    refs=[_ref(r["source_page_id"], r["page_number"], r["bbox_normalized"])], sv=sv,
                    attrs={"referenced_identifier": r["referenced_identifier"],
                           "referenced_toc_node_id": r["referenced_toc_node_id"],
                           "source_information_object_id": r["source_information_object_id"],
                           "resolution_status": r["resolution_status"],
                           "resolution_candidates": r["resolution_candidates"]})
    for r in _stream(conn, """SELECT id, page_id, region_id, stage, provider, model_name, model_version, status,
                                     raw_output_uri, metrics, started_at, completed_at
                              FROM extraction_runs WHERE document_version_id = :v ORDER BY stage, id""", p, b):
        yield _node("run", r["id"], typ=r["stage"], doc=doc_id, ver=v, status="observed",
                    refs=[_ref(r["page_id"], region_id=r["region_id"])] if r["page_id"] else [], sv=sv,
                    attrs={"stage": r["stage"], "provider": r["provider"], "model_name": r["model_name"],
                           "model_version": r["model_version"], "status": r["status"],
                           "raw_output_uri": r["raw_output_uri"], "metrics": r["metrics"],
                           "started_at": r["started_at"], "completed_at": r["completed_at"]})
    for r in _stream(conn, """SELECT c.*, p.page_number FROM page_coverage c JOIN pages p ON p.id = c.page_id
                              WHERE c.document_version_id = :v ORDER BY p.page_number, c.stage, c.id""", p, b):
        yield _node("coverage", r["id"], typ=r["stage"], doc=doc_id, ver=v, status="observed",
                    refs=[_ref(r["page_id"], r["page_number"])], sv=sv,
                    attrs={"stage": r["stage"], "state": r["state"], "expected_kinds": r["expected_kinds"],
                           "detected_counts": r["detected_counts"], "metrics": r["metrics"], "gaps": r["gaps"],
                           "review_count": r["review_count"]})
    for r in _stream(conn, """SELECT r.*, p.page_number FROM review_items r LEFT JOIN pages p ON p.id = r.page_id
                              WHERE r.document_version_id = :v ORDER BY r.issue_type, r.id""", p, b):
        yield _node("review", r["id"], typ=r["issue_type"], doc=doc_id, ver=v, status=_status_generic(r["state"]),
                    refs=[_ref(r["page_id"], r["page_number"])] if r["page_id"] else [], sv=sv,
                    attrs={"severity": r["severity"], "state": r["state"], "target_kind": r["target_kind"],
                           "target_id": r["target_id"], "summary": r["summary"], "stage": r["stage"],
                           "resolution": r["resolution"]})


# ---------------------------------------------------------------------------------------------- edges
def iter_edges(conn: Connection, v: uuid.UUID, cfg: dict, include_structural: bool) -> Iterator[dict]:
    """graph_edges_all of the version, ordered by id. Two structural rows sharing an id (one object<->entity pair
    with two association types) get a derived relationship_id for the second, so ids stay unique."""
    origin = "" if include_structural else " AND a.origin = 'stored'"
    prev = None
    for r in _stream(conn, f"""
            SELECT a.*, g.qualifier, g.stage, g.page_id, g.run_id, g.attributes AS g_attributes, g.also_seen,
                   (SELECT coalesce(array_agg(x.id ORDER BY x.id), '{{}}') FROM graph_edge_evidence x
                     WHERE x.edge_id = a.id) AS ev_edge,
                   (SELECT coalesce(array_agg(x.id ORDER BY x.id), '{{}}') FROM relationship_evidence x
                     WHERE x.relationship_id = a.id) AS ev_rel
            FROM graph_edges_all a LEFT JOIN graph_edges g ON g.id = a.id AND a.origin = 'stored'
            WHERE a.document_version_id = :v{origin}
            ORDER BY a.id, a.rel_type, a.src_id, a.tgt_id""", {"v": v}, int(cfg["batch_size"])):
        rid = r["id"]
        dup = rid == prev
        if dup:
            rid = stable_id("edge_export", r["id"], r["rel_type"], r["src_id"], r["tgt_id"])
        prev = r["id"]
        if r["origin"] == "stored":
            attrs = {**(r["g_attributes"] or {}), "qualifier": r["qualifier"], "stage": r["stage"],
                     "page_id": r["page_id"], "run_id": r["run_id"], "also_seen": r["also_seen"] or []}
            attrs = {k: val for k, val in attrs.items() if val not in (None, [])}
        else:
            attrs = {"derived_from": "foreign_key"}
        if dup:
            attrs["duplicate_of"] = str(r["id"])
        yield {"relationship_id": str(rid), "relationship_type": r["rel_type"], "source_node_id": str(r["src_id"]),
               "source_kind": r["src_kind"], "target_node_id": str(r["tgt_id"]), "target_kind": r["tgt_kind"],
               "document_version_id": _s(r["document_version_id"]),
               "evidence_refs": [str(x) for x in list(r["ev_edge"] or []) + list(r["ev_rel"] or [])],
               "method": r["method"], "confidence": float(r["confidence"]) if r["confidence"] is not None else None,
               "status": r["status"], "tier": r["tier"], "origin": r["origin"], "schema_version": cfg["schema_version"],
               "attributes": _plain(attrs)}


# ---------------------------------------------------------------------------------------------- rows
def iter_pages(conn: Connection, v: uuid.UUID, cfg: dict) -> Iterator[dict]:
    roll = cfg.get("coverage_stage") or "coverage"
    rank = {"failed": 0, "partial": 1, "skipped": 2, "complete": 3}
    for r in _stream(conn, """
            SELECT p.*, v.page_offset,
                   (SELECT jsonb_object_agg(c.stage, jsonb_build_object('state', c.state, 'metrics', c.metrics,
                                                                        'review_count', c.review_count))
                      FROM page_coverage c WHERE c.page_id = p.id) AS coverage,
                   (SELECT jsonb_agg(jsonb_build_object('toc_node_id', ps.toc_node_id, 'role', ps.role,
                                                        'method', ps.method) ORDER BY ps.role, ps.toc_node_id)
                      FROM page_sections ps WHERE ps.page_id = p.id) AS sections,
                   (SELECT count(*) FROM information_objects o WHERE o.page_id = p.id) AS n_objects,
                   (SELECT count(*) FROM regions g WHERE g.page_id = p.id) AS n_regions
            FROM pages p JOIN document_versions v ON v.id = p.document_version_id
            WHERE p.document_version_id = :v ORDER BY p.page_number""", {"v": v}, int(cfg["batch_size"])):
        cov = r["coverage"] or {}
        if roll in cov:
            state = cov[roll].get("state")
        elif cov:
            state = min((c.get("state") for c in cov.values()), key=lambda s: rank.get(s, 3))
        else:
            state = "missing"
        yield {"page_id": str(r["id"]), "document_version_id": str(r["document_version_id"]),
               "page_index": r["page_number"], "pdf_page_index": r["pdf_page_index"],
               "printed_label": r["printed_label"],
               "pack_page_number": r["pack_page_number"] or (r["page_offset"] or 0) + r["page_number"],
               "width": r["width"], "height": r["height"], "rotation": r["rotation"], "dpi": r["dpi"],
               "page_family": r["page_family"], "text_layer": r["text_layer"], "is_scanned": r["is_scanned"],
               "render_uri": r["image_uri"], "thumb_uri": r["thumb_uri"], "processing_status": r["processing_status"],
               "stage_status": r["stage_status"] or {}, "toc_node_id": _s(r["toc_node_id"]),
               "sections": _plain(r["sections"] or []), "coverage_state": state if state in rank else "missing",
               "coverage": _plain(cov), "n_objects": int(r["n_objects"]), "n_regions": int(r["n_regions"])}


def iter_objects(conn: Connection, v: uuid.UUID, cfg: dict) -> Iterator[dict]:
    for r in _stream(conn, """
            SELECT o.*, p.page_number, x.stage AS run_stage, x.provider AS run_provider,
                   x.model_name AS run_model, x.status AS run_status
            FROM information_objects o JOIN pages p ON p.id = o.page_id
            LEFT JOIN extraction_runs x ON x.id = o.extraction_run_id
            WHERE o.document_version_id = :v ORDER BY p.page_number, o.id""", {"v": v}, int(cfg["batch_size"])):
        run = ({"run_id": str(r["extraction_run_id"]), "stage": r["run_stage"], "provider": r["run_provider"],
                "model_name": r["run_model"], "status": r["run_status"]} if r["extraction_run_id"] else None)
        yield {"object_id": str(r["id"]), "document_id": str(r["document_id"]),
               "document_version_id": str(r["document_version_id"]), "page_id": str(r["page_id"]),
               "page_index": r["page_number"], "region_id": _s(r["region_id"]), "toc_node_id": _s(r["toc_node_id"]),
               "parent_object_id": _s(r["parent_object_id"]), "object_type": r["object_type"],
               "observed_type": r["observed_type"], "normalized_type": r["normalized_type"],
               "object_subtype": r["object_subtype"], "type_candidates": _plain(r["type_candidates"] or []),
               "taxonomy_version": r["taxonomy_version"], "status": r["status"] or "observed", "title": r["title"],
               "raw_text": r["content_text"], "normalized_text": r["normalized_text"],
               "structured_content": _plain(r["structured_content"] or {}), "bbox_normalized": r["bbox_normalized"],
               "bbox_source": _plain(r["bbox_source"] or {}), "source_ref": r["source_ref"],
               "method": r["extraction_method"], "run": run, "confidence": r["confidence"],
               "verification_status": r["verification_status"], "evidence_completeness": r["evidence_completeness"]}


def iter_evidence(conn: Connection, v: uuid.UUID, cfg: dict) -> Iterator[dict]:
    b, p = int(cfg["batch_size"]), {"v": v}
    for r in _stream(conn, """SELECT e.*, p.page_number FROM object_evidence e JOIN pages p ON p.id = e.page_id
                              WHERE e.document_version_id = :v ORDER BY p.page_number, e.id""", p, b):
        yield {"evidence_id": str(r["id"]), "ledger": "object_evidence",
               "target": {"kind": "object", "id": str(r["information_object_id"])}, "page_id": str(r["page_id"]),
               "page_index": r["page_number"], "region_id": _s(r["region_id"]), "evidence_type": r["evidence_type"],
               "bbox_normalized": r["bbox_normalized"], "bbox_source": _plain(r["bbox_source"] or {}),
               "source_text": r["source_text"], "asset_uri": r["source_asset_uri"], "crop_uri": r["source_crop_uri"],
               "method": r["extraction_method"], "confidence": r["confidence"], "rule": None,
               "object_evidence_id": None, "metadata": _plain(r["metadata"] or {})}
    for r in _stream(conn, """SELECT x.*, g.method, g.confidence, p.page_number FROM graph_edge_evidence x
                              JOIN graph_edges g ON g.id = x.edge_id LEFT JOIN pages p ON p.id = x.page_id
                              WHERE g.document_version_id = :v ORDER BY x.edge_id, x.id""", p, b):
        yield {"evidence_id": str(r["id"]), "ledger": "graph_edge_evidence",
               "target": {"kind": "edge", "id": str(r["edge_id"])}, "page_id": _s(r["page_id"]),
               "page_index": r["page_number"], "region_id": _s(r["region_id"]), "evidence_type": r["evidence_type"],
               "bbox_normalized": r["bbox_normalized"], "bbox_source": None, "source_text": r["source_text"],
               "asset_uri": None, "crop_uri": r["source_crop_uri"], "method": r["method"],
               "confidence": r["confidence"], "rule": r["rule"], "object_evidence_id": _s(r["object_evidence_id"]),
               "metadata": _plain(r["metadata"] or {})}
    for r in _stream(conn, """SELECT x.*, rel.extraction_method, p.page_number FROM relationship_evidence x
                              JOIN relationships rel ON rel.id = x.relationship_id LEFT JOIN pages p ON p.id = x.page_id
                              WHERE rel.document_version_id = :v ORDER BY x.relationship_id, x.id""", p, b):
        yield {"evidence_id": str(r["id"]), "ledger": "relationship_evidence",
               "target": {"kind": "edge", "id": str(r["relationship_id"])}, "page_id": _s(r["page_id"]),
               "page_index": r["page_number"], "region_id": _s(r["region_id"]), "evidence_type": r["evidence_type"],
               "bbox_normalized": r["bbox_normalized"], "bbox_source": _plain(r["bbox_source"] or {}),
               "source_text": r["source_text"], "asset_uri": r["source_asset_uri"], "crop_uri": r["source_crop_uri"],
               "method": r["extraction_method"], "confidence": r["confidence"], "rule": None,
               "object_evidence_id": None, "metadata": _plain(r["metadata"] or {})}


def iter_review(conn: Connection, v: uuid.UUID, cfg: dict) -> Iterator[dict]:
    for r in _stream(conn, f"""SELECT r.*, p.page_number FROM review_items r LEFT JOIN pages p ON p.id = r.page_id
                               WHERE r.document_version_id = :v AND r.state = 'open'
                               ORDER BY {SEVERITY_ORDER}, r.issue_type, r.id""", {"v": v}, int(cfg["batch_size"])):
        yield {"review_id": str(r["id"]), "document_version_id": str(r["document_version_id"]),
               "issue_type": r["issue_type"], "severity": r["severity"], "state": r["state"],
               "target_kind": r["target_kind"], "target_id": str(r["target_id"]), "page_id": _s(r["page_id"]),
               "page_index": r["page_number"], "summary": r["summary"], "details": _plain(r["details"] or {}),
               "stage": r["stage"], "created_at": _s(r["created_at"] and r["created_at"].isoformat()),
               "updated_at": _s(r["updated_at"] and r["updated_at"].isoformat())}


# ---------------------------------------------------------------------------------------------- json docs
def toc_hierarchy(conn: Connection, v: uuid.UUID, cfg: dict) -> dict:
    nodes = _all(conn, "SELECT * FROM toc_nodes WHERE document_version_id = :v ORDER BY depth, order_index, id",
                 {"v": v})
    counts: dict = {}
    for r in _all(conn, """SELECT toc_node_id, role, count(*) AS n FROM page_sections WHERE document_version_id = :v
                           GROUP BY 1, 2""", {"v": v}):
        counts.setdefault(r["toc_node_id"], {})[r["role"]] = int(r["n"])
    children: dict = {}
    for n in nodes:
        children.setdefault(n["parent_id"], []).append(str(n["id"]))
    out = []
    for n in nodes:
        c = counts.get(n["id"], {})
        resolved = n["start_page"] is not None and n["end_page"] is not None
        out.append({
            "id": str(n["id"]), "parent_id": _s(n["parent_id"]), "children": children.get(n["id"], []),
            "node_type": n["node_type"], "depth": n["depth"], "order_index": n["order_index"],
            "title": n["title"], "title_normalized": n["title_normalized"], "doc_number": n["doc_number"],
            "doc_number_normalized": n["doc_number_normalized"], "revision": n["revision"], "doc_kind": n["doc_kind"],
            "discipline": n["discipline"], "section_key": n["section_key"],
            "span": {"start_page": n["start_page"], "end_page": n["end_page"], "pack_start_page": n["pack_start_page"],
                     "pack_end_page": n["pack_end_page"], "in_file": n["in_file"],
                     "status": "resolved" if resolved else ("outside_file" if n["in_file"] is False else "unresolved")},
            "source": n["source"], "method": n["source"],
            "source_evidence": {"toc_page_number": n["toc_page_number"], "bbox": n["toc_bbox_normalized"]},
            "confidence": n["confidence"], "verification_status": n["verification_status"],
            "verification": _plain(n["verification"] or {}),
            "page_sections": {**{k: c.get(k, 0) for k in ("primary", "ancestor", "nested", "derived")},
                              "total": sum(c.values())},
        })
    return {"schema_version": cfg["schema_version"], "version_id": str(v), "n_nodes": len(out),
            "roots": children.get(None, []), "nodes": out}


def document_manifest(conn: Connection, v: uuid.UUID, cfg: dict, files: dict, options: dict) -> dict:
    r = _all(conn, """SELECT v.*, d.filename, d.title AS doc_title, d.document_type, d.checksum_sha256, d.size_bytes,
                             d.total_pages, d.storage_uri, d.mime_type, pp.profile_key, pp.version AS profile_version,
                             pp.id AS profile_id
                      FROM document_versions v JOIN documents d ON d.id = v.document_id
                      LEFT JOIN processing_profiles pp ON pp.id = v.processing_profile_id WHERE v.id = :v""",
             {"v": v})[0]
    pg = _all(conn, """SELECT count(*) AS n, min(page_number) AS first, max(page_number) AS last,
                              min(coalesce(pack_page_number, page_number + :off)) AS pack_first,
                              max(coalesce(pack_page_number, page_number + :off)) AS pack_last,
                              count(printed_label) AS n_labels FROM pages WHERE document_version_id = :v""",
              {"v": v, "off": r["page_offset"] or 0})[0]
    first_lab = _all(conn, """SELECT page_number, printed_label FROM pages WHERE document_version_id = :v
                              AND printed_label IS NOT NULL ORDER BY page_number LIMIT 1""", {"v": v})
    last_lab = _all(conn, """SELECT page_number, printed_label FROM pages WHERE document_version_id = :v
                             AND printed_label IS NOT NULL ORDER BY page_number DESC LIMIT 1""", {"v": v})
    stages = {k: {"ok": (s or {}).get("ok") if isinstance(s, dict) else None,
                  "message": (s or {}).get("message") if isinstance(s, dict) else str(s)}
              for k, s in sorted((r["stage_status"] or {}).items())}
    return {
        "schema_version": cfg["schema_version"],
        "document": {"id": str(r["document_id"]), "filename": r["filename"], "title": r["doc_title"],
                     "document_type": r["document_type"], "checksum_sha256": r["checksum_sha256"],
                     "size_bytes": r["size_bytes"], "total_pages": r["total_pages"], "storage_uri": r["storage_uri"],
                     "mime_type": r["mime_type"]},
        "version": {"id": str(r["id"]), "version_label": r["version_label"], "revision": r["revision"],
                    "checksum": r["checksum"], "source_uri": r["source_uri"], "page_offset": r["page_offset"],
                    "status": r["status"], "stages": stages},
        "profile": ({"id": str(r["profile_id"]), "key": r["profile_key"], "version": r["profile_version"]}
                    if r["profile_id"] else None),
        "page_count": int(pg["n"]),
        "pages": {"first": pg["first"], "last": pg["last"], "pack_first": pg["pack_first"],
                  "pack_last": pg["pack_last"]},
        "printed_labels": {"pages_with_label": int(pg["n_labels"]),
                           "first": ({"page": first_lab[0]["page_number"], "label": first_lab[0]["printed_label"]}
                                     if first_lab else None),
                           "last": ({"page": last_lab[0]["page_number"], "label": last_lab[0]["printed_label"]}
                                    if last_lab else None)},
        "files": files,
        "options": options,
    }


def coverage_report(conn: Connection, v: uuid.UUID, cfg: dict) -> dict:
    p = {"v": v}
    roll = cfg.get("coverage_stage") or "coverage"
    metric = cfg.get("coverage_metric") or "word_coverage"
    max_list, bins = int(cfg.get("max_list", 200)), int(cfg.get("histogram_bins", 10))
    n_pages = conn.execute(text("SELECT count(*) FROM pages WHERE document_version_id = :v"), p).scalar() or 0
    stages: dict = {}
    for r in _all(conn, """SELECT stage, state, count(*) AS n FROM page_coverage WHERE document_version_id = :v
                           GROUP BY 1, 2 ORDER BY 1, 2""", p):
        stages.setdefault(r["stage"], {s: 0 for s in STATES})[r["state"]] = int(r["n"])
    has_roll = roll in stages
    cond = "c.stage = :roll" if has_roll else "TRUE"
    missing = _all(conn, """SELECT p.page_number FROM pages p WHERE p.document_version_id = :v AND NOT EXISTS
                            (SELECT 1 FROM page_coverage c WHERE c.page_id = p.id) ORDER BY p.page_number""", p)
    metrics: dict = {}
    for r in _all(conn, """
            SELECT c.stage, m.key AS metric, count(*) AS n, min((m.value)::text::float) AS min,
                   max((m.value)::text::float) AS max, avg((m.value)::text::float) AS mean,
                   percentile_cont(ARRAY[0.1, 0.5, 0.9]) WITHIN GROUP (ORDER BY (m.value)::text::float) AS pct
            FROM page_coverage c, jsonb_each(c.metrics) m
            WHERE c.document_version_id = :v AND jsonb_typeof(m.value) = 'number'
            GROUP BY 1, 2 ORDER BY 1, 2""", p):
        metrics.setdefault(r["stage"], {})[r["metric"]] = {
            "count": int(r["n"]), "min": r["min"], "max": r["max"], "mean": round(float(r["mean"]), 6),
            "p10": r["pct"][0], "p50": r["pct"][1], "p90": r["pct"][2], "histogram": [0] * bins}
    for r in _all(conn, """
            SELECT c.stage, m.key AS metric,
                   least(width_bucket(least(greatest((m.value)::text::float, 0), 1), 0, 1, :b), :b) AS bucket,
                   count(*) AS n
            FROM page_coverage c, jsonb_each(c.metrics) m
            WHERE c.document_version_id = :v AND jsonb_typeof(m.value) = 'number'
            GROUP BY 1, 2, 3""", {**p, "b": bins}):
        h = metrics.get(r["stage"], {}).get(r["metric"])
        if h is not None and 1 <= r["bucket"] <= bins:
            h["histogram"][r["bucket"] - 1] += int(r["n"])
    for st in metrics.values():
        for h in st.values():
            if h["min"] is not None and (h["min"] < 0 or h["max"] > 1):
                h["histogram"] = None  # not a 0..1 fraction
    failures = _all(conn, f"""SELECT p.page_number, c.stage, c.gaps FROM page_coverage c JOIN pages p ON p.id = c.page_id
                              WHERE c.document_version_id = :v AND c.state = 'failed' AND {cond}
                              ORDER BY p.page_number, c.stage LIMIT :n""", {**p, "roll": roll, "n": max_list})
    skipped = _all(conn, f"""SELECT p.page_number, c.stage FROM page_coverage c JOIN pages p ON p.id = c.page_id
                             WHERE c.document_version_id = :v AND c.state = 'skipped' AND {cond}
                             ORDER BY p.page_number, c.stage LIMIT :n""", {**p, "roll": roll, "n": max_list})
    stage_skips = {r["stage"]: int(r["n"]) for r in _all(conn, """
            SELECT kv.key AS stage, count(*) AS n FROM pages pg, jsonb_each_text(pg.stage_status) kv
            WHERE pg.document_version_id = :v AND kv.value = 'skipped' GROUP BY 1 ORDER BY 1""", p)}
    low = _all(conn, f"""SELECT p.page_number, c.stage, (c.metrics->>:m)::float AS value, c.state
                         FROM page_coverage c JOIN pages p ON p.id = c.page_id
                         WHERE c.document_version_id = :v AND {cond} AND jsonb_typeof(c.metrics->:m) = 'number'
                           AND (c.metrics->>:m)::float < :t
                         ORDER BY value, p.page_number LIMIT :n""",
               {**p, "roll": roll, "m": metric, "t": float(cfg.get("low_coverage", 0.8)), "n": max_list})
    thr = float(cfg.get("low_confidence", 0.5))
    low_conf = {
        "threshold": thr,
        "objects": conn.execute(text("SELECT count(*) FROM information_objects WHERE document_version_id = :v "
                                     "AND confidence < :t"), {**p, "t": thr}).scalar(),
        "regions": conn.execute(text("SELECT count(*) FROM regions WHERE document_version_id = :v "
                                     "AND confidence < :t"), {**p, "t": thr}).scalar(),
        "edges": conn.execute(text("SELECT count(*) FROM graph_edges WHERE document_version_id = :v "
                                   "AND confidence < :t"), {**p, "t": thr}).scalar(),
        "objects_needs_review": conn.execute(text("SELECT count(*) FROM information_objects "
                                                  "WHERE document_version_id = :v AND status = 'needs_review'"),
                                             p).scalar(),
    }
    review: dict = {"by_state": {}, "open_by_issue": {}, "open_by_severity": {}}
    for r in _all(conn, "SELECT state, count(*) AS n FROM review_items WHERE document_version_id = :v GROUP BY 1 "
                        "ORDER BY 1", p):
        review["by_state"][r["state"]] = int(r["n"])
    for r in _all(conn, """SELECT issue_type, severity, count(*) AS n FROM review_items
                           WHERE document_version_id = :v AND state = 'open' GROUP BY 1, 2 ORDER BY 1, 2""", p):
        review["open_by_issue"][r["issue_type"]] = review["open_by_issue"].get(r["issue_type"], 0) + int(r["n"])
        review["open_by_severity"][r["severity"]] = review["open_by_severity"].get(r["severity"], 0) + int(r["n"])
    review["page_review_count"] = int(conn.execute(text(
        f"SELECT coalesce(sum(review_count), 0) FROM page_coverage c WHERE c.document_version_id = :v AND {cond}"),
        {**p, "roll": roll}).scalar() or 0)
    failed_jobs = {r["stage"]: int(r["n"]) for r in _all(conn, """
            WITH latest AS (SELECT DISTINCT ON (coalesce(page_id::text, id::text), stage) stage, status
                            FROM processing_jobs WHERE document_version_id = :v
                            ORDER BY coalesce(page_id::text, id::text), stage, created_at DESC, id)
            SELECT stage, count(*) AS n FROM latest WHERE status = 'failed' GROUP BY 1 ORDER BY 1""", p)}
    page_states = stages.get(roll) if has_roll else None
    return {
        "schema_version": cfg["schema_version"], "version_id": str(v), "pages": int(n_pages),
        "rollup_stage": roll if has_roll else None,
        "page_states": page_states,
        "pages_with_coverage": int(n_pages) - len(missing),
        "pages_without_coverage": {"count": len(missing), "pages": [m["page_number"] for m in missing[:max_list]]},
        "by_stage": stages, "metrics": metrics,
        "failures": {"count": (page_states or {}).get("failed", len(failures)),
                     "pages": [{"page": f["page_number"], "stage": f["stage"], "gaps": _plain(f["gaps"])}
                               for f in failures],
                     "failed_jobs_by_stage": failed_jobs},
        "skipped": {"pages": [{"page": s_["page_number"], "stage": s_["stage"]} for s_ in skipped],
                    "stage_status_skipped": stage_skips},
        "low_coverage": {"metric": metric, "threshold": float(cfg.get("low_coverage", 0.8)),
                         "pages": [{"page": x["page_number"], "stage": x["stage"], "value": x["value"],
                                    "state": x["state"]} for x in low]},
        "low_confidence": low_conf,
        "review": review,
    }


def graph_validation(conn: Connection, v: uuid.UUID, cfg: dict, writers: dict, edge_dupes: int,
                     storage=None) -> dict:
    p = {"v": v}
    max_list = int(cfg.get("max_list", 200))
    dangling: dict = {}
    samples: list[str] = []
    for kind, table in NODE_KINDS.items():
        for end in ("src", "tgt"):
            rows = _all(conn, f"""SELECT e.id FROM graph_edges e WHERE e.document_version_id = :v
                                  AND e.{end}_kind = :k AND NOT EXISTS (SELECT 1 FROM {table} t WHERE t.id = e.{end}_id)
                                  ORDER BY e.id""", {**p, "k": kind})
            if rows:
                dangling[f"{end}:{kind}"] = len(rows)
                samples.extend(str(r["id"]) for r in rows[: max(0, 20 - len(samples))])
    unknown_kind = _all(conn, """SELECT count(*) AS n FROM graph_edges WHERE document_version_id = :v
                                 AND (src_kind <> ALL(:k) OR tgt_kind <> ALL(:k))""", {**p, "k": list(NODE_KINDS)})
    taxonomy = _edge_types()
    violations, unknown_types = [], []
    for r in _all(conn, """SELECT rel_type, src_kind, tgt_kind, count(*) AS n FROM graph_edges
                           WHERE document_version_id = :v GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""", p):
        spec = taxonomy.get(r["rel_type"])
        if spec is None:
            unknown_types.append({"rel_type": r["rel_type"], "count": int(r["n"])})
            continue
        for kind, allowed in ((r["src_kind"], spec.get("src")), (r["tgt_kind"], spec.get("tgt"))):
            if allowed and "*" not in allowed and kind not in allowed:
                violations.append({"rel_type": r["rel_type"], "src_kind": r["src_kind"], "tgt_kind": r["tgt_kind"],
                                   "count": int(r["n"]), "allowed_src": spec.get("src"), "allowed_tgt": spec.get("tgt")})
                break
    no_ev = {r["rel_type"]: int(r["n"]) for r in _all(conn, """
            SELECT e.rel_type, count(*) AS n FROM graph_edges e WHERE e.document_version_id = :v
              AND NOT EXISTS (SELECT 1 FROM graph_edge_evidence x WHERE x.edge_id = e.id) GROUP BY 1 ORDER BY 1""", p)}
    tiers = {f"{r['tier']}/{r['status']}": int(r["n"]) for r in _all(conn, """
            SELECT tier, status, count(*) AS n FROM graph_edges WHERE document_version_id = :v GROUP BY 1, 2
            ORDER BY 1, 2""", p)}
    inferred_confirmed = conn.execute(text("""SELECT count(*) FROM graph_edges WHERE document_version_id = :v
                                              AND method IN ('vlm', 'llm') AND status = 'confirmed'
                                              AND tier <> 'EXTRACTED'"""), p).scalar()
    orphan_objects = _all(conn, """
            SELECT o.id FROM information_objects o JOIN pages pg ON pg.id = o.page_id
            WHERE o.document_version_id = :v AND o.toc_node_id IS NULL AND pg.toc_node_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM page_sections ps WHERE ps.page_id = pg.id) ORDER BY o.id LIMIT :n""",
                          {**p, "n": max_list})
    orphan_entities = _all(conn, """
            SELECT e.id FROM entities e WHERE e.document_version_id = :v
              AND NOT EXISTS (SELECT 1 FROM object_entities oe WHERE oe.entity_id = e.id)
              AND NOT EXISTS (SELECT 1 FROM graph_edges g WHERE g.src_id = e.id OR g.tgt_id = e.id)
              AND NOT EXISTS (SELECT 1 FROM relationships r WHERE r.source_entity_id = e.id OR r.target_entity_id = e.id)
            ORDER BY e.id LIMIT :n""", {**p, "n": max_list})
    pages_without_section = conn.execute(text("""
            SELECT count(*) FROM pages pg WHERE pg.document_version_id = :v AND pg.toc_node_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM page_sections ps WHERE ps.page_id = pg.id)"""), p).scalar()
    unresolved_spans = _all(conn, """SELECT id, title FROM toc_nodes WHERE document_version_id = :v AND in_file
                                     AND node_type IN ('document', 'subsection')
                                     AND (start_page IS NULL OR end_page IS NULL) ORDER BY order_index, id LIMIT :n""",
                            {**p, "n": max_list})
    dup_entities = _all(conn, """
            SELECT e.entity_type, upper(e.canonical_identifier) AS ident, count(*) AS n, array_agg(e.id ORDER BY e.id) AS ids
            FROM entities e WHERE e.document_version_id = :v AND e.canonical_identifier IS NOT NULL
            GROUP BY 1, 2 HAVING count(*) > 1 ORDER BY 1, 2 LIMIT :n""", {**p, "n": max_list})
    dup_docnos = _all(conn, """
            SELECT doc_number_normalized AS doc_number, count(*) AS n, array_agg(id ORDER BY id) AS ids FROM toc_nodes
            WHERE document_version_id = :v AND node_type = 'document' AND doc_number_normalized IS NOT NULL
            GROUP BY 1 HAVING count(*) > 1 ORDER BY 1 LIMIT :n""", {**p, "n": max_list})
    group_mismatch = _all(conn, """
            SELECT g.id, g.n_fragments, count(x.id) AS fragments FROM table_groups g
            LEFT JOIN extracted_tables x ON x.table_group_id = g.id WHERE g.document_version_id = :v
            GROUP BY g.id, g.n_fragments HAVING count(x.id) <> g.n_fragments ORDER BY g.id""", p)
    schema_errors = {name: {"validated": w.validated, "errors": w.n_errors, "samples": w.errors}
                     for name, w in sorted(writers.items()) if w.schema}
    stored_report = None
    try:
        from eidos.storage import get_storage

        st = storage or get_storage()
        key = str(cfg.get("validate_report_key", "versions/{version_id}/reports/validate.json")).format(version_id=v)
        if st.exists(key):
            rep = st.get_json(key)
            stored_report = {"uri": f"file://{key}", "issues": rep.get("issues", []),
                             **{k: rep[k] for k in ("graph", "coverage") if k in rep}}
    except Exception as e:  # noqa: BLE001 - optional input
        stored_report = {"error": str(e)}
    n_schema = sum(x["errors"] for x in schema_errors.values())
    ok = not dangling and not violations and not unknown_types and n_schema == 0 and not edge_dupes
    return {
        "schema_version": cfg["schema_version"], "version_id": str(v), "ok": ok,
        "source": "validate_report+computed" if stored_report and "issues" in stored_report else "computed",
        "schema_errors": schema_errors,
        "dangling_edges": {"count": sum(dangling.values()), "by_end": dangling, "samples": samples},
        "unknown_node_kinds": int(unknown_kind[0]["n"]) if unknown_kind else 0,
        "unsupported_edges": {"unknown_rel_types": unknown_types, "kind_violations": violations},
        "edges_without_evidence": no_ev,
        "observed_vs_inferred": {"tier_status": tiers, "inferred_marked_confirmed": int(inferred_confirmed or 0)},
        "orphan_nodes": {"objects_outside_any_section": [str(r["id"]) for r in orphan_objects],
                         "entities_without_occurrence": [str(r["id"]) for r in orphan_entities],
                         "pages_without_section": int(pages_without_section or 0)},
        "unresolved_toc_spans": [{"id": str(r["id"]), "title": r["title"]} for r in unresolved_spans],
        "identity_conflicts": {
            "duplicate_entities": [{"entity_type": r["entity_type"], "identifier": r["ident"], "count": int(r["n"]),
                                    "ids": [str(x) for x in r["ids"]]} for r in dup_entities],
            "duplicate_doc_numbers": [{"doc_number": r["doc_number"], "count": int(r["n"]),
                                       "ids": [str(x) for x in r["ids"]]} for r in dup_docnos],
            "duplicate_relationship_ids": int(edge_dupes)},
        "table_groups_fragment_mismatch": [{"id": str(r["id"]), "n_fragments": r["n_fragments"],
                                            "fragments": int(r["fragments"])} for r in group_mismatch],
        "validate_report": stored_report,
    }


# ---------------------------------------------------------------------------------------------- main
def export_version(version_id, out_dir, *, cypher: bool = False, include_structural: bool | None = None,
                   overrides: dict | None = None, storage=None) -> dict:
    """Write the required outputs of one version into out_dir. Returns a summary {out_dir, files, ok, ...}."""
    v = version_id if isinstance(version_id, uuid.UUID) else uuid.UUID(str(version_id))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cfg = _settings(v, overrides)
    cfg.setdefault("schema_version", "eidos-export/1")
    cfg.setdefault("batch_size", 2000)
    structural = bool(cfg.get("include_structural", True)) if include_structural is None else bool(include_structural)
    sample = int(cfg.get("schema_sample", 500))
    eng = get_engine()
    with eng.connect() as conn:
        row = conn.execute(text("SELECT document_id FROM document_versions WHERE id = :v"), {"v": v}).first()
        if row is None:
            raise ValueError(f"document version {v} not found")
        doc_id = row[0]
        writers: dict[str, JsonlWriter] = {}

        def run(name: str, rows: Iterator[dict], hook=None) -> JsonlWriter:
            w = JsonlWriter(out / name, schemas.FILE_SCHEMAS.get(name), sample)
            writers[name] = w
            try:
                for rec in rows:
                    w.write(rec)
                    if hook:
                        hook(rec)
            finally:
                w.close()
            return w

        (out / "toc_hierarchy.json").write_text(dumps(toc_hierarchy(conn, v, cfg), indent=1) + "\n", encoding="utf-8")
        run("page_manifest.jsonl", iter_pages(conn, v, cfg))
        run("extraction_records.jsonl", iter_objects(conn, v, cfg))
        cy = None
        cyf = None
        if cypher:
            cyf = (out / "graph.cypher").open("w", encoding="utf-8")
            cy = CypherWriter(cyf, list(NODE_KINDS))
        try:
            run("nodes.jsonl", iter_nodes(conn, v, doc_id, cfg), cy.node if cy else None)
            dupes = {"n": 0}

            def edge_hook(rec):
                if "duplicate_of" in rec["attributes"]:
                    dupes["n"] += 1
                if cy:
                    cy.edge(rec)

            run("edges.jsonl", iter_edges(conn, v, cfg, structural), edge_hook)
        finally:
            if cyf:
                cyf.close()
        run("evidence_ledger.jsonl", iter_evidence(conn, v, cfg))
        run("review_queue.jsonl", iter_review(conn, v, cfg))
        (out / "coverage_report.json").write_text(dumps(coverage_report(conn, v, cfg), indent=1) + "\n",
                                                  encoding="utf-8")
        report = graph_validation(conn, v, cfg, writers, dupes["n"], storage)
        (out / "graph_validation_report.json").write_text(dumps(report, indent=1) + "\n", encoding="utf-8")
        files = {name: w.summary() for name, w in sorted(writers.items())}
        for name in ("toc_hierarchy.json", "coverage_report.json", "graph_validation_report.json"):
            files[name] = {"records": None}
        if cy:
            files["graph.cypher"] = {"records": cy.nodes + cy.edges, "nodes": cy.nodes, "relationships": cy.edges}
        manifest = document_manifest(conn, v, cfg, files, {"include_structural": structural, "cypher": bool(cypher),
                                                           "include_cells": bool(cfg.get("include_cells", True))})
        (out / "document_manifest.json").write_text(dumps(manifest, indent=1) + "\n", encoding="utf-8")
    n_schema = sum(w.n_errors for w in writers.values())
    return {"out_dir": str(out), "version_id": str(v), "files": {**files, "document_manifest.json": {"records": None}},
            "schema_errors": n_schema, "ok": report["ok"], "include_structural": structural,
            "validation": {k: report[k] for k in ("dangling_edges", "unsupported_edges")}}
