"""Classified knowledge graph read model (meta-graph / classification-graph views of the workspace).

    outline(vid, node_id=None)              document node (meta) + its TOC children; node_id = lazy children
    toc_pages(vid, node_id, offset, limit)  pages of one TOC node (or of the version) with per-category counts
    page_tree(page_id, limit_per_group)     classified page tree: page -> categories -> groups -> items
                                            (objects, regions, tables -> rows -> cells, entities, coverage, review)
                                            + links among the items and to outside nodes
    node_info(kind, id, limit)              everything linked to one node (right-hand panel)

The category / group mapping is the `graph_categories` ruleset (config/seed/graph/classified.yaml); the same
mapping is kept here as FALLBACK_RULES / FALLBACK_PARAMS for an unseeded database.

Queries are batched per kind (no per-node queries) and filtered on indexed columns (page_id, table_id,
table_row_id, src_id / tgt_id, target_id); groups are capped with `more` counts.
"""

from __future__ import annotations

import time
import uuid
from collections import defaultdict
from typing import Any

from eidos.registry.rules import evaluate_first
from eidos.ui_data.graph_explorer import edge_families, node_labels
from eidos.ui_data.read import _one, _rows

RULESET = "graph_categories"
COUNTED_KINDS = {"object", "table", "region", "entity"}  # what category / page / outline counts count
CATEGORY_KEYS = ("text", "table", "drawing", "metadata", "entities", "residual")
SEVERITY = {"high": 0, "medium": 1, "low": 2}

# ------------------------------------------------------------------------------------------ code fallback
_GROUPS: list[tuple[str, str, str, int]] = [  # key, label, category, order
    ("header", "Header", "text", 10), ("section_heading", "Section heading", "text", 20),
    ("paragraph", "Paragraph", "text", 30), ("note_instruction", "Note / Instruction", "text", 40),
    ("list", "Numbered or lettered list", "text", 50), ("list_item", "List item", "text", 51),
    ("text_label", "Text label", "text", 60), ("toc_entry", "TOC entry", "text", 65),
    ("formula", "Formula", "text", 70), ("boilerplate", "Boilerplate", "text", 80),
    ("footer", "Footer / page number", "text", 90), ("other_text", "Other text", "text", 99),
    ("table_title", "Table title", "table", 10), ("column_header", "Column header", "table", 20),
    ("table", "Table", "table", 30), ("table_row", "Table row", "table", 40), ("table_cell", "Table cell", "table", 45),
    ("revision_table", "Revision table", "table", 50), ("revision_entry", "Revision entry", "table", 55),
    ("drawing_region", "Drawing region / View", "drawing", 10), ("drawing_view", "View label", "drawing", 15),
    ("diagram_summary", "Diagram summary", "drawing", 18), ("symbol", "Symbol / Equipment symbol", "drawing", 20),
    ("equipment_tag", "Equipment tag", "drawing", 30), ("line_pipe", "Line / Pipe", "drawing", 40),
    ("connection", "Connection / Junction", "drawing", 50), ("legend", "Legend / Symbol key", "drawing", 60),
    ("legend_entry", "Legend entry", "drawing", 61), ("dimension", "Dimension / Level annotation", "drawing", 70),
    ("grid", "Drawing grid", "drawing", 80), ("callout", "Callout / Reference marker", "drawing", 90),
    ("figure", "Figure / image", "drawing", 95), ("other_drawing", "Other drawing item", "drawing", 99),
    ("title_block", "Title block", "metadata", 10), ("fields_project", "Project / client fields", "metadata", 11),
    ("fields_number", "Drawing number / revision fields", "metadata", 12),
    ("fields_people", "Prepared / checked / approved fields", "metadata", 13),
    ("fields_other", "Other fields", "metadata", 14), ("document_metadata", "Page metadata summary", "metadata", 20),
    ("datasheet", "Datasheet", "metadata", 30), ("datasheet_field", "Datasheet field", "metadata", 31),
    ("reference", "Reference to another drawing", "metadata", 40),
    ("resolved_reference", "Resolved reference", "metadata", 41), ("stamp", "Stamp / signature", "metadata", 50),
    ("residual_text", "Residual text", "residual", 10), ("residual_region", "Residual region", "residual", 20),
    ("coverage", "Coverage", "residual", 30), ("review", "Open review items", "residual", 40),
]
DRAWING_REGION_TYPES = ["drawing_area", "sheet", "drawing", "view", "detail", "inset", "key_plan", "panel",
                        "diagram", "figure"]
FALLBACK_PARAMS: dict[str, Any] = {
    "limit_per_group": 50, "max_cells_per_row": 40, "max_links": 2000, "coverage_stage": "coverage",
    "categories": [{"key": "text", "label": "Text objects", "color": "blue"},
                   {"key": "table", "label": "Table objects", "color": "orange"},
                   {"key": "drawing", "label": "Drawing objects", "color": "green"},
                   {"key": "metadata", "label": "Document metadata objects", "color": "amber"},
                   {"key": "entities", "label": "Engineering entities", "color": "pink"},
                   {"key": "residual", "label": "Residual & coverage", "color": "red"}],
    "groups": {k: {"label": lab, "category": c, "order": o} for k, lab, c, o in _GROUPS},
    "title_block_types": ["title_block"],
    "title_block_field_groups": {
        "fields_project": ["project", "client", "consultant", "contractor", "owner", "job_number", "unit", "service",
                           "item_no", "plant", "area", "location"],
        "fields_number": ["drawing_number", "document_number", "datasheet_number", "revision", "revision_purpose",
                          "sheet", "date", "scale", "title", "status"],
        "fields_people": ["drawn_by", "drawn", "prepared_by", "prepared", "designed_by", "checked_by", "checked",
                          "approved_by", "approved", "reviewed_by", "issued_by"]},
    "drawing_region_types": DRAWING_REGION_TYPES,
    "reference_object_types": ["reference_entry", "document_reference", "standard_reference", "drawing_reference"],
    "provenance_methods": {"docling": "docling", "rules": "rules", "deterministic": "rules", "hybrid": "rules",
                           "vlm": "vlm", "llm": "vlm", "manual": "human", "human": "human",
                           "human_review": "human", "coverage": "derived"},
    "verified_statuses": ["accepted", "corrected"],
}
# (rule id, priority, node, field -> allowed values, outputs)
_FB: list[tuple[str, int, str, dict, dict]] = [
    ("o_header", 10, "object", {"object_type": ["page_header", "header"]}, {"category": "text", "group": "header"}),
    ("o_footer", 10, "object", {"object_type": ["page_footer", "footer", "page_number"]},
     {"category": "text", "group": "footer"}),
    ("o_heading", 10, "object", {"object_type": ["heading", "section", "section_header", "title"]},
     {"category": "text", "group": "section_heading"}),
    ("o_paragraph", 10, "object", {"object_type": ["paragraph", "text_block", "text"]},
     {"category": "text", "group": "paragraph"}),
    ("o_note", 10, "object", {"object_type": ["note", "warning", "caution", "instruction", "requirement",
                                              "specification"]}, {"category": "text", "group": "note_instruction"}),
    ("o_list", 10, "object", {"object_type": ["list"]}, {"category": "text", "group": "list"}),
    ("o_list_item", 10, "object", {"object_type": ["list_item"]},
     {"category": "text", "group": "list", "nest": "parent", "nested_group": "list_item"}),
    ("o_caption", 10, "object", {"object_type": ["caption"]},
     {"category": "text", "group": "text_label", "nest_edge": "CAPTION_OF", "nested_group": "table_title"}),
    ("o_text_label", 10, "object", {"object_type": ["footnote", "key_value", "abbreviation", "definition", "label",
                                                    "text_label"]}, {"category": "text", "group": "text_label"}),
    ("o_toc_entry", 10, "object", {"object_type": ["toc_entry"]}, {"category": "text", "group": "toc_entry"}),
    ("o_formula", 10, "object", {"object_type": ["formula", "equation"]}, {"category": "text", "group": "formula"}),
    ("o_boilerplate", 10, "object", {"object_type": ["boilerplate"]}, {"category": "text", "group": "boilerplate"}),
    ("o_revision_table", 5, "object", {"object_type": ["table", "revision_table"], "object_subtype": ["revision_table"]},
     {"category": "table", "group": "revision_table"}),
    ("o_revision_table_type", 6, "object", {"object_type": ["revision_table"]},
     {"category": "table", "group": "revision_table"}),
    ("o_table", 10, "object", {"object_type": ["table", "schedule", "computational_table", "ref_dwg_table"]},
     {"category": "table", "group": "table"}),
    ("o_table_part", 10, "object", {"object_type": ["table_row", "table_cell"]},
     {"category": "table", "group": "table_row", "nest": "parent"}),
    ("o_revision", 10, "object", {"object_type": ["revision"]},
     {"category": "table", "group": "revision_entry", "nest": "parent"}),
    ("o_drawing_view", 10, "object", {"object_type": ["drawing_view", "view"]},
     {"category": "drawing", "group": "drawing_view", "nest": "view"}),
    ("o_finding_line", 5, "object", {"object_type": ["finding", "tag"], "object_subtype": ["line", "pipe", "pipe_spec"]},
     {"category": "drawing", "group": "line_pipe", "nest": "view"}),
    ("o_finding", 10, "object", {"object_type": ["finding", "tag", "equipment_tag"]},
     {"category": "drawing", "group": "equipment_tag", "nest": "view"}),
    ("o_component_line", 5, "object", {"object_type": ["diagram_component"],
                                       "object_subtype": ["line", "pipe", "cable", "duct", "tubing", "signal_line"]},
     {"category": "drawing", "group": "line_pipe", "nest": "view"}),
    ("o_component_connector", 5, "object", {"object_type": ["diagram_component"],
                                            "object_subtype": ["off_page_connector", "junction"]},
     {"category": "drawing", "group": "connection", "nest": "view"}),
    ("o_symbol", 10, "object", {"object_type": ["diagram_component", "symbol", "equipment_symbol"]},
     {"category": "drawing", "group": "symbol", "nest": "view"}),
    ("o_line", 10, "object", {"object_type": ["line", "pipe"]},
     {"category": "drawing", "group": "line_pipe", "nest": "view"}),
    ("o_connection", 10, "object", {"object_type": ["connection", "junction"]},
     {"category": "drawing", "group": "connection", "nest": "view"}),
    ("o_legend", 10, "object", {"object_type": ["legend"]}, {"category": "drawing", "group": "legend", "nest": "view"}),
    ("o_legend_entry", 10, "object", {"object_type": ["legend_entry"]},
     {"category": "drawing", "group": "legend", "nest": "parent_or_view", "nested_group": "legend_entry"}),
    ("o_dimension", 10, "object", {"object_type": ["dimension", "level", "elevation"]},
     {"category": "drawing", "group": "dimension", "nest": "view"}),
    ("o_grid", 10, "object", {"object_type": ["grid", "grid_line"]},
     {"category": "drawing", "group": "grid", "nest": "view"}),
    ("o_callout", 10, "object", {"object_type": ["callout", "section_marker", "reference_marker", "detail_marker"]},
     {"category": "drawing", "group": "callout", "nest": "view"}),
    ("o_diagram", 10, "object", {"object_type": ["diagram_summary", "diagram"]},
     {"category": "drawing", "group": "diagram_summary", "nest": "view"}),
    ("o_figure", 10, "object", {"object_type": ["figure", "image_graphic"]},
     {"category": "drawing", "group": "figure", "nest": "view"}),
    ("o_title_block", 10, "object", {"object_type": ["title_block"]}, {"category": "metadata", "group": "title_block"}),
    ("o_document_metadata", 10, "object", {"object_type": ["document_metadata"]},
     {"category": "metadata", "group": "document_metadata"}),
    ("o_datasheet", 10, "object", {"object_type": ["datasheet"]}, {"category": "metadata", "group": "datasheet"}),
    ("o_datasheet_field", 10, "object", {"object_type": ["datasheet_field", "datasheet_section"]},
     {"category": "metadata", "group": "datasheet", "nest": "parent", "nested_group": "datasheet_field"}),
    ("o_reference", 10, "object", {"object_type": ["reference_entry", "document_reference", "standard_reference",
                                                   "drawing_reference"]},
     {"category": "metadata", "group": "reference"}),
    ("o_stamp", 10, "object", {"object_type": ["stamp_or_signature"]}, {"category": "metadata", "group": "stamp"}),
    ("o_residual", 10, "object", {"object_type": ["residual_text", "residual"]},
     {"category": "residual", "group": "residual_text"}),
    ("o_unknown_vlm", 90, "object", {"extraction_method": ["vlm", "llm"]},
     {"category": "drawing", "group": "other_drawing", "nest": "view"}),
    ("o_unknown", 99, "object", {}, {"category": "text", "group": "other_text"}),
    ("r_header", 10, "region", {"region_type": ["page_header"]}, {"category": "text", "group": "header"}),
    ("r_footer", 10, "region", {"region_type": ["page_footer"]}, {"category": "text", "group": "footer"}),
    ("r_boilerplate", 10, "region", {"region_type": ["boilerplate"]}, {"category": "text", "group": "boilerplate"}),
    ("r_drawing", 10, "region", {"region_type": DRAWING_REGION_TYPES},
     {"category": "drawing", "group": "drawing_region", "nest": "view"}),
    ("r_residual", 10, "region", {"region_type": ["residual", "residual_ink", "residual_text"]},
     {"category": "residual", "group": "residual_region"}),
    ("r_other", 99, "region", {}, {"category": None}),
]


def _fallback_rules() -> list[dict]:
    rules: list[dict] = [{"id": "params", "kind": "params", "then": FALLBACK_PARAMS}]
    for rid, prio, node, conds, then in _FB:
        cs = [{"field": "node", "eq": node}, *({"field": f, "in": v} for f, v in conds.items())]
        rules.append({"id": rid, "priority": prio, "when": {"all": cs}, "then": then})
    return rules


FALLBACK_RULES = _fallback_rules()

# ------------------------------------------------------------------------------------------ config
_CFG: dict[str, Any] = {"at": 0.0, "cfg": None}
CFG_TTL_S = 30.0


def build_config(rules: list[dict], source: str) -> dict:
    params = dict(FALLBACK_PARAMS)
    for r in rules:
        if r.get("kind") == "params":
            params.update(r.get("then") or {})
    params["groups"] = dict(params["groups"])  # entity groups are added per request: never touch the fallback
    return {"params": params, "rules": [r for r in rules if r.get("kind") != "params"], "source": source,
            "memo": {}}


def load_config(force: bool = False) -> dict:
    """graph_categories ruleset (cached CFG_TTL_S seconds) over the code fallback."""
    now = time.monotonic()
    if not force and _CFG["cfg"] is not None and now - _CFG["at"] < CFG_TTL_S:
        return _CFG["cfg"]
    try:
        from eidos.registry import get_ruleset

        rules = get_ruleset(RULESET)
    except Exception:  # noqa: BLE001 - registry not migrated / seeded: fall back
        rules = []
    cfg = build_config(rules, "seed") if rules else build_config(FALLBACK_RULES, "fallback")
    _CFG.update(at=now, cfg=cfg)
    return cfg


def reset_config() -> None:
    _CFG.update(at=0.0, cfg=None)


def classify(cfg: dict, data: dict) -> dict:
    """{category, group, nest, nested_group, nest_edge, rule} for one object / region (memoised per type)."""
    key = tuple(sorted((k, v if isinstance(v, (str, int, float, type(None))) else str(v)) for k, v in data.items()))
    memo = cfg["memo"]
    if key not in memo:
        out = evaluate_first(cfg["rules"], data)
        if out is None:
            out = {"category": "text", "group": "other_text"} if data.get("node") == "object" else {"category": None}
        memo[key] = {"category": out.get("category"), "group": out.get("group"), "nest": out.get("nest") or "none",
                     "nested_group": out.get("nested_group"), "nest_edge": out.get("nest_edge"),
                     "rule": out.get("_rule")}
    return memo[key]


def classify_object(cfg: dict, o: dict) -> dict:
    return classify(cfg, {"node": "object", "object_type": o.get("object_type"),
                          "object_subtype": o.get("object_subtype"), "observed_type": o.get("observed_type"),
                          "extraction_method": o.get("extraction_method")})


def classify_region(cfg: dict, r: dict) -> dict:
    return classify(cfg, {"node": "region", "region_type": r.get("region_type"),
                          "region_subtype": r.get("region_subtype"), "detector": r.get("detector")})


def group_meta(cfg: dict, key: str) -> dict:
    g = cfg["params"]["groups"].get(key)
    if g:
        return g
    if key.startswith("entity."):
        return {"label": key[7:].replace("_", " ").capitalize(), "category": "entities", "order": 50}
    return {"label": key.replace("_", " ").capitalize(), "category": None, "order": 99}


def categories(cfg: dict) -> list[dict]:
    return list(cfg["params"]["categories"])


# ------------------------------------------------------------------------------------------ helpers
def _u(v) -> uuid.UUID | None:
    if v is None or isinstance(v, uuid.UUID):
        return v
    try:
        return uuid.UUID(str(v))
    except (ValueError, TypeError, AttributeError):
        return None


def _uids(values) -> list[uuid.UUID]:
    out, seen = [], set()
    for v in values:
        u = _u(v)
        if u is not None and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _clip(s: str | None, n: int = 80) -> str | None:
    if s is None:
        return None
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _bkey(bbox: dict | None) -> tuple:
    if isinstance(bbox, dict) and "y0" in bbox:
        try:
            return (round(float(bbox["y0"]), 3), round(float(bbox.get("x0", 0)), 3))
        except (TypeError, ValueError):
            pass
    return (9.0, 9.0)


def _prov_method(cfg: dict, raw: str | None, verification: str | None = None) -> str:
    p = cfg["params"]
    if verification and verification in (p.get("verified_statuses") or []):
        return "verified"
    raw = (raw or "").lower()
    pm = p.get("provenance_methods") or {}
    return pm.get(raw) or pm.get(raw.split(":")[0]) or "derived"


def _provenance(cfg: dict, *, raw: str | None, verification: str | None = None, confidence=None,
                run: dict | None = None, stage: str | None = None, run_id: str | None = None) -> dict:
    out: dict[str, Any] = {"method": _prov_method(cfg, raw, verification), "extraction_method": raw,
                           "confidence": confidence, "stage": stage, "run_id": run_id}
    if run:
        out.update(run_id=run["id"], stage=run.get("stage") or stage, model=run.get("model_name"),
                   provider=run.get("provider"), model_version=run.get("model_version"),
                   prompt_key=run.get("prompt_key"), prompt_version=run.get("prompt_version"),
                   run_status=run.get("status"))
    return {k: v for k, v in out.items() if v is not None}


def _runs(ids) -> dict[str, dict]:
    ids = _uids(ids)
    if not ids:
        return {}
    rows = _rows("""SELECT er.id, er.stage, er.provider, er.model_name, er.model_version, er.status,
                           pt.prompt_key, pt.version AS prompt_version
                    FROM extraction_runs er LEFT JOIN prompt_templates pt ON pt.id = er.prompt_version_id
                    WHERE er.id = ANY(:ids)""", ids=ids)
    return {r["id"]: r for r in rows}


def _run_of(runs: dict, row: dict) -> dict | None:
    return runs.get(row.get("extraction_run_id") or "") or runs.get(row.get("meta_run_id") or "")


def _toc_label(r: dict) -> str:
    return " ".join(x for x in (r.get("doc_number"), r.get("title")) if x) or (r.get("node_type") or "section")


def _page_label(r: dict) -> str:
    return f"Page {r['page_number']}" + (f" ({r['printed_label']})" if r.get("printed_label") else "")


def _version_node(vid: str) -> dict:
    r = _one("""SELECT v.id, coalesce(d.title, d.filename) AS label, d.filename FROM document_versions v
                JOIN documents d ON d.id = v.document_id WHERE v.id = :vid""", vid=vid)
    return {"kind": "document_version", "id": vid, "label": (r or {}).get("label") or "Document"}


def _toc_chain(toc_id: str | None) -> list[dict]:
    if not toc_id:
        return []
    rows = _rows("""WITH RECURSIVE c AS (
                      SELECT id, parent_id, node_type, doc_number, title, start_page, end_page, 0 AS lvl
                      FROM toc_nodes WHERE id = :toc_id
                      UNION ALL
                      SELECT t.id, t.parent_id, t.node_type, t.doc_number, t.title, t.start_page, t.end_page,
                             c.lvl + 1 FROM toc_nodes t JOIN c ON t.id = c.parent_id WHERE c.lvl < 32)
                    SELECT * FROM c ORDER BY lvl DESC""", toc_id=toc_id)
    return [{"kind": "toc_node", "id": r["id"], "label": _toc_label(r), "node_type": r["node_type"],
             "span": [r["start_page"], r["end_page"]]} for r in rows]


def _region_chain(region_id: str | None) -> list[dict]:
    if not region_id:
        return []
    rows = _rows("""WITH RECURSIVE c AS (
                      SELECT id, parent_region_id, region_type, label, 0 AS lvl FROM regions WHERE id = :region_id
                      UNION ALL
                      SELECT r.id, r.parent_region_id, r.region_type, r.label, c.lvl + 1
                      FROM regions r JOIN c ON r.id = c.parent_region_id WHERE c.lvl < 32)
                    SELECT * FROM c ORDER BY lvl DESC""", region_id=region_id)
    return [{"kind": "region", "id": r["id"], "label": r["label"] or r["region_type"], "type": r["region_type"]}
            for r in rows]


def _object_chain(object_id: str | None) -> list[dict]:
    if not object_id:
        return []
    rows = _rows("""WITH RECURSIVE c AS (
                      SELECT id, parent_object_id, object_type, title, content_text, 0 AS lvl
                      FROM information_objects WHERE id = :object_id
                      UNION ALL
                      SELECT o.id, o.parent_object_id, o.object_type, o.title, o.content_text, c.lvl + 1
                      FROM information_objects o JOIN c ON o.id = c.parent_object_id WHERE c.lvl < 32)
                    SELECT id, object_type, title, left(content_text, 80) AS text, lvl FROM c
                    ORDER BY lvl DESC""", object_id=object_id)
    return [{"kind": "object", "id": r["id"], "label": _clip(r["title"] or r["text"]) or r["object_type"],
             "type": r["object_type"]} for r in rows]


def _page_row(page_id: str) -> dict | None:
    return _one("""SELECT p.id, p.document_version_id, p.page_number, p.printed_label, p.page_family, p.toc_node_id,
                          p.pack_page_number, p.width, p.height, p.summary, left(p.full_text, 2000) AS full_text,
                          p.page_classifications, p.text_layer
                   FROM pages p WHERE p.id = :page_id""", page_id=page_id)


def _page_ancestors(page: dict) -> list[dict]:
    return [_version_node(page["document_version_id"]), *_toc_chain(page.get("toc_node_id"))]


def _page_ref(page: dict) -> dict:
    return {"kind": "page", "id": page["id"], "label": _page_label(page), "page_number": page["page_number"]}


def _labels(pairs: list[tuple[str, str]]) -> dict[str, dict]:
    """node_labels + the kinds it does not know (cell, reference, coverage, review)."""
    own: dict[str, list[uuid.UUID]] = defaultdict(list)
    rest = []
    for k, i in pairs:
        if k in ("cell", "reference", "coverage", "review"):
            own[k].append(_u(i))
        else:
            rest.append((k, i))
    out = {str(k): v for k, v in node_labels(rest).items()} if rest else {}
    sql = {
        "cell": """SELECT c.id, coalesce(c.value_raw, '(empty)') AS label, 'cell r' || c.row_index || ' c' ||
                          c.column_index AS detail, p.page_number, p.id AS page_id, c.bbox_normalized AS bbox
                   FROM table_cells c JOIN extracted_tables x ON x.id = c.table_id JOIN pages p ON p.id = x.page_id
                   WHERE c.id = ANY(:ids)""",
        "reference": """SELECT d.id, d.referenced_identifier AS label, d.reference_type AS detail, p.page_number,
                               p.id AS page_id, d.bbox_normalized AS bbox
                        FROM document_references d JOIN pages p ON p.id = d.source_page_id WHERE d.id = ANY(:ids)""",
        "coverage": """SELECT c.id, c.stage || ': ' || c.state AS label, 'coverage' AS detail, p.page_number,
                              p.id AS page_id, NULL::jsonb AS bbox
                       FROM page_coverage c JOIN pages p ON p.id = c.page_id WHERE c.id = ANY(:ids)""",
        "review": """SELECT r.id, r.summary AS label, r.issue_type AS detail, p.page_number, p.id AS page_id,
                            NULL::jsonb AS bbox
                     FROM review_items r LEFT JOIN pages p ON p.id = r.page_id WHERE r.id = ANY(:ids)""",
    }
    for k, ids in own.items():
        ids = [i for i in ids if i]
        for r in _rows(sql[k], ids=ids) if ids else []:
            out[r["id"]] = {"label": r["label"], "detail": r["detail"], "page_number": r["page_number"],
                            "page_id": r["page_id"], "bbox": r["bbox"]}
    return out


def _other(kind: str, oid: str, labels: dict) -> dict:
    lab = labels.get(str(oid), {})
    return {"kind": kind, "id": str(oid), "label": lab.get("label") or f"{kind} {str(oid)[:8]}",
            "detail": lab.get("detail"), "page_number": lab.get("page_number"), "page_id": lab.get("page_id"),
            "bbox": lab.get("bbox")}


# ------------------------------------------------------------------------------------------ outline
def _version_meta(vid: str, cfg: dict) -> dict:
    stage = cfg["params"]["coverage_stage"]
    counts = _one("""SELECT (SELECT count(*) FROM pages WHERE document_version_id = :vid) AS pages,
                            (SELECT count(*) FROM toc_nodes WHERE document_version_id = :vid
                               AND node_type = 'document') AS documents,
                            (SELECT count(*) FROM toc_nodes WHERE document_version_id = :vid) AS toc_nodes,
                            (SELECT count(*) FROM entities WHERE document_version_id = :vid) AS entities,
                            (SELECT count(*) FROM review_items WHERE document_version_id = :vid
                               AND state = 'open') AS open_reviews,
                            (SELECT count(*) FROM graph_edges WHERE document_version_id = :vid) AS stored_edges""",
                  vid=vid) or {}
    cov = {r["state"]: r["n"] for r in _rows(
        "SELECT state, count(*) AS n FROM page_coverage WHERE document_version_id = :vid AND stage = :stage "
        "GROUP BY state", vid=vid, stage=stage)}
    if counts.get("pages"):
        missing = counts["pages"] - sum(cov.values())
        if missing > 0:
            cov["missing"] = missing
    by_cat = dict.fromkeys(CATEGORY_KEYS, 0)
    n_obj = 0
    for r in _rows("""SELECT object_type, object_subtype, observed_type, extraction_method, count(*) AS n
                      FROM information_objects WHERE document_version_id = :vid GROUP BY 1, 2, 3, 4""", vid=vid):
        c = classify_object(cfg, r)["category"]
        n_obj += r["n"]
        if c:
            by_cat[c] = by_cat.get(c, 0) + r["n"]
    for r in _rows("""SELECT region_type, region_subtype, detector, count(*) AS n FROM regions
                      WHERE document_version_id = :vid GROUP BY 1, 2, 3""", vid=vid):
        c = classify_region(cfg, r)["category"]
        if c:
            by_cat[c] = by_cat.get(c, 0) + r["n"]
    by_cat["entities"] = counts.get("entities") or 0
    run = _one("""SELECT id, state, preset, current_stage, progress, created_at, started_at, finished_at
                  FROM pipeline_runs WHERE document_version_id = :vid ORDER BY created_at DESC LIMIT 1""", vid=vid)
    if run:
        run["pct"] = (run.pop("progress") or {}).get("pct")
    xrun = _one("""SELECT id, stage, provider, model_name, status, started_at, completed_at FROM extraction_runs
                   WHERE document_version_id = :vid ORDER BY started_at DESC LIMIT 1""", vid=vid)
    return {**counts, "objects": n_obj, "coverage_states": cov, "objects_by_category": by_cat,
            "latest_run": run, "latest_extraction_run": xrun}


def _toc_children(vid: str, parent_id: str | None, cfg: dict, only: str | None = None) -> list[dict]:
    """TOC nodes under parent_id (None = roots) with page / object / coverage aggregates; only = just that node."""
    where = ("t.id = :only" if only else "t.parent_id = :parent_id" if parent_id else "t.parent_id IS NULL")
    kids = _rows(f"""
        SELECT t.id, t.node_type, t.doc_number, t.title, t.doc_kind, t.discipline, t.start_page, t.end_page,
               t.pack_start_page, t.pack_end_page, t.order_index, t.depth, t.verification_status, t.confidence,
               t.in_file, (SELECT count(*) FROM toc_nodes c WHERE c.parent_id = t.id) AS children_count
        FROM toc_nodes t WHERE t.document_version_id = :vid AND {where}
        ORDER BY t.order_index, t.start_page NULLS LAST, t.title""", vid=vid, parent_id=parent_id, only=only)
    if not kids:
        return []
    agg = _rows("""
        WITH k AS (SELECT id, start_page, end_page FROM toc_nodes WHERE id = ANY(:ids)),
        kp AS (
          SELECT k.id AS toc_id, ps.page_id FROM k JOIN page_sections ps ON ps.toc_node_id = k.id
          UNION
          SELECT k.id, p.id FROM k JOIN pages p ON p.document_version_id = :vid
            AND p.page_number BETWEEN k.start_page AND k.end_page
          WHERE NOT EXISTS (SELECT 1 FROM page_sections ps WHERE ps.toc_node_id = k.id))
        SELECT kp.toc_id, c.state, count(*) AS pages, coalesce(sum(oc.n), 0) AS objects,
               coalesce(sum(rv.n), 0) AS review_open
        FROM kp
        LEFT JOIN page_coverage c ON c.page_id = kp.page_id AND c.stage = :stage
        LEFT JOIN LATERAL (SELECT count(*) AS n FROM information_objects o WHERE o.page_id = kp.page_id) oc ON true
        LEFT JOIN LATERAL (SELECT count(*) AS n FROM review_items r WHERE r.page_id = kp.page_id
                             AND r.state = 'open') rv ON true
        GROUP BY kp.toc_id, c.state""", ids=_uids(k["id"] for k in kids), vid=vid,
                stage=cfg["params"]["coverage_stage"])
    per: dict[str, dict] = defaultdict(lambda: {"pages": 0, "objects": 0, "review_open": 0, "coverage": {}})
    for r in agg:
        a = per[r["toc_id"]]
        a["pages"] += r["pages"]
        a["objects"] += int(r["objects"])
        a["review_open"] += int(r["review_open"])
        a["coverage"][r["state"] or "missing"] = a["coverage"].get(r["state"] or "missing", 0) + r["pages"]
    out = []
    for k in kids:
        a = per[k["id"]]
        out.append({"id": k["id"], "kind": "toc_node", "node_type": k["node_type"], "label": _toc_label(k),
                    "title": k["title"], "doc_number": k["doc_number"], "doc_kind": k["doc_kind"],
                    "discipline": k["discipline"], "span": [k["start_page"], k["end_page"]],
                    "pack_span": [k["pack_start_page"], k["pack_end_page"]], "depth": k["depth"],
                    "verification_status": k["verification_status"], "confidence": k["confidence"],
                    "in_file": k["in_file"], "pages_count": a["pages"], "objects_count": a["objects"],
                    "review_open": a["review_open"], "coverage": a["coverage"],
                    "children_count": k["children_count"], "has_children": k["children_count"] > 0})
    return out


def outline(vid: str, node_id: str | None = None) -> dict | None:
    """Document node with meta + its top TOC nodes; with node_id, that TOC node + its children (lazy)."""
    cfg = load_config()
    if node_id is None:
        doc = _one("""SELECT v.id, coalesce(d.title, d.filename) AS label, d.filename, d.document_type,
                             v.version_label, v.status, v.frozen_at, d.total_pages
                      FROM document_versions v JOIN documents d ON d.id = v.document_id WHERE v.id = :vid""", vid=vid)
        if doc is None:
            return None
        children = _toc_children(vid, None, cfg)
        return {"id": vid, "kind": "document_version", "label": doc["label"], "filename": doc["filename"],
                "document_type": doc["document_type"], "version_label": doc["version_label"],
                "status": doc["status"], "frozen_at": doc["frozen_at"], "meta": _version_meta(vid, cfg),
                "categories": categories(cfg), "children": children, "has_children": bool(children)}
    node = _one("SELECT id, parent_id FROM toc_nodes WHERE id = :node_id AND document_version_id = :vid",
                node_id=node_id, vid=vid)
    if node is None:
        return None
    me = next(iter(_toc_children(vid, None, cfg, only=node_id)), {"id": node["id"], "kind": "toc_node"})
    return {**me, "children": _toc_children(vid, node_id, cfg)}


# ------------------------------------------------------------------------------------------ page counts
def page_category_counts(page_ids: list, cfg: dict | None = None) -> dict[str, dict]:
    """page_id -> {category: n} (objects + tree regions + linked entities), batched for all pages."""
    cfg = cfg or load_config()
    ids = _uids(page_ids)
    out: dict[str, dict] = {str(i): dict.fromkeys(CATEGORY_KEYS, 0) for i in ids}
    if not ids:
        return out
    for r in _rows("""SELECT page_id, object_type, object_subtype, observed_type, extraction_method, count(*) AS n
                      FROM information_objects WHERE page_id = ANY(:ids) GROUP BY 1, 2, 3, 4, 5""", ids=ids):
        c = classify_object(cfg, r)["category"]
        if c:
            out[r["page_id"]][c] += r["n"]
    for r in _rows("""SELECT page_id, region_type, region_subtype, detector, count(*) AS n FROM regions
                      WHERE page_id = ANY(:ids) GROUP BY 1, 2, 3, 4""", ids=ids):
        c = classify_region(cfg, r)["category"]
        if c:
            out[r["page_id"]][c] += r["n"]
    for r in _rows("""
        SELECT page_id, count(DISTINCT eid) AS n FROM (
          SELECT o.page_id, oe.entity_id AS eid FROM object_entities oe
            JOIN information_objects o ON o.id = oe.information_object_id WHERE o.page_id = ANY(:ids)
          UNION ALL SELECT g.page_id, g.src_id FROM graph_edges g WHERE g.page_id = ANY(:ids) AND g.src_kind = 'entity'
          UNION ALL SELECT g.page_id, g.tgt_id FROM graph_edges g WHERE g.page_id = ANY(:ids) AND g.tgt_kind = 'entity'
          UNION ALL SELECT r.page_id, r.source_entity_id FROM relationships r WHERE r.page_id = ANY(:ids)
          UNION ALL SELECT r.page_id, r.target_entity_id FROM relationships r WHERE r.page_id = ANY(:ids)) q
        GROUP BY page_id""", ids=ids):
        out[r["page_id"]]["entities"] = r["n"]
    return out


def _coverage_states(page_ids: list, stage: str) -> dict[str, str]:
    """page_id -> coverage state of the roll-up stage (else the worst state over all stages)."""
    rank = {"failed": 0, "partial": 1, "skipped": 2, "complete": 3}
    out: dict[str, tuple] = {}
    for r in _rows("SELECT page_id, stage, state FROM page_coverage WHERE page_id = ANY(:ids)", ids=_uids(page_ids)):
        cur = out.get(r["page_id"])
        cand = (r["stage"] == stage, -rank.get(r["state"], 1), r["state"])
        if cur is None or cand > cur:
            out[r["page_id"]] = cand
    return {k: v[2] for k, v in out.items()}


def toc_pages(vid: str, node_id: str, offset: int = 0, limit: int = 50) -> tuple[list[dict], int] | None:
    """Pages of a TOC node (page_sections membership, else its page span; node_id == vid: every page)."""
    cfg = load_config()
    if str(node_id) == str(vid):
        src = "SELECT id FROM pages WHERE document_version_id = :vid"
    else:
        node = _one("""SELECT id, start_page, end_page,
                              EXISTS (SELECT 1 FROM page_sections ps WHERE ps.toc_node_id = t.id) AS has_ps
                       FROM toc_nodes t WHERE id = :node_id AND document_version_id = :vid""",
                    node_id=node_id, vid=vid)
        if node is None:
            return None
        src = ("SELECT page_id FROM page_sections WHERE toc_node_id = :node_id" if node["has_ps"] else
               "SELECT id FROM pages WHERE document_version_id = :vid AND page_number BETWEEN "
               "coalesce(CAST(:sp AS int), -1) AND coalesce(CAST(:ep AS int), -1)")
    params = {"vid": vid, "node_id": node_id}
    if str(node_id) != str(vid) and not node["has_ps"]:
        params.update(sp=node["start_page"], ep=node["end_page"])
    rows = _rows(f"""SELECT p.id AS page_id, p.page_number, p.printed_label, p.page_family AS family,
                            count(*) OVER () AS total
                     FROM pages p WHERE p.id IN ({src}) ORDER BY p.page_number OFFSET :off LIMIT :lim""",
                 **params, off=int(offset), lim=int(limit))
    total = rows[0]["total"] if rows else _one(f"SELECT count(*) AS n FROM ({src}) q", **params)["n"]
    pids = [r["page_id"] for r in rows]
    counts = page_category_counts(pids, cfg)
    cov = _coverage_states(pids, cfg["params"]["coverage_stage"])
    rev = {r["page_id"]: r["n"] for r in _rows(
        "SELECT page_id, count(*) AS n FROM review_items WHERE page_id = ANY(:ids) AND state = 'open' "
        "GROUP BY page_id", ids=_uids(pids))} if pids else {}
    out = [{"page_id": r["page_id"], "page_number": r["page_number"], "printed_label": r["printed_label"],
            "family": r["family"], "counts_by_category": counts.get(r["page_id"], {}),
            "coverage_state": cov.get(r["page_id"]), "review_open": rev.get(r["page_id"], 0)} for r in rows]
    return out, int(total)


# ------------------------------------------------------------------------------------------ page tree
class _Tree:
    """Assembles the classified tree of one page from batched rows."""

    def __init__(self, cfg: dict, page: dict, limit: int):
        self.cfg, self.page, self.limit = cfg, page, limit
        self.pid = page["id"]
        self.nodes: dict[str, dict] = {}      # tree id -> node (no children yet)
        self.parent: dict[str, tuple[str, str]] = {}  # tree id -> (parent tree id, group key)
        self.totals: dict[tuple[str, str], int] = {}  # (parent, group) -> total when SQL-capped
        self.alias: dict[str, str] = {}       # raw id -> tree id (extracted table id -> its object id)

    def cat_id(self, cat: str) -> str:
        return f"cat:{self.pid}:{cat}"

    def group_id(self, parent: str, group: str) -> str:
        p = parent.split(":")[-1] if parent.startswith("cat:") else parent
        return f"grp:{self.pid}:{group}:{p}"

    def add(self, nid: str, kind: str, ref: dict | None, label: str | None, *, category: str | None,
            subtype=None, type_=None, bbox=None, prov=None, sort=None, **extra) -> dict:
        n = {"id": nid, "kind": kind, "ref": ref, "label": label or kind, "subtype": subtype, "type": type_,
             "category": category, "count": 0, "provenance": prov, "bbox": bbox, "page_id": self.pid, **extra}
        s = sort if sort is not None else (*_bkey(bbox), "")
        n["_sort"] = (float(s[0]), float(s[1]), (label or "").lower())  # one comparable shape for every node
        self.nodes[nid] = n
        return n

    def place(self, nid: str, parent: str, group: str) -> None:
        self.parent[nid] = (parent, group)

    def ancestors(self, nid: str) -> list[str]:
        out, cur, seen = [], nid, {nid}
        while cur in self.parent:
            cur = self.parent[cur][0]
            if cur in seen:
                break
            seen.add(cur)
            out.append(cur)
        return out

    def fix_cycles(self) -> None:
        for nid in list(self.parent):
            cur, seen = nid, set()
            while cur in self.parent and not cur.startswith("cat:"):
                if cur in seen:
                    n = self.nodes[nid]
                    self.parent[nid] = (self.cat_id(n["category"] or "text"), n.get("_group") or "other_text")
                    break
                seen.add(cur)
                cur = self.parent[cur][0]

    def root_category(self, nid: str) -> str | None:
        for a in [nid, *self.ancestors(nid)]:
            if a.startswith("cat:"):
                return a.split(":")[-1]
        return None

    def emit(self) -> tuple[dict, set[str], dict[str, str]]:
        kids: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for nid, (par, grp) in self.parent.items():
            kids[par][grp].append(nid)
        shown: set[str] = set()
        group_of: dict[str, str] = {}  # every placed node -> id of the group node holding it

        def order(g):
            m = group_meta(self.cfg, g)
            return (m.get("order", 99), m["label"])

        def build(nid: str) -> dict:
            n = {k: v for k, v in self.nodes[nid].items() if not k.startswith("_")}
            shown.add(nid)
            children, total_items = [], 0
            for g in sorted(kids.get(nid, {}), key=order):
                items = sorted(kids[nid][g], key=lambda i: self.nodes[i]["_sort"])
                total = max(self.totals.get((nid, g), 0), len(items))
                gid = self.group_id(nid, g)
                for i in items:
                    group_of[i] = gid
                show = items if g == "categories" else items[: self.limit]
                meta = group_meta(self.cfg, g)
                children.append({"id": gid, "kind": "group", "ref": None, "label": meta["label"], "subtype": g,
                                 "type": None, "category": meta.get("category") or n.get("category"),
                                 "count": total, "more": max(0, total - len(show)), "provenance": None,
                                 "bbox": None, "page_id": self.pid, "children": [build(i) for i in show]})
                shown.add(gid)
                total_items += total
            n["children"] = children
            if n["kind"] not in ("category", "page"):
                n["count"] = total_items
            return n

        root = build(self.pid)
        return root, shown, group_of


def page_tree(page_id: str, limit_per_group: int | None = None) -> dict | None:
    """Classified page tree + links (see module docstring)."""
    cfg = load_config()
    P = cfg["params"]
    page = _page_row(page_id)
    if page is None:
        return None
    pid, vid = page["id"], page["document_version_id"]
    limit = int(limit_per_group or P["limit_per_group"])
    tb_types = list(P.get("title_block_types") or ["title_block"])
    t = _Tree(cfg, page, limit)

    # ---------------------------------------------------------------- batched reads (all keyed by page_id)
    objs = _rows("""SELECT o.id, o.object_type, o.object_subtype, o.observed_type, o.normalized_type, o.status,
                           o.title, left(o.content_text, 160) AS text, o.bbox_normalized AS bbox, o.region_id,
                           o.parent_object_id, o.extraction_method, o.extraction_run_id, o.confidence,
                           o.verification_status, o.metadata->>'stage' AS stage, o.metadata->>'run_id' AS meta_run_id,
                           CASE WHEN o.object_type = ANY(:tb) THEN o.structured_content END AS structured
                    FROM information_objects o WHERE o.page_id = :page_id""", page_id=pid, tb=tb_types)
    regs = _rows("""SELECT r.id, r.region_type, r.region_subtype, r.label, r.bbox_normalized AS bbox,
                           r.parent_region_id, r.detector, r.extraction_run_id, r.confidence, r.reading_order,
                           r.metadata->>'stage' AS stage, r.metadata->>'run_id' AS meta_run_id
                    FROM regions r WHERE r.page_id = :page_id""", page_id=pid)
    tabs = _rows("""SELECT x.id, x.information_object_id, x.title, x.n_rows, x.n_cols, x.table_group_id,
                           x.fragment_index FROM extracted_tables x WHERE x.page_id = :page_id""", page_id=pid)
    tab_ids = _uids(x["id"] for x in tabs)
    rows = _rows("""SELECT * FROM (
                      SELECT r.id, r.table_id, r.row_index, r.row_type, r.row_data, r.normalized_bbox AS bbox,
                             count(*) OVER (PARTITION BY r.table_id, (r.row_type = 'header')) AS total,
                             row_number() OVER (PARTITION BY r.table_id, (r.row_type = 'header')
                                                ORDER BY r.row_index) AS rn
                      FROM table_rows r WHERE r.table_id = ANY(:ids)) q
                    WHERE rn <= :lim ORDER BY table_id, row_index""", ids=tab_ids, lim=limit) if tab_ids else []
    row_ids = _uids(r["id"] for r in rows)
    cells = _rows("""SELECT * FROM (
                       SELECT c.id, c.table_row_id, c.table_id, c.row_index, c.column_index, c.value_raw, c.unit,
                              c.cell_type, c.bbox_normalized AS bbox,
                              count(*) OVER (PARTITION BY c.table_row_id) AS total,
                              row_number() OVER (PARTITION BY c.table_row_id ORDER BY c.column_index) AS rn
                       FROM table_cells c WHERE c.table_row_id = ANY(:ids)) q WHERE rn <= :lim""",
                  ids=row_ids, lim=int(P["max_cells_per_row"])) if row_ids else []
    runs = _runs([*(o["extraction_run_id"] for o in objs), *(o["meta_run_id"] for o in objs),
                  *(r["extraction_run_id"] for r in regs), *(r["meta_run_id"] for r in regs)])
    oents = _rows("""SELECT oe.id, oe.information_object_id AS object_id, oe.entity_id, oe.association_type,
                            oe.confidence
                     FROM object_entities oe JOIN information_objects o ON o.id = oe.information_object_id
                     WHERE o.page_id = :page_id""", page_id=pid)
    rels = _rows("""SELECT r.id, r.relationship_type, r.source_entity_id, r.target_entity_id, r.extraction_method,
                           r.confidence, r.verification_status
                    FROM relationships r WHERE r.page_id = :page_id""", page_id=pid)
    refs = _rows("""SELECT d.id, d.source_information_object_id AS object_id, d.referenced_identifier,
                           d.referenced_toc_node_id, d.reference_type, d.resolution_status, d.bbox_normalized AS bbox,
                           d.metadata->>'stage' AS stage, t.doc_number, t.title AS ref_title, t.start_page AS ref_page,
                           t.document_version_id AS ref_version
                    FROM document_references d LEFT JOIN toc_nodes t ON t.id = d.referenced_toc_node_id
                    WHERE d.source_page_id = :page_id""", page_id=pid)
    covs = _rows("""SELECT id, stage, state, metrics, gaps, review_count FROM page_coverage WHERE page_id = :page_id
                    ORDER BY stage""", page_id=pid)

    item_ids = _uids([pid, *(o["id"] for o in objs), *(r["id"] for r in regs), *tab_ids, *row_ids,
                      *(c["id"] for c in cells)])
    ent_ids = set(_uids([*(e["entity_id"] for e in oents), *(r["source_entity_id"] for r in rels),
                         *(r["target_entity_id"] for r in rels)]))
    edge_sql = """SELECT g.id, g.rel_type, g.src_kind, g.src_id, g.tgt_kind, g.tgt_id, g.method, g.tier, g.status,
                         g.confidence, g.stage, g.page_id
                  FROM graph_edges g WHERE g.document_version_id = :vid AND ({cond}) ORDER BY g.rel_type, g.id
                  LIMIT :lim"""
    max_links = int(P["max_links"])
    edges = _rows(edge_sql.format(cond="g.page_id = :page_id OR g.src_id = ANY(:ids) OR g.tgt_id = ANY(:ids)"),
                  vid=vid, page_id=pid, ids=[*item_ids, *ent_ids], lim=max_links + 1)
    new_ents = set(_uids([*(e["src_id"] for e in edges if e["src_kind"] == "entity"),
                          *(e["tgt_id"] for e in edges if e["tgt_kind"] == "entity")])) - ent_ids
    if new_ents:  # entities found through edges: their other edges (outside links) too
        seen = {e["id"] for e in edges}
        edges += [e for e in _rows(edge_sql.format(cond="g.src_id = ANY(:ids) OR g.tgt_id = ANY(:ids)"), vid=vid,
                                   ids=list(new_ents), lim=max_links + 1) if e["id"] not in seen]
        ent_ids |= new_ents
    ents = _rows("""SELECT e.id, e.entity_type, e.entity_subtype, e.canonical_name, e.canonical_identifier,
                           e.resolution_status, e.occurrence_count, e.metadata->>'source' AS source,
                           e.metadata->>'stage' AS stage, e.metadata->>'run_id' AS run_id
                    FROM entities e WHERE e.id = ANY(:ids)""", ids=list(ent_ids)) if ent_ids else []
    ent_labels = {r["key"]: r["label"] for r in _rows(
        "SELECT DISTINCT ON (key) key, label FROM taxonomy_types WHERE taxonomy = 'entity_type' AND key = ANY(:k) "
        "ORDER BY key, version DESC", k=sorted({e["entity_type"] for e in ents}))} if ents else {}

    # ---------------------------------------------------------------- category nodes
    t.add(pid, "page", {"kind": "page", "id": pid}, _page_label(page), category=None, subtype=page["page_family"],
          type_="page", prov={"method": "derived"}, page_number=page["page_number"],
          printed_label=page["printed_label"])
    for i, c in enumerate(categories(cfg)):
        cid = t.cat_id(c["key"])
        t.add(cid, "category", None, c["label"], category=c["key"], subtype=c["key"], sort=(i, 0),
              color=c.get("color"))
        t.place(cid, pid, "categories")

    # ---------------------------------------------------------------- regions
    reg_by = {r["id"]: r for r in regs}
    drawing_types = set(P.get("drawing_region_types") or DRAWING_REGION_TYPES)
    drawing_regions: set[str] = set()
    for r in regs:
        cls = classify_region(cfg, r)
        if not cls["category"]:
            continue
        prov = _provenance(cfg, raw=r["detector"], confidence=r["confidence"], run=_run_of(runs, r),
                           stage=r["stage"], run_id=r["meta_run_id"])
        n = t.add(r["id"], "region", {"kind": "region", "id": r["id"]}, r["label"] or r["region_type"],
                  category=cls["category"], subtype=r["region_subtype"], type_=r["region_type"], bbox=r["bbox"],
                  prov=prov)
        n["_group"], n["_cls"] = cls["group"], cls
        if r["region_type"] in drawing_types or cls["group"] == "drawing_region":
            drawing_regions.add(r["id"])

    anchor_memo: dict[str | None, str | None] = {}

    def anchor(rid: str | None) -> str | None:
        """Nearest drawing region at or above region rid."""
        start, cur, seen = rid, rid, set()
        while cur and cur not in seen:
            if cur in anchor_memo:
                anchor_memo[start] = anchor_memo[cur]
                return anchor_memo[cur]
            seen.add(cur)
            if cur in drawing_regions:
                anchor_memo[start] = cur
                return cur
            cur = (reg_by.get(cur) or {}).get("parent_region_id")
        anchor_memo[start] = None
        return None

    for rid in list(t.nodes):
        n = t.nodes[rid]
        if n["kind"] != "region":
            continue
        cls = n["_cls"]
        par = anchor(reg_by[rid]["parent_region_id"]) if cls["nest"] in ("view", "parent_or_view") else None
        if par and par != rid:
            t.place(rid, par, cls["nested_group"] or cls["group"])
        else:
            t.place(rid, t.cat_id(cls["category"]), cls["group"])

    # ---------------------------------------------------------------- objects (+ tables, title-block fields)
    tab_by_obj = {x["information_object_id"]: x for x in tabs}
    in_view: dict[str, str] = {}
    out_edges: dict[tuple[str, str], list[str]] = defaultdict(list)
    for e in edges:
        out_edges[(e["src_id"], e["rel_type"])].append(e["tgt_id"])
        if e["rel_type"] == "IN_VIEW" and e["tgt_id"] in drawing_regions:
            in_view.setdefault(e["src_id"], e["tgt_id"])
    field_groups = {f: g for g, fs in (P.get("title_block_field_groups") or {}).items() for f in fs}
    obj_cls: dict[str, dict] = {}
    for o in objs:
        cls = classify_object(cfg, o)
        obj_cls[o["id"]] = cls
        run = _run_of(runs, o)
        prov = _provenance(cfg, raw=o["extraction_method"], verification=o["verification_status"],
                           confidence=o["confidence"], run=run, stage=o["stage"], run_id=o["meta_run_id"])
        x = tab_by_obj.get(o["id"])
        label = _clip(o["title"] or o["text"]) or o["object_type"]
        common = {"category": cls["category"] or "text", "subtype": o["object_subtype"], "type_": o["object_type"],
                  "bbox": o["bbox"], "prov": prov, "status": o["status"]}
        if x:
            t.alias[x["id"]] = o["id"]
            n = t.add(o["id"], "table", {"kind": "table", "id": x["id"]}, _clip(x["title"]) or label,
                      object_id=o["id"], n_rows=x["n_rows"], n_cols=x["n_cols"], **common)
        else:
            n = t.add(o["id"], "object", {"kind": "object", "id": o["id"]}, label, **common)
        n["_group"], n["_cls"], n["_row"] = cls["group"], cls, o
        if o["object_type"] in tb_types and isinstance(o.get("structured"), dict):
            sc = o["structured"]
            fields = sc.get("fields") if isinstance(sc.get("fields"), dict) else {
                k: {"value": v} for k, v in sc.items() if isinstance(v, (str, int, float))}
            for i, (f, fv) in enumerate(fields.items()):
                fv = fv if isinstance(fv, dict) else {"value": fv}
                fid = f"fld:{o['id']}:{f}"
                t.add(fid, "field", {"kind": "object", "id": o["id"]},
                      f"{fv.get('label') or f.replace('_', ' ')}: {fv.get('value')}", category="metadata",
                      subtype=f, type_="title_block_field", bbox=fv.get("bbox"),
                      prov={**prov, "confidence": fv.get("confidence", prov.get("confidence"))},
                      sort=(i, 0), value=fv.get("value"))
                t.place(fid, o["id"], field_groups.get(f, "fields_other"))

    for o in objs:
        oid = o["id"]
        cls = obj_cls[oid]
        par, grp = None, cls["group"]
        if cls.get("nest_edge"):
            for tgt in out_edges.get((oid, cls["nest_edge"]), []):
                tgt = t.alias.get(tgt, tgt)
                if tgt in t.nodes and tgt != oid and t.nodes[tgt]["kind"] in ("table", "object", "region"):
                    par = tgt
                    break
        if par is None and cls["nest"] in ("parent", "parent_or_view") and o["parent_object_id"] in t.nodes:
            par = o["parent_object_id"]
        if par is None and cls["nest"] in ("view", "parent_or_view"):
            par = anchor(o["region_id"]) or in_view.get(oid)
        if par and par != oid:
            t.place(oid, par, cls["nested_group"] or grp)
        else:
            t.place(oid, t.cat_id(cls["category"] or "text"), grp)

    # ---------------------------------------------------------------- rows + cells
    obj_of_table = {x["id"]: x["information_object_id"] for x in tabs}
    cells_by_row: dict[str, list[dict]] = defaultdict(list)
    for c in cells:
        cells_by_row[c["table_row_id"]].append(c)
    for r in rows:
        tnode = obj_of_table.get(r["table_id"])
        if tnode not in t.nodes:
            continue
        tprov = t.nodes[tnode]["provenance"]
        cs = sorted(cells_by_row.get(r["id"], []), key=lambda c: c["column_index"])
        vals = [c["value_raw"] or "" for c in cs] or [str(v) for v in (r["row_data"] or {}).values()]
        grp = "column_header" if r["row_type"] == "header" else "table_row"
        t.add(r["id"], "row", {"kind": "row", "id": r["id"]}, _clip(" | ".join(vals), 120) or f"row {r['row_index']}",
              category="table", subtype=r["row_type"], type_="row", bbox=r["bbox"], prov=tprov,
              sort=(r["row_index"], 0), row_index=r["row_index"])
        t.place(r["id"], tnode, grp)
        t.totals[(tnode, grp)] = int(r["total"])
        for c in cs:
            t.add(c["id"], "cell", {"kind": "cell", "id": c["id"]}, c["value_raw"] or "(empty)", category="table",
                  subtype=c["cell_type"], type_="cell", bbox=c["bbox"], prov=tprov, sort=(c["column_index"], 0),
                  row_index=c["row_index"], column_index=c["column_index"], unit=c["unit"])
            t.place(c["id"], r["id"], "table_cell")
            t.totals[(r["id"], "table_cell")] = int(c["total"])

    # ---------------------------------------------------------------- entities, references, coverage, review
    for e in ents:
        gk = f"entity.{e['entity_type']}"
        if gk not in P["groups"]:
            P["groups"][gk] = {"label": ent_labels.get(e["entity_type"]) or group_meta(cfg, gk)["label"],
                               "category": "entities", "order": 50}
        prov = _provenance(cfg, raw=e["source"] or "derived", stage=e["stage"], run_id=e["run_id"],
                           run=runs.get(e["run_id"] or ""))
        t.add(e["id"], "entity", {"kind": "entity", "id": e["id"]}, e["canonical_identifier"] or e["canonical_name"],
              category="entities", subtype=e["entity_subtype"], type_=e["entity_type"], prov=prov,
              sort=(0, 0),
              status=e["resolution_status"], occurrences=e["occurrence_count"])
        t.place(e["id"], t.cat_id("entities"), gk)
    ref_types = set(P.get("reference_object_types") or [])
    for d in refs:
        t.add(d["id"], "reference", {"kind": "reference", "id": d["id"]}, d["referenced_identifier"],
              category="metadata", subtype=d["reference_type"], type_="document_reference", bbox=d["bbox"],
              prov={"method": "rules", "stage": d["stage"]} if d["stage"] else {"method": "rules"},
              status=d["resolution_status"])
        src = t.nodes.get(d["object_id"] or "")
        if src and (src.get("type") in ref_types):
            t.place(d["id"], d["object_id"], "resolved_reference")
        else:
            t.place(d["id"], t.cat_id("metadata"), "reference")
    for c in covs:
        m = c["metrics"] or {}
        t.add(c["id"], "coverage", {"kind": "coverage", "id": c["id"]}, f"{c['stage']}: {c['state']}",
              category="residual", subtype=c["state"], type_="coverage", prov={"method": "derived", "stage": c["stage"]},
              sort=(0, 0), metrics=m, gaps=c["gaps"] or [], review_count=c["review_count"])
        t.place(c["id"], t.cat_id("residual"), "coverage")
    edge_ids = _uids(e["id"] for e in edges[:max_links])
    reviews = _rows("""SELECT id, issue_type, severity, target_kind, target_id, summary, state, stage
                       FROM review_items
                       WHERE state = 'open' AND (page_id = :page_id OR target_id = ANY(:ids))""",
                    page_id=pid, ids=[*item_ids, *ent_ids, *edge_ids])
    for r in reviews:
        t.add(r["id"], "review", {"kind": "review", "id": r["id"]}, r["summary"], category="residual",
              subtype=r["issue_type"], type_="review", prov={"method": "derived", "stage": r["stage"]},
              sort=(SEVERITY.get(r["severity"], 1), 0), severity=r["severity"],
              target={"kind": r["target_kind"], "id": r["target_id"]})
        t.place(r["id"], t.cat_id("residual"), "review")

    t.fix_cycles()
    # category counts: content items by their own classification (as in toc_pages / outline), wherever nested
    cat_counts: dict[str, int] = defaultdict(int)
    for nid, n in t.nodes.items():
        if n["kind"] in COUNTED_KINDS and nid in t.parent and n.get("category"):
            cat_counts[n["category"]] += 1
    for c in categories(cfg):
        t.nodes[t.cat_id(c["key"])]["count"] = cat_counts.get(c["key"], 0)
    root, shown, group_of = t.emit()
    root["children"] = root["children"][0]["children"] if root["children"] else []  # page -> categories directly
    root["count"] = sum(cat_counts.values())

    # ---------------------------------------------------------------- links
    links = _links(t, cfg, edges[:max_links], oents, rels, refs, shown, group_of)
    links_total = len(links)
    truncated = len(edges) > max_links or links_total > max_links
    links = links[:max_links]
    cov_state = _coverage_states([pid], P["coverage_stage"]).get(pid)
    return {"page": root, "links": links,
            "meta": {"page_id": pid, "version_id": vid, "page_number": page["page_number"],
                     "printed_label": page["printed_label"], "family": page["page_family"],
                     "toc_path": _page_ancestors(page), "coverage_state": cov_state,
                     "counts_by_category": {c["key"]: cat_counts.get(c["key"], 0) for c in categories(cfg)},
                     "review_open": len(reviews), "limit_per_group": limit, "links_total": links_total,
                     "links_truncated": truncated, "categories": categories(cfg), "config_source": cfg["source"]}}


def _links(t: _Tree, cfg: dict, edges: list[dict], oents: list[dict], rels: list[dict], refs: list[dict],
           shown: set[str], group_of: dict[str, str]) -> list[dict]:
    raw: list[dict] = []
    for e in edges:
        raw.append({"id": e["id"], "rel_type": e["rel_type"], "src": (e["src_kind"], e["src_id"]),
                    "tgt": (e["tgt_kind"], e["tgt_id"]), "tier": e["tier"], "status": e["status"],
                    "confidence": e["confidence"], "method": e["method"], "origin": "stored", "stage": e["stage"]})
    for oe in oents:
        rel = {"mentions": "MENTIONED_IN", "depicts": "DEPICTED_IN"}.get(oe["association_type"],
                                                                         (oe["association_type"] or "").upper())
        raw.append({"id": oe["id"], "rel_type": rel, "src": ("entity", oe["entity_id"]),
                    "tgt": ("object", oe["object_id"]), "tier": "EXTRACTED", "status": "confirmed",
                    "confidence": oe["confidence"], "method": "deterministic", "origin": "structural"})
    for r in rels:
        ruled = r["extraction_method"] in ("rules", "deterministic")
        raw.append({"id": r["id"], "rel_type": r["relationship_type"], "src": ("entity", r["source_entity_id"]),
                    "tgt": ("entity", r["target_entity_id"]), "tier": "EXTRACTED" if ruled else "INFERRED",
                    "status": {"accepted": "confirmed", "rejected": "rejected"}.get(r["verification_status"],
                                                                                    "candidate"),
                    "confidence": r["confidence"], "method": "deterministic" if ruled else r["extraction_method"],
                    "origin": "structural"})
    for d in refs:
        if d["referenced_toc_node_id"]:
            ok = d["resolution_status"] == "resolved"
            raw.append({"id": d["id"], "rel_type": "REFERENCES_DOCUMENT", "src": ("reference", d["id"]),
                        "tgt": ("toc_node", d["referenced_toc_node_id"]), "tier": "EXTRACTED" if ok else "AMBIGUOUS",
                        "status": "confirmed" if ok else "needs_review", "confidence": 1.0,
                        "method": "deterministic", "origin": "structural"})
    ids = _uids(r["id"] for r in raw if r["origin"] == "stored")
    ev = {r["id"]: r["n"] for r in _rows(
        "SELECT edge_id AS id, count(*) AS n FROM graph_edge_evidence WHERE edge_id = ANY(:ids) GROUP BY edge_id",
        ids=ids)} if ids else {}
    rel_ids = _uids(r["id"] for r in rels)
    if rel_ids:
        ev.update({r["id"]: r["n"] for r in _rows(
            "SELECT relationship_id AS id, count(*) AS n FROM relationship_evidence WHERE relationship_id = ANY(:ids) "
            "GROUP BY relationship_id", ids=rel_ids)})
    def tid(i) -> str:
        return t.alias.get(str(i), str(i))

    outside = {(k, str(i)) for r in raw for k, i in (r["src"], r["tgt"]) if tid(i) not in t.nodes}
    labels = _labels(sorted(outside)) if outside else {}
    out, seen = [], set()
    for r in raw:
        s, g = tid(r["src"][1]), tid(r["tgt"][1])
        if s == g or (s not in t.nodes and g not in t.nodes) or (r["id"], s, g) in seen:
            continue
        seen.add((r["id"], s, g))
        link = {"id": r["id"], "source": s, "target": g, "rel_type": r["rel_type"], "tier": r["tier"],
                "status": r["status"], "confidence": r["confidence"], "method": r["method"], "origin": r["origin"],
                "evidence_count": ev.get(r["id"], 0), "outside_source": None, "outside_target": None,
                "nested": s in t.nodes and g in t.nodes and (g in t.ancestors(s) or s in t.ancestors(g)),
                "hidden_source_in": None, "hidden_target_in": None}
        for end, (kind, raw_id), key in (("source", r["src"], s), ("target", r["tgt"], g)):
            if key not in t.nodes:
                o = _other(kind, raw_id, labels)
                o["on_this_page"] = o.get("page_id") == t.pid
                o["reason"] = "not_in_tree" if o["on_this_page"] else ("other_page" if o.get("page_id") else
                                                                       "other_node")
                link[f"outside_{end}"] = o
            elif key not in shown:
                link[f"hidden_{end}_in"] = next((a for a in [group_of.get(key)] if a in shown), None) or next(
                    (group_of.get(a) for a in t.ancestors(key) if group_of.get(a) in shown), None)
        out.append(link)
    return out


# ------------------------------------------------------------------------------------------ node info
INFO_KINDS = {"toc_node", "page", "region", "object", "table", "row", "cell", "entity", "reference", "coverage",
              "review", "category", "group", "field", "document_version"}


def _blank(kind: str, nid: str) -> dict:
    return {"id": nid, "kind": kind, "ref": {"kind": kind, "id": nid}, "label": None, "type": None,
            "observed_type": None, "normalized_type": None, "subtype": None, "status": None,
            "verification_status": None, "confidence": None, "provenance": None, "version_id": None, "page": None,
            "bbox": None, "text": None, "structured": None, "fields": {}, "ancestors": [], "children": [],
            "relationships": [], "evidence": [], "entities": [], "table": None, "coverage": [], "review": []}


def _group_items(items: list[dict], key, label_of, limit: int) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        groups[key(it)].append(it)
    return [{"key": k, "label": label_of(k), "total": len(v), "more": max(0, len(v) - limit), "items": v[:limit]}
            for k, v in sorted(groups.items(), key=lambda kv: label_of(kv[0]))]


def _relationships(ids: list, vid: str | None, limit: int) -> tuple[list[dict], list[str]]:
    """graph_edges_all around the node (both directions), grouped by (rel_type, direction), capped per group."""
    ids = _uids(ids)
    if not ids:
        return [], []
    rows = _rows("""
        WITH e AS (
          SELECT g.id, g.rel_type, g.tier, g.status, g.confidence, g.method, g.origin, 'out' AS dir,
                 g.tgt_kind AS okind, g.tgt_id AS oid
          FROM graph_edges_all g WHERE g.src_id = ANY(:ids)
            AND (CAST(:vid AS uuid) IS NULL OR g.document_version_id = CAST(:vid AS uuid))
          UNION ALL
          SELECT g.id, g.rel_type, g.tier, g.status, g.confidence, g.method, g.origin, 'in',
                 g.src_kind, g.src_id
          FROM graph_edges_all g WHERE g.tgt_id = ANY(:ids)
            AND (CAST(:vid AS uuid) IS NULL OR g.document_version_id = CAST(:vid AS uuid))
        ), r AS (
          SELECT e.*, count(*) OVER (PARTITION BY e.rel_type, e.dir) AS total,
                 row_number() OVER (PARTITION BY e.rel_type, e.dir
                                    ORDER BY (e.status = 'confirmed') DESC, e.confidence DESC NULLS LAST, e.oid) AS rn
          FROM e WHERE NOT (e.oid = ANY(:ids)))
        SELECT * FROM r WHERE rn <= :lim ORDER BY rel_type, dir, rn""", ids=ids, vid=_u(vid), lim=int(limit))
    if not rows:
        return [], []
    eids = _uids(r["id"] for r in rows)
    ev = {r["id"]: r["n"] for r in _rows(
        """SELECT edge_id AS id, count(*) AS n FROM graph_edge_evidence WHERE edge_id = ANY(:ids) GROUP BY edge_id
           UNION ALL SELECT relationship_id, count(*) FROM relationship_evidence WHERE relationship_id = ANY(:ids)
           GROUP BY relationship_id""", ids=eids)}
    labels = _labels([(r["okind"], r["oid"]) for r in rows])
    fam = {rel: f for f, rels in edge_families().items() for rel in rels}
    groups: dict[tuple, dict] = {}
    for r in rows:
        g = groups.setdefault((r["rel_type"], r["dir"]), {
            "rel_type": r["rel_type"], "direction": r["dir"], "family": fam.get(r["rel_type"], "other"),
            "total": int(r["total"]), "more": 0, "items": []})
        g["items"].append({"edge_id": r["id"], "tier": r["tier"], "status": r["status"], "confidence": r["confidence"],
                           "method": r["method"], "origin": r["origin"], "evidence_count": ev.get(r["id"], 0),
                           "target": _other(r["okind"], r["oid"], labels)})
    for g in groups.values():
        g["more"] = max(0, g["total"] - len(g["items"]))
    return list(groups.values()), [str(i) for i in eids]


def _reviews(ids: list, page_id: str | None = None) -> list[dict]:
    ids = _uids(ids)
    cond = "target_id = ANY(:ids)" + (" OR page_id = :page_id" if page_id else "")
    rows = _rows(f"""SELECT id, issue_type, severity, target_kind, target_id, summary, state, stage, details,
                            page_id, created_at FROM review_items WHERE state = 'open' AND ({cond})
                     ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, created_at""",
                 ids=ids, page_id=page_id)
    return rows


def _coverage(page_id: str | None) -> list[dict]:
    if not page_id:
        return []
    return _rows("""SELECT id, stage, state, expected_kinds, detected_counts, metrics, gaps, review_count, updated_at
                    FROM page_coverage WHERE page_id = :page_id ORDER BY stage""", page_id=page_id)


def _entities_of_objects(object_ids: list, limit: int = 200) -> list[dict]:
    ids = _uids(object_ids)
    if not ids:
        return []
    return _rows("""SELECT e.id, coalesce(e.canonical_identifier, e.canonical_name) AS label, e.entity_type,
                           e.canonical_identifier, e.resolution_status, oe.association_type, oe.confidence,
                           oe.information_object_id AS object_id
                    FROM object_entities oe JOIN entities e ON e.id = oe.entity_id
                    WHERE oe.information_object_id = ANY(:ids) ORDER BY 2 LIMIT :lim""", ids=ids, lim=limit)


def _entities_from_relationships(rels: list[dict], have: set[str]) -> list[dict]:
    extra = {}
    for g in rels:
        for it in g["items"]:
            tgt = it["target"]
            if tgt["kind"] == "entity" and tgt["id"] not in have:
                extra[tgt["id"]] = {"id": tgt["id"], "label": tgt["label"], "entity_type": tgt.get("detail"),
                                    "association_type": g["rel_type"].lower(), "confidence": it["confidence"]}
    return list(extra.values())


def _object_evidence(object_ids: list, limit: int = 30) -> list[dict]:
    ids = _uids(object_ids)
    if not ids:
        return []
    return _rows("""SELECT x.id, x.information_object_id AS object_id, x.evidence_type, x.page_id, p.page_number,
                           x.bbox_normalized AS bbox, x.source_text, x.source_crop_uri, x.extraction_method,
                           x.confidence
                    FROM object_evidence x JOIN pages p ON p.id = x.page_id
                    WHERE x.information_object_id = ANY(:ids) ORDER BY p.page_number, x.id LIMIT :lim""",
                 ids=ids, lim=limit)


def _table_preview(table_id: str, limit: int, highlight_row: str | None = None) -> dict | None:
    x = _one("""SELECT x.id, x.information_object_id AS object_id, x.title, x.n_rows, x.n_cols, x.header_structure,
                       x.table_group_id, x.fragment_index, x.page_id, g.title AS group_title, g.n_fragments
                FROM extracted_tables x LEFT JOIN table_groups g ON g.id = x.table_group_id WHERE x.id = :table_id""",
             table_id=table_id)
    if x is None:
        return None
    rows = _rows("""SELECT id, row_index, row_type, row_data, count(*) OVER () AS total FROM table_rows
                    WHERE table_id = :table_id ORDER BY row_index LIMIT :lim""", table_id=table_id, lim=limit)
    cells = _rows("""SELECT id, table_row_id, column_index, value_raw, unit, cell_type FROM table_cells
                     WHERE table_row_id = ANY(:ids) ORDER BY row_index, column_index""",
                  ids=_uids(r["id"] for r in rows)) if rows else []
    by_row: dict[str, list] = defaultdict(list)
    for c in cells:
        by_row[c["table_row_id"]].append({"id": c["id"], "column_index": c["column_index"], "value": c["value_raw"],
                                          "unit": c["unit"], "cell_type": c["cell_type"]})
    out_rows = [{"row_id": r["id"], "row_index": r["row_index"], "row_type": r["row_type"],
                 "values": [c["value"] for c in by_row.get(r["id"], [])] or list((r["row_data"] or {}).values()),
                 "cells": by_row.get(r["id"], []), "highlight": r["id"] == highlight_row} for r in rows]
    header = next((r["values"] for r in out_rows if r["row_type"] == "header"),
                  (x["header_structure"] or {}).get("columns") or [])
    total = rows[0]["total"] if rows else 0
    return {"table_id": x["id"], "object_id": x["object_id"], "title": x["title"], "n_rows": x["n_rows"],
            "n_cols": x["n_cols"], "header": header, "rows": out_rows, "more_rows": max(0, total - len(rows)),
            "table_group": ({"id": x["table_group_id"], "title": x["group_title"], "n_fragments": x["n_fragments"],
                             "fragment_index": x["fragment_index"]} if x["table_group_id"] else None)}


def _object_row(oid: str) -> dict | None:
    return _one("""SELECT o.id, o.document_version_id, o.page_id, o.region_id, o.parent_object_id, o.object_type,
                          o.object_subtype, o.observed_type, o.normalized_type, o.type_candidates, o.status, o.title,
                          o.content_text, o.structured_content, o.bbox_normalized AS bbox, o.source_ref,
                          o.extraction_method, o.extraction_run_id, o.confidence, o.verification_status,
                          o.evidence_completeness, o.taxonomy_version, o.metadata->>'stage' AS stage,
                          o.metadata->>'run_id' AS meta_run_id
                   FROM information_objects o WHERE o.id = :oid""", oid=oid)


def _nested_group(cls: dict) -> str:
    return cls.get("nested_group") or cls.get("group") or "other_text"


def _fill_object(out: dict, o: dict, cfg: dict, limit: int) -> tuple[dict, list[str]]:
    """Header + ancestors + children + evidence + entities of an information object; returns (page, ancestors ids)."""
    page = _page_row(o["page_id"])
    run = _run_of(_runs([o["extraction_run_id"], o["meta_run_id"]]), o)
    cls = classify_object(cfg, o)
    out.update(label=_clip(o["title"] or o["content_text"], 120) or o["object_type"], type=o["object_type"],
               observed_type=o["observed_type"], normalized_type=o["normalized_type"] or o["object_type"],
               subtype=o["object_subtype"], status=o["status"], verification_status=o["verification_status"],
               confidence=o["confidence"], version_id=o["document_version_id"], bbox=o["bbox"],
               text=o["content_text"], structured=o["structured_content"] or None,
               category=cls["category"], group=cls["group"],
               group_label=group_meta(cfg, cls["group"])["label"] if cls["group"] else None,
               provenance=_provenance(cfg, raw=o["extraction_method"], verification=o["verification_status"],
                                      confidence=o["confidence"], run=run, stage=o["stage"], run_id=o["meta_run_id"]),
               fields={k: v for k, v in {"source_ref": o["source_ref"], "evidence_completeness":
                                         o["evidence_completeness"], "type_candidates": o["type_candidates"] or None,
                                         "taxonomy_version": o["taxonomy_version"]}.items() if v is not None})
    out["page"] = _page_ref(page) if page else None
    out["ancestors"] = [*(_page_ancestors(page) if page else []), *([_page_ref(page)] if page else []),
                        *_region_chain(o["region_id"]), *_object_chain(o["parent_object_id"])]
    kids = _rows("""SELECT id, object_type, object_subtype, observed_type, extraction_method, title,
                           left(content_text, 80) AS text, bbox_normalized AS bbox, page_id
                    FROM information_objects WHERE parent_object_id = :oid ORDER BY bbox_normalized->>'y0', id""",
                 oid=o["id"])
    items = [{"kind": "object", "id": k["id"], "label": _clip(k["title"] or k["text"]) or k["object_type"],
              "subtype": k["object_subtype"], "type": k["object_type"], "bbox": k["bbox"], "page_id": k["page_id"],
              "_g": _nested_group(classify_object(cfg, k))} for k in kids]
    out["children"] = _group_items(items, lambda i: i["_g"], lambda g: group_meta(cfg, g)["label"], limit)
    for g in out["children"]:
        for i in g["items"]:
            i.pop("_g", None)
    tb = cfg["params"].get("title_block_types") or ["title_block"]
    sc = o["structured_content"] or {}
    if o["object_type"] in tb and isinstance(sc.get("fields"), dict):
        fg = {f: g for g, fs in (cfg["params"].get("title_block_field_groups") or {}).items() for f in fs}
        fitems = [{"kind": "field", "id": f"fld:{o['id']}:{f}", "label": f"{(v or {}).get('label') or f}: "
                   f"{(v or {}).get('value')}", "subtype": f, "bbox": (v or {}).get("bbox"), "page_id": o["page_id"],
                   "_g": fg.get(f, "fields_other")} for f, v in sc["fields"].items()]
        out["children"] += _group_items(fitems, lambda i: i["_g"], lambda g: group_meta(cfg, g)["label"], limit)
        for g in out["children"]:
            for i in g["items"]:
                i.pop("_g", None)
    ev = _object_evidence([o["id"]])
    out["evidence"] = ev
    out["entities"] = _entities_of_objects([o["id"]])
    return page, [o["id"]]


def _finish(out: dict, ids: list, vid: str | None, page_id: str | None, limit: int, page_reviews: bool = False) -> dict:
    rels, eids = _relationships(ids, vid, limit)
    out["relationships"] = rels
    have = {e["id"] for e in out["entities"]}
    out["entities"] = [*out["entities"], *_entities_from_relationships(rels, have)]
    out["review"] = _reviews([*ids, *eids], page_id if page_reviews else None)
    if not out["coverage"]:
        out["coverage"] = _coverage(page_id)
    return out


def node_info(kind: str, node_id: str, limit: int = 50) -> dict | None:
    """Everything linked to one node (right-hand panel). kind: see INFO_KINDS."""
    cfg = load_config()
    if kind in ("category", "group"):
        return _synthetic_info(kind, node_id, cfg, limit)
    if kind == "field":
        return _field_info(node_id, cfg, limit)
    out = _blank(kind, node_id)
    if kind == "object":
        o = _object_row(node_id)
        if o is None:
            return None
        _page, ids = _fill_object(out, o, cfg, limit)
        x = _one("SELECT id FROM extracted_tables WHERE information_object_id = :oid LIMIT 1", oid=node_id)
        if x:
            out["table"] = _table_preview(x["id"], limit)
            ids.append(x["id"])
        return _finish(out, ids, o["document_version_id"], o["page_id"], limit)
    if kind == "table":
        x = _one("SELECT id, information_object_id FROM extracted_tables WHERE id = :tid OR information_object_id = :tid "
                 "LIMIT 1", tid=node_id)
        if x is None:
            return None
        o = _object_row(x["information_object_id"])
        _page, ids = _fill_object(out, o, cfg, limit)
        out.update(id=x["id"], ref={"kind": "table", "id": x["id"]}, object_id=o["id"])
        out["ancestors"].append({"kind": "object", "id": o["id"], "label": out["label"], "type": o["object_type"]})
        out["table"] = _table_preview(x["id"], limit)
        tbl = out["table"]
        out["children"] = [g for g in out["children"]] + _group_items(
            [{"kind": "row", "id": r["row_id"], "label": _clip(" | ".join(str(v) for v in r["values"]), 120),
              "subtype": r["row_type"], "page_id": o["page_id"]} for r in tbl["rows"]],
            lambda i: "column_header" if i["subtype"] == "header" else "table_row",
            lambda g: group_meta(cfg, g)["label"], limit)
        return _finish(out, [*ids, x["id"]], o["document_version_id"], o["page_id"], limit)
    if kind in ("row", "cell"):
        return _row_cell_info(kind, node_id, out, cfg, limit)
    if kind == "region":
        return _region_info(node_id, out, cfg, limit)
    if kind == "page":
        return _page_info(node_id, out, cfg, limit)
    if kind == "toc_node":
        return _toc_info(node_id, out, cfg, limit)
    if kind == "entity":
        return _entity_info(node_id, out, cfg, limit)
    if kind == "document_version":
        doc = outline(node_id)
        if doc is None:
            return None
        out.update(label=doc["label"], type="document_version", status=doc["status"], version_id=node_id,
                   structured=doc["meta"])
        out["children"] = [{"key": "toc", "label": "Sections", "total": len(doc["children"]), "more": 0,
                            "items": doc["children"][:limit]}]
        return out
    if kind in ("reference", "coverage", "review"):
        return _misc_info(kind, node_id, out, cfg, limit)
    return None


def _row_cell_info(kind: str, nid: str, out: dict, cfg: dict, limit: int) -> dict | None:
    if kind == "row":
        r = _one("""SELECT r.id, r.table_id, r.row_index, r.row_type, r.row_data, r.normalized_bbox AS bbox,
                           x.information_object_id AS object_id, x.page_id
                    FROM table_rows r JOIN extracted_tables x ON x.id = r.table_id WHERE r.id = :nid""", nid=nid)
    else:
        r = _one("""SELECT c.id, c.table_id, c.table_row_id AS row_id, c.row_index, c.column_index, c.row_span,
                           c.col_span, c.header_path, c.value_raw, c.value_normalized, c.unit, c.cell_type,
                           c.bbox_normalized AS bbox, x.information_object_id AS object_id, x.page_id
                    FROM table_cells c JOIN extracted_tables x ON x.id = c.table_id WHERE c.id = :nid""", nid=nid)
    if r is None:
        return None
    tobj = _blank("object", r["object_id"])
    o = _object_row(r["object_id"])
    page, _ = _fill_object(tobj, o, cfg, limit)
    out.update(version_id=o["document_version_id"], page=tobj["page"], bbox=r["bbox"], category="table",
               provenance=tobj["provenance"], confidence=o["confidence"], status=o["status"],
               evidence=[{"evidence_type": "bbox", "page_id": r["page_id"], "page_number": page["page_number"],
                          "bbox": r["bbox"] or o["bbox"], "source_text": None}] if (r["bbox"] or o["bbox"]) else [],
               entities=tobj["entities"])
    chain = [*tobj["ancestors"], {"kind": "table", "id": r["table_id"], "label": tobj["label"], "type": o["object_type"]}]
    if kind == "row":
        cells = _rows("""SELECT id, column_index, value_raw, unit, cell_type, header_path, bbox_normalized AS bbox
                         FROM table_cells WHERE table_row_id = :nid ORDER BY column_index""", nid=nid)
        vals = [c["value_raw"] or "" for c in cells] or [str(v) for v in (r["row_data"] or {}).values()]
        out.update(label=_clip(" | ".join(vals), 120) or f"row {r['row_index']}", type="row", subtype=r["row_type"],
                   structured=r["row_data"], text=" | ".join(vals), group="column_header"
                   if r["row_type"] == "header" else "table_row")
        out["children"] = [{"key": "table_cell", "label": group_meta(cfg, "table_cell")["label"], "total": len(cells),
                            "more": max(0, len(cells) - limit),
                            "items": [{"kind": "cell", "id": c["id"], "label": c["value_raw"] or "(empty)",
                                       "subtype": c["cell_type"], "column_index": c["column_index"],
                                       "bbox": c["bbox"], "page_id": r["page_id"]} for c in cells[:limit]]}]
        out["ancestors"] = chain
        out["table"] = _table_preview(r["table_id"], limit, highlight_row=nid)
    else:
        out.update(label=r["value_raw"] or "(empty)", type="cell", subtype=r["cell_type"], text=r["value_raw"],
                   group="table_cell",
                   structured={k: r[k] for k in ("row_index", "column_index", "row_span", "col_span", "header_path",
                                                 "value_normalized", "unit")})
        row = _one("SELECT id, row_index FROM table_rows WHERE id = :rid", rid=r["row_id"])
        out["ancestors"] = [*chain, {"kind": "row", "id": r["row_id"], "label": f"row {row['row_index']}"}]
        out["table"] = _table_preview(r["table_id"], limit, highlight_row=r["row_id"])
    return _finish(out, [nid], o["document_version_id"], r["page_id"], limit)


def _region_info(nid: str, out: dict, cfg: dict, limit: int) -> dict | None:
    r = _one("""SELECT r.id, r.page_id, r.document_version_id, r.parent_region_id, r.region_type, r.region_subtype,
                       r.label, r.bbox_normalized AS bbox, r.crop_uri, r.detector, r.route, r.confidence,
                       r.is_boilerplate, r.discipline, r.extraction_run_id, r.metadata,
                       r.metadata->>'run_id' AS meta_run_id, r.metadata->>'stage' AS stage
                FROM regions r WHERE r.id = :nid""", nid=nid)
    if r is None:
        return None
    page = _page_row(r["page_id"])
    cls = classify_region(cfg, r)
    md = r["metadata"] or {}
    out.update(label=r["label"] or r["region_type"], type=r["region_type"], observed_type=r["region_type"],
               normalized_type=r["region_type"], subtype=r["region_subtype"], confidence=r["confidence"],
               status=md.get("status"), version_id=r["document_version_id"], bbox=r["bbox"], page=_page_ref(page),
               category=cls["category"], group=cls["group"],
               provenance=_provenance(cfg, raw=r["detector"], confidence=r["confidence"],
                                      run=_run_of(_runs([r["extraction_run_id"], r["meta_run_id"]]), r),
                                      stage=r["stage"], run_id=r["meta_run_id"]),
               structured={k: v for k, v in md.items() if k not in ("stage", "run_id")} or None,
               fields={k: v for k, v in {"route": r["route"], "detector": r["detector"],
                                         "discipline": r["discipline"], "is_boilerplate": r["is_boilerplate"]}.items()
                       if v is not None})
    out["ancestors"] = [*_page_ancestors(page), _page_ref(page), *_region_chain(r["parent_region_id"])]
    sub = _rows("""SELECT id, region_type, region_subtype, label, bbox_normalized AS bbox FROM regions
                   WHERE parent_region_id = :nid ORDER BY bbox_normalized->>'y0', id""", nid=nid)
    objs = _rows("""SELECT id, object_type, object_subtype, observed_type, extraction_method, title,
                           left(content_text, 80) AS text, bbox_normalized AS bbox
                    FROM information_objects WHERE region_id = :nid ORDER BY bbox_normalized->>'y0', id""", nid=nid)
    items = [{"kind": "region", "id": s["id"], "label": s["label"] or s["region_type"], "subtype": s["region_subtype"],
              "type": s["region_type"], "bbox": s["bbox"], "page_id": r["page_id"],
              "_g": classify_region(cfg, s)["group"] or "region"} for s in sub]
    items += [{"kind": "object", "id": o["id"], "label": _clip(o["title"] or o["text"]) or o["object_type"],
               "subtype": o["object_subtype"], "type": o["object_type"], "bbox": o["bbox"], "page_id": r["page_id"],
               "_g": classify_object(cfg, o)["group"] or "other_text"} for o in objs]
    out["children"] = _group_items(items, lambda i: i["_g"], lambda g: group_meta(cfg, g)["label"], limit)
    for g in out["children"]:
        for i in g["items"]:
            i.pop("_g", None)
    out["evidence"] = [{"evidence_type": "region", "page_id": r["page_id"], "page_number": page["page_number"],
                        "bbox": r["bbox"], "source_text": r["label"], "source_crop_uri": r["crop_uri"]}]
    out["entities"] = _entities_of_objects([o["id"] for o in objs])
    return _finish(out, [nid], r["document_version_id"], r["page_id"], limit)


def _page_info(nid: str, out: dict, cfg: dict, limit: int) -> dict | None:
    page = _page_row(nid)
    if page is None:
        return None
    tree = page_tree(nid, limit_per_group=limit)
    out.update(label=_page_label(page), type="page", subtype=page["page_family"], version_id=page["document_version_id"],
               page=_page_ref(page), text=page["summary"] or page["full_text"],
               structured={"page_classifications": page["page_classifications"] or None,
                           "text_layer": page["text_layer"], "width": page["width"], "height": page["height"]},
               fields={"printed_label": page["printed_label"], "pack_page_number": page["pack_page_number"],
                       "coverage_state": tree["meta"]["coverage_state"]},
               provenance={"method": "derived"})
    out["ancestors"] = _page_ancestors(page)
    out["children"] = [{"key": c["subtype"], "label": c["label"], "id": c["id"], "total": c["count"], "more": 0,
                        "items": [{"kind": "group", "id": g["id"], "label": g["label"], "subtype": g["subtype"],
                                   "count": g["count"]} for g in c["children"]]} for c in tree["page"]["children"]]
    ents = _rows("""SELECT DISTINCT e.id, coalesce(e.canonical_identifier, e.canonical_name) AS label, e.entity_type,
                           e.resolution_status
                    FROM object_entities oe JOIN information_objects o ON o.id = oe.information_object_id
                    JOIN entities e ON e.id = oe.entity_id WHERE o.page_id = :nid ORDER BY 2 LIMIT :lim""",
                 nid=nid, lim=limit)
    out["entities"] = ents
    out["evidence"] = []
    return _finish(out, [nid], page["document_version_id"], nid, limit, page_reviews=True)


def _toc_info(nid: str, out: dict, cfg: dict, limit: int) -> dict | None:
    t = _one("""SELECT id, document_version_id, parent_id, node_type, doc_number, revision, title, doc_kind, discipline,
                       section_key, start_page, end_page, pack_start_page, pack_end_page, in_file, source,
                       toc_page_number, toc_bbox_normalized AS bbox, confidence, verification_status, verification,
                       summary, key_terms, stats, extraction_run_id
                FROM toc_nodes WHERE id = :nid""", nid=nid)
    if t is None:
        return None
    vid = t["document_version_id"]
    run = _runs([t["extraction_run_id"]]).get(t["extraction_run_id"] or "")
    toc_page = _one("SELECT id, page_number, printed_label FROM pages WHERE document_version_id = :vid "
                    "AND page_number = :n", vid=vid, n=t["toc_page_number"]) if t["toc_page_number"] else None
    out.update(label=_toc_label(t), type=t["node_type"], subtype=t["doc_kind"], status=t["verification_status"],
               verification_status=t["verification_status"], confidence=t["confidence"], version_id=vid,
               text=t["summary"], bbox=t["bbox"], page=_page_ref(toc_page) if toc_page else None,
               provenance=_provenance(cfg, raw=t["source"], confidence=t["confidence"], run=run),
               structured={"key_terms": t["key_terms"] or [], "stats": t["stats"] or {},
                           "verification": t["verification"] or {}},
               fields={k: v for k, v in {"doc_number": t["doc_number"], "revision": t["revision"],
                                         "discipline": t["discipline"], "section_key": t["section_key"],
                                         "span": [t["start_page"], t["end_page"]],
                                         "pack_span": [t["pack_start_page"], t["pack_end_page"]],
                                         "in_file": t["in_file"], "source": t["source"]}.items() if v is not None})
    out["ancestors"] = [_version_node(vid), *_toc_chain(t["parent_id"])]
    kids = _toc_children(vid, nid, cfg)
    pages = toc_pages(vid, nid, 0, limit) or ([], 0)
    out["children"] = [
        {"key": "sections", "label": "Sections", "total": len(kids), "more": max(0, len(kids) - limit),
         "items": [{**k, "subtype": k["node_type"]} for k in kids[:limit]]},
        {"key": "pages", "label": "Pages", "total": pages[1], "more": max(0, pages[1] - len(pages[0])),
         "items": [{"kind": "page", "id": p["page_id"], "label": _page_label(p), "page_number": p["page_number"],
                    "subtype": p["family"], "coverage_state": p["coverage_state"],
                    "counts_by_category": p["counts_by_category"]} for p in pages[0]]}]
    me = next(iter(_toc_children(vid, None, cfg, only=nid)), None)
    if me:
        out["coverage"] = [{"stage": cfg["params"]["coverage_stage"], "pages_by_state": me["coverage"],
                            "pages": me["pages_count"], "objects": me["objects_count"]}]
    return _finish(out, [nid], vid, None, limit)


def _entity_info(nid: str, out: dict, cfg: dict, limit: int) -> dict | None:
    e = _one("""SELECT id, document_version_id, entity_type, entity_subtype, canonical_name, canonical_identifier,
                       discipline, description, attributes, resolution_status, occurrence_count, metadata
                FROM entities WHERE id = :nid""", nid=nid)
    if e is None:
        return None
    md = e["metadata"] or {}
    run = _runs([md.get("run_id")]).get(md.get("run_id") or "")
    out.update(label=e["canonical_identifier"] or e["canonical_name"], type=e["entity_type"],
               subtype=e["entity_subtype"], status=e["resolution_status"], version_id=e["document_version_id"],
               text=e["description"], structured=e["attributes"] or None, category="entities",
               group=f"entity.{e['entity_type']}",
               provenance=_provenance(cfg, raw=md.get("source") or "derived", run=run, stage=md.get("stage"),
                                      run_id=md.get("run_id")),
               fields={k: v for k, v in {"canonical_name": e["canonical_name"], "canonical_identifier":
                                         e["canonical_identifier"], "discipline": e["discipline"],
                                         "occurrence_count": e["occurrence_count"]}.items() if v is not None})
    out["ancestors"] = [_version_node(e["document_version_id"])] if e["document_version_id"] else []
    occ = _rows("""SELECT o.id, o.object_type, o.object_subtype, o.title, left(o.content_text, 80) AS text,
                          o.bbox_normalized AS bbox, o.page_id, p.page_number, oe.association_type, oe.confidence
                   FROM object_entities oe JOIN information_objects o ON o.id = oe.information_object_id
                   JOIN pages p ON p.id = o.page_id WHERE oe.entity_id = :nid ORDER BY p.page_number, o.id""", nid=nid)
    items = [{"kind": "object", "id": o["id"], "label": _clip(o["title"] or o["text"]) or o["object_type"],
              "type": o["object_type"], "subtype": o["object_subtype"], "page_number": o["page_number"],
              "page_id": o["page_id"], "bbox": o["bbox"], "association": o["association_type"]} for o in occ]
    out["children"] = _group_items(items, lambda i: i["association"] or "mentions",
                                   lambda g: {"mentions": "Mentioned in", "depicts": "Depicted in"}.get(
                                       g, g.replace("_", " ").capitalize()), limit)
    pages = sorted({(o["page_number"], o["page_id"]) for o in occ})
    out["children"].append({"key": "pages", "label": "Pages", "total": len(pages), "more": max(0, len(pages) - limit),
                            "items": [{"kind": "page", "id": p, "label": f"Page {n}", "page_number": n}
                                      for n, p in pages[:limit]]})
    out["evidence"] = _object_evidence([o["id"] for o in occ])
    return _finish(out, [nid], e["document_version_id"], None, limit)


def _misc_info(kind: str, nid: str, out: dict, cfg: dict, limit: int) -> dict | None:
    if kind == "reference":
        r = _one("""SELECT d.id, d.source_page_id AS page_id, d.source_information_object_id AS object_id,
                           d.referenced_identifier, d.referenced_identifier_normalized, d.reference_type,
                           d.resolution_status, d.resolution_candidates, d.bbox_normalized AS bbox,
                           d.referenced_toc_node_id, d.referenced_document_id
                    FROM document_references d WHERE d.id = :nid""", nid=nid)
        if r is None:
            return None
        out.update(label=r["referenced_identifier"], type="document_reference", subtype=r["reference_type"],
                   status=r["resolution_status"], bbox=r["bbox"], provenance={"method": "rules"},
                   category="metadata", group="reference",
                   structured={"resolution_candidates": r["resolution_candidates"] or [],
                               "normalized": r["referenced_identifier_normalized"]})
        if r["referenced_toc_node_id"]:
            tgt = _toc_chain(r["referenced_toc_node_id"])
            out["fields"]["resolved_to"] = tgt[-1] if tgt else None
    elif kind == "coverage":
        r = _one("""SELECT id, page_id, stage, state, expected_kinds, detected_counts, metrics, gaps, review_count
                    FROM page_coverage WHERE id = :nid""", nid=nid)
        if r is None:
            return None
        out.update(label=f"{r['stage']}: {r['state']}", type="coverage", subtype=r["state"], status=r["state"],
                   provenance={"method": "derived", "stage": r["stage"]}, category="residual", group="coverage",
                   structured={k: r[k] for k in ("expected_kinds", "detected_counts", "metrics", "gaps",
                                                 "review_count")})
    else:
        r = _one("""SELECT id, page_id, issue_type, severity, target_kind, target_id, summary, details, state, stage,
                           resolution FROM review_items WHERE id = :nid""", nid=nid)
        if r is None:
            return None
        out.update(label=r["summary"], type="review", subtype=r["issue_type"], status=r["state"],
                   provenance={"method": "derived", "stage": r["stage"]}, category="residual", group="review",
                   structured={"details": r["details"], "resolution": r["resolution"], "severity": r["severity"]},
                   fields={"target": {"kind": r["target_kind"], "id": r["target_id"]}})
    page = _page_row(r["page_id"]) if r.get("page_id") else None
    if page:
        out.update(page=_page_ref(page), version_id=page["document_version_id"])
        out["ancestors"] = [*_page_ancestors(page), _page_ref(page)]
        if kind == "reference" and r.get("object_id"):
            out["ancestors"] += _object_chain(r["object_id"])
        if r.get("bbox"):
            out["evidence"] = [{"evidence_type": "bbox", "page_id": page["id"], "page_number": page["page_number"],
                                "bbox": r["bbox"], "source_text": out["label"]}]
    ids = [nid] + ([r["target_id"]] if kind == "review" else [])
    out = _finish(out, ids, out["version_id"], r.get("page_id"), limit)
    if kind == "reference" and r["referenced_toc_node_id"]:  # the view's edge starts at the source object
        tgt = out["fields"].get("resolved_to") or {}
        ok = r["resolution_status"] == "resolved"
        out["relationships"].insert(0, {
            "rel_type": "REFERENCES_DOCUMENT", "direction": "out", "family": "crosslink", "total": 1, "more": 0,
            "items": [{"edge_id": r["id"], "tier": "EXTRACTED" if ok else "AMBIGUOUS",
                       "status": "confirmed" if ok else "needs_review", "confidence": 1.0, "method": "deterministic",
                       "origin": "structural", "evidence_count": 0,
                       "target": {"kind": "toc_node", "id": r["referenced_toc_node_id"], "label": tgt.get("label"),
                                  "detail": tgt.get("node_type"), "page_number": (tgt.get("span") or [None])[0],
                                  "page_id": None, "bbox": None}}]})
    return out


def _field_info(fid: str, cfg: dict, limit: int) -> dict | None:
    parts = fid.split(":")
    if len(parts) < 3 or parts[0] != "fld" or _u(parts[1]) is None:
        return None
    oid, field = parts[1], ":".join(parts[2:])
    o = _object_row(oid)
    if o is None:
        return None
    f = ((o["structured_content"] or {}).get("fields") or {}).get(field)
    if f is None and field in (o["structured_content"] or {}):
        f = {"value": o["structured_content"][field]}
    if f is None:
        return None
    parent = _blank("object", oid)
    page, _ = _fill_object(parent, o, cfg, limit)
    fg = {x: g for g, xs in (cfg["params"].get("title_block_field_groups") or {}).items() for x in xs}
    out = _blank("field", fid)
    out.update(ref={"kind": "object", "id": oid}, label=f"{f.get('label') or field}: {f.get('value')}",
               type="title_block_field", subtype=field, confidence=f.get("confidence"), version_id=o["document_version_id"],
               page=parent["page"], bbox=f.get("bbox"), text=str(f.get("value")), structured=f, category="metadata",
               group=fg.get(field, "fields_other"),
               provenance={**(parent["provenance"] or {}), **({"confidence": f["confidence"]}
                                                             if f.get("confidence") is not None else {}),
                           **({"rule": f["rule"]} if f.get("rule") else {})},
               ancestors=[*parent["ancestors"], {"kind": "object", "id": oid, "label": parent["label"],
                                                 "type": o["object_type"]}],
               entities=parent["entities"], coverage=_coverage(o["page_id"]))
    if f.get("bbox"):
        out["evidence"] = [{"evidence_type": "bbox", "page_id": o["page_id"], "page_number": page["page_number"],
                            "bbox": f["bbox"], "source_text": out["label"]}]
    out["review"] = _reviews([oid])
    return out


def _find(node: dict, nid: str, path: list[dict]) -> tuple[dict, list[dict]] | None:
    if node["id"] == nid:
        return node, path
    for c in node.get("children") or []:
        hit = _find(c, nid, [*path, node])
        if hit:
            return hit
    return None


def _walk(node: dict):
    yield node
    for c in node.get("children") or []:
        yield from _walk(c)


def _synthetic_info(kind: str, nid: str, cfg: dict, limit: int) -> dict | None:
    """cat:<page>:<category> | grp:<page>:<group>:<parent> - located in the page tree."""
    parts = nid.split(":")
    if len(parts) < 3 or parts[0] not in ("cat", "grp") or _u(parts[1]) is None:
        return None
    if (kind == "category") != (parts[0] == "cat"):
        return None
    tree = page_tree(parts[1], limit_per_group=limit)
    if tree is None:
        return None
    hit = _find(tree["page"], nid, [])
    if hit is None:
        return None
    node, path = hit
    page = _page_row(parts[1])
    out = _blank(kind, nid)
    out.update(ref=None, label=node["label"], type=kind, subtype=node["subtype"], category=node.get("category"),
               count=node["count"], more=node.get("more", 0), version_id=page["document_version_id"],
               page=_page_ref(page), provenance=None)
    out["ancestors"] = [*_page_ancestors(page),
                        *({"kind": n["kind"], "id": n["id"], "label": n["label"],
                           **({"page_number": page["page_number"]} if n["kind"] == "page" else {})} for n in path)]

    def item(n: dict) -> dict:
        return {"kind": n["kind"], "id": n["id"], "label": n["label"], "subtype": n.get("subtype"),
                "type": n.get("type"), "count": n.get("count"), "bbox": n.get("bbox"), "page_id": n.get("page_id"),
                "ref": n.get("ref")}

    if kind == "category":
        out["children"] = [{"key": g["subtype"], "id": g["id"], "label": g["label"], "total": g["count"],
                            "more": g.get("more", 0), "items": [item(i) for i in g["children"]]}
                           for g in node["children"]]
    else:
        out["children"] = [{"key": node["subtype"], "id": node["id"], "label": node["label"], "total": node["count"],
                            "more": node.get("more", 0), "items": [item(i) for i in node["children"]]}]
    sub = {n["id"] for n in _walk(node)}
    rels: dict[tuple, dict] = {}
    for lk in tree["links"]:
        for direction, me, other, osd in (("out", lk["source"], lk["target"], "outside_target"),
                                          ("in", lk["target"], lk["source"], "outside_source")):
            if me in sub and other not in sub:
                g = rels.setdefault((lk["rel_type"], direction), {"rel_type": lk["rel_type"], "direction": direction,
                                                                  "total": 0, "more": 0, "items": []})
                g["total"] += 1
                if len(g["items"]) < limit:
                    tgt = lk[osd] or {"kind": "tree", "id": other}
                    g["items"].append({"edge_id": lk["id"], "tier": lk["tier"], "status": lk["status"],
                                       "confidence": lk["confidence"], "method": lk["method"], "origin": lk["origin"],
                                       "evidence_count": lk["evidence_count"], "source": me, "target": tgt})
    for g in rels.values():
        g["more"] = g["total"] - len(g["items"])
    out["relationships"] = list(rels.values())
    nodes = list(_walk(node))
    out["entities"] = [{"id": n["id"], "label": n["label"], "entity_type": n.get("type")} for n in nodes
                       if n["kind"] == "entity"]
    out["review"] = [{"id": n["id"], "summary": n["label"], "issue_type": n.get("subtype"),
                      "severity": n.get("severity"), "target": n.get("target")} for n in nodes if n["kind"] == "review"]
    out["coverage"] = _coverage(parts[1])
    out["evidence"] = [{"evidence_type": "bbox", "page_id": n["page_id"], "bbox": n["bbox"], "source_text": n["label"],
                        "ref": n.get("ref")} for n in nodes if n.get("bbox") and n["id"] != nid][:limit]
    return out
