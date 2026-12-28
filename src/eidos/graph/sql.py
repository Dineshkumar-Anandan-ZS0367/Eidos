"""SQL for the unified graph view.

graph_edges_all = stored edges (graph_edges) UNION ALL structural edges implied by foreign keys. Structural
edges get a deterministic id md5(rel|src|tgt)::uuid, tier EXTRACTED, method deterministic, status confirmed
(except where the source row carries its own status/confidence, e.g. relationships, entity_resolution).

Columns: id, document_version_id, rel_type, src_kind, src_id, tgt_kind, tgt_id, method, tier, confidence,
status, origin ('stored' | 'structural').
"""

from __future__ import annotations

_S = "md5(%s)::uuid"


def _sid(rel: str, src: str, tgt: str) -> str:
    return _S % f"'{rel}|' || {src}::text || '|' || {tgt}::text"


def _struct(rel: str, src_kind: str, src: str, tgt_kind: str, tgt: str, ver: str, frm: str,
            where: str = "") -> str:
    w = f" WHERE {where}" if where else ""
    return (f"SELECT {_sid(rel, src, tgt)} AS id, {ver} AS document_version_id, '{rel}'::varchar AS rel_type, "
            f"'{src_kind}'::varchar AS src_kind, {src} AS src_id, '{tgt_kind}'::varchar AS tgt_kind, "
            f"{tgt} AS tgt_id, 'deterministic'::varchar AS method, 'EXTRACTED'::varchar AS tier, "
            f"1.0::float AS confidence, 'confirmed'::varchar AS status, 'structural'::varchar AS origin "
            f"FROM {frm}{w}")


STRUCTURAL_PARTS: list[str] = [
    # hierarchy
    _struct("CHILD_SECTION_OF", "toc_node", "t.id", "toc_node", "t.parent_id", "t.document_version_id",
            "toc_nodes t", "t.parent_id IS NOT NULL"),
    _struct("BELONGS_TO_SECTION", "page", "p.id", "toc_node", "p.toc_node_id", "p.document_version_id",
            "pages p", "p.toc_node_id IS NOT NULL"),
    _struct("NEXT_PAGE", "page", "p.id", "page", "q.id", "p.document_version_id",
            "pages p JOIN pages q ON q.document_version_id = p.document_version_id "
            "AND q.page_number = p.page_number + 1"),
    _struct("PAGE_OF_DOCUMENT", "page", "p.id", "document_version", "p.document_version_id",
            "p.document_version_id", "pages p"),
    # content
    _struct("REGION_OF_PAGE", "region", "r.id", "page", "r.page_id", "r.document_version_id", "regions r"),
    _struct("CHILD_REGION_OF", "region", "r.id", "region", "r.parent_region_id", "r.document_version_id",
            "regions r", "r.parent_region_id IS NOT NULL"),
    _struct("ON_PAGE", "object", "o.id", "page", "o.page_id", "o.document_version_id", "information_objects o"),
    _struct("IN_REGION", "object", "o.id", "region", "o.region_id", "o.document_version_id",
            "information_objects o", "o.region_id IS NOT NULL"),
    _struct("PART_OF_OBJECT", "object", "o.id", "object", "o.parent_object_id", "o.document_version_id",
            "information_objects o", "o.parent_object_id IS NOT NULL"),
    _struct("IN_SECTION", "object", "o.id", "toc_node", "o.toc_node_id", "o.document_version_id",
            "information_objects o", "o.toc_node_id IS NOT NULL"),
    _struct("TABLE_OF_OBJECT", "table", "x.id", "object", "x.information_object_id", "o.document_version_id",
            "extracted_tables x JOIN information_objects o ON o.id = x.information_object_id"),
    _struct("FRAGMENT_OF_TABLE", "table", "x.id", "table_group", "x.table_group_id", "g.document_version_id",
            "extracted_tables x JOIN table_groups g ON g.id = x.table_group_id"),
    _struct("ROW_OF_TABLE", "row", "r.id", "table", "r.table_id", "o.document_version_id",
            "table_rows r JOIN extracted_tables x ON x.id = r.table_id "
            "JOIN information_objects o ON o.id = x.information_object_id"),
    _struct("CELL_OF_ROW", "cell", "c.id", "row", "c.table_row_id", "o.document_version_id",
            "table_cells c JOIN extracted_tables x ON x.id = c.table_id "
            "JOIN information_objects o ON o.id = x.information_object_id"),
    _struct("FORMULA_OF_OBJECT", "formula", "f.id", "object", "f.information_object_id", "o.document_version_id",
            "formulas f JOIN information_objects o ON o.id = f.information_object_id"),
    # semantics (rows that already exist in typed tables)
    ("SELECT " + _sid("ENTITY_IN_OBJECT", "oe.entity_id", "oe.information_object_id") + " AS id, "
     "o.document_version_id, (CASE oe.association_type WHEN 'mentions' THEN 'MENTIONED_IN' "
     "WHEN 'depicts' THEN 'DEPICTED_IN' ELSE upper(oe.association_type) END)::varchar AS rel_type, "
     "'entity'::varchar, oe.entity_id, 'object'::varchar, oe.information_object_id, "
     "'deterministic'::varchar, 'EXTRACTED'::varchar, coalesce(oe.confidence, 1.0)::float, "
     "'confirmed'::varchar, 'structural'::varchar "
     "FROM object_entities oe JOIN information_objects o ON o.id = oe.information_object_id"),
    ("SELECT r.id, r.document_version_id, r.relationship_type::varchar, 'entity'::varchar, r.source_entity_id, "
     "'entity'::varchar, r.target_entity_id, (CASE WHEN r.extraction_method IN ('rules','deterministic') "
     "THEN 'deterministic' ELSE r.extraction_method END)::varchar, "
     "(CASE WHEN r.extraction_method IN ('rules','deterministic') THEN 'EXTRACTED' ELSE 'INFERRED' END)::varchar, "
     "r.confidence::float, (CASE r.verification_status WHEN 'accepted' THEN 'confirmed' "
     "WHEN 'rejected' THEN 'rejected' ELSE 'candidate' END)::varchar, 'structural'::varchar "
     "FROM relationships r"),
    ("SELECT er.id, e.document_version_id, 'SAME_ENTITY_AS'::varchar, 'entity'::varchar, er.candidate_entity_id, "
     "'entity'::varchar, er.canonical_entity_id, 'deterministic'::varchar, "
     "(CASE WHEN er.verification_status = 'needs_review' THEN 'AMBIGUOUS' ELSE 'INFERRED' END)::varchar, "
     "er.confidence::float, (CASE er.verification_status WHEN 'accepted' THEN 'confirmed' "
     "WHEN 'rejected' THEN 'rejected' WHEN 'needs_review' THEN 'needs_review' ELSE 'candidate' END)::varchar, "
     "'structural'::varchar FROM entity_resolution er JOIN entities e ON e.id = er.candidate_entity_id "
     # a stored SAME_ENTITY_AS edge for the same pair wins (it carries evidence + review state)
     "WHERE NOT EXISTS (SELECT 1 FROM graph_edges g WHERE g.rel_type = 'SAME_ENTITY_AS' "
     "AND g.src_id = er.candidate_entity_id AND g.tgt_id = er.canonical_entity_id)"),
    ("SELECT " + _sid("REFERENCES_DOCUMENT", "coalesce(d.source_information_object_id, d.source_page_id)",
                      "d.referenced_toc_node_id") + ", p.document_version_id, 'REFERENCES_DOCUMENT'::varchar, "
     "(CASE WHEN d.source_information_object_id IS NULL THEN 'page' ELSE 'object' END)::varchar, "
     "coalesce(d.source_information_object_id, d.source_page_id), 'toc_node'::varchar, d.referenced_toc_node_id, "
     "'deterministic'::varchar, (CASE d.resolution_status WHEN 'resolved' THEN 'EXTRACTED' "
     "ELSE 'AMBIGUOUS' END)::varchar, 1.0::float, (CASE d.resolution_status WHEN 'resolved' THEN 'confirmed' "
     "ELSE 'needs_review' END)::varchar, 'structural'::varchar "
     "FROM document_references d JOIN pages p ON p.id = d.source_page_id "
     "WHERE d.referenced_toc_node_id IS NOT NULL"),
]

STORED_PART = ("SELECT e.id, e.document_version_id, e.rel_type, e.src_kind, e.src_id, e.tgt_kind, e.tgt_id, "
               "e.method, e.tier, e.confidence, e.status, 'stored'::varchar AS origin FROM graph_edges e")

VIEW_DDL = ("CREATE OR REPLACE VIEW graph_edges_all AS\n"
            + "\nUNION ALL\n".join([STORED_PART, *STRUCTURAL_PARTS]))

INDEX_DDL = [
    # Evidence RAG ledger (columns added by db-migrate: ALTER ADD COLUMN creates no index)
    "CREATE INDEX IF NOT EXISTS ix_vir_ver_unit ON vector_index_references (document_version_id, unit_kind, indexing_status)",
    "CREATE INDEX IF NOT EXISTS ix_vir_page ON vector_index_references (page_id)",
    "CREATE INDEX IF NOT EXISTS ix_kb_src_concept ON kb_sources (concept_id)",
    # full-text over table rows (retrieval.signal_table_rows; 10K+ page versions)
    "CREATE INDEX IF NOT EXISTS ix_table_rows_fts ON table_rows USING gin (to_tsvector('simple', row_data::text))",
    "CREATE INDEX IF NOT EXISTS ix_ge_ver_rel ON graph_edges (document_version_id, rel_type)",
    "CREATE INDEX IF NOT EXISTS ix_review_ver_state ON review_items (document_version_id, state, issue_type)",
    "CREATE INDEX IF NOT EXISTS ix_cov_ver_stage ON page_coverage (document_version_id, stage, state)",
    "CREATE INDEX IF NOT EXISTS ix_ps_toc ON page_sections (toc_node_id)",
]
