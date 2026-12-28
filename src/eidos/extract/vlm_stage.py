"""Stage 60 `vlm_diagrams`: per-view diagram reading with the remote VLM (schema-validated, never invented).

Candidates (ruleset `vlm_routing`, profile vlm.*): drawing_extract `view` regions (schematic / SLD / wiring
views on any sheet, every drawing view on diagram documents; legends, notes, schedules and key plans are
skipped; a view nested in a selected view is covered by that crop), the drawing area when no view qualifies,
and Docling `figure` regions with route `vlm_candidate` (diagram pictures on text pages).
Per candidate:
  crop (pymupdf clip render at vlm.crop_dpi; or the rendered page PNG). A crop that would need less than
  `tile_min_dpi` to fit `max_crop_px` is tiled (overlap `tile_overlap`) instead; tile -> crop -> page
  coordinates are mapped exactly and tile results merged by tag equality + IoU.
  -> Region(region_type "diagram", parent = the view / figure) + RegionAsset per crop / tile
  -> DB prompt + chat client (providers.get_chat_client).chat(image, json_schema) -> jsonschema validation -> one repair round
  -> raw + validated JSON in storage, ExtractionRun (provider "vlm:<key>") + PromptExecutionRecords
  -> objects diagram_summary / diagram_component / connection (+ evidence with crop uri and page bbox),
     candidate Entities + Relationship rows (verification "unverified"; the entities stage rewires them)
  -> graph edges (stage vlm_diagrams): CROPPED_FROM diagram region -> view / figure; IN_VIEW component ->
     view; CONNECTED_TO component -> component (INFERRED, AMBIGUOUS when the model marks the connection as
     inferred / low confidence; connections to unknown components are dropped); EXPLAINS_SYMBOL_TYPE legend
     entry (same sheet or a legend sheet from the TOC) -> component of the matching type (INFERRED).
Skipped entirely when profile vlm.enabled is false or the provider is missing.

Cross-model confirmation (profile cross_model_confirmation.extraction, Admin > Processing): a second model
(provider cross_model_confirmation.provider_key, default verifier_llm, needs supports_vision) checks the merged
components and connections on the same crop (prompt `cross_model_confirmation`). Confirmed items get
attributes.confirmed_by; their CONNECTED_TO edge becomes status confirmed (an edge that was AMBIGUOUS becomes an
INFERRED candidate). Rejected items become AMBIGUOUS edges (IN_VIEW for a component, CONNECTED_TO for a connection)
with a review item. Items the verifier cannot judge stay unchanged. Counts: confirmed / rejected / unjudged.
"""

from __future__ import annotations

import io
import json
import logging
import math
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import jsonschema
from sqlalchemy import and_, delete, or_, select

from eidos.db.models import (
    Entity,
    ExtractionRun,
    InformationObject,
    ObjectEntity,
    ObjectEvidence,
    Page,
    PromptExecutionRecord,
    Region,
    RegionAsset,
    Relationship,
    RelationshipEvidence,
)
from eidos.db.session import session_scope
from eidos.extract.readers._layout import norm_space, params, words_from_json
from eidos.extract.readers._persist import (
    PdfCache,
    delete_stage_outputs,
    profile_for_version,
    source_path,
    toc_nodes_by_id,
)
from eidos.geometry import crop_to_page, union, valid
from eidos.graph import EdgeEvidence, add_edge, add_review_item
from eidos.ids import stable_id
from eidos.pipeline.stages import StageContext, StageResult, stage
from eidos.providers import get_chat_client
from eidos.providers.openai_compat import ProviderError, image_part
from eidos.registry import get_prompt, get_provider, get_ruleset, get_taxonomy
from eidos.registry.rules import evaluate_first
from eidos.storage import keys

STAGE = "vlm_diagrams"
SOURCE_STAGE = "drawing_extract"
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------------------------- helpers
def area_frac(b: dict) -> float:
    return max(0.0, b["x1"] - b["x0"]) * max(0.0, b["y1"] - b["y0"])


def page_drawing_type(page: Page) -> str | None:
    for c in page.page_classifications or []:
        if isinstance(c, dict) and c.get("source") == "title_block":
            return c.get("drawing_type")
    return None


def select_regions(page: Page, toc, regions: list[dict], rules: list[dict], p: dict, vcfg: dict) -> list[dict]:
    route_rules = [r for r in rules if r.get("kind") != "params"]
    min_area = float(vcfg.get("min_region_area", 0.0))
    min_view = float(p.get("min_view_area_frac", 0.01))
    out = []
    for r in regions:
        bn = r["bbox_normalized"]
        if not valid(bn):
            continue
        a = area_frac(bn)
        data = {"doc_kind": toc.doc_kind if toc else None, "drawing_type": page_drawing_type(page),
                "page_family": page.page_family, "discipline": toc.discipline if toc else None,
                "region_type": r["region_type"], "region_subtype": r["region_subtype"], "area_frac": a,
                "region_route": r.get("route"), "region_status": r.get("status"), "text_layer": page.text_layer}
        res = evaluate_first(route_rules, data) or {}
        if res.get("route") == "vlm" and a >= (min_view if r["region_type"] == "view" else min_area):
            out.append({**r, "area": a, "prompt_key": res.get("prompt_key") or "diagram_component_extraction",
                        "route_rule": res.get("_rule")})
    if p.get("prefer_views", True) and any(c["region_type"] == "view" for c in out):
        out = [c for c in out if c["region_type"] != "drawing_area"]
    if p.get("skip_nested_views", True):
        parent = {r["id"]: r.get("parent_region_id") for r in regions}
        chosen = {c["id"] for c in out}

        def covered(rid) -> bool:
            cur, seen = parent.get(rid), 0
            while cur is not None and seen < 20:
                if cur in chosen:
                    return True
                cur, seen = parent.get(cur), seen + 1
            return False

        out = [c for c in out if not (c["region_type"] == "view" and covered(c["id"]))]
    out.sort(key=lambda c: (-c["area"], str(c["id"])))
    return out[: int(vcfg.get("max_regions_per_page", 6))]


def plan_tiles(bn: dict, page_w: float, page_h: float, dpi: float, max_px: int, min_dpi: float,
               overlap: float = 0.1, max_tiles: int = 16) -> tuple[int, list[dict]]:
    """Crop plan for a region: (dpi, [tile boxes, page-normalized]). One crop when it fits `max_px` at
    >= min(dpi, min_dpi); otherwise overlapping tiles of `max_px` at that dpi (fewer, coarser tiles when
    more than `max_tiles` would be needed)."""
    w_pt = (bn["x1"] - bn["x0"]) * page_w
    h_pt = (bn["y1"] - bn["y0"]) * page_h
    fit = max_px * 72.0 / max(w_pt, h_pt, 1.0)
    floor = min(float(dpi), float(min_dpi))
    if fit >= floor:
        return max(36, int(min(float(dpi), fit))), [dict(bn)]
    def starts(length: float, side: float) -> list[float]:
        if length <= side:
            return [0.0]
        n = max(2, math.ceil((length - side * overlap) / (side * (1 - overlap))))
        step = (length - side) / (n - 1)
        return [i * step for i in range(n)]

    eff = floor
    while True:
        side = max_px * 72.0 / eff
        xs, ys = starts(w_pt, side), starts(h_pt, side)
        if len(xs) * len(ys) <= max_tiles or eff <= 36:
            break
        eff *= 0.8
    tw, th = min(side, w_pt), min(side, h_pt)
    tiles = []
    for y in ys:
        for x in xs:
            tiles.append({"x0": bn["x0"] + x / page_w, "y0": bn["y0"] + y / page_h,
                          "x1": min(bn["x1"], bn["x0"] + (x + tw) / page_w),
                          "y1": min(bn["y1"], bn["y0"] + (y + th) / page_h)})
    return int(eff), tiles


def make_crop(pdf: PdfCache, page: Page, bn: dict, storage, dpi: int, max_px: int) -> tuple[bytes, dict]:
    """PNG of the region (displayed orientation) + transform metadata."""
    w_pt = (bn["x1"] - bn["x0"]) * page.width
    h_pt = (bn["y1"] - bn["y0"]) * page.height
    eff_dpi = max(36, min(int(dpi), int(max_px * 72 / max(w_pt, h_pt, 1))))
    d = pdf.doc() if pdf else None
    if d is not None and page.pdf_page_index < len(d) and not (page.rotation or 0) % 360:
        import pymupdf as fitz

        pg = d[page.pdf_page_index]
        clip = fitz.Rect(bn["x0"] * page.width, bn["y0"] * page.height, bn["x1"] * page.width, bn["y1"] * page.height)
        pix = pg.get_pixmap(clip=clip, dpi=eff_dpi)
        return pix.tobytes("png"), {"source": "pdf_clip", "dpi": eff_dpi, "px_w": pix.width, "px_h": pix.height}
    if page.image_uri and storage.exists(page.image_uri):
        from PIL import Image

        img = Image.open(io.BytesIO(storage.get_bytes(page.image_uri)))
        W, H = img.size
        box = (int(bn["x0"] * W), int(bn["y0"] * H), max(int(bn["x1"] * W), int(bn["x0"] * W) + 1),
               max(int(bn["y1"] * H), int(bn["y0"] * H) + 1))
        crop = img.crop(box)
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        return buf.getvalue(), {"source": "page_image", "dpi": page.dpi, "px_w": crop.width, "px_h": crop.height}
    raise FileNotFoundError("neither the source PDF nor a rendered page image is available for cropping")


def ocr_hints(storage, version_id, page: Page, bn: dict, scale: int, limit: int) -> list[list]:
    key = keys(version_id)["page_words"].format(page=page.page_number)
    if not storage.exists(key):
        return []
    data = storage.get_json(key)
    pw, ph = float(data.get("page_w") or page.width), float(data.get("page_h") or page.height)
    cw, ch = bn["x1"] - bn["x0"], bn["y1"] - bn["y0"]
    out = []
    for w in words_from_json(data):
        cx, cy = (w.x0 + w.x1) / 2 / pw, (w.y0 + w.y1) / 2 / ph
        if bn["x0"] <= cx <= bn["x1"] and bn["y0"] <= cy <= bn["y1"]:
            out.append([w.text] + [round(max(0.0, min(1.0, v)) * scale) for v in
                                   ((w.x0 / pw - bn["x0"]) / cw, (w.y0 / ph - bn["y0"]) / ch,
                                    (w.x1 / pw - bn["x0"]) / cw, (w.y1 / ph - bn["y0"]) / ch)])
            if len(out) >= limit:
                break
    return out


def validate(parsed, schema: dict) -> list[str]:
    if parsed is None:
        return ["response is not valid JSON"]
    v = jsonschema.Draft202012Validator(schema)
    return [f"{'/'.join(str(x) for x in e.absolute_path) or '(root)'}: {e.message}"
            for e in sorted(v.iter_errors(parsed), key=lambda e: list(e.absolute_path))][:50]


def inner_bbox(b, scale: float, px_w: int, px_h: int) -> dict | None:
    """Model bbox [x0,y0,x1,y1] (fractions, 0..scale, or pixels) -> normalized inside the crop."""
    if not isinstance(b, (list, tuple)) or len(b) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in b)
    except (TypeError, ValueError):
        return None
    m = max(x0, y0, x1, y1)
    if m <= 1.0:
        sx = sy = 1.0
    elif m <= scale:
        sx = sy = float(scale)
    else:
        sx, sy = float(px_w or 1), float(px_h or 1)
    x0, x1 = sorted((x0 / sx, x1 / sx))
    y0, y1 = sorted((y0 / sy, y1 / sy))
    c = lambda v: max(0.0, min(1.0, v))
    out = {"x0": c(x0), "y0": c(y0), "x1": c(x1), "y1": c(y1)}
    return out if valid(out) else None


def to_page(crop_bn: dict, inner: dict | None) -> dict | None:
    if not inner:
        return None
    b = crop_to_page(crop_bn, inner)
    return {k: round(v, 5) for k, v in b.items()}


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (s or "").lower()).strip("_")


def _ident(tag: str | None) -> str | None:
    t = re.sub(r"\s+", "", tag or "").upper()
    return t or None


# ---------------------------------------------------------------------------------------------- stage
@stage(STAGE, order=60, label="Analyzing diagrams")
def run(ctx: StageContext) -> StageResult:
    with ctx.session() as s:
        v = ctx.version(s)
        prof = profile_for_version(s, v)
        vcfg = prof.get("vlm") or {}
        if not vcfg.get("enabled"):
            return StageResult(ok=True, counts={"skipped": 1}, message="vlm disabled in processing profile")
        provider = get_provider(vcfg.get("provider_key") or "", s)
        if provider is None or not provider.supports_vision:
            return StageResult(ok=True, counts={"skipped": 1},
                               message=f"vlm provider {vcfg.get('provider_key')!r} missing or without vision")
        if provider in s:  # the registry returns a detached effective copy
            s.expunge(provider)
        rules = get_ruleset("vlm_routing", s)
        p = params(rules)
        tax_ent = get_taxonomy("entity_type", s)
        tax_rel = get_taxonomy("relationship_type", s)
        tocs = toc_nodes_by_id(s, v.id)
        pages = ctx.pages(s)
        fig_types = p.get("figure_region_types") or ["figure"]
        region_rows = s.scalars(select(Region).where(
            Region.document_version_id == v.id,
            or_(and_(Region.metadata_["stage"].astext == SOURCE_STAGE,
                     Region.region_type.in_(p.get("candidate_region_types", ["view", "drawing_area"]))),
                and_(Region.metadata_["stage"].astext == p.get("figure_stage", "docling_extract"),
                     Region.region_type.in_(fig_types), Region.route == p.get("figure_route", "vlm_candidate"))))
            .order_by(Region.page_id, Region.reading_order, Region.id))
        regions_by_page: dict = {}
        for r in region_rows:
            regions_by_page.setdefault(r.page_id, []).append(
                {"id": r.id, "region_type": r.region_type, "region_subtype": r.region_subtype, "label": r.label,
                 "bbox_normalized": r.bbox_normalized, "route": r.route,
                 "status": (r.metadata_ or {}).get("status"), "parent_region_id": r.parent_region_id})
        lrx = p.get("legend_sheet_title_regex")
        legend_pages = {pg.id for pg in pages if lrx and pg.toc_node_id in tocs
                        and re.search(lrx, tocs[pg.toc_node_id].title or "", re.IGNORECASE)}
        src = source_path(ctx.storage, v)
    cfg = {
        "vcfg": vcfg, "p": p, "provider_key": provider.provider_key, "model": provider.model_name,
        "component_types": [t["key"] for t in tax_ent if t.get("diagram")],
        "entity_types": {t["key"] for t in tax_ent},
        "relationship_types": [t["key"] for t in tax_rel if t.get("diagram")],
        "rel_tax": {t["key"]: t for t in tax_rel},
        "legend_pages": legend_pages,
    }
    client = get_chat_client(provider)
    note = setup_confirmation(cfg, prof)
    counts = {"pages": 0, "regions": 0, "tiles": 0, "components": 0, "connections": 0, "invalid": 0, "repaired": 0,
              "skipped_done": 0, "no_candidates": 0, "edges": 0, **CONFIRM_COUNTS}
    plans = []
    for page in pages:
        if p.get("skip_done_pages", True) and not ctx.force and (page.stage_status or {}).get(STAGE) == "done":
            counts["skipped_done"] += 1
            continue
        toc = tocs.get(page.toc_node_id)
        cands = select_regions(page, toc, regions_by_page.get(page.id, []), rules, p, vcfg)
        if cands:
            plans.append((page, toc, cands))
        else:
            counts["no_candidates"] += 1
    pdf = PdfCache(src)
    # every VLM call (pages x views x tiles, plus confirmation) runs in parallel; the model client's semaphore
    # (Admin -> model "max concurrent requests") caps the requests in flight. Page workers keep the pipe full.
    call_par = max(1, int(provider.max_concurrency or 1))
    # page workers and their per-page view threads hold DB sessions (pool 40), so they stay <= 32 together;
    # tiles do not touch the DB and make up the rest of the parallel calls on large views
    cap = int((prof.get("concurrency") or {}).get("vlm_pages") or p.get("max_page_workers", 24))
    workers = max(1, min(call_par, cap, 32))
    cfg["call_concurrency"] = call_par
    cfg["region_parallel"] = max(1, min(int(p.get("region_parallel", 4)), -(-call_par // workers), 32 // workers))
    cfg["tile_parallel"] = max(1, min(int(p.get("tile_parallel", 8)), call_par))
    failed: list[int] = []

    def one(plan):
        page, toc, cands = plan
        ok, res = False, None
        with ctx.page_job(page):
            res = process_page(ctx, client, cfg, pdf, page, toc, cands)
            ok = True
        return page.page_number, ok, res

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for n, ok, res in ex.map(one, plans):
            if not ok:
                failed.append(n)
                continue
            counts["pages"] += 1
            for k in ("regions", "tiles", "components", "connections", "invalid", "repaired", "edges",
                      *CONFIRM_COUNTS):
                counts[k] += res.get(k, 0)
    return StageResult(ok=True, counts=counts, failed_pages=sorted(failed), message=note or "")


def clear_page(s, page_id, version_id) -> None:
    s.execute(delete(Entity).where(Entity.document_version_id == version_id,
                                   Entity.metadata_["stage"].astext == STAGE,
                                   Entity.metadata_["page_id"].astext == str(page_id))
              .execution_options(synchronize_session=False))
    delete_stage_outputs(s, page_id, STAGE)


def process_page(ctx: StageContext, client, cfg: dict, pdf: PdfCache, page: Page, toc,
                 cands: list[dict]) -> dict:
    with session_scope() as s:
        clear_page(s, page.id, page.document_version_id)
    out = {"regions": 0, "tiles": 0, "components": 0, "connections": 0, "invalid": 0, "repaired": 0, "edges": 0,
           **CONFIRM_COUNTS}
    par = max(1, min(len(cands), int(cfg.get("region_parallel") or 1)))
    if par == 1:
        results = [process_region(ctx, client, cfg, pdf, page, toc, cand, i) for i, cand in enumerate(cands)]
    else:  # views of one sheet are analysed concurrently (the client semaphore bounds the calls)
        with ThreadPoolExecutor(max_workers=par) as ex:
            results = list(ex.map(lambda a: process_region(ctx, client, cfg, pdf, page, toc, a[1], a[0]),
                                  enumerate(cands)))
    for r in results:
        for k in out:
            out[k] += r.get(k, 0)
    if out["components"]:
        with session_scope() as s:
            out["edges"] += bind_legend(s, page, cfg)
    return out


def call_model(client, prompt, png: bytes, p: dict, run_id, stats: dict) -> tuple[dict | None, list[str], list[dict]]:
    """One image -> validated JSON (one repair round). Returns (parsed, errors, attempts)."""
    schema = prompt.output_schema
    attempts: list[dict] = []
    messages = [{"role": "system", "content": prompt.system_prompt},
                {"role": "user", "content": [{"type": "text", "text": prompt.user_prompt}, image_part(png)]}]
    parsed, errors = None, ["not called"]
    try:
        res = client.chat(messages, json_schema=schema, schema_name=p.get("schema_name", "output"))
        attempts.append({"kind": "initial", "content": res.content, "model": res.model, "latency_s": res.latency_s,
                         "attempts": res.attempts})
        parsed, errors = res.parsed, validate(res.parsed, schema)
        for _ in range(int(p.get("repair_attempts", 1)) if errors else 0):
            stats["invalid"] += 1
            rp = get_prompt(p.get("repair_prompt_key", "json_repair"),
                            {"schema": schema, "errors": "\n".join(errors), "previous_output": res.content})
            if rp is None:
                break
            with session_scope() as s:
                s.add(PromptExecutionRecord(extraction_run_id=run_id, prompt_template_id=uuid.UUID(rp.template_id),
                                            prompt_version=rp.version, rendered_prompt_hash=rp.rendered_hash,
                                            input_variables_snapshot={"errors": errors[:20]}))
            res = client.chat([{"role": "system", "content": rp.system_prompt},
                               {"role": "user", "content": rp.user_prompt}],
                              json_schema=schema, schema_name=p.get("schema_name", "output"))
            attempts.append({"kind": "repair", "content": res.content, "model": res.model,
                             "latency_s": res.latency_s, "attempts": res.attempts, "errors_before": errors})
            parsed, errors = res.parsed, validate(res.parsed, schema)
            if not errors:
                stats["repaired"] += 1
                break
    except ProviderError as e:
        errors = [f"provider error: {e}"]
    return (parsed if not errors else None), errors, attempts


def process_region(ctx, client, cfg, pdf, page: Page, toc, cand: dict, idx: int) -> dict:
    p, vcfg = cfg["p"], cfg["vcfg"]
    scale = int(p.get("bbox_scale", 1000))
    bn = cand["bbox_normalized"]
    vid = page.document_version_id
    region_id = stable_id("region", page.id, STAGE, "vlm_crop", cand["id"], idx)
    max_px = int(p.get("max_crop_px", 2048))
    dpi, tiles = plan_tiles(bn, page.width, page.height, int(vcfg.get("crop_dpi", 150)), max_px,
                            float(p.get("tile_min_dpi", 100)), float(p.get("tile_overlap", 0.1)),
                            int(p.get("max_tiles", 16)))
    crops = []
    for ti, tbn in enumerate(tiles):
        png, tmeta = make_crop(pdf, page, tbn, ctx.storage, dpi, max_px)
        name = str(region_id) if len(tiles) == 1 else f"{region_id}_t{ti}"
        uri = ctx.storage.put_bytes(keys(vid)["region_crop"].format(page=page.page_number, region_id=name), png)
        crops.append((tbn, png, tmeta, uri))
    base_vars = {
        "doc_number": (toc.doc_number if toc else None) or "unknown", "doc_title": (toc.title if toc else None) or "unknown",
        "doc_kind": (toc.doc_kind if toc else None) or "unknown", "drawing_type": page_drawing_type(page) or "unknown",
        "page_number": page.page_number, "region_type": cand["region_type"],
        "component_types": ", ".join(cfg["component_types"]),
        "relationship_types": ", ".join(cfg["relationship_types"]), "bbox_scale": scale,
    }
    label = cand.get("label") or cand["region_type"]
    prompts = []
    for ti, (tbn, _png, _m, _u) in enumerate(crops):
        hints = ocr_hints(ctx.storage, vid, page, tbn, scale, int(p.get("max_hint_words", 300)))
        variables = {**base_vars, "region_label": label if len(crops) == 1 else f"{label} (tile {ti + 1} of {len(crops)})",
                     "ocr_hints": json.dumps(hints, ensure_ascii=False)}
        prompt = get_prompt(cand["prompt_key"], variables)
        if prompt is None:
            raise LookupError(f"prompt {cand['prompt_key']!r} not configured")
        prompts.append((prompt, variables, len(hints)))
    first_uri = crops[0][3]
    with session_scope() as s:
        reg = Region(id=region_id, page_id=page.id, document_version_id=vid, toc_node_id=page.toc_node_id,
                     parent_region_id=cand["id"], region_type="diagram", region_subtype=cand["region_type"],
                     label=cand.get("label"), bbox_source={}, bbox_normalized=bn, crop_uri=first_uri,
                     detector=f"vlm_routing:{cand.get('route_rule')}", route="vlm", reading_order=idx,
                     metadata_={"stage": STAGE, "source_region_id": str(cand["id"]), "tiles": len(crops),
                                "crop_dpi": dpi})
        s.add(reg)
        s.flush()
        for ti, (tbn, _png, tmeta, uri) in enumerate(crops):
            s.add(RegionAsset(
                id=stable_id("region_asset", region_id, ti), region_id=region_id,
                asset_type="crop" if len(crops) == 1 else "tile", storage_uri=uri, transformation_metadata={
                    **tmeta, "tile_index": ti, "n_tiles": len(crops), "crop_box_norm": tbn, "region_box_norm": bn,
                    "crop_box_pt": [tbn["x0"] * page.width, tbn["y0"] * page.height, tbn["x1"] * page.width,
                                    tbn["y1"] * page.height],
                    "to_page": "page = crop_box_norm.x0 + x * (x1 - x0), likewise for y (normalized, top-left)"}))
        prompt0 = prompts[0][0]
        run = ctx.start_run(s, provider=f"vlm:{cfg['provider_key']}", model_name=cfg["model"], page_id=page.id,
                            region_id=region_id, prompt_version_id=uuid.UUID(prompt0.template_id),
                            config={"routing_rule": cand.get("route_rule"), "prompt_key": prompt0.prompt_key,
                                    "prompt_version": prompt0.version, "crop": crops[0][2], "bbox_scale": scale,
                                    "tiles": [c[0] for c in crops], "crop_dpi": dpi,
                                    "n_hints": sum(n for _, _, n in prompts)})
        run_id = run.id
        for prompt, variables, n_h in prompts:
            s.add(PromptExecutionRecord(extraction_run_id=run_id, prompt_template_id=uuid.UUID(prompt.template_id),
                                        prompt_version=prompt.version, rendered_prompt_hash=prompt.rendered_hash,
                                        input_variables_snapshot={k: v for k, v in variables.items() if k != "ocr_hints"}
                                        | {"ocr_hints_count": n_h}))
    stats = {"regions": 1, "tiles": len(crops), "components": 0, "connections": 0, "invalid": 0, "repaired": 0,
             "edges": 0}
    attempts: list[dict] = []
    results, errors_all = [], []
    def _call(ti):
        (_tbn, png, _tmeta, _uri), (prompt, _v, _n) = crops[ti], prompts[ti]
        st = {"invalid": 0, "repaired": 0}
        return (*call_model(client, prompt, png, p, run_id, st), st)

    par = max(1, min(len(crops), int(cfg.get("tile_parallel") or 1)))
    if par == 1:
        outs = [_call(ti) for ti in range(len(crops))]
    else:  # tiles of one large view in parallel
        with ThreadPoolExecutor(max_workers=par) as ex:
            outs = list(ex.map(_call, range(len(crops))))
    for ti, ((tbn, _png, tmeta, _uri), (parsed, errors, att, st)) in enumerate(zip(crops, outs, strict=True)):
        stats["invalid"] += st["invalid"]
        stats["repaired"] += st["repaired"]
        attempts += [{**a, "tile": ti} for a in att]
        if errors:
            errors_all += [f"tile {ti}: {e}" if len(crops) > 1 else e for e in errors]
        else:
            results.append((ti, tbn, (tmeta["px_w"], tmeta["px_h"]), parsed))
    raw_uri = ctx.storage.put_json(keys(vid)["run_raw"].format(run_id=run_id), {"attempts": attempts})
    if not results:
        with session_scope() as s:
            run = s.get(ExtractionRun, run_id)
            run.status, run.raw_output_uri = "failed", raw_uri
            run.error_details = {"validation_errors": errors_all}
            run.completed_at = datetime.now(UTC)
            run.metrics = {"attempts": len(attempts)}
        return stats
    merged = merge_tiles(results, bn, scale, p)
    if cfg.get("verifier") is not None and (merged["components"] or merged["connections"]):
        vpng = crops[0][1] if len(crops) == 1 else make_crop(pdf, page, bn, ctx.storage, dpi, max_px)[0]
        conf_info = confirm_diagram(cfg, merged, vpng, base_vars, label, run_id)
        attempts.append({"kind": "cross_model_confirmation", **conf_info})
        for k in CONFIRM_COUNTS:
            stats[k] = conf_info.get(k, 0)
    validated_uri = ctx.storage.put_json(keys(vid)["run_validated"].format(run_id=run_id),
                                         results[0][3] if len(crops) == 1 else
                                         {"tiles": [{"tile": t, "box": b, "output": d} for t, b, _px, d in results],
                                          "merged": merged})
    with session_scope() as s:
        n_comp, n_conn, n_edges = persist_diagram(s, page, cfg, merged, region_id=region_id, run_id=run_id,
                                                  crop_bn=bn, crop_uri=first_uri, label=cand.get("label"), cand=cand)
        run = s.get(ExtractionRun, run_id)
        run.status, run.raw_output_uri, run.validated_output_uri = "done", raw_uri, validated_uri
        if errors_all:
            run.error_details = {"validation_errors": errors_all, "partial": True}
        run.completed_at = datetime.now(UTC)
        run.metrics = {"attempts": len(attempts), "components": n_comp, "connections": n_conn, "tiles": len(crops),
                       "tiles_ok": len(results), "latency_s": sum(a.get("latency_s") or 0 for a in attempts)}
    stats.update({"components": n_comp, "connections": n_conn, "edges": n_edges})
    return stats


# ---------------------------------------------------------------------------------------------- confirmation
CONFIRM_PROMPT = "cross_model_confirmation"
CONFIRM_COUNTS = {"confirmed": 0, "rejected": 0, "unjudged": 0}


def setup_confirmation(cfg: dict, prof: dict) -> str | None:
    """Puts the verifier client into cfg when profile cross_model_confirmation.extraction is on and the verifier
    provider is active with vision. Returns a note for the stage message when it is on but unusable."""
    xc = prof.get("cross_model_confirmation") or {}
    cfg["verifier"] = None
    if not xc.get("extraction"):
        return None
    key = xc.get("provider_key") or "verifier_llm"
    vp = get_provider(key)
    if vp is None:
        return f"cross-model confirmation skipped: provider {key!r} is not enabled"
    if not vp.supports_vision:
        return f"cross-model confirmation skipped: provider {key!r} has no vision support"
    cfg.update(verifier=get_chat_client(vp), verifier_key=vp.provider_key, verifier_model=vp.model_name)
    return None


def _scaled(b: dict | None, scale: int) -> list[int] | None:
    if not b:
        return None
    return [round(max(0.0, min(1.0, float(b[k]))) * scale) for k in ("x0", "y0", "x1", "y1")]


def confirm_diagram(cfg: dict, merged: dict, png: bytes, base_vars: dict, label: str | None, run_id) -> dict:
    """Second-model check of the merged extraction on the same crop. Annotates merged components / connections
    with `_verification` {verdict, reason, model} (confirmed | rejected); items it cannot judge (or a failed call)
    stay unannotated. Returns counts + the raw call for the run's attempts log. Never raises."""
    p = cfg["p"]
    scale = int(p.get("bbox_scale", 1000))
    comps = [{"id": str(c.get("id")), "type": c.get("type"), "tag": c.get("tag"), "label": c.get("label"),
              "bbox": _scaled(c.get("crop_bbox"), scale)} for c in merged["components"]]
    conns = [{"index": i, "source_id": c.get("source_id"), "target_id": c.get("target_id"),
              "relationship_type": c.get("relationship_type"), "line_label": c.get("line_label")}
             for i, c in enumerate(merged["connections"])]
    info: dict = {**CONFIRM_COUNTS, "unjudged": len(comps) + len(conns), "model": cfg.get("verifier_model")}
    prompt = get_prompt(CONFIRM_PROMPT, {**base_vars, "region_label": label or base_vars.get("region_type"),
                                         "components": json.dumps(comps, ensure_ascii=False),
                                         "connections": json.dumps(conns, ensure_ascii=False)})
    if prompt is None:
        info["error"] = f"prompt {CONFIRM_PROMPT!r} not configured"
        return info
    with session_scope() as s:
        s.add(PromptExecutionRecord(extraction_run_id=run_id, prompt_template_id=uuid.UUID(prompt.template_id),
                                    prompt_version=prompt.version, rendered_prompt_hash=prompt.rendered_hash,
                                    input_variables_snapshot={"purpose": CONFIRM_PROMPT, "components": len(comps),
                                                              "connections": len(conns)}))
    messages = [{"role": "system", "content": prompt.system_prompt},
                {"role": "user", "content": [{"type": "text", "text": prompt.user_prompt}, image_part(png)]}]
    try:
        res = cfg["verifier"].chat(messages, json_schema=prompt.output_schema, schema_name=CONFIRM_PROMPT)
    except Exception as e:  # noqa: BLE001 - the extraction stands when the verifier is unreachable
        info["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        return info
    info.update(content=res.content, latency_s=res.latency_s, model=res.model or cfg.get("verifier_model"))
    errors = validate(res.parsed, prompt.output_schema)
    if errors:
        info["error"] = "invalid verifier output: " + "; ".join(errors[:5])
        return info
    model = info["model"]
    by_id = {str(c.get("id")): c for c in merged["components"]}
    judged = 0
    for v in res.parsed.get("components") or []:
        c = by_id.get(str(v.get("id")))
        if c is not None and v.get("verdict") in ("confirmed", "rejected") and "_verification" not in c:
            c["_verification"] = {"verdict": v["verdict"], "reason": v.get("reason"), "model": model}
            info[v["verdict"]] += 1
            judged += 1
    for v in res.parsed.get("connections") or []:
        i = v.get("index")
        if isinstance(i, int) and 0 <= i < len(merged["connections"]) and v.get("verdict") in ("confirmed", "rejected") \
                and "_verification" not in merged["connections"][i]:
            merged["connections"][i]["_verification"] = {"verdict": v["verdict"], "reason": v.get("reason"),
                                                         "model": model}
            info[v["verdict"]] += 1
            judged += 1
    info["unjudged"] = len(comps) + len(conns) - judged
    return info


def verdict_attrs(item: dict) -> dict:
    """attributes recorded on objects / entities / edges for a verifier verdict."""
    v = item.get("_verification") or {}
    if v.get("verdict") == "confirmed":
        return {"confirmed_by": v.get("model") or "verifier"}
    if v.get("verdict") == "rejected":
        return {"rejected_by": v.get("model") or "verifier", "rejection_reason": v.get("reason")}
    return {}


def edge_verdict(c: dict, uncertain: bool, src_name: str, tgt_name: str) -> tuple[str, str | None, str]:
    """(tier, status, review summary) of a CONNECTED_TO edge given the verifier verdict."""
    v = c.get("_verification") or {}
    if v.get("verdict") == "confirmed":
        return "INFERRED", "candidate" if uncertain else "confirmed", ""
    if v.get("verdict") == "rejected":
        return "AMBIGUOUS", "needs_review", (f"cross-model confirmation rejected connection {src_name} -> "
                                             f"{tgt_name}: {v.get('reason') or 'no line between them'}")
    return ("AMBIGUOUS" if uncertain else "INFERRED"), None, f"uncertain connection {src_name} -> {tgt_name}"


# ---------------------------------------------------------------------------------------------- tiles
def _iou(a: dict, b: dict) -> float:
    ix = max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]))
    iy = max(0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))
    inter = ix * iy
    u = area_frac(a) + area_frac(b) - inter
    return inter / u if u > 0 else 0.0


def _touch(a: dict, b: dict) -> bool:
    return a["x0"] <= b["x1"] and b["x0"] <= a["x1"] and a["y0"] <= b["y1"] and b["y0"] <= a["y1"]


def merge_tiles(results: list[tuple], region_bn: dict, scale: int, p: dict) -> dict:
    """Tile outputs -> one diagram: component boxes mapped tile -> page (exact), components seen in two
    overlapping tiles merged (equal tag + IoU / touching; untagged: equal type + IoU), connections remapped."""
    single = len(results) == 1
    comps: list[dict] = []
    for ti, tbn, px, data in results:
        for k, c in enumerate(data.get("components") or []):
            cid = str(c.get("id") or f"c{k + 1}")
            inner = inner_bbox(c.get("bbox"), scale, *px)
            comps.append({**c, "_key": cid if single else f"t{ti}:{cid}", "_tile": ti, "_cid": cid,
                          "_page": to_page(tbn, inner), "_inner_tile": inner})
    parent = list(range(len(comps)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    if not single:
        thr, thr_u = float(p.get("merge_iou", 0.3)), float(p.get("merge_iou_untagged", 0.5))
        for i in range(len(comps)):
            for j in range(i + 1, len(comps)):
                a, b = comps[i], comps[j]
                if a["_tile"] == b["_tile"] or not a["_page"] or not b["_page"]:
                    continue
                ta, tb = _ident(a.get("tag")), _ident(b.get("tag"))
                same = (ta and ta == tb and (_iou(a["_page"], b["_page"]) >= thr or _touch(a["_page"], b["_page"]))) \
                    or (not ta and not tb and _slug(a.get("type")) == _slug(b.get("type"))
                        and _iou(a["_page"], b["_page"]) >= thr_u)
                if same:
                    parent[find(j)] = find(i)
    groups: dict[int, list[dict]] = {}
    for i, c in enumerate(comps):
        groups.setdefault(find(i), []).append(c)
    out_comps, key_of = [], {}
    w, h = region_bn["x1"] - region_bn["x0"], region_bn["y1"] - region_bn["y0"]
    for g in sorted(groups.values(), key=lambda g: (g[0]["_tile"], comps.index(g[0]))):
        rep = max(g, key=lambda c: float(c.get("confidence") or 0))
        boxes = [c["_page"] for c in g if c["_page"]]
        pb = union(boxes) if boxes else None
        crop_bb = None
        if pb:
            crop_bb = {"x0": (pb["x0"] - region_bn["x0"]) / w, "y0": (pb["y0"] - region_bn["y0"]) / h,
                       "x1": (pb["x1"] - region_bn["x0"]) / w, "y1": (pb["y1"] - region_bn["y0"]) / h}
            crop_bb = {k: round(max(0.0, min(1.0, v)), 5) for k, v in crop_bb.items()}
        if single:
            crop_bb = rep["_inner_tile"]
        key = g[0]["_key"]
        for c in g:
            key_of[(c["_tile"], c["_cid"])] = key
        out_comps.append({**{k: v for k, v in rep.items() if not k.startswith("_")}, "id": key,
                          "page_bbox": {k: round(v, 5) for k, v in pb.items()} if pb else None, "crop_bbox": crop_bb,
                          "tiles": sorted({c["_tile"] for c in g}),
                          "confidence": max(float(c.get("confidence") or 0) for c in g)})
    conns: dict[tuple, dict] = {}
    for ti, tbn, px, data in results:
        for c in data.get("connections") or []:
            s_ = key_of.get((ti, str(c.get("source_id"))))
            t_ = key_of.get((ti, str(c.get("target_id"))))
            if not s_ or not t_ or s_ == t_:
                continue  # never invent: dangling ids are dropped
            k = (s_, t_, str(c.get("relationship_type")), c.get("direction"))
            pb = to_page(tbn, inner_bbox(c.get("bbox"), scale, *px))
            prev = conns.get(k)
            if prev is None or float(c.get("confidence") or 0) > float(prev.get("confidence") or 0):
                conns[k] = {**c, "source_id": s_, "target_id": t_, "page_bbox": pb, "tile": ti}
    first = results[0][3]
    unc = []
    for _ti, _b, _px, d in results:
        unc += [u for u in d.get("uncertainties") or [] if u not in unc]
    return {"diagram_type": first.get("diagram_type"), "diagram_type_confidence": first.get("diagram_type_confidence"),
            "summary": " ".join(dict.fromkeys(d.get("summary") or "" for _t, _b, _p, d in results)).strip(),
            "uncertainties": unc, "components": out_comps, "connections": list(conns.values()),
            "tiles": len(results)}


# ---------------------------------------------------------------------------------------------- persist
def persist_diagram(s, page: Page, cfg: dict, data: dict, *, region_id, run_id, crop_bn: dict, crop_uri: str,
                    label: str | None, cand: dict) -> tuple[int, int, int]:
    p = cfg["p"]
    vid = page.document_version_id
    base = {"document_id": page.document_id, "document_version_id": vid, "page_id": page.id, "region_id": region_id,
            "toc_node_id": page.toc_node_id}
    meta = {"stage": STAGE, "run_id": str(run_id)}
    summary = InformationObject(
        id=stable_id("object", region_id, "diagram_summary"), **base, object_type="diagram_summary",
        object_subtype=_slug(data.get("diagram_type")) or None,
        title=f"{label or 'Diagram'} ({data.get('diagram_type') or 'diagram'})", content_text=data.get("summary"),
        normalized_text=norm_space(data.get("summary") or "").lower() or None,
        structured_content={"diagram_type": data.get("diagram_type"),
                            "diagram_type_confidence": data.get("diagram_type_confidence"),
                            "uncertainties": data.get("uncertainties") or [],
                            "n_components": len(data.get("components") or []),
                            "n_connections": len(data.get("connections") or []), "tiles": data.get("tiles", 1)},
        bbox_normalized=crop_bn, extraction_method="vlm", extraction_run_id=run_id,
        confidence=data.get("diagram_type_confidence"), evidence_completeness="partial", metadata_=meta)
    s.add(summary)
    s.flush()
    s.add(ObjectEvidence(id=stable_id("evidence", summary.id, "crop"), information_object_id=summary.id,
                         document_id=page.document_id, document_version_id=vid,
                         page_id=page.id, region_id=region_id, evidence_type="crop", bbox_normalized=crop_bn,
                         source_crop_uri=crop_uri, source_asset_uri=page.image_uri, extraction_method="vlm",
                         confidence=data.get("diagram_type_confidence"), metadata_=meta))
    n_edges = 0
    add_edge(s, version_id=vid, rel_type="CROPPED_FROM", src=("region", region_id), tgt=("region", cand["id"]),
             stage=STAGE, method="deterministic", page_id=page.id, run_id=run_id,
             attributes={"source_region_type": cand["region_type"], "tiles": data.get("tiles", 1)},
             evidence=EdgeEvidence(page_id=page.id, region_id=region_id, evidence_type="crop", bbox=crop_bn,
                                   crop_uri=crop_uri, text=label, rule=f"vlm_routing:{cand.get('route_rule')}"))
    n_edges += 1
    in_view = cand["region_type"] == "view"
    comp_ent: dict[str, tuple[Entity, dict | None, InformationObject]] = {}
    n_comp = 0
    for c in data.get("components") or []:
        cid = str(c.get("id") or f"c{n_comp + 1}")
        pb = c.get("page_bbox")
        inner = c.get("crop_bbox")
        ctype = _slug(c.get("type"))
        etype = ctype if ctype in cfg["entity_types"] else "unknown"
        tag = norm_space(c.get("tag") or "") or None
        conf = max(0.0, min(1.0, float(c.get("confidence") or 0)))
        obj = InformationObject(
            id=stable_id("object", region_id, "diagram_component", cid, n_comp), **base, parent_object_id=summary.id,
            object_type="diagram_component",
            object_subtype=etype, title=tag or c.get("label") or etype,
            content_text=" ".join(x for x in (tag, c.get("label"), etype) if x),
            normalized_text=norm_space(" ".join(x for x in (tag, c.get("label")) if x)).lower() or None,
            structured_content={"component_id": cid, "type": c.get("type"), "entity_type": etype, "tag": tag,
                                "tag_normalized": _ident(tag), "label": c.get("label"),
                                "attributes": c.get("attributes") or [], "evidence_mode": c.get("evidence"),
                                "notes": c.get("notes"), "crop_bbox": inner, "bbox": pb,
                                **({"tiles": c["tiles"]} if len(c.get("tiles") or []) > 1 else {}),
                                **verdict_attrs(c)},
            bbox_normalized=pb, extraction_method="vlm", extraction_run_id=run_id, confidence=conf,
            evidence_completeness="complete" if pb else "partial", metadata_=meta)
        s.add(obj)
        s.flush()
        s.add(ObjectEvidence(id=stable_id("evidence", obj.id, "vlm_claim"), information_object_id=obj.id,
                             document_id=page.document_id, document_version_id=vid,
                             page_id=page.id, region_id=region_id, evidence_type="vlm_claim", bbox_normalized=pb,
                             source_text=tag or c.get("label"), source_crop_uri=crop_uri,
                             source_asset_uri=page.image_uri, extraction_method="vlm", confidence=conf,
                             metadata_={**meta, "evidence_mode": c.get("evidence"), "crop_bbox": inner}))
        ent = Entity(id=stable_id("entity_candidate", obj.id), document_version_id=vid, entity_type=etype,
                     entity_subtype=ctype if etype == "unknown" else None,
                     canonical_name=tag or c.get("label") or etype, canonical_identifier=_ident(tag),
                     description=c.get("label"), resolution_status="candidate", occurrence_count=1,
                     attributes={"attributes": c.get("attributes") or [], "evidence_mode": c.get("evidence")},
                     metadata_={**meta, "page_id": str(page.id), "region_id": str(region_id), "component_id": cid,
                                "information_object_id": str(obj.id), "source": "vlm"})
        s.add(ent)
        s.flush()
        s.add(ObjectEntity(information_object_id=obj.id, entity_id=ent.id, association_type="depicts", confidence=conf))
        verdict = (c.get("_verification") or {}).get("verdict")
        if verdict == "confirmed":
            ent.attributes = {**ent.attributes, **verdict_attrs(c)}
        if in_view:
            rejected = verdict == "rejected"
            add_edge(s, version_id=vid, rel_type="IN_VIEW", src=("object", obj.id), tgt=("region", cand["id"]),
                     stage=STAGE, method="vlm" if rejected else "deterministic",
                     tier="AMBIGUOUS" if rejected else None, confidence=conf if rejected else None,
                     page_id=page.id, run_id=run_id,
                     attributes={"source": "vlm", "component_id": cid, **verdict_attrs(c)},
                     evidence=EdgeEvidence(page_id=page.id, region_id=region_id, evidence_type="vlm_claim", bbox=pb,
                                           text=tag or c.get("label"), crop_uri=crop_uri, rule="vlm:crop_of_view"),
                     review_summary=f"cross-model confirmation rejected component {tag or c.get('label') or etype}: "
                                    f"{(c.get('_verification') or {}).get('reason') or 'not visible'}"
                     if rejected else None)
            n_edges += 1
        if verdict == "rejected":
            add_review_item(s, version_id=vid, issue_type="cross_model_rejected", target_kind="object",
                            target_id=obj.id, stage=STAGE, page_id=page.id, severity="medium",
                            summary=f"the confirmation model rejected component {tag or c.get('label') or etype}",
                            details=verdict_attrs(c))
        comp_ent[cid] = (ent, pb, obj)
        n_comp += 1
    n_conn = 0
    min_conf = float(p.get("connection_min_confidence", 0.5))
    amb_modes = set(p.get("connection_ambiguous_evidence") or ["inferred"])
    for c in data.get("connections") or []:
        src, tgt = comp_ent.get(str(c.get("source_id"))), comp_ent.get(str(c.get("target_id")))
        if not src or not tgt or src[0].id == tgt[0].id:
            continue
        rtype = re.sub(r"[^A-Z_]", "", str(c.get("relationship_type") or "").upper().replace(" ", "_"))
        orig = rtype
        if rtype not in cfg["rel_tax"]:
            rtype = "ASSOCIATED_WITH"
        direction = c.get("direction") or "unknown"
        if direction == "reverse":
            src, tgt = tgt, src
        tax = cfg["rel_tax"].get(rtype, {})
        conf = max(0.0, min(1.0, float(c.get("confidence") or 0)))
        pb = c.get("page_bbox") or union([src[1], tgt[1]])
        conn = InformationObject(
            id=stable_id("object", region_id, "connection", c.get("source_id"), c.get("target_id"), n_conn), **base,
            parent_object_id=summary.id, object_type="connection", object_subtype=rtype,
            title=f"{src[0].canonical_name} {rtype} {tgt[0].canonical_name}",
            content_text=" ".join(x for x in (src[0].canonical_name, rtype.replace("_", " ").lower(),
                                              tgt[0].canonical_name, c.get("line_label")) if x),
            structured_content={"source_id": c.get("source_id"), "target_id": c.get("target_id"),
                                "relationship_type": rtype, "original_type": orig, "direction": direction,
                                "line_label": c.get("line_label"), "evidence_mode": c.get("evidence")},
            bbox_normalized=pb, extraction_method="vlm", extraction_run_id=run_id, confidence=conf,
            evidence_completeness="complete" if pb else "partial", metadata_=meta)
        s.add(conn)
        s.flush()
        rel = Relationship(id=stable_id("relationship", conn.id), source_entity_id=src[0].id, target_entity_id=tgt[0].id,
                           relationship_type=rtype, relationship_direction=tax.get("direction", "directed"),
                           attributes={"stage": STAGE, "direction": direction, "original_type": orig,
                                       "line_label": c.get("line_label"), "evidence_mode": c.get("evidence")},
                           source_information_object_id=conn.id, document_id=page.document_id,
                           document_version_id=vid, page_id=page.id, region_id=region_id, extraction_method="vlm",
                           extraction_run_id=run_id, confidence=conf, verification_status="unverified")
        s.add(rel)
        s.flush()
        s.add(RelationshipEvidence(id=stable_id("relationship_evidence", rel.id), relationship_id=rel.id,
                                   page_id=page.id, region_id=region_id,
                                   evidence_type="vlm_claim", bbox_normalized=pb, source_crop_uri=crop_uri,
                                   source_asset_uri=page.image_uri, source_text=c.get("line_label"),
                                   confidence=conf, metadata_={**meta, "evidence_mode": c.get("evidence")}))
        uncertain = (c.get("evidence") in amb_modes or conf < min_conf
                     or any(str(c.get("source_id")) in u and str(c.get("target_id")) in u
                            for u in data.get("uncertainties") or []))
        tier, status, why = edge_verdict(c, uncertain, src[0].canonical_name, tgt[0].canonical_name)
        if verdict_attrs(c):
            conn.structured_content = {**conn.structured_content, **verdict_attrs(c)}
            rel.attributes = {**rel.attributes, **verdict_attrs(c)}
        add_edge(s, version_id=vid, rel_type="CONNECTED_TO", src=("object", src[2].id), tgt=("object", tgt[2].id),
                 stage=STAGE, method="vlm", tier=tier, confidence=conf, status=status,
                 qualifier=rtype, page_id=page.id, run_id=run_id,
                 attributes={"relationship_type": rtype, "original_type": orig, "direction": direction,
                             "line_label": c.get("line_label"), "evidence_mode": c.get("evidence"),
                             "connection_object_id": str(conn.id), **verdict_attrs(c)},
                 evidence=EdgeEvidence(page_id=page.id, region_id=region_id, evidence_type="vlm_claim", bbox=pb,
                                       text=c.get("line_label"), crop_uri=crop_uri, rule="vlm:connection"),
                 review_summary=why)
        n_edges += 1
        n_conn += 1
    return n_comp, n_conn, n_edges


# ---------------------------------------------------------------------------------------------- legend
def _words(s: str | None) -> str:
    return " " + re.sub(r"[^A-Z0-9]+", " ", (s or "").upper()).strip() + " "


def bind_legend(s, page: Page, cfg: dict) -> int:
    """Legend entries of this sheet (and of legend sheets in the TOC) -> components of the matching type."""
    p = cfg["p"]
    lm = p.get("legend_match") or {}
    lc = p.get("legend_confidence") or {}
    min_len = int(lm.get("min_len", 3))
    pids = {page.id} | set(cfg.get("legend_pages") or set())
    entries = list(s.scalars(select(InformationObject).where(
        InformationObject.document_version_id == page.document_version_id,
        InformationObject.object_type == "legend_entry", InformationObject.page_id.in_(pids))
        .order_by(InformationObject.page_id, InformationObject.id)))
    if not entries:
        return 0
    comps = list(s.scalars(select(InformationObject).where(
        InformationObject.page_id == page.id, InformationObject.object_type == "diagram_component",
        InformationObject.metadata_["stage"].astext == STAGE).order_by(InformationObject.id)))
    n = 0
    for e in entries:
        text = _words(e.content_text or e.title)
        first = text.split()[0] if text.strip() else ""
        for c in comps:
            sc = c.structured_content or {}
            how = None
            typ = _words((sc.get("type") or "").replace("_", " "))
            lab = _words(sc.get("label"))
            tag = sc.get("tag_normalized") or ""
            prefix = re.match(r"^(?:\d+-)?([A-Z]+)-", tag)
            if lm.get("type_phrase", True) and len(typ.strip()) >= min_len and sc.get("entity_type") != "unknown" \
                    and typ in text:
                how = "type_phrase"
            elif lm.get("label_phrase", True) and len(lab.strip()) >= min_len and lab in text:
                how = "label_phrase"
            elif lm.get("tag_prefix", True) and prefix and len(first) >= 2 and prefix.group(1) == first:
                how = "tag_prefix"
            if how is None:
                continue
            add_edge(s, version_id=page.document_version_id, rel_type="EXPLAINS_SYMBOL_TYPE", src=("object", e.id),
                     tgt=("object", c.id), stage=STAGE, method="deterministic", tier="INFERRED",
                     confidence=float(lc.get(how, 0.65)), page_id=page.id,
                     attributes={"match": how, "legend_page_id": str(e.page_id),
                                 "same_sheet": e.page_id == page.id, "component_type": sc.get("type")},
                     evidence=EdgeEvidence(page_id=e.page_id, evidence_type="rule", bbox=e.bbox_normalized,
                                           text=e.content_text, rule=f"vlm_routing:legend_{how}"))
            n += 1
    return n
