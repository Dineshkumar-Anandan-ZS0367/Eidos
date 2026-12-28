"""Stages 70 `references` and 75 `entities`: the engineering graph in PostgreSQL.

references (per page): identifiers (ruleset `reference_patterns`) in reference-table entries, object text of
  every stage and pages.full_text -> document_references, resolved against TOC document numbers: exact
  normalized match -> resolved; several exact or fuzzy (rapidfuzz) candidates -> ambiguous; else unresolved.

entities (per version): mentions from findings, title blocks, datasheets, diagram components, document
  references, TOC documents and pattern scans of object text (ruleset `entity_patterns`) -> one canonical
  Entity per (type group, normalized identifier). Conservative resolution (ruleset `entity_resolution`):
  exact identifier + compatible type merges (VLM candidates get an EntityResolution "identifier_exact");
  variants (unit prefix, OCR-confusable characters) are only flagged "ambiguous" for review, never merged.
  Structural relationships with evidence: document REFERENCES document, diagram component PART_OF its drawing
  document, datasheet item HAS_SPECIFICATION datasheet document. Page appearances are entity attributes.

  Graph edges (eidos.graph.add_edge, stage "entities", rulesets `entity_graph` + `spec_properties`):
  - MENTIONED_IN entity -> page for identifiers found only in pages.full_text (no object holds them);
  - DEPICTED_IN entity -> view region for objects with an IN_VIEW edge (agent A) or inside a view region;
  - SAME_ENTITY_AS alias proposals by rule only (token containment + equal digit runs + minimum length) with a
    co-occurrence veto (never two identifiers seen in the same object / view / table row): entity_resolution
    rows + INFERRED/candidate edges, AMBIGUOUS when several canonicals compete. Nothing is merged;
  - VLM relationships between candidate entities mirrored onto their canonical entities (method vlm, INFERRED);
  - SPECIFIED_BY entity -> datasheet_field object / table cell {property, value_raw, value_normalized, unit};
    different normalized values for one entity + property -> CONFLICTS_WITH + review item (all values kept).
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import Counter, defaultdict

from rapidfuzz import fuzz, process
from sqlalchemy import delete, select, update

from eidos.db.models import (
    DocumentReference,
    Entity,
    EntityResolution,
    ExtractedTable,
    GraphEdge,
    InformationObject,
    ObjectEntity,
    Page,
    Region,
    Relationship,
    RelationshipEvidence,
    TableCell,
    TocNode,
)
from eidos.db.session import session_scope
from eidos.extract.readers._layout import norm_space, of_kind, params, rx, words_from_json
from eidos.extract.readers.findings import scan_text
from eidos.extract.readers.ref_tables import identifier_spans
from eidos.geometry import norm_bbox, union
from eidos.graph import EdgeEvidence, add_edge, add_review_item, clear_edges, clear_review_items, edge_types
from eidos.ids import stable_id
from eidos.pipeline.stages import StageContext, StageResult, stage
from eidos.registry import get_ruleset
from eidos.registry.rules import evaluate_first
from eidos.storage import keys

REF_STAGE = "references"
ENT_STAGE = "entities"
VLM_STAGE = "vlm_diagrams"
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------------------------- identifiers
def normalize_identifier(text: str, cfg: dict | None = None, remove: str | None = None) -> str:
    cfg = cfg or {}
    t = text or ""
    for ch in cfg.get("dash_chars", ""):
        t = t.replace(ch, "-")
    if cfg.get("upper", True):
        t = t.upper()
    t = re.sub(remove or cfg.get("remove", r"\s"), "", t)
    return t.strip(".,;:")


def toc_index(tocs: list[TocNode], cfg: dict) -> dict[str, list[TocNode]]:
    idx: dict[str, list[TocNode]] = defaultdict(list)
    for t in tocs:
        if t.doc_number:
            idx[normalize_identifier(t.doc_number, cfg)].append(t)
    return idx


def resolve(norm: str, idx: dict[str, list[TocNode]], p: dict) -> tuple[str, TocNode | None, list[dict], str | None]:
    exact = idx.get(norm) or []
    if len(exact) == 1:
        return "resolved", exact[0], [], "exact"
    if len(exact) > 1:
        return "ambiguous", None, [{"toc_node_id": str(t.id), "doc_number": t.doc_number, "title": t.title,
                                    "score": 100.0} for t in exact], "exact_multiple"
    scorer = getattr(fuzz, p.get("fuzzy_scorer", "ratio"))
    hits = process.extract(norm, list(idx), scorer=scorer, limit=int(p.get("max_candidates", 5)),
                           score_cutoff=float(p.get("fuzzy_min_score", 90)))
    cands = [{"toc_node_id": str(t.id), "doc_number": t.doc_number, "title": t.title, "score": round(sc, 1)}
             for key, sc, _ in hits for t in idx[key]]
    return ("ambiguous", None, cands, "fuzzy") if cands else ("unresolved", None, [], None)


def words_bbox(words, target_norm: str, cfg: dict, pw: float, ph: float, remove: str | None) -> dict | None:
    """Normalized bbox of the first run of up to 5 consecutive words whose normalized text contains target."""
    n = len(words)
    for i in range(n):
        acc = ""
        for j in range(i, min(n, i + 5)):
            acc += normalize_identifier(words[j].text, cfg, remove)
            if target_norm in acc:
                b = union([norm_bbox(w.x0, w.y0, w.x1, w.y1, pw, ph) for w in words[i:j + 1]])
                return {k: round(v, 5) for k, v in b.items()} if b else None
            if not target_norm.startswith(acc) and j > i:
                break
    return None


# ---------------------------------------------------------------------------------------------- references
@stage(REF_STAGE, order=70, label="Connecting engineering information")
def run_references(ctx: StageContext) -> StageResult:
    with ctx.session() as s:
        v = ctx.version(s)
        rules = get_ruleset("reference_patterns", s)
        tocs = list(s.scalars(select(TocNode).where(TocNode.document_version_id == v.id)))
        pages = ctx.pages(s)
        doc_id = v.document_id
    p = params(rules)
    idx = toc_index(tocs, p.get("normalize", {}))
    toc_by_id = {t.id: t for t in tocs}
    counts = Counter()
    failed = []
    for page in pages:
        ok = False
        with ctx.page_job(page):
            c = references_for_page(ctx, page, rules, p, idx, toc_by_id, doc_id)
            counts.update(c)
            ok = True
        if not ok:
            failed.append(page.page_number)
    return StageResult(ok=True, counts=dict(counts), failed_pages=failed)


def references_for_page(ctx: StageContext, page: Page, rules: list[dict], p: dict, idx: dict, toc_by_id: dict,
                        doc_id) -> Counter:
    ncfg = p.get("normalize", {})
    excl = set(p.get("scan_exclude_object_types", []))
    c = Counter()
    words, pw, ph = [], page.width, page.height
    wkey = keys(page.document_version_id)["page_words"].format(page=page.page_number)
    if ctx.storage.exists(wkey):
        data = ctx.storage.get_json(wkey)
        words = words_from_json(data)
        pw, ph = float(data.get("page_w") or pw), float(data.get("page_h") or ph)
    with session_scope() as s:
        s.execute(delete(DocumentReference).where(DocumentReference.source_page_id == page.id,
                                                  DocumentReference.metadata_["stage"].astext == REF_STAGE)
                  .execution_options(synchronize_session=False))
        objs = list(s.execute(select(InformationObject.id, InformationObject.object_type,
                                     InformationObject.content_text, InformationObject.structured_content,
                                     InformationObject.bbox_normalized)
                              .where(InformationObject.page_id == page.id)))
        toc = toc_by_id.get(page.toc_node_id)
        self_ids = set()
        if p.get("skip_self", True):
            if toc and toc.doc_number:
                self_ids.add(normalize_identifier(toc.doc_number, ncfg))
            for o in objs:
                if o.object_type == "title_block" and (o.structured_content or {}).get("drawing_number"):
                    self_ids.add(normalize_identifier(o.structured_content["drawing_number"], ncfg))
        found: dict[str, dict] = {}

        def add(ident: str, ref_type: str | None, remove: str | None, obj_id, bbox, origin: str, rule, title=None):
            norm = normalize_identifier(ident, ncfg, remove)
            if not norm:
                return
            if norm in self_ids:
                c["self_skipped"] += 1
                return
            rec = found.get(norm)
            if rec is None:
                if len(found) >= int(p.get("max_refs_per_page", 300)):
                    return
                found[norm] = {"ident": norm_space(ident), "type": ref_type or p.get("default_reference_type", "document"), "obj": obj_id,
                               "bbox": bbox, "origin": origin, "rule": rule, "title": title, "n": 1,
                               "remove": remove}
            else:
                rec["n"] += 1
                rec["bbox"] = rec["bbox"] or bbox
                rec["title"] = rec["title"] or title

        for o in objs:  # reference-table entries first (most explicit)
            if o.object_type == "reference_entry":
                sc = o.structured_content or {}
                spans = identifier_spans(sc.get("identifier") or "", rules)
                rm = spans[0].get("normalize_remove") if spans else None
                add(sc.get("identifier") or "", sc.get("reference_type") or (spans[0].get("reference_type") if spans else None),
                    rm, o.id, o.bbox_normalized, "ref_table", spans[0].get("rule") if spans else None, sc.get("title"))
        for o in objs:
            if o.object_type in excl or o.object_type == "reference_entry" or not o.content_text:
                continue
            for sp in identifier_spans(o.content_text, rules):
                add(sp["text"], sp.get("reference_type"), sp.get("normalize_remove"), o.id, None, "object_text",
                    sp.get("rule"))
        if p.get("scan_full_text", True) and page.full_text:
            for sp in identifier_spans(page.full_text, rules):
                add(sp["text"], sp.get("reference_type"), sp.get("normalize_remove"), None, None, "page_text",
                    sp.get("rule"))
        for norm, rec in found.items():
            bbox = rec["bbox"] or (words_bbox(words, norm, ncfg, pw, ph, rec["remove"]) if words else None)
            status, node, cands, method = resolve(norm, idx, p)
            s.add(DocumentReference(
                source_information_object_id=rec["obj"], source_page_id=page.id, source_toc_node_id=page.toc_node_id,
                referenced_identifier=rec["ident"][:256], referenced_identifier_normalized=norm[:256],
                referenced_toc_node_id=node.id if node else None, referenced_document_id=doc_id if node else None,
                reference_type=rec["type"], resolution_status=status, resolution_candidates=cands,
                bbox_normalized=bbox,
                metadata_={"stage": REF_STAGE, "origin": rec["origin"], "rule": rec["rule"], "occurrences": rec["n"],
                           "method": method, "title": rec["title"]}))
            c["references"] += 1
            c[status] += 1
    return c


# ---------------------------------------------------------------------------------------------- entities
class _Policy:
    def __init__(self, p: dict, ncfg: dict):
        self.p, self.ncfg = p, ncfg
        self.group_of_type = {t: g for g, ts in (p.get("type_groups") or {}).items() for t in ts}
        self.generic = set(p.get("generic_types", []))
        self.alt_rx = rx(p["alternatives_regex"]) if p.get("alternatives_regex") else None
        self.strip = [rx(x) for x in p.get("variant_strip_patterns", [])]
        self.conf = {k.upper(): v for k, v in (p.get("confusables") or {}).items()}
        self.expand_groups = set(p.get("expand_alternatives_groups", []))
        self.no_variant_groups = set(p.get("variant_exclude_groups", []))
        self.doc_type = p.get("document_entity_type", "document")
        self.item_type = p.get("datasheet_item_entity_type", "equipment")

    def group(self, etype: str) -> str:
        return self.group_of_type.get(etype, etype)

    def norm(self, ident: str, remove: str | None = None) -> str:
        return normalize_identifier(ident, self.ncfg, remove)

    def expand(self, tag: str, etype: str) -> list[str]:
        if not self.alt_rx or self.group(etype) not in self.expand_groups:
            return [tag]
        m = self.alt_rx.match(norm_space(tag))
        if not m:
            return [tag]
        base = m.group("base")
        return [base + a.strip() for a in m.group("alts").split("/") if a.strip()]

    def fold(self, ident: str) -> str:
        t = ident
        for r in self.strip:
            t = r.sub("", t)
        return "".join(self.conf.get(ch, ch) for ch in t)


def _mention(ms: list, ident: str, etype: str, *, obj=None, page=None, raw=None, conf=None, source: str,
             bbox=None, extra=None):
    if ident and etype:
        ms.append({"ident": ident, "etype": etype, "obj": obj, "page": page, "raw": raw or ident, "conf": conf,
                   "source": source, "bbox": bbox, **(extra or {})})


@stage(ENT_STAGE, order=75, label="Connecting engineering information")
def run_entities(ctx: StageContext) -> StageResult:
    with session_scope() as s:
        v = ctx.version(s)
        vid, doc_id = v.id, v.document_id
        er = params(get_ruleset("entity_resolution", s))
        ep_rules = get_ruleset("entity_patterns", s)
        ep = params(ep_rules)
        scan_rules = [r for r in ep_rules if r.get("kind") in ("pattern", "exclude")]
        for inc in of_kind(ep_rules, "include_ruleset"):
            scan_rules += [r for r in get_ruleset(inc["ruleset"], s) if r.get("kind") in ("pattern", "exclude")]
        ref_p = params(get_ruleset("reference_patterns", s))
        pol = _Policy(er, ref_p.get("normalize", {}))
        # ---- idempotency: drop our canonical entities (cascades links/relationships/resolutions), reset VLM
        s.execute(delete(Entity).where(Entity.document_version_id == vid, Entity.metadata_["stage"].astext == ENT_STAGE)
                  .execution_options(synchronize_session=False))
        s.execute(update(Entity).where(Entity.document_version_id == vid, Entity.metadata_["stage"].astext == VLM_STAGE)
                  .values(resolution_status="candidate").execution_options(synchronize_session=False))
        clear_edges(s, version_id=vid, stage=ENT_STAGE)
        clear_review_items(s, version_id=vid, stage=ENT_STAGE)
        pages = {p.id: p for p in s.scalars(select(Page).where(Page.document_version_id == vid))}
        tocs = {t.id: t for t in s.scalars(select(TocNode).where(TocNode.document_version_id == vid))}
        objs = list(s.execute(select(InformationObject.id, InformationObject.page_id, InformationObject.object_type,
                                     InformationObject.object_subtype, InformationObject.content_text,
                                     InformationObject.structured_content, InformationObject.bbox_normalized,
                                     InformationObject.confidence, InformationObject.region_id,
                                     InformationObject.parent_object_id, InformationObject.title)
                              .where(InformationObject.document_version_id == vid)))
        refs = list(s.scalars(select(DocumentReference).join(Page, Page.id == DocumentReference.source_page_id)
                              .where(Page.document_version_id == vid)))
        vlm_ents = list(s.scalars(select(Entity).where(Entity.document_version_id == vid,
                                                       Entity.metadata_["stage"].astext == VLM_STAGE)))
        sem = load_semantics(s, vid)
        counts = build_graph(s, ctx, vid, doc_id, pol, er, ep, scan_rules, pages, tocs, objs, refs, vlm_ents, sem=sem)
    return StageResult(ok=True, counts=counts)


def load_semantics(s, vid) -> dict:
    """Inputs of the graph-edge layer: rulesets, view regions, IN_VIEW edges, VLM relationships, table cells."""
    eg = params(get_ruleset("entity_graph", s))
    sp_rules = get_ruleset("spec_properties", s)
    view_types = list(eg.get("view_region_types") or ["view"])
    views = list(s.execute(select(Region.id, Region.page_id, Region.bbox_normalized, Region.label)
                           .where(Region.document_version_id == vid, Region.region_type.in_(view_types))))
    in_view = list(s.execute(select(GraphEdge.src_id, GraphEdge.tgt_kind, GraphEdge.tgt_id, GraphEdge.page_id)
                             .where(GraphEdge.document_version_id == vid, GraphEdge.rel_type == "IN_VIEW",
                                    GraphEdge.src_kind == "object", GraphEdge.status != "rejected")))
    vlm_rels = list(s.scalars(select(Relationship).where(Relationship.document_version_id == vid,
                                                         Relationship.attributes["stage"].astext == VLM_STAGE)))
    sp = params(sp_rules)
    cells = []
    if sp.get("enabled", True) and sp.get("scan_tables", True):
        cells = list(s.execute(
            select(TableCell.id, TableCell.table_row_id, TableCell.table_id, TableCell.row_index,
                   TableCell.column_index, TableCell.header_path, TableCell.value_raw, TableCell.value_normalized,
                   TableCell.unit, TableCell.cell_type, TableCell.bbox_normalized, ExtractedTable.page_id,
                   ExtractedTable.information_object_id)
            .join(ExtractedTable, ExtractedTable.id == TableCell.table_id)
            .join(InformationObject, InformationObject.id == ExtractedTable.information_object_id)
            .where(InformationObject.document_version_id == vid)
            .order_by(ExtractedTable.page_id, TableCell.table_id, TableCell.row_index, TableCell.column_index)))
    return {"eg": eg, "sp": sp, "sp_rules": [r for r in sp_rules if r.get("kind") == "property"],
            "views": views, "in_view": in_view, "vlm_rels": vlm_rels, "cells": cells}


def build_graph(s, ctx, vid, doc_id, pol: _Policy, er: dict, ep: dict, scan_rules, pages, tocs, objs, refs,
                vlm_ents, sem: dict | None = None) -> dict:
    sem = sem or {"eg": {}, "sp": {"enabled": False}, "sp_rules": [], "views": [], "in_view": [], "vlm_rels": [],
                  "cells": []}
    eg = sem["eg"]
    ms: list[dict] = []
    excl = set(ep.get("scan_exclude_object_types", []))
    max_per_obj = int(ep.get("max_mentions_per_object", 60))
    page_doc_ident: dict = {}  # page_id -> (ident, etype) of the document the page belongs to
    for pid, pg in pages.items():
        t = tocs.get(pg.toc_node_id)
        if t and t.doc_number:
            page_doc_ident[pid] = pol.norm(t.doc_number)
    datasheets = []
    components = []
    for o in objs:
        sc = o.structured_content or {}
        if o.object_type == "finding":
            if sc.get("entity_type"):
                for tag in pol.expand(sc.get("tag") or "", sc["entity_type"]):
                    _mention(ms, pol.norm(tag), sc["entity_type"], obj=o.id, page=o.page_id, raw=sc.get("tag"),
                             conf=o.confidence, source="finding", bbox=o.bbox_normalized)
        elif o.object_type == "diagram_component":
            if sc.get("tag"):
                for tag in pol.expand(sc["tag"], sc.get("entity_type") or "unknown"):
                    _mention(ms, pol.norm(tag), sc.get("entity_type") or "unknown", obj=o.id, page=o.page_id,
                             raw=sc["tag"], conf=o.confidence, source="diagram_component", bbox=o.bbox_normalized)
                components.append(o)
        elif o.object_type == "title_block":
            if sc.get("drawing_number"):
                ident = pol.norm(sc["drawing_number"])
                _mention(ms, ident, pol.doc_type, obj=o.id, page=o.page_id, raw=sc["drawing_number"],
                         conf=o.confidence, source="title_block", bbox=o.bbox_normalized,
                         extra={"title": sc.get("title"), "revision": sc.get("revision")})
                page_doc_ident.setdefault(o.page_id, ident)
        elif o.object_type == "datasheet":
            hdr = sc.get("header") or {}
            if hdr.get("item_no"):
                for tag in pol.expand(hdr["item_no"], pol.item_type):
                    _mention(ms, pol.norm(tag), pol.item_type, obj=o.id, page=o.page_id, raw=hdr["item_no"],
                             conf=o.confidence, source="datasheet", bbox=o.bbox_normalized)
            if hdr.get("datasheet_number"):
                ident = pol.norm(hdr["datasheet_number"])
                _mention(ms, ident, pol.doc_type, obj=o.id, page=o.page_id, raw=hdr["datasheet_number"],
                         source="datasheet")
                page_doc_ident.setdefault(o.page_id, ident)
            datasheets.append(o)
        elif o.object_type not in excl and o.content_text:
            n = 0
            for sp in scan_text(o.content_text, scan_rules):
                if not sp.get("entity_type"):
                    continue
                for tag in pol.expand(sp["tag"], sp["entity_type"]):
                    _mention(ms, pol.norm(tag), sp["entity_type"], obj=o.id, page=o.page_id, raw=sp["tag"],
                             conf=sp.get("confidence"), source=f"text:{o.object_type}")
                n += 1
                if n >= max_per_obj:
                    break
    if ep.get("scan_page_text_when_no_objects", True):  # e.g. text pages whose Docling stage produced nothing
        covered = {o.page_id for o in objs}
        for pid, pg in pages.items():
            if pid in covered or not pg.full_text:
                continue
            for sp in scan_text(pg.full_text, scan_rules)[:max_per_obj]:
                if sp.get("entity_type"):
                    for tag in pol.expand(sp["tag"], sp["entity_type"]):
                        _mention(ms, pol.norm(tag), sp["entity_type"], page=pid, raw=sp["tag"],
                                 conf=sp.get("confidence"), source="page_text")
    if eg.get("scan_page_text_residual", False):  # identifiers in the text layer that no object holds
        held = {(m["page"], pol.group(m["etype"]), m["ident"]) for m in ms if m["obj"]}
        covered = {o.page_id for o in objs}
        for pid, pg in pages.items():
            if pid not in covered or not pg.full_text:
                continue
            n = 0
            for sp in scan_text(pg.full_text, scan_rules)[:max_per_obj]:
                if not sp.get("entity_type"):
                    continue
                for tag in pol.expand(sp["tag"], sp["entity_type"]):
                    ident = pol.norm(tag)
                    if (pid, pol.group(sp["entity_type"]), ident) in held:
                        continue
                    _mention(ms, ident, sp["entity_type"], page=pid, raw=sp["tag"], conf=sp.get("confidence"),
                             source="page_text_residual")
                    n += 1
                if n >= int(eg.get("max_page_mentions_per_page", 200)):
                    break
    rte = ep.get("reference_type_entity") or {}
    ref_target: dict = {}
    for r in refs:
        etype = rte.get(r.reference_type, pol.doc_type)
        ident = r.referenced_identifier_normalized or pol.norm(r.referenced_identifier)
        if r.referenced_toc_node_id and tocs.get(r.referenced_toc_node_id) and tocs[r.referenced_toc_node_id].doc_number:
            ident = pol.norm(tocs[r.referenced_toc_node_id].doc_number)
        _mention(ms, ident, etype, obj=r.source_information_object_id, page=r.source_page_id,
                 raw=r.referenced_identifier, source="reference", bbox=r.bbox_normalized,
                 extra={"subtype": r.reference_type})
        ref_target[r.id] = (pol.group(etype), ident)
    if er.get("create_document_entities_for_toc", True):
        for t in tocs.values():
            if t.doc_number:
                _mention(ms, pol.norm(t.doc_number), pol.doc_type, raw=t.doc_number, source="toc",
                         extra={"title": t.title, "toc_node_id": str(t.id), "subtype": t.doc_kind})

    # ---- canonical entities: one per (type group, normalized identifier)
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for m in ms:
        groups[(pol.group(m["etype"]), m["ident"])].append(m)
    max_app = int(er.get("max_appearances", 50))
    ents: dict[tuple[str, str], Entity] = {}
    links: dict[tuple, float | None] = {}
    for key, mm in groups.items():
        types = Counter(m["etype"] for m in mm)
        specific = [t for t, _ in types.most_common() if t not in pol.generic and t != "unknown"]
        etype = specific[0] if specific else types.most_common(1)[0][0]
        names = Counter(m["raw"] for m in mm if m["source"] != "toc") or Counter(m["raw"] for m in mm)
        toc_m = next((m for m in mm if m["source"] == "toc"), None)
        titled = next((m for m in mm if m.get("title")), None)
        appears, seen_pages = [], set()
        for m in mm:
            if m["page"] and m["page"] not in seen_pages and len(appears) < max_app:
                seen_pages.add(m["page"])
                pg = pages.get(m["page"])
                t = tocs.get(pg.toc_node_id) if pg else None
                appears.append({"page_id": str(m["page"]), "page_number": pg.page_number if pg else None,
                                "toc_node_id": str(t.id) if t else None, "doc_number": t.doc_number if t else None})
        obj_mentions = [m for m in mm if m["obj"]]
        e = Entity(id=stable_id("entity", vid, key[0], key[1]), document_version_id=vid, entity_type=etype,
                   entity_subtype=next((m.get("subtype") for m in mm if m.get("subtype")), None),
                   canonical_name=names.most_common(1)[0][0], canonical_identifier=key[1][:256],
                   description=(titled or {}).get("title"), resolution_status="resolved",
                   occurrence_count=len(obj_mentions) or len(mm),
                   attributes={"variants": sorted({m["raw"] for m in mm})[:20], "appears_on": appears,
                               "sources": dict(Counter(m["source"] for m in mm)),
                               "types": dict(types),
                               **({"toc_node_id": toc_m["toc_node_id"], "title": toc_m.get("title")} if toc_m else {}),
                               **({"revision": next((m["revision"] for m in mm if m.get("revision")), None)}
                                  if any(m.get("revision") for m in mm) else {})},
                   metadata_={"stage": ENT_STAGE, "group": key[0], "method": "identifier_exact"})
        s.add(e)
        ents[key] = e
        for m in obj_mentions:
            lk = (m["obj"], key)
            links[lk] = max(links.get(lk) or 0, m["conf"] or 0) or m["conf"]
    s.flush()
    for (obj_id, key), conf in links.items():
        s.add(ObjectEntity(id=stable_id("object_entity", obj_id, ents[key].id, "mentions"),
                           information_object_id=obj_id, entity_id=ents[key].id, association_type="mentions",
                           confidence=conf))

    counts = Counter(entities=len(ents), mentions=len(ms), object_links=len(links))
    # ---- VLM candidates -> canonical (exact identifier only)
    vlm_canon: dict = {}
    for ve in vlm_ents:
        if not ve.canonical_identifier:
            continue
        key = (pol.group(ve.entity_type), pol.norm(ve.canonical_identifier))
        canon = ents.get(key)
        if canon is None:
            continue
        s.add(EntityResolution(id=stable_id("entity_resolution", ve.id, canon.id, "identifier_exact"),
                               candidate_entity_id=ve.id, canonical_entity_id=canon.id,
                               resolution_method="identifier_exact",
                               confidence=1.0, evidence={"stage": ENT_STAGE, "identifier": key[1], "group": key[0]}))
        vlm_canon[ve.id] = canon.id
        ve.resolution_status = "resolved"
        ve.metadata_ = {**(ve.metadata_ or {}), "canonical_entity_id": str(canon.id)}
        counts["vlm_resolved"] += 1
    # ---- variants: same folded identifier, different exact identifier -> ambiguous, never merged
    variant_pairs: set[frozenset] = set()
    folded: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for key in ents:
        if key[0] in pol.no_variant_groups:
            continue
        folded[(key[0], pol.fold(key[1]))].append(key)
    for fk, keys_ in folded.items():
        if len(keys_) < 2:
            continue
        keys_.sort(key=lambda k: (-ents[k].occurrence_count, k[1]))
        primary = ents[keys_[0]]
        for k in keys_[1:]:
            cand = ents[k]
            variant_pairs.add(frozenset((k, keys_[0])))
            s.add(EntityResolution(id=stable_id("entity_resolution", cand.id, primary.id, "identifier_variant"),
                                   candidate_entity_id=cand.id, canonical_entity_id=primary.id,
                                   resolution_method="identifier_variant", confidence=er.get("variant_confidence", 0.6),
                                   verification_status="needs_review",
                                   evidence={"stage": ENT_STAGE, "candidate": k[1], "canonical": keys_[0][1],
                                             "folded": fk[1], "reason": "same identifier after prefix stripping / "
                                                                         "OCR-confusable folding"}))
            cand.resolution_status = "ambiguous"
            primary.resolution_status = "ambiguous"
            counts["ambiguous"] += 1

    # ---- structural relationships (deduplicated, evidence capped)
    max_ev = int(er.get("max_evidence_per_relationship", 5))
    rels: dict[tuple, dict] = {}

    def link(src: Entity | None, tgt: Entity | None, rtype: str, *, page_id, obj_id=None, bbox=None, text=None,
             conf=None):
        if src is None or tgt is None or src.id == tgt.id or page_id is None:
            return
        r = rels.setdefault((src.id, tgt.id, rtype), {"ev": [], "obj": obj_id, "page": page_id, "conf": conf})
        if len(r["ev"]) < max_ev:
            r["ev"].append({"page_id": page_id, "bbox": bbox, "text": text, "conf": conf})

    def doc_entity(page_id):
        ident = page_doc_ident.get(page_id)
        return ents.get((pol.group(pol.doc_type), ident)) if ident else None

    for r in refs:
        tgt = ents.get(ref_target.get(r.id))
        link(doc_entity(r.source_page_id), tgt, "REFERENCES", page_id=r.source_page_id,
             obj_id=r.source_information_object_id, bbox=r.bbox_normalized, text=r.referenced_identifier,
             conf=1.0 if r.resolution_status == "resolved" else 0.7)
    for o in components:
        sc = o.structured_content or {}
        for tag in pol.expand(sc["tag"], sc.get("entity_type") or "unknown"):
            comp = ents.get((pol.group(sc.get("entity_type") or "unknown"), pol.norm(tag)))
            link(comp, doc_entity(o.page_id), "PART_OF", page_id=o.page_id, obj_id=o.id, bbox=o.bbox_normalized,
                 text=sc["tag"], conf=o.confidence)
    for o in datasheets:
        hdr = (o.structured_content or {}).get("header") or {}
        if not hdr.get("item_no"):
            continue
        for tag in pol.expand(hdr["item_no"], pol.item_type):
            link(ents.get((pol.group(pol.item_type), pol.norm(tag))), doc_entity(o.page_id), "HAS_SPECIFICATION",
                 page_id=o.page_id, obj_id=o.id, bbox=o.bbox_normalized, text=hdr["item_no"], conf=o.confidence)
    for (src_id, tgt_id, rtype), r in rels.items():
        rel = Relationship(id=stable_id("relationship", src_id, tgt_id, rtype), source_entity_id=src_id, target_entity_id=tgt_id, relationship_type=rtype,
                           relationship_direction="directed",
                           attributes={"stage": ENT_STAGE, "evidence_count": len(r["ev"])},
                           source_information_object_id=r["obj"], document_id=doc_id, document_version_id=vid,
                           page_id=r["page"], extraction_method="rules", confidence=r["conf"],
                           verification_status="unverified")
        s.add(rel)
        s.flush()
        for i, ev in enumerate(r["ev"]):
            s.add(RelationshipEvidence(id=stable_id("relationship_evidence", rel.id, i),
                                       relationship_id=rel.id, page_id=ev["page_id"], evidence_type="text_span",
                                       bbox_normalized=ev["bbox"], source_text=ev["text"], confidence=ev["conf"],
                                       metadata_={"stage": ENT_STAGE}))
        counts[f"rel_{rtype}"] += 1
    s.flush()
    graph_edges(s, vid, pol, sem, scan_rules, pages, objs, ms, ents, links, vlm_ents, vlm_canon, variant_pairs,
                counts)
    return dict(counts)


# ---------------------------------------------------------------------------------------------- graph edges
_DIGIT_RUNS = re.compile(r"\d+")


def digit_runs(ident: str) -> tuple[str, ...]:
    """Ordered digit runs ("PUMP P-101A" -> ("101",)); digits are never folded (P-101 != P-1010)."""
    return tuple(_DIGIT_RUNS.findall(ident or ""))


def _center_in(b: dict | None, box: dict | None) -> bool:
    if not b or not box:
        return False
    try:
        cx, cy = (b["x0"] + b["x1"]) / 2, (b["y0"] + b["y1"]) / 2
        return box["x0"] <= cx <= box["x1"] and box["y0"] <= cy <= box["y1"]
    except (KeyError, TypeError):
        return False


def _area(b: dict | None) -> float:
    try:
        return max(0.0, (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]))
    except (KeyError, TypeError):
        return 1.0


def object_views(sem: dict, obj_by_id: dict, obj_ids, containment: str | None) -> dict:
    """object id -> {view region id: rule}. IN_VIEW edges (object -> view region, or -> drawing_view object whose
    region is a view) first; else the object's own region is a view; else bbox centre inside the smallest view."""
    views = {v.id: v for v in sem["views"]}
    by_page: dict = defaultdict(list)
    for v in sem["views"]:
        by_page[v.page_id].append(v)
    out: dict = defaultdict(dict)
    for src_id, tgt_kind, tgt_id, _pid in sem["in_view"]:
        if tgt_kind == "region" and tgt_id in views:
            out[src_id][tgt_id] = "in_view_edge"
        elif tgt_kind == "object":
            o = obj_by_id.get(tgt_id)
            if o is not None and o.region_id in views:
                out[src_id][o.region_id] = "in_view_edge"
    for oid in obj_ids:
        if oid in out:
            continue
        o = obj_by_id.get(oid)
        if o is None:
            continue
        if o.region_id in views:
            out[oid][o.region_id] = "view_region"
        elif containment == "center" and o.bbox_normalized:
            inside = [v for v in by_page.get(o.page_id, []) if _center_in(o.bbox_normalized, v.bbox_normalized)]
            if inside:
                v = min(inside, key=lambda v: (_area(v.bbox_normalized), str(v.id)))
                out[oid][v.id] = "view_contains"
    return out


def _num(text: str) -> float | None:
    t = text.strip()
    if t.count(",") == 1 and "." not in t and len(t.split(",")[1]) <= 2:
        t = t.replace(",", ".")
    else:
        t = t.replace(",", "")
    try:
        return float(t)
    except ValueError:
        return None


def normalize_value(raw: str | None, unit: str | None, label: str | None, sp: dict) -> dict:
    """value_raw (+ unit / header unit) -> {value_normalized, num, unit (canonical)}. Numbers with a known unit are
    converted (spec_properties.units); text values are upper-cased without whitespace."""
    raw = norm_space(raw or "")
    m = rx(sp.get("number_regex") or r"(?P<num>[-+]?\d+(?:[.,]\d+)?)").search(raw)
    if m and m.start() == 0 and len(raw[m.end():].strip()) <= 16:
        num = _num(m.group("num"))
        u = (unit or raw[m.end():].strip() or "").strip()
        if not u and label and sp.get("header_unit_regex"):
            hm = rx(sp["header_unit_regex"]).search(label)
            u = hm.group("unit").strip() if hm else ""
        if num is not None:
            canon, factor = (sp.get("units") or {}).get(re.sub(r"\s", "", u).lower(), [u, 1])
            val = round(num * float(factor), 6)
            return {"value_normalized": f"{val:g} {canon}".strip(), "num": val, "unit": canon or None}
    return {"value_normalized": re.sub(r"\s", "", raw).upper() or None, "num": None, "unit": unit or None}


def _differs(a: dict, b: dict, tol: float) -> bool:
    if a["num"] is not None and b["num"] is not None and a["unit"] == b["unit"]:
        scale = max(abs(a["num"]), abs(b["num"]), 1e-12)
        return abs(a["num"] - b["num"]) / scale > tol
    return a["value_normalized"] != b["value_normalized"]


def graph_edges(s, vid, pol: _Policy, sem: dict, scan_rules, pages, objs, ms, ents, links, vlm_ents, vlm_canon,
                variant_pairs, counts: Counter) -> None:
    eg, sp = sem["eg"], sem["sp"]
    obj_by_id = {o.id: o for o in objs}
    by_ident: dict[str, list] = defaultdict(list)
    for k in ents:
        by_ident[k[1]].append(k)
    cooc: dict = defaultdict(lambda: {"object": set(), "view": set(), "row": set()})
    for obj_id, key in links:
        cooc[key]["object"].add(obj_id)

    # ---- MENTIONED_IN entity -> page (mentions without an object: text layer / page-level references)
    if eg.get("page_mentions", True):
        done: set = set()
        for m in ms:
            if m["obj"] or not m["page"]:
                continue
            key = (pol.group(m["etype"]), m["ident"])
            e = ents.get(key)
            if e is None or (key, m["page"]) in done:
                continue
            done.add((key, m["page"]))
            add_edge(s, version_id=vid, rel_type="MENTIONED_IN", src=("entity", e.id), tgt=("page", m["page"]),
                     stage=ENT_STAGE, method="deterministic", page_id=m["page"],
                     attributes={"source": m["source"], "raw": m["raw"]},
                     evidence=EdgeEvidence(page_id=m["page"], evidence_type="text_span", bbox=m.get("bbox"),
                                           text=(m["raw"] or "")[:500], rule=f"{ENT_STAGE}:{m['source']}"))
            counts["page_mentions"] += 1

    # ---- DEPICTED_IN entity -> view region
    vlm_obj = {ve.id: uuid_or_none((ve.metadata_ or {}).get("information_object_id")) for ve in vlm_ents}
    ov = object_views(sem, obj_by_id, {o for o, _ in links} | {o for o in vlm_obj.values() if o},
                      eg.get("view_containment", "center"))
    for (obj_id, key), _conf in sorted(links.items(), key=lambda t: (str(t[0][0]), t[0][1])):
        o = obj_by_id.get(obj_id)
        for rid, rule in sorted(ov.get(obj_id, {}).items(), key=lambda t: str(t[0])):
            cooc[key]["view"].add(rid)
            add_edge(s, version_id=vid, rel_type="DEPICTED_IN", src=("entity", ents[key].id), tgt=("region", rid),
                     stage=ENT_STAGE, method="deterministic", page_id=o.page_id if o else None,
                     attributes={"object_id": str(obj_id), "rule": rule},
                     evidence=EdgeEvidence(page_id=o.page_id if o else None, region_id=rid, evidence_type="bbox",
                                           bbox=o.bbox_normalized if o else None,
                                           text=((o.title or o.content_text or "") if o else "")[:500],
                                           rule=f"{ENT_STAGE}:{rule}", metadata={"object_id": str(obj_id)}))
            counts["depicted_in"] += 1

    # ---- table rows: entity identifiers per row (co-occurrence veto + specifications)
    row_ents: dict = defaultdict(set)
    rows: dict = defaultdict(list)
    for c in sem["cells"]:
        rows[c.table_row_id].append(c)
    for rid, cells in rows.items():
        for c in cells:
            if c.cell_type == "header" or not c.value_raw:
                continue
            found = set(by_ident.get(pol.norm(c.value_raw), []))
            for spn in scan_text(c.value_raw, scan_rules):
                if spn.get("entity_type"):
                    for tag in pol.expand(spn["tag"], spn["entity_type"]):
                        k = (pol.group(spn["entity_type"]), pol.norm(tag))
                        if k in ents:
                            found.add(k)
            for k in found:
                row_ents[rid].add((k, c.id))
                cooc[k]["row"].add(rid)

    # ---- aliases (rule-based proposals, never merged)
    ap = eg.get("alias") or {}
    if ap.get("enabled", True):
        propose_aliases(s, vid, pol, ap, ents, by_ident, cooc, vlm_ents, vlm_canon, vlm_obj, ov, variant_pairs,
                        counts)

    # ---- VLM relationships -> canonical entities
    vr = eg.get("vlm_rewire") or {}
    if vr.get("enabled", True):
        rewire_vlm(s, vid, vr, sem["vlm_rels"], vlm_canon, obj_by_id, counts)

    # ---- specifications
    if sp.get("enabled", True):
        specifications(s, vid, pol, sp, sem["sp_rules"], ents, objs, obj_by_id, rows, row_ents, pages, counts)


def uuid_or_none(v) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(v)) if v else None
    except ValueError:
        return None


def propose_aliases(s, vid, pol: _Policy, ap: dict, ents: dict, by_ident: dict, cooc: dict, vlm_ents, vlm_canon,
                    vlm_obj: dict, ov: dict, variant_pairs: set, counts: Counter) -> None:
    """Containment on whole tokens + equal digit runs + minimum length -> SAME_ENTITY_AS proposals (superset ->
    base). Co-occurrence veto: never two identifiers seen in the same object / view / table row."""
    split = re.compile(ap.get("token_split_regex") or r"\s+")
    max_span = int(ap.get("max_span_tokens", 6))
    min_len = int(ap.get("min_length", 4))
    wild = set(ap.get("wildcard_groups") or [])
    veto_kinds = list(ap.get("veto") or ["object", "view", "row"])
    supersets: list[tuple] = []  # (node id, group, ident, names, cooc sets, label)
    for k, e in sorted(ents.items(), key=lambda t: t[0]):
        names = sorted({e.canonical_name, *((e.attributes or {}).get("variants") or [])} - {None, ""})
        supersets.append((e.id, k[0], k[1], names, cooc[k], k))
    if ap.get("include_vlm_candidates", True):
        for ve in sorted(vlm_ents, key=lambda v: str(v.id)):
            if ve.id in vlm_canon or not ve.canonical_identifier:
                continue
            oid = vlm_obj.get(ve.id)
            co = {"object": {oid} if oid else set(), "view": set(ov.get(oid, {})) if oid else set(), "row": set()}
            supersets.append((ve.id, pol.group(ve.entity_type), pol.norm(ve.canonical_identifier),
                              sorted({ve.canonical_name or "", ve.canonical_identifier} - {""}), co, None))
    for sid, group, ident, names, co, own_key in supersets:
        digits = digit_runs(ident)
        if ap.get("require_digits", True) and not digits:
            continue
        bases: dict = {}
        vetoed: dict = {}
        spans: list[tuple[str, str]] = []  # (normalized base candidate, raw span)
        if ap.get("token_boundary", True):
            for raw in names:
                toks = [t for t in split.split(raw) if t]
                for i in range(len(toks)):
                    for j in range(i + 1, min(len(toks), i + max_span) + 1):
                        spans.append((pol.norm(" ".join(toks[i:j])), " ".join(toks[i:j])))
        else:  # plain containment on the normalized identifier
            spans = [(k[1], k[1]) for k in ents if k[1] != ident and k[1] in ident]
        for cand, span in spans:
            if cand == ident or len(cand) < min_len or len(cand) >= len(ident):
                continue
            for bk in by_ident.get(cand, []):
                if bk == own_key or not (bk[0] == group or bk[0] in wild or group in wild):
                    continue
                if ap.get("equal_digit_runs", True) and digit_runs(bk[1]) != digits:
                    continue
                if own_key is not None and frozenset((own_key, bk)) in variant_pairs:
                    continue
                shared = [kind for kind in veto_kinds if co[kind] & cooc[bk][kind]]
                (vetoed if shared else bases)[bk] = {"span": span, "veto": shared}
        counts["alias_vetoed"] += len(vetoed)
        if not bases:
            continue
        ambiguous = len(bases) > 1
        for bk, info in sorted(bases.items()):
            base = ents[bk]
            status = "needs_review" if ambiguous else "unverified"
            conf = float(ap.get("ambiguous_confidence" if ambiguous else "confidence", 0.3 if ambiguous else 0.75))
            ev = {"stage": ENT_STAGE, "rule": "alias_containment", "superset": ident, "base": bk[1],
                  "digits": list(digits), "token_span": info["span"],
                  "competing": [k[1] for k in bases] if ambiguous else []}
            s.add(EntityResolution(id=stable_id("entity_resolution", sid, base.id, "alias_containment"),
                                   candidate_entity_id=sid, canonical_entity_id=base.id,
                                   resolution_method="alias_containment", confidence=conf,
                                   verification_status=status, evidence=ev))
            add_edge(s, version_id=vid, rel_type="SAME_ENTITY_AS", src=("entity", sid), tgt=("entity", base.id),
                     stage=ENT_STAGE, method="deterministic", tier="AMBIGUOUS" if ambiguous else "INFERRED",
                     confidence=conf, status="needs_review" if ambiguous else "candidate", attributes=ev,
                     evidence=EdgeEvidence(evidence_type="rule", text=info["span"][:500],
                                           rule=f"{ENT_STAGE}:alias_containment"),
                     review_summary=f"'{ident}' may be the same as several entities: "
                                    f"{', '.join(k[1] for k in bases)}" if ambiguous else None)
            counts["alias_ambiguous" if ambiguous else "alias_proposed"] += 1
    s.flush()


def rewire_vlm(s, vid, vr: dict, vlm_rels, vlm_canon: dict, obj_by_id: dict, counts: Counter) -> None:
    """Relationship rows between VLM candidate entities -> the same relation between their canonical entities
    (graph edge, method vlm, INFERRED). The original rows are kept."""
    et = edge_types(s)
    fallback = vr.get("fallback_edge_type", "CONNECTED_TO")
    for rel in sorted(vlm_rels, key=lambda r: str(r.id)):
        a, b = vlm_canon.get(rel.source_entity_id), vlm_canon.get(rel.target_entity_id)
        if a is None and b is None:
            continue
        if vr.get("require_both_resolved", False) and (a is None or b is None):
            continue
        src, tgt = a or rel.source_entity_id, b or rel.target_entity_id
        if src == tgt:
            continue
        spec = et.get(rel.relationship_type) or {}
        ok = bool(spec) and all(("entity" in (spec.get(end) or [])) or ("*" in (spec.get(end) or []))
                                for end in ("src", "tgt"))
        rtype, qual = (rel.relationship_type, None) if ok else (fallback, rel.relationship_type)
        conn = obj_by_id.get(rel.source_information_object_id)
        attrs = {"relationship_id": str(rel.id), "relationship_type": rel.relationship_type,
                 "connection_object_id": str(rel.source_information_object_id) if rel.source_information_object_id
                 else None, "candidate_source": str(rel.source_entity_id),
                 "candidate_target": str(rel.target_entity_id),
                 "direction": (rel.attributes or {}).get("direction")}
        add_edge(s, version_id=vid, rel_type=rtype, src=("entity", src), tgt=("entity", tgt), stage=ENT_STAGE,
                 method="vlm", tier="INFERRED", confidence=rel.confidence, qualifier=qual, page_id=rel.page_id,
                 attributes=attrs,
                 evidence=EdgeEvidence(page_id=rel.page_id, region_id=rel.region_id, evidence_type="vlm_claim",
                                       bbox=conn.bbox_normalized if conn else None,
                                       text=((conn.content_text or "") if conn else "")[:500],
                                       rule=f"{ENT_STAGE}:vlm_rewire",
                                       metadata={"connection_object_id": attrs["connection_object_id"],
                                                 "relationship_id": str(rel.id)}))
        counts["vlm_rewired"] += 1


def specifications(s, vid, pol: _Policy, sp: dict, prop_rules: list[dict], ents: dict, objs, obj_by_id: dict,
                   rows: dict, row_ents: dict, pages: dict, counts: Counter) -> None:
    """SPECIFIED_BY entity -> datasheet_field object / table cell; conflicting values -> CONFLICTS_WITH + review."""
    specs: list[dict] = []
    field_types = set(sp.get("datasheet_field_types") or ["datasheet_field"])
    ds_types = set(sp.get("datasheet_types") or ["datasheet"])
    ds_by_page: dict = defaultdict(list)
    for o in objs:
        if o.object_type in ds_types:
            ds_by_page[o.page_id].append(o)

    def prop_of(label: str | None, key: str | None = None, section: str | None = None) -> dict | None:
        if not label and not key:
            return None
        return evaluate_first(prop_rules, {"label": label or key or "", "key": key or "", "section": section or ""})

    for o in sorted(objs, key=lambda o: str(o.id)):
        if o.object_type not in field_types:
            continue
        sc = o.structured_content or {}
        parent = obj_by_id.get(o.parent_object_id)
        if parent is None or parent.object_type not in ds_types:
            parent = next(iter(sorted(ds_by_page.get(o.page_id, []), key=lambda x: str(x.id))), None)
        item = ((parent.structured_content or {}).get("header") or {}).get("item_no") if parent else None
        if not item or not sc.get("value"):
            continue
        hit = prop_of(sc.get("label") or o.title, sc.get("key"), sc.get("section"))
        if not hit or not hit.get("property"):
            continue
        for tag in pol.expand(item, pol.item_type):
            k = (pol.group(pol.item_type), pol.norm(tag))
            if k in ents:
                specs.append({"key": k, "property": hit["property"], "rule": hit.get("_rule"),
                              "target": ("object", o.id), "page": o.page_id, "bbox": o.bbox_normalized,
                              "value_raw": str(sc.get("value")), "unit_raw": sc.get("unit"),
                              "label": sc.get("label") or o.title, "source": "datasheet_field"})
    for rid, cells in rows.items():
        if rid not in row_ents:
            continue
        id_cells = {cid for _, cid in row_ents[rid]}
        for c in cells:
            if c.cell_type == "header" or not c.value_raw or c.id in id_cells:
                continue
            label = " / ".join(str(x) for x in (c.header_path or []) if x)
            hit = prop_of(label)
            if not hit or not hit.get("property"):
                continue
            for k in sorted({k for k, _ in row_ents[rid]}):
                specs.append({"key": k, "property": hit["property"], "rule": hit.get("_rule"),
                              "target": ("cell", c.id), "page": c.page_id, "bbox": c.bbox_normalized,
                              "value_raw": c.value_raw, "unit_raw": c.unit, "label": label, "source": "table_cell"})
    groups: dict = defaultdict(list)
    for spc in specs:
        spc.update(normalize_value(spc["value_raw"], spc["unit_raw"], spc["label"], sp))
        e = ents[spc["key"]]
        add_edge(s, version_id=vid, rel_type="SPECIFIED_BY", src=("entity", e.id), tgt=spc["target"],
                 stage=ENT_STAGE, method="deterministic", qualifier=spc["property"], page_id=spc["page"],
                 attributes={"property": spc["property"], "value_raw": spc["value_raw"],
                             "value_normalized": spc["value_normalized"], "unit": spc["unit"],
                             "unit_raw": spc["unit_raw"], "source": spc["source"], "label": spc["label"]},
                 evidence=EdgeEvidence(page_id=spc["page"], evidence_type="table_cell" if spc["target"][0] == "cell"
                                       else "bbox", bbox=spc["bbox"], text=f"{spc['label']}: {spc['value_raw']}"[:500],
                                       rule=f"{ENT_STAGE}:spec:{spc['rule']}"))
        groups[(spc["key"], spc["property"])].append(spc)
        counts["specified_by"] += 1
    tol = float(sp.get("numeric_rel_tolerance", 0.001))
    max_pairs = int(sp.get("max_conflict_pairs", 10))
    for (key, prop), lst in sorted(groups.items(), key=lambda t: (t[0][0], t[0][1])):
        lst = sorted(lst, key=lambda x: (pages[x["page"]].page_number if x["page"] in pages else 0, str(x["target"][1])))
        n = 0
        for i in range(len(lst)):
            for j in range(i + 1, len(lst)):
                a, b = lst[i], lst[j]
                if a["target"] == b["target"] or not _differs(a, b, tol) or n >= max_pairs:
                    continue
                n += 1
                values = [{"target_kind": x["target"][0], "target_id": str(x["target"][1]), "value_raw": x["value_raw"],
                           "value_normalized": x["value_normalized"], "unit": x["unit"], "source": x["source"]}
                          for x in lst]
                edge = add_edge(s, version_id=vid, rel_type="CONFLICTS_WITH", src=a["target"], tgt=b["target"],
                                stage=ENT_STAGE, method="deterministic", qualifier=prop, page_id=a["page"],
                                attributes={"entity_id": str(ents[key].id), "identifier": key[1], "property": prop,
                                            "values": values},
                                evidence=[EdgeEvidence(page_id=x["page"], bbox=x["bbox"],
                                                       evidence_type="table_cell" if x["target"][0] == "cell"
                                                       else "bbox", text=f"{x['label']}: {x['value_raw']}"[:500],
                                                       rule=f"{ENT_STAGE}:spec_conflict") for x in (a, b)])
                add_review_item(s, version_id=vid, issue_type="spec_conflict", target_kind="edge", target_id=edge.id,
                                stage=ENT_STAGE, page_id=a["page"], severity="medium",
                                summary=f"{key[1]}: {prop} differs ({a['value_raw']} vs {b['value_raw']})",
                                details={"entity_id": str(ents[key].id), "property": prop, "values": values})
                counts["spec_conflicts"] += 1
