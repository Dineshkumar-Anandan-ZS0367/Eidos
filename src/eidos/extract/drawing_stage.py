"""Stage 55 `drawing_extract`: drawings + datasheets from the text / vector / raster layers (no model calls,
except the optional VLM layout pass of the sheet segmentation, off by default).

Per page routed to reader "drawing" / "datasheet" by the `extract_routing` ruleset:
words.json + vector paths of the source PDF + a ~100 dpi raster (drawing pages) + Docling picture boxes
-> eidos.extract.readers.analyze_page -> regions (zones; views parented to the drawing area / the enclosing
view; border; residual), information objects (title_block, document_metadata, note, legend_entry, table +
reference_entry / revision, drawing_view, callout, finding, residual_text, datasheet + datasheet_field) with
evidence, extracted tables, same-sheet graph edges (HAS_VIEW, CHILD_VIEW_OF, IN_VIEW, APPLIES_TO,
REFERENCES_NOTE, SECTION_CUT_IN, LOCATES), a page_coverage row (stage drawing_extract: word / ink accounting)
and a review item when the residual ink share is above the threshold.

Cross-sheet pass (after every page is done, inside this stage): callout objects -> REFERENCES_VIEW (same
sheet by view id / label; other sheets via toc_nodes.doc_number_normalized -> that document's pages -> view
with that id) and CONTINUES_TO (match lines, CONT. ON SHEET n, off-page connectors). These edges are owned by
the stage name `drawing_xref` and rebuilt for the whole version on every run (clear_edges +
clear_review_items first), so the pass is idempotent and also sees pages that were not re-run.
Idempotent: everything tagged metadata.stage == "drawing_extract" for the page is replaced; ids are
deterministic (zone keys / natural keys), so a re-run reproduces region, object and edge ids.
"""

from __future__ import annotations

import io
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from eidos.db.models import ConfigRuleSet, InformationObject, Page, Region, TocNode
from eidos.db.session import session_scope
from eidos.extract.readers import RULESETS, analyze_page
from eidos.extract.readers._layout import params
from eidos.extract.readers._persist import (
    PdfCache,
    add_object,
    add_region,
    add_table,
    delete_stage_outputs,
    load_page_input,
    nb,
    profile_for_version,
    route_page,
    source_path,
    toc_nodes_by_id,
)
from eidos.extract.readers.base import Item
from eidos.extract.segment.callouts import norm_doc, norm_view_id
from eidos.graph import (
    EdgeEvidence,
    add_edge,
    add_review_item,
    clear_edges,
    clear_review_items,
    upsert_coverage,
)
from eidos.pipeline.stages import StageContext, StageResult, stage
from eidos.registry import get_ruleset

STAGE = "drawing_extract"
XREF_STAGE = "drawing_xref"
READERS = ("drawing", "datasheet")
log = logging.getLogger(__name__)


def ruleset_versions(s: Session, keys_: list[str]) -> dict:
    out = {}
    for k in keys_:
        rs = s.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == k, ConfigRuleSet.active.is_(True))
                      .order_by(ConfigRuleSet.version.desc()).limit(1))
        out[k] = rs.version if rs else None
    return out


def load_rules(s: Session) -> dict[str, list[dict]]:
    return {k: get_ruleset(k, s) for k in RULESETS}


def seg_params(rules: dict) -> dict:
    return {**params(rules.get("view_labels") or []), **params(rules.get("sheet_segmentation") or [])}


@stage(STAGE, order=55, label="Organizing page information")
def run(ctx: StageContext) -> StageResult:
    with ctx.session() as s:
        v = ctx.version(s)
        prof = profile_for_version(s, v)
        rules = load_rules(s)
        routing = get_ruleset("extract_routing", s)
        versions = ruleset_versions(s, [*RULESETS, "extract_routing"])
        tocs = toc_nodes_by_id(s, v.id)
        pages = ctx.pages(s)
        src = source_path(ctx.storage, v)
    jobs = []
    counts = {"pages": 0, "skipped_route": 0, "no_words": 0, "objects": 0, "regions": 0, "views": 0, "edges": 0}
    for p in pages:
        toc = tocs.get(p.toc_node_id)
        route = route_page(p, toc, routing)
        if route.get("reader") in READERS:
            jobs.append((p, toc, route))
        else:
            counts["skipped_route"] += 1
    pdf = PdfCache(src)
    vec_opts = params(rules.get("drawing_zones") or []).get("vector_lines", {})
    workers = max(1, min(ctx.workers, int((prof.get("concurrency") or {}).get("pages", ctx.workers))))
    failed: list[int] = []
    vlm_cfg = {"profile": prof.get("vlm") or {}}

    def one(job):
        page, toc, route = job
        ok = False
        res = None
        with ctx.page_job(page):
            res = process_page(ctx, page, toc, route, rules, versions, pdf, vec_opts, vlm_cfg)
            ok = True
        return page.page_number, ok, res

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for n, ok, res in ex.map(one, jobs):
            if not ok:
                failed.append(n)
                continue
            if res is None:
                counts["no_words"] += 1
                continue
            counts["pages"] += 1
            for k in ("objects", "regions", "views", "edges"):
                counts[k] += res.get(k, 0)
    xref = resolve_cross_references(ctx.document_version_id, rules)
    counts.update({f"xref_{k}": n for k, n in xref.items()})
    return StageResult(ok=True, counts=counts, failed_pages=sorted(failed))


# ---------------------------------------------------------------------------------------------- inputs
def docling_candidates(s: Session, page: Page, seg: dict):
    """Docling picture boxes on the page (if the page also went through Docling) -> candidates."""
    from eidos.extract.segment.signals import Candidate

    types = seg.get("docling_region_types") or ["figure", "picture"]
    out = []
    for r in s.scalars(select(Region).where(Region.page_id == page.id, Region.region_type.in_(types),
                                            Region.metadata_["stage"].astext == "docling_extract")
                       .order_by(Region.id)):
        b = r.bbox_normalized or {}
        if not b or (r.metadata_ or {}).get("bbox_missing"):
            continue
        out.append(Candidate((b["x0"] * page.width, b["y0"] * page.height, b["x1"] * page.width, b["y1"] * page.height),
                             {"docling": 1.0}, meta={"docling_region_id": str(r.id)}))
    return out


def vlm_layout_candidates(page: Page, pi, seg: dict, vlm_profile: dict) -> tuple[list, dict]:
    """Optional VLM layout pass (prompt `sheet_panel_layout`) on a downscaled page image. Never raises."""
    from eidos.extract.segment.signals import parse_vlm_layout
    from eidos.providers import get_chat_client
    from eidos.providers.openai_compat import image_part
    from eidos.registry import get_prompt, get_provider

    cfg = seg.get("vlm_layout") or {}
    info: dict = {"called": False}
    try:
        provider = get_provider(vlm_profile.get("provider_key") or "")
        if provider is None or not provider.supports_vision or pi.raster is None:
            info["skipped"] = "no vision provider or raster"
            return [], info
        prompt = get_prompt(cfg.get("prompt_key", "sheet_panel_layout"),
                            {"page_number": page.page_number, "bbox_scale": int(cfg.get("bbox_scale", 1000))})
        if prompt is None:
            info["skipped"] = "prompt missing"
            return [], info
        from PIL import Image

        img = Image.fromarray(pi.raster.gray)
        img.thumbnail((int(cfg.get("max_px", 1600)),) * 2)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        res = get_chat_client(provider).chat(
            [{"role": "system", "content": prompt.system_prompt},
             {"role": "user", "content": [{"type": "text", "text": prompt.user_prompt}, image_part(buf.getvalue())]}],
            json_schema=prompt.output_schema, schema_name="sheet_panel_layout")
        info.update({"called": True, "prompt_version": prompt.version, "model": res.model})
        return parse_vlm_layout(res.parsed, pi.page_w, pi.page_h, float(cfg.get("bbox_scale", 1000))), info
    except Exception as e:  # noqa: BLE001 - the layout pass only confirms; never fail the page for it
        log.warning("sheet_panel_layout failed on page %s: %r", page.page_number, e)
        info["error"] = repr(e)
        return [], info


# ---------------------------------------------------------------------------------------------- page
def process_page(ctx: StageContext, page: Page, toc, route: dict, rules: dict, versions: dict,
                 pdf: PdfCache | None, vec_opts: dict, vlm_cfg: dict | None = None) -> dict | None:
    reader = route.get("reader")
    seg = seg_params(rules)
    pi = load_page_input(ctx.storage, ctx.document_version_id, page, toc, reader, pdf, vec_opts, seg,
                         raster=reader == "drawing")
    if pi is None:
        return None
    if reader == "drawing":
        with session_scope() as s:
            pi.extra_candidates = docling_candidates(s, page, seg)
    analysis = analyze_page(pi, rules, reader)
    vlm_info = None
    if analysis.sheet is not None and (analysis.sheet.stats or {}).get("needs_vlm_layout"):
        cands, vlm_info = vlm_layout_candidates(page, pi, seg, (vlm_cfg or {}).get("profile") or {})
        if cands:
            pi.extra_candidates = list(pi.extra_candidates) + cands
            analysis = analyze_page(pi, rules, reader)
    cls = analysis.classification
    discipline = (cls or {}).get("discipline")
    W, H = pi.page_w, pi.page_h
    n_obj = n_edges = 0
    with session_scope() as s:
        pg = s.get(Page, page.id)
        delete_stage_outputs(s, pg.id, STAGE)
        run = ctx.start_run(s, provider="rules", page_id=pg.id,
                            config={"rulesets": versions, "reader": reader, "route_rule": route.get("_rule"),
                                    "vector_segments": {"h": len(pi.segments.h), "v": len(pi.segments.v)},
                                    "vector_shapes": {"rects": len(pi.rects), "circles": len(pi.circles)},
                                    "raster": bool(pi.raster is not None),
                                    "segmentation": (analysis.sheet.stats if analysis.sheet else None),
                                    **({"vlm_layout": vlm_info} if vlm_info else {})})
        # zones -> regions, parents first (views hang under the drawing area / their enclosing view)
        regions: dict = {}
        zones = {z.key: z for z in analysis.zones}
        order = {z.key: i for i, z in enumerate(analysis.zones)}
        pending = list(analysis.zones)
        while pending:
            progressed = False
            for z in list(pending):
                if z.parent and z.parent in zones and z.parent not in regions:
                    continue
                parent = regions.get(z.parent) if z.parent else None
                regions[z.key] = add_region(s, pg, z, stage=STAGE, page_w=W, page_h=H, run_id=run.id,
                                            order=order[z.key], route=reader, parent_id=parent.id if parent else None)
                pending.remove(z)
                progressed = True
            if not progressed:  # broken parent chain: persist the rest flat
                for z in pending:
                    regions[z.key] = add_region(s, pg, z, stage=STAGE, page_w=W, page_h=H, run_id=run.id,
                                                order=order[z.key], route=reader)
                pending = []
        s.flush()
        obj_ids: dict[int, object] = {}

        def persist(item: Item, parent_id=None):
            nonlocal n_obj
            reg = regions.get(item.zone) if item.zone else None
            o = add_object(s, pg, item, stage=STAGE, page_w=W, page_h=H, method="rules", run_id=run.id,
                           region_id=reg.id if reg else None, parent_id=parent_id, discipline=discipline)
            obj_ids[id(item)] = o.id
            n_obj += 1
            if item.table:
                add_table(s, o, pg, item.table, region_id=reg.id if reg else None, page_w=W, page_h=H)
            for c in item.children:
                persist(c, o.id)

        for it in analysis.items:
            persist(it)
        s.flush()
        n_edges = write_edges(s, pg, analysis.edges, regions, obj_ids, run.id, W, H)
        n_review = write_coverage(s, pg, analysis, regions, W, H) if analysis.coverage else 0
        if cls:
            entry = {**{k: v for k, v in cls.items() if v is not None}, "stage": STAGE}
            pg.page_classifications = [c for c in (pg.page_classifications or [])
                                       if not (isinstance(c, dict) and c.get("source") == "title_block")] + [entry]
        meta = analysis.metadata
        if not pg.summary or (pg.metadata_ or {}).get("summary_source") == STAGE:
            pg.summary = meta.get("summary")
            pg.metadata_ = {**(pg.metadata_ or {}), "summary_source": STAGE}
        cov = (analysis.coverage or {}).get("metrics") or {}
        pg.metadata_ = {**(pg.metadata_ or {}),
                        STAGE: {"reader": reader, "drawing_type": meta.get("drawingType"),
                                "drawing_number": meta.get("drawingNumber"), "revision": meta.get("revision"),
                                "counts": meta.get("counts"),
                                **({"coverage": {k: cov.get(k) for k in ("word_coverage", "ink_coverage",
                                                                         "residual_ink_share", "n_views")}}
                                   if cov else {})}}
        run.status = "done"
        run.completed_at = datetime.now(UTC)
        run.metrics = {"objects": n_obj, "regions": len(regions), "edges": n_edges, "review_items": n_review,
                       **(meta.get("counts") or {})}
    n_views = sum(1 for z in analysis.zones if z.kind == "view")
    return {"objects": n_obj, "regions": len(analysis.zones), "views": n_views, "edges": n_edges}


def write_edges(s: Session, pg: Page, specs: list, regions: dict, obj_ids: dict, run_id, W: float, H: float) -> int:
    n = 0
    for e in specs:
        ends = []
        for kind, ref in (e.src, e.tgt):
            if kind == "zone":
                r = regions.get(ref)
                ends.append(("region", r.id) if r is not None else None)
            else:
                oid = obj_ids.get(id(ref))
                ends.append(("object", oid) if oid is not None else None)
        if None in ends:
            continue
        ev = [EdgeEvidence(page_id=pg.id, evidence_type="rule", bbox=nb(b, W, H) if b else None, text=t, rule=rule)
              for b, t, rule in e.evidence] or None
        add_edge(s, version_id=pg.document_version_id, rel_type=e.rel_type, src=ends[0], tgt=ends[1], stage=STAGE,
                 method="deterministic", tier=e.tier, confidence=e.confidence, status=e.status,
                 qualifier=e.qualifier, page_id=pg.id, run_id=run_id, attributes=e.attributes, evidence=ev)
        n += 1
    return n


def write_coverage(s: Session, pg: Page, analysis, regions: dict, W: float, H: float) -> int:
    cov = analysis.coverage
    kinds = sorted({z.kind for z in analysis.zones})
    detected = {k: sum(1 for z in analysis.zones if z.kind == k) for k in kinds}
    n_review = 0
    if cov.get("review"):
        m = cov["metrics"]
        target = regions.get("residual")
        add_review_item(s, version_id=pg.document_version_id, issue_type="residual_ink",
                        target_kind="region" if target is not None else "page",
                        target_id=target.id if target is not None else pg.id, stage=STAGE, page_id=pg.id,
                        summary=f"{m.get('residual_ink_share', 0):.1%} of the ink on page {pg.page_number} lies "
                                f"outside every view and zone",
                        severity="medium", details={"metrics": m, "gaps": cov.get("gaps")})
        n_review = 1
    state = "partial" if cov.get("review") else "complete"
    upsert_coverage(s, version_id=pg.document_version_id, page_id=pg.id, stage=STAGE, state=state,
                    expected_kinds=["view", "title_block", "notes", "legend", "revision_table"],
                    detected_counts={**detected, "words": cov["metrics"].get("n_words"),
                                     "by_zone_words": cov.get("by_zone_words"),
                                     "by_zone_ink": cov.get("by_zone_ink")},
                    metrics=cov["metrics"], gaps=cov.get("gaps") or [], review_count=n_review)
    return n_review


# ---------------------------------------------------------------------------------------------- xref pass
def _label_key(s: str | None) -> str | None:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper()) or None


def resolve_cross_references(version_id, rules: dict | None = None) -> dict:
    """Second pass over every drawing page of the version: callout objects -> REFERENCES_VIEW / CONTINUES_TO.
    Rebuilt from scratch on each run (edges + open review items of stage `drawing_xref`)."""
    cp = params((rules or {}).get("callout_patterns") or get_ruleset("callout_patterns"))
    ncfg = cp.get("doc_normalize")
    counts = {"references_view": 0, "continues_to": 0, "ambiguous": 0, "unresolved": 0}
    with session_scope() as s:
        clear_edges(s, version_id=version_id, stage=XREF_STAGE)
        clear_review_items(s, version_id=version_id, stage=XREF_STAGE)
        pages = {p.id: p for p in s.scalars(select(Page).where(Page.document_version_id == version_id))}
        tocs = list(s.scalars(select(TocNode).where(TocNode.document_version_id == version_id)))
        by_doc: dict[str, list[TocNode]] = {}
        for t in tocs:
            key = norm_doc(t.doc_number_normalized or t.doc_number, ncfg)
            if key:
                by_doc.setdefault(key, []).append(t)
        pages_of_toc: dict = {}
        for p in sorted(pages.values(), key=lambda p: p.page_number):
            if p.toc_node_id:
                pages_of_toc.setdefault(p.toc_node_id, []).append(p.id)
        views: dict = {}
        areas: dict = {}
        for r in s.scalars(select(Region).where(Region.document_version_id == version_id,
                                                Region.metadata_["stage"].astext == STAGE,
                                                Region.region_type.in_(["view", "drawing_area"]))
                           .order_by(Region.page_id, Region.reading_order)):
            if r.region_type == "drawing_area":
                areas[r.page_id] = r
            else:
                views.setdefault(r.page_id, []).append(r)
        callouts = list(s.scalars(select(InformationObject).where(
            InformationObject.document_version_id == version_id, InformationObject.object_type == "callout",
            InformationObject.metadata_["stage"].astext == STAGE)))
        callouts.sort(key=lambda o: (pages[o.page_id].page_number, (o.bbox_normalized or {}).get("y0", 0),
                                     (o.bbox_normalized or {}).get("x0", 0), str(o.id)))

        def view_matches(page_ids, vid_):
            out = []
            for pid in page_ids:
                for r in views.get(pid, []):
                    md = r.metadata_ or {}
                    if vid_ and (norm_view_id(md.get("view_id")) == vid_ or _label_key(r.label) == _label_key(vid_)):
                        out.append(r)
            return out

        for c in callouts:
            sc = c.structured_content or {}
            kind = sc.get("kind")
            if kind not in ("view_ref", "continuation"):
                continue
            pg = pages[c.page_id]
            doc = sc.get("target_doc_normalized") or norm_doc(sc.get("target_doc"), ncfg)
            ev = EdgeEvidence(page_id=pg.id, evidence_type="rule", bbox=c.bbox_normalized, text=c.content_text,
                              rule=f"callout_patterns:{sc.get('rule')}")
            own_toc = pg.toc_node_id
            target_tocs: list[TocNode] = []
            sheet_no = None
            if doc:
                target_tocs = by_doc.get(doc, [])
                if not target_tocs and re.fullmatch(r"(?:SH(?:EET|T)?\.?)?\d{1,3}", doc):
                    sheet_no = int(re.sub(r"\D", "", doc))
            if kind == "view_ref":
                vid_ = norm_view_id(sc.get("target_view_id"))
                if doc and target_tocs:
                    scope = [pid for t in target_tocs for pid in pages_of_toc.get(t.id, [])]
                    where = "cross_sheet"
                elif doc and sheet_no and own_toc and sheet_no <= len(pages_of_toc.get(own_toc, [])):
                    scope = [pages_of_toc[own_toc][sheet_no - 1]]
                    where = "sheet_number"
                elif doc:
                    scope, where = [], "document_not_found"
                else:
                    scope = [pg.id]
                    where = "same_sheet"
                matches = view_matches(scope, vid_)
                if not matches and where == "same_sheet" and own_toc:
                    matches = view_matches([p for p in pages_of_toc.get(own_toc, []) if p != pg.id], vid_)
                    where = "same_document" if matches else where
                if matches:
                    tier = "INFERRED" if len(matches) == 1 else "AMBIGUOUS"
                    for r in matches:
                        add_edge(s, version_id=version_id, rel_type="REFERENCES_VIEW", src=("object", c.id),
                                 tgt=("region", r.id), stage=XREF_STAGE, method="deterministic", tier=tier,
                                 confidence=0.85 if where != "same_sheet" else 0.95, page_id=pg.id,
                                 attributes={"view_id": vid_, "target_doc": doc, "resolution": where,
                                             "candidates": len(matches),
                                             "target_page": pages[r.page_id].page_number},
                                 evidence=ev, review_summary=f"'{c.content_text}' matches {len(matches)} views")
                        counts["references_view"] += 1
                    counts["ambiguous"] += tier == "AMBIGUOUS"
                elif scope:
                    # the sheet is known but the view is not on it: point at the sheet's drawing area, AMBIGUOUS
                    for pid in scope[:5]:
                        if pid in areas:
                            add_edge(s, version_id=version_id, rel_type="REFERENCES_VIEW", src=("object", c.id),
                                     tgt=("region", areas[pid].id), stage=XREF_STAGE, method="deterministic",
                                     tier="AMBIGUOUS", page_id=pg.id,
                                     attributes={"view_id": vid_, "target_doc": doc, "resolution": where,
                                                 "missing_view": True, "target_page": pages[pid].page_number},
                                     evidence=ev, review_summary=f"view {vid_} of '{c.content_text}' not found")
                            counts["references_view"] += 1
                            counts["ambiguous"] += 1
                if not matches and not any(pid in areas for pid in scope[:5]):
                    add_review_item(s, version_id=version_id, issue_type="unresolved_view_reference",
                                    target_kind="object", target_id=c.id, stage=XREF_STAGE, page_id=pg.id,
                                    summary=f"'{c.content_text}' on page {pg.page_number}: no view {vid_}"
                                            + (f" on {doc}" if doc else ""),
                                    severity="low", details={"view_id": vid_, "target_doc": doc, "resolution": where})
                    counts["unresolved"] += 1
            else:  # continuation
                if target_tocs:
                    tier = "INFERRED" if len(target_tocs) == 1 else "AMBIGUOUS"
                    for t in target_tocs:
                        add_edge(s, version_id=version_id, rel_type="CONTINUES_TO", src=("object", c.id),
                                 tgt=("toc_node", t.id), stage=XREF_STAGE, method="deterministic", tier=tier,
                                 confidence=0.75, page_id=pg.id,
                                 attributes={"continuation": sc.get("continuation"), "target_doc": doc,
                                             "candidates": len(target_tocs)}, evidence=ev)
                        counts["continues_to"] += 1
                elif sheet_no and own_toc and sheet_no <= len(pages_of_toc.get(own_toc, [])):
                    tp = pages_of_toc[own_toc][sheet_no - 1]
                    if tp in areas:
                        add_edge(s, version_id=version_id, rel_type="CONTINUES_TO", src=("object", c.id),
                                 tgt=("region", areas[tp].id), stage=XREF_STAGE, method="deterministic",
                                 tier="INFERRED", confidence=0.75, page_id=pg.id,
                                 attributes={"continuation": sc.get("continuation"), "sheet": sheet_no}, evidence=ev)
                        counts["continues_to"] += 1
                elif doc:
                    add_review_item(s, version_id=version_id, issue_type="unresolved_continuation",
                                    target_kind="object", target_id=c.id, stage=XREF_STAGE, page_id=pg.id,
                                    summary=f"'{c.content_text}' on page {pg.page_number}: {doc} not in the TOC",
                                    severity="low", details={"target_doc": doc})
                    counts["unresolved"] += 1
    return counts
