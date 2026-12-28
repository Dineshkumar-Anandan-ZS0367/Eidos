"""Background stage 98 `kb_build`: knowledge-base concepts of one document version.

Sources (ruleset `kb_rules`, config/seed/kb/kb.yaml):
  - legend_entry objects            -> legend_symbol (symbol / label split from structured_content or the text)
  - abbreviation objects            -> abbreviation  (structured abbr / expansion, else split rules)
  - definition objects              -> term
  - rows of legend / abbreviation tables (table rules on title / headers) whose rows were not already turned
    into abbreviation objects by the Docling stage
Every definition is a KbSource row: exact text, definition, page, region, bbox, object, extraction method.

Concepts: scope document_version (scope_id = version id), id = stable_id("kb", scope, scope_id, kind,
normalized_label). Several different normalized definitions of one label -> status `conflicting` (all sources
kept; never merged or resolved). Re-running replaces the version's concepts (a `reviewed` status survives
when the concept is reproduced without conflict). Domains come from eidos.domain.lookup (if classified).
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import delete, insert, select

from eidos.db.models import (
    DocumentVersion,
    ExtractedTable,
    InformationObject,
    KbConcept,
    KbSource,
    Page,
    TableRow,
    TocNode,
)
from eidos.domain.rules import profile_section
from eidos.ids import stable_id
from eidos.kb import normalize_definition, normalize_label
from eidos.pipeline.stages import StageContext, StageResult, stage
from eidos.registry import get_ruleset
from eidos.registry.rules import evaluate_first, matches

log = logging.getLogger(__name__)

STAGE = "kb_build"
SCOPE = "document_version"
PROFILE_DEFAULTS = {"enabled": True}
PARAM_DEFAULTS = {"max_label_len": 120, "max_definition_len": 2000, "label_strip_chars": " .:;,-–—",
                  "table_label_columns": 1}
_BATCH = 2000


@dataclass
class KbRules:
    params: dict
    sources: list[dict]
    splits: list[dict]
    tables: list[dict]

    @property
    def object_types(self) -> list[str]:
        """Object types named by the source rules ({field: object_type, in: [...]})."""
        out: list[str] = []
        for r in self.sources:
            w = r.get("when") or {}
            for c in [w, *(w.get("any") or [])]:
                if c.get("field") == "object_type":
                    out += [t for t in c.get("in") or [c.get("eq")] if t and t not in out]
        return out


def load_kb_rules(s) -> KbRules:
    rules = get_ruleset("kb_rules", s)
    params = dict(PARAM_DEFAULTS)
    for r in rules:
        if r.get("kind") == "params":
            params.update(r.get("then") or {})
    return KbRules(params, [r for r in rules if r.get("kind") == "source"],
                   [r for r in rules if r.get("kind") == "split"], [r for r in rules if r.get("kind") == "table"])


def split_text(rules: KbRules, text: str) -> tuple[str | None, str | None, str | None]:
    """(label, definition, rule id) from a legend / abbreviation line, or (None, None, None)."""
    for r in sorted(rules.splits, key=lambda r: r.get("priority", 100)):
        groups: dict = {}
        if matches(r.get("when"), {"text": text}, groups) and groups.get("label") and groups.get("definition"):
            return groups["label"].strip(), groups["definition"].strip(), r.get("id")
    return None, None, None


@dataclass
class Src:
    kind: str
    label: str
    definition: str | None
    exact_text: str
    method: str
    object_id: uuid.UUID | None
    page_id: uuid.UUID | None
    region_id: uuid.UUID | None
    bbox: dict | None
    key: str  # natural key of the source inside the concept


def _first(sc: dict, keys: list[str]) -> str | None:
    for k in keys or []:
        v = sc.get(k)
        if isinstance(v, str) and v.strip() and not v.strip().startswith("{"):
            return v.strip()
    return None


def collect_sources(s, vid: uuid.UUID, rules: KbRules) -> tuple[list[Src], Counter]:
    c: Counter = Counter()
    p = rules.params
    max_lab, max_def = int(p.get("max_label_len") or 120), int(p.get("max_definition_len") or 2000)
    out: list[Src] = []
    types = rules.object_types
    parents_with_entries: set = set()
    if types:
        for o in s.execute(select(InformationObject.id, InformationObject.page_id, InformationObject.region_id,
                                  InformationObject.object_type, InformationObject.title,
                                  InformationObject.content_text, InformationObject.structured_content,
                                  InformationObject.bbox_normalized, InformationObject.parent_object_id)
                           .where(InformationObject.document_version_id == vid,
                                  InformationObject.object_type.in_(types))
                           .order_by(InformationObject.page_id, InformationObject.id)):
            if o.parent_object_id:
                parents_with_entries.add(o.parent_object_id)
            res = evaluate_first(rules.sources, {"object_type": o.object_type})
            if not res:
                continue
            sc = o.structured_content or {}
            text = " ".join((o.content_text or o.title or "").split())
            label, definition = _first(sc, res.get("label_keys")), _first(sc, res.get("definition_keys"))
            method = res.get("method") or o.object_type
            if not (label and definition) and text:
                sl, sd, rid = split_text(rules, text)
                if sl:
                    label, definition, method = sl, sd, f"{method}:split:{rid}"
            if not label and res.get("concept_kind") == "legend_symbol" and text:
                label, definition = text, None  # graphical symbol: the text is the label, the mark is the source
            if not label:
                c["skipped_unsplit"] += 1
                continue
            out.append(Src(res.get("concept_kind") or "term", label[:max_lab],
                           definition[:max_def] if definition else None, text or label, method, o.id, o.page_id,
                           o.region_id, o.bbox_normalized or sc.get("bbox"), f"object:{o.id}"))
            c[f"source:{o.object_type}"] += 1

    if rules.tables:
        tabs = list(s.execute(select(ExtractedTable.id, ExtractedTable.information_object_id, ExtractedTable.page_id,
                                     ExtractedTable.region_id, ExtractedTable.title, ExtractedTable.header_structure,
                                     InformationObject.title.label("obj_title"))
                              .join(InformationObject, InformationObject.id == ExtractedTable.information_object_id)
                              .where(InformationObject.document_version_id == vid)
                              .order_by(ExtractedTable.page_id, ExtractedTable.id)))
        chosen: dict = {}
        for t in tabs:
            if t.information_object_id in parents_with_entries:
                continue  # rows already became abbreviation / legend objects
            hs = t.header_structure or {}
            headers = " | ".join(str(h) for h in (hs.get("headers") or hs.get("columns") or []) if h)
            res = evaluate_first(rules.tables, {"title": t.title or t.obj_title or "", "headers": headers})
            if res:
                chosen[t.id] = (t, res)
        if chosen:
            n_label = max(1, int(p.get("table_label_columns") or 1))
            for r in s.execute(select(TableRow.id, TableRow.table_id, TableRow.row_index, TableRow.row_data,
                                      TableRow.normalized_bbox)
                               .where(TableRow.table_id.in_(list(chosen)), TableRow.row_type == "body")
                               .order_by(TableRow.table_id, TableRow.row_index)):
                t, res = chosen[r.table_id]
                vals = [" ".join(str(v).split()) for v in (r.row_data or {}).values() if v not in (None, "")]
                vals = [v for v in vals if v]
                if len(vals) <= n_label:
                    c["skipped_table_row"] += 1
                    continue
                label, definition = " ".join(vals[:n_label]), " ".join(vals[n_label:])
                out.append(Src(res.get("concept_kind") or "term", label[:max_lab], definition[:max_def],
                               " : ".join(vals), res.get("method") or "table_row", t.information_object_id,
                               t.page_id, t.region_id, r.normalized_bbox, f"row:{r.id}"))
                c["source:table_row"] += 1
    return out, c


def build(s, vid: uuid.UUID, rules: KbRules, srcs: list[Src], run_id=None) -> tuple[list[dict], list[dict]]:
    """Concept rows + source rows (dicts for bulk insert)."""
    strip = rules.params.get("label_strip_chars") or " .:;,-–—"
    v = s.get(DocumentVersion, vid)
    groups: dict[tuple[str, str], list[Src]] = {}
    for x in srcs:
        nl = normalize_label(x.label, strip)
        if nl:
            groups.setdefault((x.kind, nl), []).append(x)
    if not groups:
        return [], []

    page_ids = {x.page_id for x in srcs if x.page_id}
    page_toc = dict(s.execute(select(Page.id, Page.toc_node_id).where(Page.id.in_(page_ids))).all()) if page_ids else {}
    tocs = {t for t in page_toc.values() if t}
    toc_info = {r.id: r for r in s.execute(select(TocNode.id, TocNode.doc_number, TocNode.revision)
                                           .where(TocNode.id.in_(tocs)))} if tocs else {}
    obj_ids = [x.object_id for x in srcs if x.object_id]
    domains_by_obj: dict = {}
    if obj_ids:
        from eidos.domain.lookup import effective_domains

        eff = effective_domains(s, [vid], [("object", o) for o in set(obj_ids)])
        domains_by_obj = {k[1]: [d["domain"] for d in lst if d["domain"] not in ("unknown",)] for k, lst in eff.items()}
    prev_status = dict(s.execute(select(KbConcept.id, KbConcept.status).where(
        KbConcept.scope == SCOPE, KbConcept.scope_id == vid)).all())

    concepts, sources = [], []
    for (kind, nl), lst in sorted(groups.items()):
        cid = stable_id("kb", SCOPE, vid, kind, nl)
        raw_labels = Counter(x.label for x in lst)
        label = raw_labels.most_common(1)[0][0]
        defs = {normalize_definition(x.definition) for x in lst if x.definition and normalize_definition(x.definition)}
        status = "conflicting" if len(defs) > 1 else "candidate"
        if status == "candidate" and prev_status.get(cid) == "reviewed":
            status = "reviewed"
        docs = sorted({toc_info[page_toc[x.page_id]].doc_number for x in lst
                       if x.page_id in page_toc and page_toc[x.page_id] in toc_info
                       and toc_info[page_toc[x.page_id]].doc_number})
        revs = sorted({toc_info[page_toc[x.page_id]].revision for x in lst
                       if x.page_id in page_toc and page_toc[x.page_id] in toc_info
                       and toc_info[page_toc[x.page_id]].revision})
        doms = sorted({d for x in lst if x.object_id for d in domains_by_obj.get(str(x.object_id), [])})
        concepts.append({
            "id": cid, "kind": kind, "label": label, "normalized_label": nl,
            "aliases": sorted(a for a in raw_labels if a != label), "domains": doms, "scope": SCOPE, "scope_id": vid,
            "status": status,
            "applicability": {"document_version_id": str(vid), "document_id": str(v.document_id) if v else None,
                              "version_label": v.version_label if v else None,
                              "revision": (v.revision if v and v.revision else (revs[0] if len(revs) == 1 else None)),
                              "doc_number": docs[0] if len(docs) == 1 else None, "doc_numbers": docs,
                              **({"conflict_definitions": len(defs)} if status == "conflicting" else {})}})
        seen: set = set()
        for x in lst:
            sid = stable_id("kb_source", cid, x.key)
            if sid in seen:
                continue
            seen.add(sid)
            sources.append({"id": sid, "concept_id": cid, "document_version_id": vid, "object_id": x.object_id,
                            "page_id": x.page_id, "region_id": x.region_id, "bbox": x.bbox,
                            "exact_text": x.exact_text, "definition_text": x.definition,
                            "normalized_definition": normalize_definition(x.definition) if x.definition else None,
                            "extraction_method": x.method[:64], "run_id": run_id})
    return concepts, sources


def write(s, vid: uuid.UUID, concepts: list[dict], sources: list[dict]) -> None:
    scope_ids = select(KbConcept.id).where(KbConcept.scope == SCOPE, KbConcept.scope_id == vid)
    s.execute(delete(KbSource).where(KbSource.concept_id.in_(scope_ids)))
    s.execute(delete(KbConcept).where(KbConcept.scope == SCOPE, KbConcept.scope_id == vid))
    s.flush()
    for i in range(0, len(concepts), _BATCH):
        s.execute(insert(KbConcept), concepts[i:i + _BATCH])
    for i in range(0, len(sources), _BATCH):
        s.execute(insert(KbSource), sources[i:i + _BATCH])


@stage(STAGE, order=98, label="Building knowledge base", background=True)
def run(ctx: StageContext) -> StageResult:
    vid = ctx.document_version_id
    with ctx.session() as s:
        cfg = profile_section(s, vid, "kb", PROFILE_DEFAULTS, ctx.options)
        if not cfg.get("enabled", True):
            return StageResult(ok=True, counts={"skipped": 1}, message="knowledge base disabled (profile)")
        rules = load_kb_rules(s)
        srcs, counts = collect_sources(s, vid, rules)
    ctx.checkpoint()
    with ctx.session() as s:
        run_id = uuid.UUID(str(ctx.run_id)) if ctx.run_id else None
        concepts, sources = build(s, vid, rules, srcs, run_id)
        write(s, vid, concepts, sources)
    by_kind = Counter(c["kind"] for c in concepts)
    n_conf = sum(1 for c in concepts if c["status"] == "conflicting")
    out = {"concepts": len(concepts), "sources": len(sources), "conflicting": n_conf,
           **{f"kind:{k}": n for k, n in sorted(by_kind.items())}, **counts}
    return StageResult(ok=True, counts=out,
                       message=f"{len(concepts)} concepts ({n_conf} conflicting) from {len(sources)} sources")
