"""Stage 50 `docling_extract` - Stage-2 Docling reader for text / spec / scope / list / table pages.

Flow (per DocumentVersion):
1. Pages routed to "docling" by ruleset `extract_routing` (eidos.extract.common.page_route) are grouped into
   contiguous runs of the same TOC document and the same OCR need, then chunked to profile
   docling.max_pages_per_request.
2. Each chunk is cut out of the source PDF (eidos.docling.doc.slice_pdf) and converted by Docling Serve
   (do_ocr only for page families in profile docling.ocr_for_families; force_ocr additionally when the page's
   text_layer is in docling.force_ocr_text_layers). Docling page_no k -> original page start + k - 1.
   Raw DoclingDocument JSON -> storage keys()["docling_raw"]; one ExtractionRun per chunk.
3. Items -> Region (ruleset `docling_label_map`) + InformationObject (+ ObjectEvidence). Final object type by
   ruleset `text_object_types`; clause numbering + section headings (rulesets `clause_numbering`,
   `docling_section_kinds`) build section paths and parent links that carry across pages and chunks of the
   same TOC document. Tables -> extracted_tables/rows/cells (eidos.extract.common.add_table); continued tables
   are linked with metadata.continues_from. Formulas -> formulas; key-value items -> key_value objects.
4. A failed chunk marks only its pages failed (per-page processing_jobs); the stage continues.

Lossless accounting (Phase 2):
- Every prov fragment of an item is used: an item running over a page break becomes one object per page
  fragment (text split by charspan when Docling gives it), linked in page order by CONTINUES_ON edges.
- List groups become a `list` object; list items are its children (parent_object_id) with HAS_LIST_ITEM
  (list -> item, attributes.index) and NEXT_LIST_ITEM (item -> next item) edges.
- Captions / footnotes referenced by a table or picture get CAPTION_OF / FOOTNOTE_OF edges to its object.
- Tables continued over pages (ruleset `table_continuation`) form a TableGroup (extracted_tables.table_group_id,
  fragment_index, repeated_header); fragments keep their own cells and are chained by CONTINUES_ON (table ->
  table, INFERRED with the rule's confidence; the group records method + confidence).
- Pictures are classified by Docling (profile docling.do_picture_classification); ruleset `picture_class_map`
  gives the object type (figure | image_graphic | stamp_or_signature); classes in docling_params
  .diagram_picture_classes get route=vlm_candidate (read by vlm_diagrams).
- Every Docling item / fragment maps to object ids or an explicit skip reason; the per-page tally is
  page_coverage(stage="docling_extract").metrics.docling_item_coverage (gaps = unmapped items) and
  page.docling_reference["items"].
"""

from __future__ import annotations

import copy
import json
import logging
import time
from collections import Counter, deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from eidos.db.models import ExtractedTable, Formula, InformationObject, Page, Region, TableGroup, TocNode
from eidos.docling.client import DoclingClient, DoclingError, DoclingResult
from eidos.docling.doc import DItem, bbox_to_norm, iter_items, picture_classes, provs, ref_of, slice_pdf
from eidos.extract.common import (
    CellSpec,
    TableBuild,
    add_evidence,
    add_object,
    add_region,
    add_table,
    boilerplate_key,
    boilerplate_keys,
    clear_stage_outputs,
    normalize_text,
    page_route,
    table_readable_text,
)
from eidos.geometry import union
from eidos.graph import EdgeEvidence, add_edge, upsert_coverage
from eidos.ids import stable_id
from eidos.pipeline.stages import StageContext, StageResult, stage
from eidos.registry import get_profile, get_ruleset
from eidos.registry.rules import evaluate_first
from eidos.storage import keys

_log = logging.getLogger("eidos.docling_extract")

STAGE = "docling_extract"
METHOD = "docling"
READER = "docling"
_TEXT_BASES = ("heading", "paragraph", "list_item", "text_block")
_DEFAULT_PARAMS: dict[str, Any] = {"diagram_picture_classes": ["engineering_drawing", "cad_drawing", "flow_chart",
                                                               "electrical_diagram"],
                                   "picture_min_confidence": 0.5, "continuation_types": {"heading": "text_block"},
                                   "max_picture_classes_kept": 3}


# ================================================================================================ config
@dataclass
class Rules:
    label_map: list[dict]
    section_kinds: list[dict]
    clauses: list[dict]
    text_types: list[dict]
    header: list[dict]
    units: list[dict]
    group_map: list[dict] = field(default_factory=list)
    picture_map: list[dict] = field(default_factory=list)
    table_cont: list[dict] = field(default_factory=list)
    params: dict = field(default_factory=lambda: dict(_DEFAULT_PARAMS))

    @classmethod
    def load(cls, s: Session) -> Rules:
        params = next(((r.get("then") or {}) for r in get_ruleset("docling_params", s) if r.get("kind") == "params"),
                      {})
        return cls(get_ruleset("docling_label_map", s), get_ruleset("docling_section_kinds", s),
                   get_ruleset("clause_numbering", s), get_ruleset("text_object_types", s),
                   get_ruleset("table_header_detection", s), get_ruleset("units", s),
                   get_ruleset("docling_group_map", s), get_ruleset("picture_class_map", s),
                   get_ruleset("table_continuation", s), {**_DEFAULT_PARAMS, **params})


def docling_options(prof: dict, doc_kind: str | None) -> dict:
    """Docling Serve request switches for a chunk of one TOC document (profile docling.*)."""
    return {"do_picture_classification": bool(prof.get("do_picture_classification", False)),
            "do_pdf_heading_hierarchy": bool(prof.get("do_pdf_heading_hierarchy", False)),
            "do_formula_enrichment": bool(doc_kind) and doc_kind in (prof.get("formula_enrichment_doc_kinds") or []),
            "do_code_enrichment": bool(doc_kind) and doc_kind in (prof.get("code_enrichment_doc_kinds") or [])}


# ================================================================================================ chunks
@dataclass
class Chunk:
    toc_node_id: Any
    start: int
    end: int
    page_ids: list = field(default_factory=list)
    do_ocr: bool = False
    force_ocr: bool = False
    options: dict = field(default_factory=dict)  # docling_options(): picture classes, heading levels, formulas
    pipeline: str = "standard"  # standard (layout + TableFormer) | vlm (e.g. granite_docling_v2_500m)

    @property
    def name(self) -> str:
        return f"doc_{self.toc_node_id or 'none'}_{self.start}-{self.end}"


def plan_chunks(pages: list[Page], max_pages: int, ocr_families: list[str],
                force_ocr_layers: list[str], pipeline_of=None, vlm_max_pages: int | None = None) -> list[Chunk]:
    """Contiguous pages of one TOC node with the same OCR need and the same Docling pipeline, at most max_pages
    per chunk (vlm_max_pages for VLM chunks - page-image models are slower per request)."""
    chunks: list[Chunk] = []
    for p in sorted(pages, key=lambda x: x.page_number):
        do_ocr = p.page_family in ocr_families
        force = do_ocr and p.text_layer in force_ocr_layers
        pipe = pipeline_of(p) if pipeline_of else "standard"
        cap = (vlm_max_pages or max_pages) if pipe == "vlm" else max_pages
        c = chunks[-1] if chunks else None
        if (c and c.toc_node_id == p.toc_node_id and c.do_ocr == do_ocr and c.force_ocr == force
                and c.pipeline == pipe and p.page_number == c.end + 1 and len(c.page_ids) < cap):
            c.end = p.page_number
            c.page_ids.append(p.id)
        else:
            chunks.append(Chunk(p.toc_node_id, p.page_number, p.page_number, [p.id], do_ocr, force, pipeline=pipe))
    return chunks


@dataclass
class Converted:
    result: DoclingResult | None
    error: Exception | None
    seconds: float
    dropped_options: list[str] = field(default_factory=list)  # enrichments removed after a failed attempt


# Optional model-backed enrichments: when a request fails (e.g. the server lacks the model), the chunk is retried
# once without them, so a missing optional model never costs the pages their base extraction.
# defaults when the profile predates these settings (profile docling.vlm_pipeline / also_process_readers)
DEFAULT_VLM_PIPELINE = {"enabled": True, "preset": "granite_docling_v2_500m", "for_readers": ["drawing", "datasheet"],
                        "for_page_families": ["drawing", "datasheet"], "max_pages_per_request": 2}
DEFAULT_ALSO_READERS = ["drawing", "datasheet"]

# request keys that select the page-image VLM pipeline (dropped, with the enrichments, if the VLM chunk fails)
VLM_KEYS = ("pipeline", "vlm_pipeline_preset")

OPTIONAL_ENRICHMENTS = ("do_formula_enrichment", "do_code_enrichment", "do_chart_extraction",
                        "do_picture_description", "do_picture_classification")


def convert_chunk(client: DoclingClient, src: Path, chunk: Chunk) -> Converted:
    t = time.time()
    try:
        pdf = slice_pdf(str(src), chunk.start, chunk.end)
    except Exception as e:  # noqa: BLE001 - isolate chunk failures
        return Converted(None, e, time.time() - t)
    options = dict(chunk.options)
    dropped: list[str] = []
    for attempt in (0, 1):
        try:
            # pipeline keys are plain form fields (`extra`); the do_* switches are named convert() arguments
            extra = {k: options[k] for k in VLM_KEYS if k in options}
            switches = {k: v for k, v in options.items() if k not in VLM_KEYS}
            res = client.convert(pdf, chunk.name + ".pdf", do_ocr=chunk.do_ocr, force_ocr=chunk.force_ocr,
                                 extra=extra or None, **switches)
            if res.status not in ("success", "partial_success") or not res.document:
                raise DoclingError(f"docling status={res.status} errors={res.errors[:3]}")
            if dropped:
                res.request_options = {**(res.request_options or {}), "dropped_enrichments": dropped}
            return Converted(res, None, time.time() - t, dropped)
        except Exception as e:  # noqa: BLE001 - isolate chunk failures
            dropped = [k for k in OPTIONAL_ENRICHMENTS if options.get(k)]
            if options.get("pipeline") == "vlm":  # VLM preset unavailable / failed: fall back to standard
                dropped += [k for k in VLM_KEYS if k in options]
            if "API key" in str(e) or "HTTP 401" in str(e) or "HTTP 403" in str(e):
                return Converted(None, e, time.time() - t, [])  # auth errors: retrying cannot help
            if attempt == 1 or not dropped:
                return Converted(None, e, time.time() - t, dropped)
            _log.warning("docling chunk %s failed (%s); retrying without %s", chunk.name, e, dropped)
            options = {k: v for k, v in options.items() if k not in dropped}
    return Converted(None, DoclingError("unreachable"), time.time() - t)


# ================================================================================================ sections
@dataclass(frozen=True)
class Sec:
    level: int
    clause_no: str | None
    heading: str | None  # None for numbered paragraphs (clause items)
    object_id: Any
    kind: str | None = None
    relative: bool = False  # a), (i) items: parents of their sub-items, not of following plain text

    @property
    def label(self) -> str:
        return " ".join(x for x in (self.clause_no, self.heading) if x) or ""


@dataclass
class DocState:
    """Section state of one TOC document, carried across pages and chunks."""
    stack: list[Sec] = field(default_factory=list)
    last_table: dict | None = None  # {build, object_id, page_number, n_cols}
    last_was_table: bool = False

    def snapshot(self) -> DocState:
        return replace(self, stack=list(self.stack))

    def pop_to(self, level: int) -> None:
        while self.stack and self.stack[-1].level >= level:
            self.stack.pop()

    def decimal_level(self) -> int:
        return next((s.level for s in reversed(self.stack) if not s.relative), 0)

    def kind(self) -> str | None:
        return next((s.kind for s in reversed(self.stack) if s.kind), None)

    def body_parent(self) -> Sec | None:
        return next((s for s in reversed(self.stack) if not s.relative), None)

    def context(self, upto: Sec | None = None) -> dict:
        stack = self.stack if upto is None else self.stack[: self.stack.index(upto) + 1]
        heading = next((s for s in reversed(stack) if s.heading), None)
        clause = next((s.clause_no for s in reversed(stack) if s.clause_no), None)
        return {"section_path": [s.label for s in stack if s.label], "clause_no": clause,
                "heading": heading.heading if heading else None}


@dataclass
class Links:
    """Cross-item bookkeeping of one converted chunk (refs are local to its DoclingDocument JSON). Snapshotted
    per page so a failed page leaves no references to objects that were rolled back."""
    objs: dict[str, list[dict]] = field(default_factory=dict)  # ref -> fragment objects in page order
    pending: dict[str, list[tuple[str, Any]]] = field(default_factory=dict)  # caption ref -> [(rel, target)]
    lists: dict[str, dict] = field(default_factory=dict)  # list group ref -> {id, n, last}

    def snapshot(self) -> Links:
        return copy.deepcopy(self)


def clause_level(clause: dict, state: DocState, docling_level: int | None) -> int:
    if clause.get("level") is not None:
        return int(clause["level"])
    if clause.get("relative_level") is not None:
        return state.decimal_level() + int(clause["relative_level"])
    sep = clause.get("separator")
    if sep:
        parts = [p for p in str(clause.get("clause_no", "")).strip(sep).split(sep) if p != ""]
        while len(parts) > 1 and parts[-1].strip("0") == "":
            parts.pop()
        return max(1, len(parts))
    return int(docling_level or 1)


# ================================================================================================ helpers
def _clean(t: str | None) -> str:
    return " ".join((t or "").split())


def _text_data(text: str, label: str) -> dict:
    words = text.split()
    return {"text": text, "label": label, "n_words": len(words), "n_chars": len(text),
            "ends_with_period": text.rstrip().endswith(".")}


def _page_size(doc: dict, page_no: int | None) -> tuple[float | None, float | None]:
    s = ((doc.get("pages") or {}).get(str(page_no)) or {}).get("size") or {}
    return s.get("width"), s.get("height")


def _bbox_source(doc: dict, item: DItem) -> dict:
    if not item.bbox_src:
        return {}
    w, h = _page_size(doc, item.page_no)
    return {**item.bbox_src, "coord_system": "docling", "page_w": w, "page_h": h,
            "page_no_in_slice": item.page_no}


def _resolve(doc: dict, ref: str) -> dict | None:
    try:
        _, coll, idx = ref.split("/")
        return doc[coll][int(idx)]
    except (ValueError, KeyError, IndexError, AttributeError):
        return None


def _ref_texts(doc: dict, refs: list | None) -> str:
    out = []
    for r in refs or []:
        node = _resolve(doc, ref_of(r))
        if node and node.get("text"):
            out.append(_clean(node["text"]))
    return " ".join(out)


def kv_items(doc: dict, start_order: int) -> list[DItem]:
    """key_value_items / form_items (not walked by iter_items) as DItems, one per prov fragment; raw keeps the
    graph (the pairs are read once, on the first fragment)."""
    out: list[DItem] = []
    for coll in ("key_value_items", "form_items"):
        for i, it in enumerate(doc.get(coll) or []):
            pairs = kv_pairs(it)
            text = "; ".join(f"{p['key']}: {p['value']}" for p in pairs)
            ref, label, order = f"#/{coll}/{i}", it.get("label", "key_value_region"), start_order + i
            pl = provs(it)
            if not pl:
                out.append(DItem(ref, coll, label, text, None, None, None, None, order, it))
                continue
            for k, prov in enumerate(pl):
                pno, bb = prov.get("page_no"), prov.get("bbox")
                out.append(DItem(ref, coll, label, text if k == 0 else "", pno, bb,
                                 bbox_to_norm(doc, pno, bb) if pno and bb else None, None, order, it,
                                 frag_index=k, n_frags=len(pl)))
    return out


def kv_pairs(item: dict) -> list[dict]:
    graph = item.get("graph") or {}
    cells = {c.get("cell_id"): c for c in graph.get("cells") or []}
    pairs = []
    for ln in graph.get("links") or []:
        k, v = cells.get(ln.get("source_cell_id")), cells.get(ln.get("target_cell_id"))
        if k and v:
            pairs.append({"key": _clean(k.get("text")), "value": _clean(v.get("text")),
                          "key_prov": k.get("prov"), "value_prov": v.get("prov")})
    return pairs


def table_cells(doc: dict, item: DItem) -> tuple[list[CellSpec], int, int]:
    data = item.raw.get("data") or {}
    n_rows, n_cols = int(data.get("num_rows") or 0), int(data.get("num_cols") or 0)
    seen: set[tuple[int, int]] = set()
    cells: list[CellSpec] = []
    for c in data.get("table_cells") or []:
        r0, c0 = int(c.get("start_row_offset_idx", 0)), int(c.get("start_col_offset_idx", 0))
        if (r0, c0) in seen:
            continue
        seen.add((r0, c0))
        rs = int(c.get("row_span") or (c.get("end_row_offset_idx", r0 + 1) - r0) or 1)
        cs = int(c.get("col_span") or (c.get("end_col_offset_idx", c0 + 1) - c0) or 1)
        bb = c.get("bbox")
        cells.append(CellSpec(r0, c0, c.get("text") or "", rs, cs, bool(c.get("column_header")),
                              bool(c.get("row_header")),
                              bbox_to_norm(doc, item.page_no, bb) if bb and item.page_no else None, bb))
        n_rows, n_cols = max(n_rows, r0 + rs), max(n_cols, c0 + cs)
    return cells, n_rows, n_cols


# ================================================================================================ page writer
@dataclass
class PageWriter:
    """Persists the Docling items of one page (one DB session)."""
    s: Session
    page: Page
    doc: dict
    chunk: Chunk
    run_id: Any
    rules: Rules
    state: DocState
    counts: Counter
    links: Links = field(default_factory=Links)
    first_content: bool = True
    acct: list[dict] = field(default_factory=list)  # item accounting of this page
    _cur: list = field(default_factory=list)  # object ids created for the current item fragment
    _pic: dict = field(default_factory=dict)  # picture classification of the current item

    # -------------------------------------------------------------------------------------------- common
    def _obj(self, item: DItem, region: Region | None, object_type: str, *, text: str | None,
             title: str | None = None, subtype: str | None = None, structured: dict | None = None,
             parent: Any = None, bbox: dict | None = None, metadata: dict | None = None, evidence: bool = True,
             observed_type: str | None = None) -> InformationObject:
        frag = {"fragment_index": item.frag_index, "n_fragments": item.n_frags} if item.n_frags > 1 else {}
        o = add_object(self.s, self.page, stage=STAGE, object_type=object_type, object_subtype=subtype,
                       extraction_method=METHOD, content_text=text, title=title, region=region, bbox=bbox,
                       bbox_source=_bbox_source(self.doc, item), structured=structured, parent_object_id=parent,
                       source_ref=item.ref, run_id=self.run_id, observed_type=observed_type or item.label,
                       metadata={"docling_label": item.label, **frag, **(metadata or {})})
        if evidence:
            add_evidence(self.s, o, evidence_type="bbox", source_text=text or title, extraction_method=METHOD)
        self.counts[f"obj:{object_type}"] += 1
        self._cur.append(o.id)
        self.first_content = False
        if item.label not in ("caption", "footnote"):  # a table's caption must not end "table was last"
            self.state.last_was_table = False
        return o

    def _edge(self, rel: str, src: Any, tgt: Any, *, rule: str, bbox: dict | None = None,
              src_kind: str = "object", tgt_kind: str = "object", method: str = METHOD, tier: str | None = None,
              confidence: float | None = None, attributes: dict | None = None) -> None:
        add_edge(self.s, version_id=self.page.document_version_id, rel_type=rel, src=(src_kind, src),
                 tgt=(tgt_kind, tgt), stage=STAGE, method=method, tier=tier, confidence=confidence,
                 page_id=self.page.id, run_id=self.run_id, attributes=attributes,
                 evidence=EdgeEvidence(page_id=self.page.id, evidence_type="bbox" if bbox else "rule", bbox=bbox,
                                       rule=rule))

    def _ctx(self, parent: Sec | None) -> dict:
        return self.state.context(parent) if parent else {"section_path": [], "clause_no": None, "heading": None}

    def list_parent(self, item: DItem) -> Any:
        """Object id of the list this item belongs to (first fragment only)."""
        if item.frag_index or not item.parent_ref:
            return None
        lst = self.links.lists.get(item.parent_ref)
        return lst["id"] if lst else None

    def write(self, items: list[DItem], bp_lines: set[str]) -> tuple[Counter, list[str]]:
        labels: Counter = Counter()
        texts: list[str] = []
        for item in items:
            self._cur, self._pic = [], {}
            if item.kind != "groups":
                labels[item.label] += 1
            reason = self.write_item(item, bp_lines, texts)
            if self._cur:
                self.after_item(item)
            self.account(item, reason)
        st = self.state
        if st.last_was_table and st.last_table and st.last_table["page_number"] == self.page.page_number:
            st.last_table = {**st.last_table, "last_on_page": True}
        return labels, texts

    def account(self, item: DItem, reason: str | None) -> None:
        status = "mapped" if self._cur else ("skipped" if reason else "unmapped")
        self.acct.append({"ref": item.ref, "frag": item.frag_index, "label": item.label, "kind": item.kind,
                          "status": status, "object_ids": [str(i) for i in self._cur[:5]],
                          "reason": None if self._cur else (reason or "no_object_written")})

    def write_item(self, item: DItem, bp_lines: set[str], texts: list[str]) -> str | None:
        """Write one item fragment; returns the skip reason when no object is (meant to be) written."""
        if item.kind == "groups":
            return self.group(item)
        if item.is_continuation and item.kind in ("key_value_items", "form_items"):
            return "kv_continuation"  # pairs are read once, on the first fragment
        text = _clean(item.text)
        lm = evaluate_first(self.rules.label_map, {
            "label": item.label, "kind": item.kind, "content_layer": item.raw.get("content_layer"),
            "is_boilerplate_line": bool(text) and boilerplate_key(text) in bp_lines}) or {}
        region_meta: dict = {}
        if item.kind == "pictures" and lm.get("create_object", True):
            self._pic = self.classify_picture(item)
            lm = {**lm, "object_type": self._pic["object_type"], "object_subtype": self._pic.get("object_subtype"),
                  "route": self._pic.get("route")}
            region_meta = {"picture_class": self._pic["picture_class"],
                           "picture_confidence": self._pic["picture_confidence"],
                           "picture_rule": self._pic.get("rule")}
        frag_meta = {"fragment_index": item.frag_index, "n_fragments": item.n_frags} if item.n_frags > 1 else {}
        region = add_region(
            self.s, self.page, stage=STAGE, region_type=lm.get("region_type", item.label),
            bbox=item.bbox_norm, bbox_source=_bbox_source(self.doc, item), detector=METHOD,
            label=text[:200] or None,
            region_subtype=(self._pic.get("picture_class") if self._pic else None) or lm.get("object_subtype"),
            reading_order=item.order, is_boilerplate=bool(lm.get("boilerplate")), run_id=self.run_id,
            route=lm.get("route"),
            metadata={"docling_label": item.label, "self_ref": item.ref, **frag_meta, **region_meta})
        self.counts["regions"] += 1
        if not lm.get("create_object", True):
            return lm.get("skip_reason") or "not_extracted"
        base = lm.get("object_type") or "text_block"
        if item.is_continuation and item.kind in ("texts", "tables") and self.links.objs.get(item.ref):
            self.continuation(item, region, text)
        elif item.kind == "tables":
            self.table(item, region, base, lm.get("object_subtype"))
        elif item.kind == "pictures":
            self.figure(item, region, base, lm.get("object_subtype"))
        elif item.kind in ("key_value_items", "form_items") or base == "key_value":
            self.key_values(item, region, base, lm.get("object_subtype"))
        elif base == "formula":
            self.formula(item, region, text)
        elif text:
            self.text(item, region, text, base, lm.get("object_subtype"))
        if text and item.kind == "texts":
            texts.append(text)
        return None if self._cur else ("empty" if not text and item.kind != "tables" else None)

    def after_item(self, item: DItem) -> None:
        """Fragment chain, list membership, caption / footnote links of the object just written."""
        main = self._cur[0]
        o = self.s.get(InformationObject, main)
        bbox = o.bbox_normalized if o is not None else None
        frags = self.links.objs.setdefault(item.ref, [])
        if frags:
            self._edge("CONTINUES_ON", frags[-1]["id"], main, rule="docling:prov_fragments", bbox=bbox,
                       attributes={"fragment_index": item.frag_index, "n_fragments": item.n_frags,
                                   "text_split": item.text_split})
        frags.append({"id": main, "page": self.page.page_number, "object_type": o.object_type if o else None,
                      "subtype": o.object_subtype if o else None, "parent": o.parent_object_id if o else None,
                      "structured": {k: v for k, v in ((o.structured_content or {}) if o else {}).items()
                                     if k in ("section_path", "clause_no", "heading", "section_kind")},
                      "text": o.content_text if o else None})
        if item.frag_index:
            return
        lst = self.links.lists.get(item.parent_ref) if item.parent_ref else None
        if lst is not None and lst["id"] != main:
            self._edge("HAS_LIST_ITEM", lst["id"], main, rule="docling:list_group", bbox=bbox,
                       attributes={"index": lst["n"]})
            if lst["last"] is not None:
                self._edge("NEXT_LIST_ITEM", lst["last"], main, rule="docling:list_group", bbox=bbox,
                           attributes={"index": lst["n"]})
            self.links.lists[item.parent_ref] = {**lst, "n": lst["n"] + 1, "last": main}
        for rel, key in (("CAPTION_OF", "captions"), ("FOOTNOTE_OF", "footnotes")):
            for r in item.raw.get(key) or []:
                cref = ref_of(r)
                got = self.links.objs.get(cref)
                if got:
                    self._edge(rel, got[0]["id"], main, rule=f"docling:{key}", bbox=bbox)
                elif cref:
                    self.links.pending.setdefault(cref, []).append((rel, main))
        for rel, tgt in self.links.pending.pop(item.ref, []):
            self._edge(rel, main, tgt, rule=f"docling:{'captions' if rel == 'CAPTION_OF' else 'footnotes'}",
                       bbox=bbox)

    # -------------------------------------------------------------------------------------------- groups
    def group(self, item: DItem) -> str | None:
        gm = evaluate_first(self.rules.group_map, {"label": item.label,
                                                    "n_children": item.raw.get("_n_children", 0)}) or {}
        if not gm.get("create_object"):
            return gm.get("skip_reason") or "structural_group"
        region = add_region(self.s, self.page, stage=STAGE, region_type=gm.get("region_type") or "list",
                            bbox=item.bbox_norm, detector=METHOD, reading_order=item.order, run_id=self.run_id,
                            metadata={"docling_label": item.label, "self_ref": item.ref})
        self.counts["regions"] += 1
        sec = self.state.body_parent()
        parent = self.list_parent(item) or (sec.object_id if sec else None)
        o = self._obj(item, region, gm.get("object_type") or "list", text=None,
                      structured={**self._ctx(sec), "n_items": item.raw.get("_n_children", 0),
                                  "list_label": item.label},
                      parent=parent, metadata={"rules": [gm.get("_rule")]})
        self.links.lists[item.ref] = {"id": o.id, "n": 0, "last": None}
        return None

    def continuation(self, item: DItem, region: Region, text: str) -> None:
        """Fragment 2..n of a multi-page item: same type / parent / section as the first fragment, no section
        logic (a heading fragment must not open a new section)."""
        first = self.links.objs[item.ref][0]
        otype = (self.rules.params.get("continuation_types") or {}).get(first["object_type"], first["object_type"])
        structured = {**first["structured"], "continuation_of": str(first["id"]), "fragment_index": item.frag_index,
                      "n_fragments": item.n_frags, "text_split": item.text_split}
        if item.kind == "tables":
            structured["cells_on_first_fragment"] = True
        self._obj(item, region, otype or "text_block", text=text or None,
                  subtype="continuation" if otype != first["object_type"] else first["subtype"],
                  structured=structured, parent=first["parent"])

    # -------------------------------------------------------------------------------------------- text
    def text(self, item: DItem, region: Region, text: str, base: str, subtype: str | None) -> None:
        marker = _clean(item.raw.get("marker"))
        ctext = f"{marker} {text}" if marker and not text.startswith(marker) else text
        clause = (evaluate_first(self.rules.clauses, _text_data(ctext, item.label)) or {}) \
            if base in _TEXT_BASES else {}
        is_heading = base == "heading" or clause.get("role") == "heading"
        if is_heading:
            self.heading(item, region, ctext, clause, subtype)
            return
        st = self.state
        own_clause = clause.get("clause_no")
        if own_clause:
            st.pop_to(clause_level(clause, st, item.level))
            parent = st.stack[-1] if st.stack else None
        else:
            parent = st.body_parent()
        body = clause.get("rest") or text
        data = {**_text_data(body, item.label), "base_type": base, "section_kind": st.kind(),
                "clause_scheme": clause.get("scheme"), "clause_role": clause.get("role")}
        tt = evaluate_first(self.rules.text_types, data) or {}
        ctx = self._ctx(parent)
        structured = {**ctx, "clause_no": own_clause or ctx["clause_no"], "own_clause": bool(own_clause),
                      **({"clause_scheme": clause["scheme"]} if clause else {}),
                      **(tt.get("structured") or {})}
        list_parent = self.list_parent(item)
        o = self._obj(item, region, tt.get("object_type") or base, text=ctext,
                      subtype=tt.get("object_subtype") or subtype, structured=structured,
                      parent=list_parent or (parent.object_id if parent else None),
                      metadata={"rules": [r for r in (clause.get("_rule"), tt.get("_rule")) if r]})
        if own_clause:
            st.stack.append(Sec(clause_level(clause, st, item.level), own_clause, None, o.id, None,
                                clause.get("relative_level") is not None))

    def heading(self, item: DItem, region: Region, text: str, clause: dict, subtype: str | None) -> None:
        st = self.state
        if clause:
            level = clause_level(clause, st, item.level)
        elif subtype == "title":
            level = 0
        else:
            level = int(item.level or 1)
        heading_text = _clean(clause.get("rest")) or text
        kind = (evaluate_first(self.rules.section_kinds, {"text": heading_text,
                                                          "clause_no": clause.get("clause_no")}) or {})
        st.pop_to(level)
        parent = st.stack[-1] if st.stack else None
        sec = Sec(level, clause.get("clause_no"), heading_text, None, kind.get("section_kind"))
        path = [s.label for s in st.stack if s.label] + [sec.label]
        o = self._obj(item, region, "heading", text=text, title=heading_text,
                      subtype=subtype or clause.get("scheme"),
                      structured={"section_path": path, "clause_no": clause.get("clause_no"),
                                  "heading": heading_text, "level": level,
                                  "docling_level": item.level,
                                  "section_kind": kind.get("section_kind")},
                      parent=parent.object_id if parent else None,
                      metadata={"rules": [r for r in (clause.get("_rule"), kind.get("_rule")) if r]})
        st.stack.append(replace(sec, object_id=o.id))

    # -------------------------------------------------------------------------------------------- tables
    def table(self, item: DItem, region: Region, base: str, subtype: str | None) -> None:
        st = self.state
        cells, n_rows, n_cols = table_cells(self.doc, item)
        caption = _ref_texts(self.doc, item.raw.get("captions"))
        prev = st.last_table
        row0 = [normalize_text(c.text) for c in sorted(cells, key=lambda c: c.col) if c.row == 0]
        has_own_header = any(c.is_header for c in cells)
        header_repeats = bool(prev and prev.get("header_row0") and any(row0) and row0 == prev["header_row0"])
        data = {"has_prev": bool(prev), "page_gap": (self.page.page_number - prev["page_number"]) if prev else None,
                "same_n_cols": bool(prev and prev["n_cols"] == n_cols), "header_repeats": header_repeats,
                "has_own_header": has_own_header, "is_first_content": self.first_content,
                "prev_last_on_page": bool(prev and prev.get("last_on_page")), "has_caption": bool(caption),
                "n_cols": n_cols}
        cont = (evaluate_first(self.rules.table_cont, data) or {}) if prev else {}
        continues = bool(cont.get("continues"))
        parent = st.body_parent()
        ctx = self._ctx(parent)
        meta = {"continues_from": str(prev["object_id"])} if continues else {}
        o = self._obj(item, region, base, text=None, title=caption or None, subtype=subtype,
                      parent=self.list_parent(item) or (parent.object_id if parent else None), metadata=meta,
                      evidence=False)
        build = add_table(self.s, o, cells, n_rows=n_rows, n_cols=n_cols, title=caption or None,
                          header_rules=self.rules.header, unit_rules=self.rules.units,
                          inherit_headers=prev["build"] if continues else None, region_id=region.id,
                          metadata={"stage": STAGE, **meta})
        readable = table_readable_text(build)
        o.content_text = "\n".join(x for x in (caption, readable) if x) or None
        o.normalized_text = normalize_text(o.content_text) or None
        add_evidence(self.s, o, evidence_type="bbox", source_text=o.content_text, extraction_method=METHOD)
        group_id = None
        if continues:
            group_id = self.join_group(prev, build, cont, header_repeats, o.bbox_normalized)
        o.structured_content = {**ctx, "n_rows": n_rows, "n_cols": n_cols, "headers": build.headers,
                                "header_rows": build.header_rows, "units": build.units,
                                **({"continues_from": str(prev["object_id"]), "table_group_id": str(group_id),
                                    "continuation_rule": cont.get("_rule"),
                                    "repeated_header": header_repeats} if continues else {})}
        self.counts["tables"] += 1
        self.counts["cells"] += len(cells)
        header_row0 = (prev.get("header_row0") if continues and prev.get("header_row0")
                       else (row0 if build.header_rows else None))
        st.last_table = {"build": build, "object_id": o.id, "table_id": build.table.id,
                         "page_number": self.page.page_number, "n_cols": n_cols, "header_row0": header_row0,
                         "group_id": group_id, "last_on_page": False}
        st.last_was_table = True
        self.table_row_objects(item, region, o, build)

    def join_group(self, prev: dict, build: TableBuild, cont: dict, header_repeats: bool,
                   bbox: dict | None) -> Any:
        """Add `build` as the next fragment of the previous table's TableGroup (created on the first
        continuation) and chain the fragments with CONTINUES_ON (table -> table)."""
        conf = float(cont.get("confidence") or 0.75)
        method = str(cont.get("method") or cont.get("_rule") or "rules")[:32]
        gid = prev.get("group_id") or stable_id("table_group", prev["table_id"])
        g = self.s.get(TableGroup, gid)
        if g is None:
            first = self.s.get(ExtractedTable, prev["table_id"])
            first_obj = self.s.get(InformationObject, prev["object_id"])
            g = TableGroup(id=gid, document_version_id=self.page.document_version_id,
                           toc_node_id=self.page.toc_node_id, title=first.title if first else None,
                           table_kind=first_obj.object_subtype if first_obj else None, n_fragments=1,
                           first_page=prev["page_number"], last_page=prev["page_number"],
                           header_structure=(first.header_structure if first else {}) or {}, method=method,
                           confidence=conf, status="confirmed",
                           metadata_={"stage": STAGE, "first_table_id": str(prev["table_id"]), "links": []})
            self.s.add(g)
            self.s.flush()
            if first is not None:
                first.table_group_id, first.fragment_index, first.repeated_header = gid, 0, False
        g.n_fragments = int(g.n_fragments or 1) + 1
        g.last_page = self.page.page_number
        if g.confidence is None or conf <= g.confidence:
            g.confidence, g.method = conf, method
        g.status = cont.get("status") or ("confirmed" if g.confidence >= 0.85 else "candidate")
        md = dict(g.metadata_ or {})
        md["links"] = [*md.get("links", []), {"fragment_index": g.n_fragments - 1, "rule": cont.get("_rule"),
                                              "method": method, "confidence": conf,
                                              "page_number": self.page.page_number,
                                              "repeated_header": header_repeats}]
        g.metadata_ = md
        t = build.table
        t.table_group_id, t.fragment_index, t.repeated_header = gid, g.n_fragments - 1, header_repeats
        self.s.flush()
        self._edge("CONTINUES_ON", prev["table_id"], t.id, src_kind="table", tgt_kind="table",
                   rule=f"table_continuation:{cont.get('_rule')}", bbox=bbox, method="deterministic",
                   tier="INFERRED", confidence=conf,
                   attributes={"table_group_id": str(gid), "fragment_index": g.n_fragments - 1,
                               "method": method, "repeated_header": header_repeats})
        return gid

    def table_row_objects(self, item: DItem, region: Region, table_obj: InformationObject,
                          build: TableBuild) -> None:
        """Rows of a table inside e.g. an ABBREVIATIONS section -> abbreviation objects (text_object_types)."""
        kind = self.state.kind()
        if not kind or len(build.headers) < 2:
            return
        section_path = (table_obj.structured_content or {}).get("section_path") or []
        for br in build.body_rows:
            vals = [v for v in br["row_data"].values() if v]
            if len(vals) < 2:
                continue
            row_text = f"{vals[0]} : {' '.join(vals[1:])}"
            tt = evaluate_first(self.rules.text_types, {**_text_data(row_text, "table_row"),
                                                        "base_type": "table_row", "section_kind": kind}) or {}
            if not tt.get("object_type"):
                continue
            o = add_object(self.s, self.page, stage=STAGE, object_type=tt["object_type"],
                           object_subtype=tt.get("object_subtype"), extraction_method=METHOD,
                           content_text=row_text, region=region, bbox=br["bbox"],
                           structured={"section_path": section_path, "row_index": br["row_index"],
                                       **(tt.get("structured") or {})},
                           parent_object_id=table_obj.id, source_ref=item.ref, run_id=self.run_id,
                           observed_type="table_row",
                           metadata={"docling_label": item.label, "from_table_row": br["row_index"]})
            add_evidence(self.s, o, evidence_type="table_cell", source_text=row_text, extraction_method=METHOD)
            self.counts[f"obj:{tt['object_type']}"] += 1

    # -------------------------------------------------------------------------------------------- pictures
    def classify_picture(self, item: DItem) -> dict:
        """Docling picture class -> object type / route (ruleset picture_class_map, docling_params)."""
        p = self.rules.params
        preds = picture_classes(item.raw)
        top = preds[0] if preds else None
        name = top["class_name"] if top else None
        conf = top["confidence"] if top else None
        floor = float(p.get("picture_min_confidence") or 0.0)
        confident = bool(top) and (conf is None or float(conf) >= floor)
        is_diagram = confident and name in (p.get("diagram_picture_classes") or [])
        pm = evaluate_first(self.rules.picture_map, {
            "picture_class": name, "picture_confidence": conf, "classified": bool(top), "confident": confident,
            "is_diagram": is_diagram}) or {}
        return {"object_type": pm.get("object_type") or "figure", "object_subtype": pm.get("object_subtype"),
                "route": pm.get("route"), "rule": pm.get("_rule"), "picture_class": name,
                "picture_confidence": conf, "is_diagram": is_diagram,
                "picture_classes": preds[: int(p.get("max_picture_classes_kept") or 3)]}

    def figure(self, item: DItem, region: Region, base: str, subtype: str | None) -> None:
        caption = _ref_texts(self.doc, item.raw.get("captions"))
        parent = self.state.body_parent()
        ctx = self.state.context(parent) if parent else {}
        pic = self._pic or {}
        structured = {**ctx, "picture_class": pic.get("picture_class"),
                      "picture_confidence": pic.get("picture_confidence"),
                      "picture_classes": pic.get("picture_classes") or [], "route": pic.get("route")}
        self._obj(item, region, base, text=caption or None, title=caption or None, subtype=subtype,
                  structured=structured, parent=self.list_parent(item) or (parent.object_id if parent else None),
                  observed_type=pic.get("picture_class") or item.label,
                  metadata={"picture_rule": pic.get("rule")} if pic else None)

    # -------------------------------------------------------------------------------------------- others
    def formula(self, item: DItem, region: Region, text: str) -> None:
        parent = self.state.body_parent()
        ctx = self.state.context(parent) if parent else {}
        formula_text = _clean(item.raw.get("text") or item.raw.get("orig") or text)
        if not formula_text:
            return
        enriched = bool(self.chunk.options.get("do_formula_enrichment"))
        o = self._obj(item, region, "formula", text=formula_text, structured={**ctx, "latex": enriched},
                      parent=self.list_parent(item) or (parent.object_id if parent else None))
        md = {"orig": item.raw.get("orig")} if item.raw.get("orig") else {}
        if enriched:
            md["latex"] = formula_text
        self.s.add(Formula(id=stable_id("formula", o.id), information_object_id=o.id, formula_text=formula_text,
                           normalized_formula="".join(formula_text.split()), metadata_=md))

    def key_values(self, item: DItem, region: Region, base: str, subtype: str | None) -> None:
        parent = self.state.body_parent()
        ctx = self.state.context(parent) if parent else {}
        pairs = kv_pairs(item.raw)
        if not pairs:
            if _clean(item.text):
                self._obj(item, region, base, text=_clean(item.text), subtype=subtype, structured=ctx,
                          parent=parent.object_id if parent else None)
            return
        for p in pairs:
            boxes = []
            for pv in (p.get("key_prov"), p.get("value_prov")):
                pv = pv[0] if isinstance(pv, list) and pv else pv
                if isinstance(pv, dict) and pv.get("bbox"):
                    boxes.append(bbox_to_norm(self.doc, pv.get("page_no") or item.page_no, pv["bbox"]))
            self._obj(item, region, "key_value", text=f"{p['key']}: {p['value']}", title=p["key"],
                      subtype=subtype, bbox=union(boxes), parent=parent.object_id if parent else None,
                      structured={**ctx, "key": p["key"], "value": p["value"]})


def page_item_coverage(acct: list[dict]) -> tuple[str, dict, list[dict]]:
    """(state, metrics, gaps) of one page's Docling item accounting."""
    st = Counter(a["status"] for a in acct)
    n = len(acct)
    reasons = Counter(a["reason"] for a in acct if a["status"] == "skipped")
    metrics = {"docling_item_coverage": round((st["mapped"] + st["skipped"]) / n, 4) if n else 1.0,
               "docling_items": n, "docling_items_mapped": st["mapped"], "docling_items_skipped": st["skipped"],
               "docling_items_unmapped": st["unmapped"], "skip_reasons": dict(reasons),
               "continuation_fragments": sum(1 for a in acct if a["frag"])}
    gaps = [{"kind": "docling_item_unmapped", "ref": a["ref"], "frag": a["frag"], "label": a["label"],
             "reason": a["reason"]} for a in acct if a["status"] == "unmapped"]
    return ("complete" if not gaps else "partial"), metrics, gaps


# ================================================================================================ stage
def _select_pages(ctx: StageContext, s: Session, also_readers: list[str] | None = None
                  ) -> tuple[list[Page], int, int, dict, dict]:
    """Pages for Docling: routed to the docling reader, plus pages of `also_readers` (profile
    docling.also_process_readers, e.g. drawing / datasheet: Docling then reads them too, alongside the rule
    readers). Returns (todo, n_elsewhere, n_done, doc_kinds, route_of_page_id)."""
    pages = ctx.pages(s)
    route_rules = get_ruleset("extract_routing", s)
    nodes = {n.id: n for n in s.scalars(select(TocNode).where(
        TocNode.document_version_id == ctx.document_version_id))}
    route_of = {p.id: page_route(s, p, rules=route_rules, toc_node=nodes.get(p.toc_node_id)) for p in pages}
    wanted = {READER, *(also_readers or [])}
    routed = [p for p in pages if route_of[p.id] in wanted]
    todo = [p for p in routed if ctx.force or (p.stage_status or {}).get(STAGE) != "done"]
    return (todo, len(pages) - len(routed), len(routed) - len(todo), {k: n.doc_kind for k, n in nodes.items()},
            route_of)


def _model_version(health: dict) -> str | None:
    v = health.get("version")
    if v is None:
        return None
    return (json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else str(v))[:128]


def _coverage_failed(ctx: StageContext, page: Page, error: Exception | str) -> None:
    with ctx.session() as s:
        upsert_coverage(s, version_id=page.document_version_id, page_id=page.id, stage=STAGE, state="failed",
                        metrics={"docling_item_coverage": 0.0},
                        gaps=[{"kind": "stage_failed", "detail": repr(error)[:500]}])


def _fail_pages(ctx: StageContext, chunk: Chunk, error: Exception, failed: list[int]) -> None:
    with ctx.session() as s:
        pages = [s.get(Page, pid) for pid in chunk.page_ids]
    for p in pages:
        with ctx.page_job(p):
            raise error
        _coverage_failed(ctx, p, error)
        failed.append(p.page_number)


def _record_failed_run(ctx: StageContext, chunk: Chunk, conv: Converted, health: dict) -> None:
    with ctx.session() as s:
        run = ctx.start_run(s, provider=METHOD, model_name="docling-serve", config={
            "page_ids": [str(i) for i in chunk.page_ids], "pages": [chunk.start, chunk.end],
            "toc_node_id": str(chunk.toc_node_id) if chunk.toc_node_id else None,
            "do_ocr": chunk.do_ocr, "force_ocr": chunk.force_ocr, **chunk.options})
        run.model_version = _model_version(health)
        run.status = "failed"
        run.error_details = {"error": repr(conv.error)[:4000]}
        run.metrics = {"seconds": round(conv.seconds, 2)}
        run.completed_at = datetime.now(UTC)


def _items_by_page(doc: dict, chunk: Chunk) -> tuple[dict[int, list[DItem]], list[DItem]]:
    """Item fragments per original page number + the items that have no page in this chunk (orphans)."""
    items = list(iter_items(doc))
    items += kv_items(doc, len(items))
    by_page: dict[int, list[DItem]] = {}
    orphans: list[DItem] = []
    for it in items:
        if not it.page_no:
            orphans.append(it)
            continue
        pn = chunk.start + int(it.page_no) - 1
        if not chunk.start <= pn <= chunk.end:
            orphans.append(it)
            continue
        by_page.setdefault(pn, []).append(it)
    return by_page, orphans


def _orphan_accounting(orphans: list[DItem]) -> list[dict]:
    """Items without a page: structural groups / empty items are explicit skips, anything with content is a gap."""
    out = []
    for it in orphans:
        has_content = bool(_clean(it.text)) or it.kind in ("tables", "pictures")
        reason = "structural_group" if it.kind == "groups" else (None if has_content else "empty")
        out.append({"ref": it.ref, "frag": it.frag_index, "label": it.label, "kind": it.kind,
                    "status": "skipped" if reason else "unmapped", "object_ids": [],
                    "reason": reason or "no_page"})
    return out


def _table_groups_of(s: Session, page_ids: list) -> list:
    return list(s.scalars(
        select(ExtractedTable.table_group_id).join(InformationObject,
                                                   InformationObject.id == ExtractedTable.information_object_id)
        .where(InformationObject.page_id.in_(page_ids), InformationObject.metadata_["stage"].astext == STAGE,
               ExtractedTable.table_group_id.is_not(None)).distinct()))


def _tidy_table_groups(s: Session, group_ids: list) -> None:
    """After a re-run cleared fragments: drop groups without fragments, recount the others."""
    for gid in group_ids:
        frags = s.execute(select(ExtractedTable.fragment_index, Page.page_number)
                          .join(Page, Page.id == ExtractedTable.page_id)
                          .where(ExtractedTable.table_group_id == gid)).all()
        if not frags:
            s.execute(delete(TableGroup).where(TableGroup.id == gid))
            continue
        g = s.get(TableGroup, gid)
        if g is not None:
            g.n_fragments = len(frags)
            g.first_page = min(p for _, p in frags)
            g.last_page = max(p for _, p in frags)


def _process_chunk(ctx: StageContext, chunk: Chunk, conv: Converted, rules: Rules, health: dict,
                   states: dict, counts: Counter, failed: list[int]) -> None:
    if conv.error is not None or conv.result is None:
        _record_failed_run(ctx, chunk, conv, health)
        _fail_pages(ctx, chunk, conv.error or DoclingError("no result"), failed)
        counts["failed_chunks"] += 1
        return
    res = conv.result
    doc = res.document
    raw_uri = ctx.storage.put_json(keys(ctx.document_version_id)["docling_raw"].format(name=chunk.name), doc)
    by_page, orphans = _items_by_page(doc, chunk)
    counts["items_without_page"] += sum(1 for o in orphans if o.kind != "groups")
    with ctx.session() as s:
        groups = _table_groups_of(s, chunk.page_ids)
        clear_stage_outputs(s, chunk.page_ids, STAGE)
        _tidy_table_groups(s, groups)
        run = ctx.start_run(s, provider=METHOD, model_name="docling-serve", config={
            **res.request_options, "page_ids": [str(i) for i in chunk.page_ids],
            "pages": [chunk.start, chunk.end],
            "toc_node_id": str(chunk.toc_node_id) if chunk.toc_node_id else None})
        run.model_version = _model_version(health)
        run.raw_output_uri = raw_uri
        run.status = "done" if res.status == "success" else res.status
        run.metrics = {"seconds": round(conv.seconds, 2), "processing_time": res.processing_time,
                       "n_items": sum(len(v) for v in by_page.values()), "n_items_without_page": len(orphans),
                       "errors": res.errors[:20]}
        run.completed_at = datetime.now(UTC)
        run_id = run.id
        pages = [s.get(Page, pid) for pid in chunk.page_ids]
    state = states.setdefault(chunk.toc_node_id, DocState())
    links = Links()
    for p in pages:
        saved, saved_links = state.snapshot(), links.snapshot()
        page_counts: Counter = Counter()
        done = False
        with ctx.page_job(p):
            with ctx.session() as s:
                page = s.get(Page, p.id)
                w = PageWriter(s, page, doc, chunk, run_id, rules, state, page_counts, links)
                labels, texts = w.write(by_page.get(page.page_number, []), boilerplate_keys(page.triage))
                acct = w.acct + (_orphan_accounting(orphans) if page.page_number == chunk.start else [])
                cov_state, metrics, gaps = page_item_coverage(acct)
                upsert_coverage(s, version_id=page.document_version_id, page_id=page.id, stage=STAGE,
                                state=cov_state, metrics=metrics, gaps=gaps,
                                detected_counts={k.split(":", 1)[1]: v for k, v in page_counts.items()
                                                 if k.startswith("obj:")})
                page.docling_reference = {"run_id": str(run_id), "raw_uri": raw_uri,
                                          "page_no_in_slice": page.page_number - chunk.start + 1,
                                          "slice": [chunk.start, chunk.end], "options": chunk.options,
                                          "items": [{k: a[k] for k in ("ref", "frag", "status", "object_ids",
                                                                       "reason") if a[k] not in (None, [])}
                                                    for a in acct]}
                page.page_classifications = [c for c in (page.page_classifications or [])
                                             if not (isinstance(c, dict) and c.get("source") == METHOD)] + [
                    {"source": METHOD, "labels": dict(labels)}]
                if texts and (chunk.do_ocr or not page.full_text):
                    page.full_text = "\n".join(texts)
                page_counts["items"] += metrics["docling_items"]
                page_counts["items_unmapped"] += metrics["docling_items_unmapped"]
            done = True
        if done:
            counts.update(page_counts)
            counts["pages"] += 1
        else:
            states[chunk.toc_node_id] = state = saved
            links = saved_links
            _coverage_failed(ctx, p, "page failed (see processing_jobs)")
            failed.append(p.page_number)


@stage(STAGE, order=50, label="Organizing page information")
def run(ctx: StageContext) -> StageResult:
    with ctx.session() as s:
        profile = get_profile(ctx.options.get("profile", "generic"), s) or {}
        prof = profile.get("docling") or {}
        rules = Rules.load(s)
        vlm_cfg = {**DEFAULT_VLM_PIPELINE, **(prof.get("vlm_pipeline") or {})}
        also = prof.get("also_process_readers", DEFAULT_ALSO_READERS)
        pages, routed_elsewhere, already_done, doc_kinds, route_of = _select_pages(ctx, s, list(also or []))
        version = ctx.version(s)
        src_key = keys(version.id)["source"]
    counts: Counter = Counter()
    failed: list[int] = []
    base = {"routed_elsewhere": routed_elsewhere, "skipped_done": already_done}
    if not pages:
        return StageResult(ok=True, counts={**base, "pages": 0}, message="no pages for the Docling reader")
    vlm_on = bool(vlm_cfg.get("enabled")) and bool(vlm_cfg.get("preset"))
    vlm_readers = set(vlm_cfg.get("for_readers") or [])
    vlm_families = set(vlm_cfg.get("for_page_families") or [])

    vlm_all = vlm_cfg.get("scope") == "all"  # Admin: Granite Docling for every page, not only drawings

    def pipeline_of(p: Page) -> str:
        if vlm_on and (vlm_all or route_of.get(p.id) in vlm_readers or p.page_family in vlm_families):
            return "vlm"
        return "standard"

    chunks = plan_chunks(pages, int(prof.get("max_pages_per_request") or 1), list(prof.get("ocr_for_families") or []),
                         list(prof.get("force_ocr_text_layers") or []), pipeline_of,
                         int(vlm_cfg.get("max_pages_per_request") or 2))
    for c in chunks:
        c.options = docling_options(prof, doc_kinds.get(c.toc_node_id))
        if c.pipeline == "vlm":
            c.options.update({"pipeline": "vlm", "vlm_pipeline_preset": vlm_cfg["preset"]})
    counts["chunks_vlm"] = sum(1 for c in chunks if c.pipeline == "vlm")
    client = DoclingClient()
    health = client.health() or {}
    if not health.get("ok"):
        err = DoclingError(f"Docling Serve unavailable at {health.get('url')}: {health.get('error') or health}")
        for c in chunks:
            _fail_pages(ctx, c, err, failed)
        return StageResult(ok=True, counts={**base, "pages": 0, "failed_pages": len(failed)},
                           failed_pages=sorted(failed), message=str(err)[:500])
    src = ctx.storage.local_path(src_key)
    workers = max(1, int((profile.get("concurrency") or {}).get("docling") or 1))
    states: dict = {}
    seconds = 0.0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        queue: deque[tuple[Chunk, Future]] = deque()
        pending = iter(chunks)

        def submit_next() -> None:
            c = next(pending, None)
            if c is not None:
                queue.append((c, ex.submit(convert_chunk, client, src, c)))

        for _ in range(workers):
            submit_next()
        while queue:
            c, fut = queue.popleft()
            submit_next()
            conv = fut.result()
            seconds += conv.seconds
            _process_chunk(ctx, c, conv, rules, health, states, counts, failed)
    by_type = {k.split(":", 1)[1]: v for k, v in sorted(counts.items()) if k.startswith("obj:")}
    out = {**base, "pages": counts["pages"], "chunks": len(chunks), "failed_chunks": counts["failed_chunks"],
           "objects": sum(by_type.values()), "objects_by_type": by_type, "regions": counts["regions"],
           "tables": counts["tables"], "cells": counts["cells"], "docling_seconds": round(seconds, 2),
           "failed_pages": len(failed), "items_without_page": counts["items_without_page"],
           "docling_items": counts["items"], "docling_items_unmapped": counts["items_unmapped"]}
    msg = f"{len(failed)} page(s) failed" if failed else ""
    return StageResult(ok=True, counts=out, failed_pages=sorted(failed), message=msg)


__all__ = ["Chunk", "DocState", "Links", "PageWriter", "convert_chunk", "docling_options", "page_item_coverage",
           "plan_chunks", "run"]
