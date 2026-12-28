"""Read-model queries for the UI. Every function returns plain dicts / lists / DataFrames with ids as str.

Design for big packs (10k+ pages): everything is keyed by version / page / node id, lists are paginated and
page-level detail (regions, objects, tables...) is only loaded for one page at a time.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any

import pandas as pd
from sqlalchemy import text

from eidos.db.session import get_engine


# ------------------------------------------------------------------------------------------------ helpers
def _clean(v: Any) -> Any:
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


def _rows(sql: str, **params) -> list[dict]:
    params = {k: (uuid.UUID(v) if isinstance(v, str) and k.endswith("id") and _is_uuid(v) else v)
              for k, v in params.items()}
    with get_engine().connect() as c:
        res = c.execute(text(sql), params).mappings().all()
    return [{k: _clean(v) for k, v in r.items()} for r in res]


def _one(sql: str, **params) -> dict | None:
    r = _rows(sql, **params)
    return r[0] if r else None


def _scalar(sql: str, **params) -> Any:
    r = _rows(sql, **params)
    if not r:
        return None
    return next(iter(r[0].values()))


def _is_uuid(v: str) -> bool:
    try:
        uuid.UUID(v)
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def db_ok() -> tuple[bool, str]:
    try:
        with get_engine().connect() as c:
            c.execute(text("SELECT 1 FROM documents LIMIT 1"))
        return True, ""
    except Exception as e:  # noqa: BLE001 - surfaced as a friendly message
        return False, str(e).splitlines()[0][:300]


# ---------------------------------------------------------------------------------------------- documents
def list_versions() -> list[dict]:
    """One row per document version (library list)."""
    return _rows("""
        SELECT v.id AS version_id, d.id AS document_id, d.filename, d.title, d.document_type, d.total_pages,
               d.size_bytes, v.version_label, v.revision, v.page_offset, v.status, v.stage_status,
               v.source_uri, v.created_at, p.profile_key, p.version AS profile_version,
               (SELECT count(*) FROM pages pg WHERE pg.document_version_id = v.id) AS n_pages
        FROM document_versions v
        JOIN documents d ON d.id = v.document_id
        LEFT JOIN processing_profiles p ON p.id = v.processing_profile_id
        ORDER BY v.created_at DESC
    """)


def version(version_id: str) -> dict | None:
    return _one("""
        SELECT v.id AS version_id, d.id AS document_id, d.filename, d.title, d.document_type, d.total_pages,
               d.size_bytes, d.storage_uri, v.version_label, v.revision, v.page_offset, v.status,
               v.stage_status, v.source_uri, v.created_at, v.metadata AS metadata,
               p.profile_key, p.version AS profile_version
        FROM document_versions v JOIN documents d ON d.id = v.document_id
        LEFT JOIN processing_profiles p ON p.id = v.processing_profile_id
        WHERE v.id = :version_id
    """, version_id=version_id)


def version_counts(version_id: str) -> dict:
    """Headline counts for one version (each a cheap indexed count)."""
    q = {
        "pages": "SELECT count(*) FROM pages WHERE document_version_id = :version_id",
        "rendered": "SELECT count(*) FROM pages WHERE document_version_id = :version_id AND image_uri IS NOT NULL",
        "toc_documents": "SELECT count(*) FROM toc_nodes WHERE document_version_id = :version_id "
                         "AND node_type = 'document'",
        "toc_sections": "SELECT count(*) FROM toc_nodes WHERE document_version_id = :version_id "
                        "AND node_type = 'section'",
        "regions": "SELECT count(*) FROM regions WHERE document_version_id = :version_id",
        "objects": "SELECT count(*) FROM information_objects WHERE document_version_id = :version_id",
        "tables": "SELECT count(*) FROM extracted_tables t JOIN pages p ON p.id = t.page_id "
                  "WHERE p.document_version_id = :version_id",
        "entities": "SELECT count(*) FROM entities WHERE document_version_id = :version_id",
        "relationships": "SELECT count(*) FROM relationships WHERE document_version_id = :version_id",
        "references": "SELECT count(*) FROM document_references r JOIN pages p ON p.id = r.source_page_id "
                      "WHERE p.document_version_id = :version_id",
    }
    return {k: int(_scalar(sql, version_id=version_id) or 0) for k, sql in q.items()}


def page_family_counts(version_id: str) -> list[dict]:
    return _rows("""
        SELECT coalesce(page_family, 'unclassified') AS page_family, count(*) AS pages
        FROM pages WHERE document_version_id = :version_id
        GROUP BY 1 ORDER BY 2 DESC
    """, version_id=version_id)


def job_counts(version_id: str) -> list[dict]:
    """Latest job per (page, stage) -> counts per stage/status (retries do not double count)."""
    return _rows("""
        WITH latest AS (
          SELECT DISTINCT ON (coalesce(page_id::text, id::text), stage) stage, status
          FROM processing_jobs WHERE document_version_id = :version_id
          ORDER BY coalesce(page_id::text, id::text), stage, created_at DESC
        )
        SELECT stage, status, count(*) AS n FROM latest GROUP BY stage, status ORDER BY stage, status
    """, version_id=version_id)


def thumbnails(version_id: str, start_page: int = 1, limit: int = 12) -> list[dict]:
    return _rows("""
        SELECT id AS page_id, page_number, pack_page_number, page_family, thumb_uri, image_uri
        FROM pages WHERE document_version_id = :version_id AND page_number >= :start
        ORDER BY page_number LIMIT :limit
    """, version_id=version_id, start=start_page, limit=limit)


def active_profiles() -> list[dict]:
    return _rows("""
        SELECT DISTINCT ON (profile_key) profile_key, version, name
        FROM processing_profiles WHERE active ORDER BY profile_key, version DESC
    """)


# ---------------------------------------------------------------------------------------------------- TOC
TOC_COLS = """id AS node_id, parent_id, node_type, order_index, depth, doc_number, revision, title, doc_kind,
              discipline, section_key, start_page, end_page, pack_start_page, pack_end_page, in_file, source,
              toc_page_number, confidence, verification_status, verification, summary, key_terms, stats"""
TOC_FIELDS = [c.strip().split(" AS ")[-1] for c in TOC_COLS.replace("\n", " ").split(",")]


def toc_nodes(version_id: str) -> pd.DataFrame:
    """All TOC nodes of a version in tree order (pack -> section -> document -> subsection).
    ~1k rows for a large pack: small enough to filter client-side."""
    rows = _rows(f"SELECT {TOC_COLS} FROM toc_nodes WHERE document_version_id = :version_id",
                 version_id=version_id)
    if not rows:
        return pd.DataFrame(columns=TOC_FIELDS + ["section_title", "tree_depth"])
    by_parent: dict[str | None, list[dict]] = defaultdict(list)
    ids = {r["node_id"] for r in rows}
    for r in rows:
        by_parent[r["parent_id"] if r["parent_id"] in ids else None].append(r)
    for lst in by_parent.values():
        lst.sort(key=lambda r: (r["order_index"] or 0, r["start_page"] or 0))
    ordered: list[dict] = []

    def walk(pid, section_title, depth):
        for r in by_parent.get(pid, []):
            st = r["title"] if r["node_type"] == "section" else section_title
            ordered.append({**r, "section_title": st, "tree_depth": depth})
            walk(r["node_id"], st, depth + 1)

    walk(None, None, 0)
    df = pd.DataFrame(ordered)
    return df


def toc_family_mix(version_id: str) -> dict[str, dict[str, int]]:
    """toc_node_id -> {page_family: pages} for all nodes at once (one grouped query)."""
    out: dict[str, dict[str, int]] = defaultdict(dict)
    for r in _rows("""
        SELECT toc_node_id, coalesce(page_family, 'unclassified') AS fam, count(*) AS n
        FROM pages WHERE document_version_id = :version_id AND toc_node_id IS NOT NULL GROUP BY 1, 2
    """, version_id=version_id):
        out[r["toc_node_id"]][r["fam"]] = int(r["n"])
    return dict(out)


def toc_node(node_id: str) -> dict | None:
    return _one(f"SELECT {TOC_COLS}, document_version_id FROM toc_nodes WHERE id = :node_id", node_id=node_id)


def toc_issues(version_id: str) -> list[dict]:
    return _rows(f"""
        SELECT {TOC_COLS} FROM toc_nodes
        WHERE document_version_id = :version_id AND node_type <> 'pack'
          AND (verification_status IN ('needs_review', 'mismatch', 'suspect', 'flagged')
               OR (in_file AND node_type = 'document' AND (start_page IS NULL OR end_page IS NULL)))
        ORDER BY start_page NULLS LAST, order_index
    """, version_id=version_id)


# --------------------------------------------------------------------------------------------------- pages
PAGE_COLS = """p.id AS page_id, p.document_version_id, p.document_id, p.toc_node_id, p.page_number,
               p.pdf_page_index, p.pack_page_number, p.width, p.height, p.rotation, p.dpi, p.image_uri,
               p.thumb_uri, p.page_family, p.text_layer, p.is_scanned, p.triage, p.page_classifications,
               p.classification_confidence, p.summary, p.processing_status, p.stage_status, p.metadata AS metadata"""


def page_bounds(version_id: str) -> dict:
    r = _one("""SELECT min(page_number) AS first, max(page_number) AS last, count(*) AS n,
                       min(pack_page_number) AS pack_first, max(pack_page_number) AS pack_last
                FROM pages WHERE document_version_id = :version_id""", version_id=version_id)
    return r or {"first": None, "last": None, "n": 0}


def page(version_id: str, page_number: int) -> dict | None:
    return _one(f"""SELECT {PAGE_COLS} FROM pages p
                    WHERE p.document_version_id = :version_id AND p.page_number = :n""",
                version_id=version_id, n=int(page_number))


def page_by_id(page_id: str) -> dict | None:
    return _one(f"SELECT {PAGE_COLS} FROM pages p WHERE p.id = :page_id", page_id=page_id)


def page_number_for_pack_page(version_id: str, pack_page: int) -> int | None:
    n = _scalar("""SELECT page_number FROM pages WHERE document_version_id = :version_id
                   AND pack_page_number = :pp ORDER BY page_number LIMIT 1""",
                version_id=version_id, pp=int(pack_page))
    if n is not None:
        return int(n)
    off = _scalar("SELECT page_offset FROM document_versions WHERE id = :version_id", version_id=version_id)
    return int(pack_page) - int(off or 0)


def page_full_text(page_id: str) -> str:
    return _scalar("SELECT full_text FROM pages WHERE id = :page_id", page_id=page_id) or ""


def list_pages(version_id: str, offset: int = 0, limit: int = 100, family: str | None = None) -> list[dict]:
    fam = "AND page_family = :fam" if family else ""
    return _rows(f"""SELECT id AS page_id, page_number, pack_page_number, page_family, text_layer, is_scanned,
                            toc_node_id, thumb_uri
                     FROM pages WHERE document_version_id = :version_id {fam}
                     ORDER BY page_number OFFSET :off LIMIT :lim""",
                 version_id=version_id, fam=family, off=int(offset), lim=int(limit))


# ----------------------------------------------------------------------------------- page-level information
def page_regions(page_id: str) -> list[dict]:
    return _rows("""SELECT id AS region_id, parent_region_id, region_type, region_subtype, discipline, label,
                           bbox_normalized, reading_order, crop_uri, detector, route, confidence, is_boilerplate,
                           metadata AS metadata
                    FROM regions WHERE page_id = :page_id ORDER BY reading_order NULLS LAST, region_type""",
                 page_id=page_id)


def page_objects(page_id: str) -> list[dict]:
    """Objects on one page + the latest human correction (kept separately in review_actions)."""
    rows = _rows("""
        SELECT o.id AS object_id, o.region_id, o.parent_object_id, o.object_type, o.object_subtype, o.discipline,
               o.title, o.content_text, o.structured_content, o.bbox_normalized, o.extraction_method,
               o.confidence, o.verification_status, o.evidence_completeness, o.source_ref,
               coalesce(r.is_boilerplate, false) AS is_boilerplate, r.region_type,
               (SELECT ra.after FROM review_actions ra WHERE ra.target_table = 'information_objects'
                  AND ra.target_id = o.id AND ra.action = 'correct' ORDER BY ra.created_at DESC LIMIT 1)
                 AS correction
        FROM information_objects o LEFT JOIN regions r ON r.id = o.region_id
        WHERE o.page_id = :page_id
        ORDER BY (o.bbox_normalized->>'y0')::float NULLS LAST, (o.bbox_normalized->>'x0')::float
    """, page_id=page_id)
    return rows


def object_detail(object_id: str) -> dict | None:
    o = _one("""SELECT o.id AS object_id, o.page_id, o.region_id, o.toc_node_id, o.object_type, o.object_subtype,
                       o.discipline, o.title, o.content_text, o.normalized_text, o.structured_content,
                       o.bbox_normalized, o.bbox_source, o.extraction_method, o.confidence,
                       o.verification_status, o.evidence_completeness, o.source_ref, o.metadata AS metadata,
                       o.created_at, p.page_number, p.pack_page_number
                FROM information_objects o JOIN pages p ON p.id = o.page_id WHERE o.id = :object_id""",
             object_id=object_id)
    if not o:
        return None
    o["evidence"] = _rows("""SELECT id AS evidence_id, evidence_type, bbox_normalized, source_text,
                                    source_crop_uri, extraction_method, confidence, page_id
                             FROM object_evidence WHERE information_object_id = :object_id""",
                          object_id=object_id)
    o["entities"] = _rows("""SELECT e.id AS entity_id, e.entity_type, e.canonical_name, e.canonical_identifier,
                                    oe.association_type, oe.confidence, e.resolution_status
                             FROM object_entities oe JOIN entities e ON e.id = oe.entity_id
                             WHERE oe.information_object_id = :object_id""", object_id=object_id)
    o["reviews"] = review_history(object_id)
    return o


def review_history(target_id: str) -> list[dict]:
    return _rows("""SELECT action, before, after, comment, actor, created_at FROM review_actions
                    WHERE target_id = :target_id ORDER BY created_at DESC""", target_id=target_id)


def page_tables(page_id: str) -> list[dict]:
    """Tables on a page, each with a rendered DataFrame built from cells (header_path -> column names)."""
    tables = _rows("""SELECT t.id AS table_id, t.information_object_id, t.region_id, t.title, t.n_rows, t.n_cols,
                             t.header_structure, t.table_summary, o.bbox_normalized
                      FROM extracted_tables t JOIN information_objects o ON o.id = t.information_object_id
                      WHERE t.page_id = :page_id ORDER BY (o.bbox_normalized->>'y0')::float NULLS LAST""",
                   page_id=page_id)
    if not tables:
        return []
    cells = _rows("""SELECT table_id, row_index, column_index, row_span, col_span, header_path, value_raw,
                            value_normalized, unit, cell_type
                     FROM table_cells WHERE table_id = ANY(:ids) ORDER BY row_index, column_index""",
                  ids=[uuid.UUID(t["table_id"]) for t in tables])
    by_table: dict[str, list[dict]] = defaultdict(list)
    for c in cells:
        by_table[c["table_id"]].append(c)
    for t in tables:
        t["frame"], t["units"] = cells_to_frame(by_table.get(t["table_id"], []))
        t["n_cells"] = len(by_table.get(t["table_id"], []))
    return tables


def cells_to_frame(cells: list[dict]) -> tuple[pd.DataFrame, dict[str, str]]:
    """Body cells -> DataFrame. Column name = ' / '.join(header_path) (falls back to header cells, then index).
    Units per column are collected separately and appended to the column name as '[unit]'."""
    if not cells:
        return pd.DataFrame(), {}
    header_cells = [c for c in cells if c["cell_type"] == "header"]
    body = [c for c in cells if c["cell_type"] != "header"]
    col_names: dict[int, str] = {}
    for c in body:
        hp = c.get("header_path") or []
        if hp and c["column_index"] not in col_names:
            col_names[c["column_index"]] = " / ".join(str(h) for h in hp if h not in (None, ""))
    for c in header_cells:  # header rows when header_path is missing
        ci = c["column_index"]
        if ci not in col_names and (c.get("value_raw") or "").strip():
            col_names[ci] = c["value_raw"].strip()
    units: dict[int, str] = {}
    for c in body:
        if c.get("unit") and c["column_index"] not in units:
            units[c["column_index"]] = c["unit"]
    ncols = max(c["column_index"] for c in cells) + 1
    names, seen = [], set()
    for ci in range(ncols):
        n = col_names.get(ci) or f"Col {ci + 1}"
        if ci in units:
            n = f"{n} [{units[ci]}]"
        while n in seen:
            n += " "
        seen.add(n)
        names.append(n)
    grid: dict[int, list] = {}
    for c in body:
        row = grid.setdefault(c["row_index"], [None] * ncols)
        v = c.get("value_raw")
        row[c["column_index"]] = v if v is not None else c.get("value_normalized")
    df = pd.DataFrame([grid[k] for k in sorted(grid)], columns=names) if grid else pd.DataFrame(columns=names)
    return df, {names[k]: u for k, u in units.items()}


def page_entities(page_id: str) -> list[dict]:
    return _rows("""
        SELECT e.id AS entity_id, e.entity_type, e.entity_subtype, e.canonical_name, e.canonical_identifier,
               e.discipline, e.resolution_status, e.occurrence_count, count(*) AS mentions_on_page,
               array_agg(DISTINCT oe.association_type) AS associations, array_agg(DISTINCT o.id::text) AS object_ids
        FROM object_entities oe
        JOIN information_objects o ON o.id = oe.information_object_id
        JOIN entities e ON e.id = oe.entity_id
        WHERE o.page_id = :page_id
        GROUP BY e.id ORDER BY e.entity_type, e.canonical_name
    """, page_id=page_id)


REL_COLS = """r.id AS relationship_id, r.relationship_type, r.relationship_direction, r.attributes,
              r.source_entity_id, se.canonical_name AS source_name, se.entity_type AS source_type,
              r.target_entity_id, te.canonical_name AS target_name, te.entity_type AS target_type,
              r.page_id, r.source_information_object_id, r.extraction_method, r.confidence,
              r.verification_status"""


def page_relationships(page_id: str) -> list[dict]:
    rows = _rows(f"""
        SELECT {REL_COLS}, rp.page_number
        FROM relationships r
        JOIN entities se ON se.id = r.source_entity_id JOIN entities te ON te.id = r.target_entity_id
        LEFT JOIN pages rp ON rp.id = r.page_id
        LEFT JOIN information_objects o ON o.id = r.source_information_object_id
        WHERE r.page_id = :page_id OR o.page_id = :page_id
        ORDER BY r.relationship_type
    """, page_id=page_id)
    _attach_rel_evidence(rows)
    return rows


def _attach_rel_evidence(rows: list[dict]) -> None:
    if not rows:
        return
    ev = _rows("""SELECT e.relationship_id, e.page_id, p.page_number, e.evidence_type, e.bbox_normalized,
                         e.source_text, e.confidence
                  FROM relationship_evidence e JOIN pages p ON p.id = e.page_id
                  WHERE e.relationship_id = ANY(:ids)""",
               ids=[uuid.UUID(r["relationship_id"]) for r in rows])
    by: dict[str, list] = defaultdict(list)
    for e in ev:
        by[e["relationship_id"]].append(e)
    for r in rows:
        r["evidence"] = by.get(r["relationship_id"], [])


def page_evidence(page_id: str) -> list[dict]:
    return _rows("""
        SELECT ev.id AS evidence_id, ev.information_object_id AS object_id, o.object_type, o.title,
               ev.evidence_type, ev.bbox_normalized, ev.source_text, ev.source_crop_uri, ev.extraction_method,
               ev.confidence
        FROM object_evidence ev JOIN information_objects o ON o.id = ev.information_object_id
        WHERE ev.page_id = :page_id ORDER BY o.object_type, ev.evidence_type
    """, page_id=page_id)


def page_references(page_id: str) -> list[dict]:
    return _rows("""
        SELECT r.id AS reference_id, r.referenced_identifier, r.reference_type, r.resolution_status,
               r.resolution_candidates, r.bbox_normalized, r.referenced_toc_node_id,
               t.doc_number AS target_doc_number, t.title AS target_title, t.start_page AS target_start_page,
               t.pack_start_page AS target_pack_start_page, t.in_file AS target_in_file
        FROM document_references r LEFT JOIN toc_nodes t ON t.id = r.referenced_toc_node_id
        WHERE r.source_page_id = :page_id ORDER BY r.reference_type, r.referenced_identifier
    """, page_id=page_id)


def incoming_references(node_id: str, limit: int = 50) -> list[dict]:
    """Pages elsewhere in the pack that reference this TOC document."""
    return _rows("""
        SELECT r.referenced_identifier, r.reference_type, p.page_number, p.pack_page_number,
               t.doc_number AS source_doc_number, t.title AS source_title
        FROM document_references r JOIN pages p ON p.id = r.source_page_id
        LEFT JOIN toc_nodes t ON t.id = r.source_toc_node_id
        WHERE r.referenced_toc_node_id = :node_id ORDER BY p.page_number LIMIT :lim
    """, node_id=node_id, lim=limit)


# ------------------------------------------------------------------------------------------------ entities
def entity_facets(version_id: str) -> dict[str, list[str]]:
    def distinct(col):
        return [r["v"] for r in _rows(f"""SELECT DISTINCT {col} AS v FROM entities
                                           WHERE (document_version_id = :version_id OR document_version_id IS NULL)
                                             AND {col} IS NOT NULL ORDER BY 1""", version_id=version_id)]
    rel = [r["v"] for r in _rows("""SELECT DISTINCT relationship_type AS v FROM relationships
                                    WHERE document_version_id = :version_id ORDER BY 1""", version_id=version_id)]
    return {"entity_type": distinct("entity_type"), "discipline": distinct("discipline"),
            "resolution_status": distinct("resolution_status"), "relationship_type": rel}


def entities(version_id: str, entity_type: list[str] | None = None, discipline: list[str] | None = None,
             resolution: list[str] | None = None, search: str = "", limit: int = 200, offset: int = 0) -> list[dict]:
    where = ["(e.document_version_id = :version_id OR e.document_version_id IS NULL)"]
    params: dict[str, Any] = {"version_id": version_id, "lim": limit, "off": offset}
    if entity_type:
        where.append("e.entity_type = ANY(:et)")
        params["et"] = list(entity_type)
    if discipline:
        where.append("e.discipline = ANY(:di)")
        params["di"] = list(discipline)
    if resolution:
        where.append("e.resolution_status = ANY(:rs)")
        params["rs"] = list(resolution)
    if search.strip():
        where.append("(e.canonical_name ILIKE :q OR e.canonical_identifier ILIKE :q)")
        params["q"] = f"%{search.strip()}%"
    return _rows(f"""
        SELECT e.id AS entity_id, e.entity_type, e.entity_subtype, e.canonical_name, e.canonical_identifier,
               e.discipline, e.resolution_status, e.occurrence_count, e.description, e.attributes
        FROM entities e WHERE {' AND '.join(where)}
        ORDER BY e.occurrence_count DESC NULLS LAST, e.canonical_name OFFSET :off LIMIT :lim
    """, **params)


def entity(entity_id: str) -> dict | None:
    return _one("""SELECT id AS entity_id, document_version_id, entity_type, entity_subtype, canonical_name,
                          canonical_identifier, discipline, description, attributes, resolution_status,
                          occurrence_count FROM entities WHERE id = :entity_id""", entity_id=entity_id)


def entity_occurrences(entity_id: str, limit: int = 200) -> list[dict]:
    return _rows("""
        SELECT o.id AS object_id, o.object_type, o.title, left(o.content_text, 200) AS snippet,
               o.bbox_normalized, oe.association_type, p.id AS page_id, p.page_number, p.pack_page_number,
               p.document_version_id, t.doc_number, t.title AS toc_title
        FROM object_entities oe JOIN information_objects o ON o.id = oe.information_object_id
        JOIN pages p ON p.id = o.page_id LEFT JOIN toc_nodes t ON t.id = p.toc_node_id
        WHERE oe.entity_id = :entity_id ORDER BY p.page_number LIMIT :lim
    """, entity_id=entity_id, lim=limit)


def relationships_for_entities(entity_ids: list[str], rel_types: list[str] | None = None,
                               limit: int = 500) -> list[dict]:
    if not entity_ids:
        return []
    filt = "AND r.relationship_type = ANY(:rt)" if rel_types else ""
    rows = _rows(f"""
        SELECT {REL_COLS}, rp.page_number
        FROM relationships r
        JOIN entities se ON se.id = r.source_entity_id JOIN entities te ON te.id = r.target_entity_id
        LEFT JOIN pages rp ON rp.id = r.page_id
        WHERE (r.source_entity_id = ANY(:ids) OR r.target_entity_id = ANY(:ids)) {filt}
        LIMIT :lim
    """, ids=[uuid.UUID(i) for i in entity_ids], rt=list(rel_types or []), lim=limit)
    return rows


def relationship(rel_id: str) -> dict | None:
    rows = _rows(f"""SELECT {REL_COLS}, rp.page_number FROM relationships r
                     JOIN entities se ON se.id = r.source_entity_id JOIN entities te ON te.id = r.target_entity_id
                     LEFT JOIN pages rp ON rp.id = r.page_id WHERE r.id = :rel_id""", rel_id=rel_id)
    _attach_rel_evidence(rows)
    return rows[0] if rows else None


# -------------------------------------------------------------------------------------------------- quality
def coverage(version_id: str) -> dict:
    r = _one("""
        SELECT count(*) AS pages,
               count(*) FILTER (WHERE image_uri IS NOT NULL) AS rendered,
               count(*) FILTER (WHERE page_family IS NOT NULL) AS classified,
               count(*) FILTER (WHERE toc_node_id IS NOT NULL) AS in_toc_document,
               count(*) FILTER (WHERE is_scanned) AS scanned,
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM information_objects o WHERE o.page_id = pages.id))
                 AS with_information
        FROM pages WHERE document_version_id = :version_id
    """, version_id=version_id) or {}
    return {k: int(v or 0) for k, v in r.items()}


def page_stage_status_counts(version_id: str) -> list[dict]:
    """pages.stage_status {stage: done|failed} -> counts per stage/status."""
    return _rows("""
        SELECT kv.key AS stage, kv.value AS status, count(*) AS pages
        FROM pages p, jsonb_each_text(p.stage_status) kv
        WHERE p.document_version_id = :version_id GROUP BY 1, 2 ORDER BY 1, 2
    """, version_id=version_id)


def failed_jobs(version_id: str, limit: int = 300) -> list[dict]:
    """Latest job per (page, stage) whose status is failed (a later successful retry clears it)."""
    return _rows("""
        WITH latest AS (
          SELECT DISTINCT ON (coalesce(j.page_id::text, j.id::text), j.stage) j.*
          FROM processing_jobs j WHERE j.document_version_id = :version_id
          ORDER BY coalesce(j.page_id::text, j.id::text), j.stage, j.created_at DESC
        )
        SELECT l.id AS job_id, l.stage, l.status, l.attempt_count, l.error_details, l.created_at,
               l.completed_at, l.page_id, p.page_number, p.pack_page_number
        FROM latest l LEFT JOIN pages p ON p.id = l.page_id
        WHERE l.status = 'failed' ORDER BY l.stage, p.page_number NULLS FIRST LIMIT :lim
    """, version_id=version_id, lim=limit)


def query_logs(version_id: str | None, limit: int = 30) -> list[dict]:
    filt = "WHERE document_version_id = :version_id OR document_version_id IS NULL" if version_id else ""
    return _rows(f"""SELECT id AS query_id, query_text, plan, results, answer, latency_ms, created_at
                     FROM query_logs {filt} ORDER BY created_at DESC LIMIT :lim""",
                 version_id=version_id, lim=limit)


# ---------------------------------------------------------------------------------------------------- admin
def providers() -> list[dict]:
    return _rows("""SELECT id, provider_key, kind, adapter, base_url, model_name, secret_ref, params, timeout_s,
                           max_concurrency, retry_policy, supports_vision, supports_json_schema, active, updated_at
                    FROM model_providers ORDER BY kind, provider_key""")


def profiles() -> list[dict]:
    return _rows("""SELECT id, profile_key, version, name, domain, settings, active, created_at
                    FROM processing_profiles ORDER BY profile_key, version DESC""")


def rulesets() -> list[dict]:
    return _rows("""SELECT id, ruleset_key, version, description, rules, active, created_at
                    FROM config_rulesets ORDER BY ruleset_key, version DESC""")


def taxonomies() -> list[dict]:
    return _rows("""SELECT id, taxonomy, key, label, parent_key, description, attributes, version, active
                    FROM taxonomy_types ORDER BY taxonomy, key, version DESC""")


def prompts() -> list[dict]:
    return _rows("""SELECT t.id, t.prompt_key, t.name, t.purpose, t.stage, t.domain, t.object_type, t.version,
                           t.system_prompt, t.user_prompt_template, t.output_schema, t.input_variables,
                           t.status, t.created_by, t.created_at,
                           (SELECT count(*) FROM prompt_execution_records x WHERE x.prompt_template_id = t.id)
                             AS executions
                    FROM prompt_templates t ORDER BY t.prompt_key, t.version DESC""")


def config_audit(limit: int = 200, table_name: str | None = None) -> list[dict]:
    filt = "WHERE table_name = :tn" if table_name else ""
    return _rows(f"""SELECT table_name, row_id, action, before, after, actor, created_at FROM config_audit
                     {filt} ORDER BY created_at DESC LIMIT :lim""", tn=table_name, lim=limit)


def taxonomy_labels() -> dict[str, dict[str, str]]:
    """Active vocabulary labels: {taxonomy: {key: label}} (highest active version wins)."""
    out: dict[str, dict[str, str]] = defaultdict(dict)
    for r in _rows("""SELECT DISTINCT ON (taxonomy, key) taxonomy, key, label FROM taxonomy_types
                      WHERE active ORDER BY taxonomy, key, version DESC"""):
        out[r["taxonomy"]][r["key"]] = r["label"]
    return dict(out)
