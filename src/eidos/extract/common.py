"""Shared persistence helpers for Stage-2 extract stages (docling_extract, drawing_extract, vlm_diagrams ...).

Stable API (other stages import these; signatures only grow with keyword arguments):

    clear_stage_outputs(session, page_ids, stage_name, *, include_runs=True, keep_run_ids=()) -> dict
    add_region(session, page, *, stage, region_type, bbox, detector, ...) -> Region
    add_object(session, page, *, stage, object_type, extraction_method, ...) -> InformationObject
    add_evidence(session, obj, *, bbox=None, source_text=None, ...) -> ObjectEvidence
    add_table(session, obj, cells, *, n_rows, n_cols, ...) -> TableBuild
    load_words(storage, version_id, page_number) -> list[Word]
    page_route(session, page, *, rules=None, toc_node=None) -> str
    route_data(page, toc_node) -> dict
    parse_unit(text, unit_rules) -> dict | None          (unit token in a header -> {unit, quantity, raw})
    parse_value_unit(text, unit_rules) -> dict | None    ("12.5 mm" -> {num, unit, quantity, raw})
    normalize_text(text) -> str
    boilerplate_key(text) -> str / boilerplate_keys(triage) -> set[str]   (match triage.boilerplate_lines)

Idempotency: every Region / InformationObject written through these helpers carries metadata["stage"]; a
re-run of a stage calls clear_stage_outputs() for its pages first (delete-then-insert). Ids are deterministic
(eidos.ids): region/object/evidence/table/row/cell ids derive from page + stage + natural key (type, bbox,
source_ref, text, parent; or an explicit `key=`), so a re-run reproduces the same ids and graph edges that
point at them stay valid. clear_stage_outputs also removes the stage's graph edges and open review items. Evidence, tables
(rows/cells) and formulas hang off the objects and are removed with them. ExtractionRuns of the stage that
of the pages (run.page_id in page_ids, or a multi-page run whose configuration_snapshot["page_ids"] lies
entirely within page_ids) are removed too unless kept.

Coordinates: bbox arguments are normalized top-left {x0,y0,x1,y1} (eidos.geometry); bbox_source keeps the
producer's coordinates + {"coord_system", "page_w", "page_h"}.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from eidos.db.models import (
    ExtractedTable,
    ExtractionRun,
    Formula,
    InformationObject,
    ObjectEvidence,
    Page,
    Region,
    TableCell,
    TableRow,
    TocNode,
)
from eidos.geometry import union, valid
from eidos.ids import bbox_key, reset_session_scopes, session_scope_ids, stable_id, text_key
from eidos.registry import get_ruleset
from eidos.registry.rules import evaluate, evaluate_first
from eidos.storage import FileStorage, keys

FULL_PAGE = {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}
_WS = re.compile(r"\s+")


# ---------------------------------------------------------------------------------------------- text utils
def normalize_text(text: str | None) -> str:
    """Case-folded, whitespace-collapsed text (used for normalized_text / boilerplate matching)."""
    return _WS.sub(" ", (text or "")).strip().casefold()


_DIGITS = re.compile(r"\d")


def boilerplate_key(text: str | None) -> str:
    """Key for matching text against triage.boilerplate_lines (same normalisation as the ingest triage:
    lower-case, digits -> '#', collapsed whitespace), so "Page 3 of 14" matches "Page 4 of 14"."""
    return _WS.sub(" ", _DIGITS.sub("#", (text or "").lower())).strip()


def boilerplate_keys(triage: dict | None) -> set[str]:
    """Boilerplate keys of a page from triage["boilerplate_lines"] (strings or {"text": ...})."""
    out: set[str] = set()
    for x in (triage or {}).get("boilerplate_lines") or []:
        t = x.get("text") if isinstance(x, dict) else x
        if t:
            out.add(boilerplate_key(str(t)))
    return out


def _clean(text: str | None) -> str:
    return _WS.sub(" ", (text or "")).strip()


def _as_number(text: str) -> float | None:
    t = (text or "").strip().replace(",", "")
    try:
        return float(t)
    except ValueError:
        return None


# ---------------------------------------------------------------------------------------------- idempotency
def clear_stage_outputs(session: Session, page_ids: Iterable[uuid.UUID], stage_name: str, *,
                        include_runs: bool = True, keep_run_ids: Iterable[uuid.UUID] = ()) -> dict[str, int]:
    """Delete regions / information objects (+ evidence, tables, rows, cells, formulas) that `stage_name`
    produced on these pages, and (optionally) that stage's ExtractionRuns of these pages (run.page_id in
    page_ids, or a multi-page run whose configuration_snapshot["page_ids"] lies entirely within page_ids).
    Objects on other pages whose parent is removed are kept (parent_object_id set to NULL)."""
    ids = list(page_ids)
    if not ids:
        return {}
    obj_ids = select(InformationObject.id).where(
        InformationObject.page_id.in_(ids), InformationObject.metadata_["stage"].astext == stage_name)
    tbl_ids = select(ExtractedTable.id).where(ExtractedTable.information_object_id.in_(obj_ids))

    def run(stmt) -> int:
        return session.execute(stmt.execution_options(synchronize_session=False)).rowcount

    # objects on OTHER pages (e.g. paragraphs under a heading on a cleared page) must survive: detach them
    run(update(InformationObject).where(InformationObject.parent_object_id.in_(obj_ids),
                                        InformationObject.page_id.notin_(ids)).values(parent_object_id=None))
    counts: dict[str, int] = {
        "cells": run(delete(TableCell).where(TableCell.table_id.in_(tbl_ids))),
        "rows": run(delete(TableRow).where(TableRow.table_id.in_(tbl_ids))),
        "tables": run(delete(ExtractedTable).where(ExtractedTable.id.in_(tbl_ids))),
        "formulas": run(delete(Formula).where(Formula.information_object_id.in_(obj_ids))),
        "evidence": run(delete(ObjectEvidence).where(ObjectEvidence.information_object_id.in_(obj_ids))),
    }
    vids = list(session.scalars(select(Page.document_version_id).where(Page.id.in_(ids)).distinct()))
    from eidos.graph import clear_edges, clear_review_items

    counts["edges"] = sum(clear_edges(session, version_id=v, stage=stage_name, page_ids=ids) for v in vids)
    counts["review_items"] = sum(clear_review_items(session, version_id=v, stage=stage_name, page_ids=ids)
                                 for v in vids)
    counts["objects"] = run(delete(InformationObject).where(
        InformationObject.page_id.in_(ids), InformationObject.metadata_["stage"].astext == stage_name))
    counts["regions"] = run(delete(Region).where(Region.page_id.in_(ids),
                                                 Region.metadata_["stage"].astext == stage_name))
    if include_runs:
        keep = list(keep_run_ids)
        cond = [ExtractionRun.stage == stage_name,
                or_(ExtractionRun.page_id.in_(ids),
                    ExtractionRun.configuration_snapshot["page_ids"].contained_by([str(i) for i in ids]))]
        if keep:
            cond.append(ExtractionRun.id.notin_(keep))
        counts["runs"] = run(delete(ExtractionRun).where(*cond))
    reset_session_scopes(session, ids, stage_name)
    session.expire_all()
    return counts


# ---------------------------------------------------------------------------------------------- toc lookup
def toc_node_of(session: Session, page: Page) -> TocNode | None:
    return session.get(TocNode, page.toc_node_id) if page.toc_node_id else None


# ---------------------------------------------------------------------------------------------- regions
def add_region(session: Session, page: Page, *, stage: str, region_type: str, bbox: dict | None,
               detector: str, bbox_source: dict | None = None, label: str | None = None,
               region_subtype: str | None = None, reading_order: int | None = None,
               is_boilerplate: bool = False, confidence: float | None = None,
               run_id: uuid.UUID | None = None, route: str | None = None,
               parent_region_id: uuid.UUID | None = None, discipline: str | None = None,
               metadata: dict | None = None, key: str | None = None) -> Region:
    """Region on a page. A missing/invalid bbox becomes the full page (metadata.bbox_missing=True).
    Id: deterministic from (page, stage, key) or (page, stage, type, subtype, bbox, label, parent)."""
    meta = {**(metadata or {}), "stage": stage}
    if not valid(bbox):
        meta["bbox_missing"] = True
        bbox = dict(FULL_PAGE)
    scope = session_scope_ids(session, (str(page.id), stage))
    rid = scope.alloc("region", page.id, stage, key) if key else scope.alloc(
        "region", page.id, stage, region_type, region_subtype, bbox_key(bbox), label, parent_region_id)
    if discipline is None:
        node = toc_node_of(session, page)
        discipline = node.discipline if node else None
    r = Region(id=rid, page_id=page.id, document_version_id=page.document_version_id, toc_node_id=page.toc_node_id,
               parent_region_id=parent_region_id, region_type=region_type, region_subtype=region_subtype,
               discipline=discipline, label=label, bbox_source=bbox_source or {}, bbox_normalized=bbox,
               reading_order=reading_order, detector=detector, route=route, confidence=confidence,
               is_boilerplate=is_boilerplate, extraction_run_id=run_id, metadata_=meta)
    session.add(r)
    session.flush()
    return r


# ---------------------------------------------------------------------------------------------- objects
def add_object(session: Session, page: Page, *, stage: str, object_type: str, extraction_method: str,
               content_text: str | None = None, title: str | None = None, object_subtype: str | None = None,
               region: Region | None = None, bbox: dict | None = None, bbox_source: dict | None = None,
               structured: dict | None = None, parent_object_id: uuid.UUID | None = None,
               source_ref: str | None = None, run_id: uuid.UUID | None = None,
               confidence: float | None = None, discipline: str | None = None,
               evidence_completeness: str = "complete", metadata: dict | None = None,
               key: str | None = None, observed_type: str | None = None, status: str | None = None,
               type_candidates: list | None = None) -> InformationObject:
    """InformationObject on a page. Document/version/TOC ids come from the page; discipline from the TOC node
    when not given; bbox defaults to the region's. object_type is the normalized (taxonomy) type;
    observed_type what the producer called it (defaults to object_type). Id: deterministic from (page, stage,
    key) or (page, stage, type, subtype, source_ref|bbox, text, parent)."""
    if discipline is None:
        node = toc_node_of(session, page)
        discipline = node.discipline if node else None
    if bbox is None and region is not None and not (region.metadata_ or {}).get("bbox_missing"):
        bbox = region.bbox_normalized
    scope = session_scope_ids(session, (str(page.id), stage))
    oid = scope.alloc("object", page.id, stage, key) if key else scope.alloc(
        "object", page.id, stage, object_type, object_subtype, source_ref or bbox_key(bbox),
        text_key(content_text or title), parent_object_id)
    o = InformationObject(
        id=oid, document_id=page.document_id, document_version_id=page.document_version_id, page_id=page.id,
        region_id=region.id if region is not None else None, toc_node_id=page.toc_node_id,
        parent_object_id=parent_object_id, object_type=object_type, object_subtype=object_subtype,
        discipline=discipline, title=title, content_text=content_text,
        normalized_text=normalize_text(content_text or title) or None, structured_content=structured or {},
        bbox_source=bbox_source or {}, bbox_normalized=bbox if valid(bbox) else None, source_ref=source_ref,
        extraction_method=extraction_method, extraction_run_id=run_id, confidence=confidence,
        evidence_completeness=evidence_completeness, metadata_={**(metadata or {}), "stage": stage},
        observed_type=observed_type or object_type, normalized_type=object_type,
        type_candidates=type_candidates or [], status=status or "observed",
    )
    session.add(o)
    session.flush()
    return o


def add_evidence(session: Session, obj: InformationObject, *, evidence_type: str = "bbox",
                 bbox: dict | None = None, bbox_source: dict | None = None, source_text: str | None = None,
                 extraction_method: str | None = None, source_asset_uri: str | None = None,
                 source_crop_uri: str | None = None, confidence: float | None = None,
                 metadata: dict | None = None) -> ObjectEvidence:
    """Evidence row for an object (defaults: the object's bbox, region, method, confidence)."""
    if bbox is None:
        bbox = obj.bbox_normalized
    scope = session_scope_ids(session, ("evidence", str(obj.id)))
    eid = scope.alloc("evidence", obj.id, evidence_type, bbox_key(bbox), text_key(source_text), source_crop_uri)
    e = ObjectEvidence(
        id=eid, information_object_id=obj.id, document_id=obj.document_id, document_version_id=obj.document_version_id,
        page_id=obj.page_id, region_id=obj.region_id, evidence_type=evidence_type,
        bbox_source=bbox_source if bbox_source is not None else (obj.bbox_source or {}),
        bbox_normalized=bbox if valid(bbox) else None, source_text=source_text,
        source_asset_uri=source_asset_uri, source_crop_uri=source_crop_uri,
        extraction_method=extraction_method or obj.extraction_method,
        confidence=confidence if confidence is not None else obj.confidence, metadata_=metadata or {},
    )
    session.add(e)
    session.flush()
    return e


# ---------------------------------------------------------------------------------------------- units
def _unit_rules(rules: list[dict], phase: str) -> list[dict]:
    return [r for r in rules if (r.get("then") or {}).get("phase") == phase]


def normalize_unit(raw: str, unit_rules: list[dict]) -> dict | None:
    token = (raw or "").strip().lower().rstrip(".").strip()
    if not token:
        return None
    hit = evaluate_first(_unit_rules(unit_rules, "normalize"), {"unit_raw": token})
    if not hit:
        return None
    return {"unit": hit.get("unit"), "quantity": hit.get("quantity"), "raw": raw.strip()}


def parse_unit(text: str | None, unit_rules: list[dict]) -> dict | None:
    """Unit token in a column header, e.g. "Thickness (mm)" -> {unit: mm, quantity: length, raw: mm}.
    Every phase=extract rule that matches is tried in priority order; the first token that normalizes wins."""
    if not text:
        return None
    for hit in evaluate(_unit_rules(unit_rules, "extract"), {"text": _clean(text)}):
        got = normalize_unit(str(hit.get("unit", "")), unit_rules)
        if got:
            return got
    return None


def parse_value_unit(text: str | None, unit_rules: list[dict]) -> dict | None:
    """Number + unit in one cell, e.g. "12.5 mm" -> {num: 12.5, unit: mm, quantity: length, raw: mm}."""
    if not text:
        return None
    for hit in evaluate(_unit_rules(unit_rules, "value"), {"text": _clean(text)}):
        num = _as_number(str(hit.get("num", "")))
        got = normalize_unit(str(hit.get("unit", "")), unit_rules)
        if num is not None and got:
            return {"num": num, **got}
    return None


# ---------------------------------------------------------------------------------------------- tables
@dataclass
class CellSpec:
    """One (possibly spanning) table cell; indices are 0-based, spans >= 1."""
    row: int
    col: int
    text: str
    row_span: int = 1
    col_span: int = 1
    is_header: bool = False  # column header (Docling column_header)
    is_row_header: bool = False
    bbox: dict | None = None  # normalized top-left
    bbox_source: dict | None = None


@dataclass
class TableBuild:
    table: ExtractedTable
    headers: list[str]  # one label per column
    header_rows: list[int]
    units: dict[str, str]  # column label -> unit
    body_rows: list[dict] = field(default_factory=list)  # [{row_index, row_data, bbox}]


def detect_header_rows(cells: Sequence[CellSpec], n_rows: int, n_cols: int,
                       header_rules: list[dict] | None = None) -> list[int]:
    """Leading rows flagged as column headers; fallback: first row by the `table_header_detection` ruleset."""
    flagged = {r for c in cells if c.is_header for r in range(c.row, c.row + max(1, c.row_span))}
    rows: list[int] = []
    for r in range(n_rows):
        if r in flagged:
            rows.append(r)
        else:
            break
    if rows or not header_rules or n_rows < 2:
        return rows

    def stats(r: int) -> dict:
        texts = [_clean(c.text) for c in cells if c.row == r]
        nonempty = [t for t in texts if t]
        numeric = [t for t in nonempty if _as_number(t) is not None]
        return {"row_text": " | ".join(nonempty), "n_cells": len(texts), "n_nonempty": len(nonempty),
                "numeric_share": (len(numeric) / len(nonempty)) if nonempty else 0.0}

    first, second = stats(0), stats(1)
    hit = evaluate_first(header_rules, {**first, "next_numeric_share": second["numeric_share"]})
    return [0] if hit and hit.get("is_header") else []


def column_headers(cells: Sequence[CellSpec], header_rows: Sequence[int], n_cols: int) -> list[list[str]]:
    """Header path per column (top -> bottom), spans expanded, consecutive duplicates removed."""
    paths: list[list[str]] = [[] for _ in range(n_cols)]
    for r in header_rows:
        for c in cells:
            if c.row <= r < c.row + max(1, c.row_span):
                t = _clean(c.text)
                for col in range(c.col, min(n_cols, c.col + max(1, c.col_span))):
                    if t and (not paths[col] or paths[col][-1] != t):
                        paths[col].append(t)
    return paths


def _labels(paths: list[list[str]]) -> list[str]:
    out: list[str] = []
    for i, p in enumerate(paths):
        base = " / ".join(p) if p else f"col_{i + 1}"
        lab, k = base, 2
        while lab in out:
            lab, k = f"{base} ({k})", k + 1
        out.append(lab)
    return out


def add_table(session: Session, obj: InformationObject, cells: Sequence[CellSpec], *, n_rows: int, n_cols: int,
              title: str | None = None, header_rules: list[dict] | None = None,
              unit_rules: list[dict] | None = None, inherit_headers: TableBuild | None = None,
              region_id: uuid.UUID | None = None, table_summary: str | None = None,
              metadata: dict | None = None) -> TableBuild:
    """ExtractedTable + TableRow + TableCell for `obj`. Header rows from cell flags (fallback ruleset);
    header_path per cell; units from headers (`units` ruleset) or from "<number> <unit>" values; row_data =
    {column label: value}. `inherit_headers` (a previous TableBuild) supplies labels/units for a continuation
    table without its own header rows."""
    unit_rules = unit_rules or []
    cells = sorted(cells, key=lambda c: (c.row, c.col))
    header_rows = detect_header_rows(cells, n_rows, n_cols, header_rules)
    paths = column_headers(cells, header_rows, n_cols)
    if not header_rows and inherit_headers is not None and len(inherit_headers.headers) == n_cols:
        labels = list(inherit_headers.headers)
        paths = [[lab] for lab in labels]
        col_units = {i: ({"unit": inherit_headers.units[lab]} if lab in inherit_headers.units else None)
                     for i, lab in enumerate(labels)}
    else:
        labels = _labels(paths)
        col_units = {i: parse_unit(" ".join(paths[i]), unit_rules) for i in range(n_cols)}
    units = {labels[i]: u["unit"] for i, u in col_units.items() if u}

    t = ExtractedTable(id=session_scope_ids(session, ("table", str(obj.id))).alloc("table", obj.id),
                       information_object_id=obj.id, page_id=obj.page_id, region_id=region_id or obj.region_id,
                       title=title, n_rows=n_rows, n_cols=n_cols, table_summary=table_summary,
                       header_structure={"headers": labels, "header_rows": header_rows, "header_paths": paths,
                                         "units": units},
                       metadata_=metadata or {})
    session.add(t)
    session.flush()
    build = TableBuild(t, labels, header_rows, units)

    by_row: dict[int, list[CellSpec]] = {}
    for c in cells:
        by_row.setdefault(c.row, []).append(c)
    hdr = set(header_rows)
    for r in range(n_rows):
        rc = by_row.get(r, [])
        data: dict[str, Any] = {}
        if r not in hdr:
            for c in rc:
                for col in range(c.col, min(n_cols, c.col + max(1, c.col_span))):
                    data[labels[col]] = _clean(c.text)
        rbox = union([c.bbox for c in rc if c.bbox])
        row = TableRow(id=stable_id("row", t.id, r), table_id=t.id, row_index=r, row_type="header" if r in hdr else "body", row_data=data,
                       normalized_bbox=rbox)
        session.add(row)
        session.flush()
        if r not in hdr:
            build.body_rows.append({"row_index": r, "row_data": data, "bbox": rbox, "row_id": row.id})
        for c in rc:
            raw = _clean(c.text)
            col_unit = col_units.get(c.col)
            value_norm, unit = raw or None, (col_unit or {}).get("unit")
            num = _as_number(raw)
            if num is not None:
                value_norm = repr(num) if not num.is_integer() else str(int(num))
            elif r not in hdr and raw:
                vu = parse_value_unit(raw, unit_rules)
                if vu:
                    n = vu["num"]
                    value_norm, unit = (str(int(n)) if float(n).is_integer() else repr(n)), vu["unit"]
            is_h = r in hdr
            session.add(TableCell(
                id=stable_id("cell", t.id, r, c.col), table_row_id=row.id, table_id=t.id, row_index=r, column_index=c.col,
                row_span=max(1, c.row_span), col_span=max(1, c.col_span),
                header_path=(paths[c.col][: header_rows.index(r) + 1] if is_h and c.col < len(paths)
                             else (paths[c.col] if c.col < len(paths) else [])),
                value_raw=raw or None, value_normalized=value_norm, unit=None if is_h else unit,
                cell_type="header" if is_h else ("data" if raw else "empty"),
                bbox_source=c.bbox_source, bbox_normalized=c.bbox if valid(c.bbox) else None,
                metadata_={"row_header": True} if c.is_row_header else {},
            ))
    session.flush()
    return build


def table_readable_text(build: TableBuild, max_rows: int | None = None) -> str:
    """Readable table text for content_text / search: header line then one line per body row."""
    lines = [" | ".join(build.headers)] if build.header_rows else []
    rows = build.body_rows if max_rows is None else build.body_rows[:max_rows]
    for br in rows:
        vals = [f"{k}: {v}" if build.header_rows else str(v) for k, v in br["row_data"].items() if v]
        if vals:
            lines.append("; ".join(vals) if build.header_rows else " | ".join(vals))
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- words
class Word(NamedTuple):
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    block: int = 0
    line: int = 0
    word: int = 0


def load_words(storage: FileStorage, version_id: uuid.UUID | str, page_number: int) -> list[Word]:
    """words.json of a page (points, top-left origin). Accepts {"words": [...]} or a bare list. [] if absent."""
    key = keys(version_id)["page_words"].format(page=page_number)
    if not storage.exists(key):
        return []
    try:
        data = storage.get_json(key)
    except (OSError, json.JSONDecodeError):
        return []
    rows = data.get("words", []) if isinstance(data, dict) else data
    out: list[Word] = []
    for w in rows or []:
        if isinstance(w, dict):
            w = [w.get("x0"), w.get("y0"), w.get("x1"), w.get("y1"), w.get("text", ""), w.get("block", 0),
                 w.get("line", 0), w.get("word", 0)]
        if len(w) >= 5:
            out.append(Word(float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4]),
                            *[int(x) for x in list(w[5:8])]))
    return out


# ---------------------------------------------------------------------------------------------- routing
def route_data(page: Page, toc_node: TocNode | None) -> dict:
    tri = page.triage or {}
    return {"page_family": page.page_family, "doc_kind": toc_node.doc_kind if toc_node else None,
            "discipline": toc_node.discipline if toc_node else None, "text_layer": page.text_layer,
            "is_scanned": page.is_scanned, "width_pt": page.width, "height_pt": page.height,
            "size_class": tri.get("size_class")}


def page_route(session: Session, page: Page, *, rules: list[dict] | None = None,
               toc_node: TocNode | None = None) -> str:
    """Stage-2 reader for a page by ruleset `extract_routing` (docling | drawing | datasheet | skip).
    Pass `rules` (get_ruleset("extract_routing")) when routing many pages. No match -> "skip"."""
    if rules is None:
        rules = get_ruleset("extract_routing", session)
    if toc_node is None:
        toc_node = toc_node_of(session, page)
    hit = evaluate_first(rules, route_data(page, toc_node))
    return str(hit.get("reader")) if hit and hit.get("reader") else "skip"
