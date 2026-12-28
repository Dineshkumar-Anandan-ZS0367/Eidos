"""Ingest stages: register_pages (10), render (20), triage (30).

Work per page runs in a spawned process pool (each worker opens the PDF itself); results are persisted in
batches (pages upserted / bulk-updated, page_assets upserted, one processing_jobs row per page outcome).
A failing page is recorded (job status "failed", page.stage_status[stage] = "failed") and never stops the
stage. All thresholds / vocabularies / regexes come from the registry (see config/seed/ingest/ingest.yaml).
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from eidos.db.models import Document
from eidos.ingest import workers
from eidos.ingest.boilerplate import find_boilerplate
from eidos.ingest.config import IngestConfig, load_config
from eidos.ingest.persist import (
    insert_jobs,
    update_pages,
    upsert_assets,
    upsert_pages,
)
from eidos.ingest.pool import run_chunks
from eidos.ingest.register import count_pages
from eidos.pipeline.stages import StageContext, StageResult, stage
from eidos.registry.rules import evaluate_first
from eidos.storage import keys

log = logging.getLogger("eidos.ingest.stages")


# ----------------------------------------------------------------------------------------------- helpers
def _source(ctx: StageContext) -> tuple[Path, IngestConfig, dict]:
    with ctx.session() as s:
        v = ctx.version(s)
        if v is None:
            raise ValueError(f"document version {ctx.document_version_id} not found")
        cfg = load_config(s, v.id)
        info = {"document_id": v.document_id, "page_offset": v.page_offset or 0,
                "metadata": dict(v.metadata_ or {})}
        src = ctx.storage.local_path(v.source_uri)
    if not src.exists():
        raise FileNotFoundError(f"source PDF missing from storage: {src}")
    return src, cfg, info


def _pool(ctx: StageContext, cfg: IngestConfig, fn, src: Path, items: list[dict], args: tuple) -> list[dict]:
    res = run_chunks(fn, str(src), items, workers=int(ctx.workers or 1), chunk=int(cfg.triage["chunk_pages"]),
                     inline_max=int(cfg.triage["inline_max_pages"]), args=args)
    out = sorted(res, key=lambda r: r["page_number"])
    workers.close_cached(str(src))
    return out


def size_class(cfg: IngestConfig, w: float, h: float) -> str | None:
    if not w or not h:
        return None
    hit = evaluate_first(cfg.size_class_rules, {"long_pt": max(w, h), "short_pt": min(w, h),
                                                "width_pt": w, "height_pt": h})
    return (hit or {}).get("size_class")


def _orientation(w: float, h: float) -> str | None:
    if not w or not h:
        return None
    return "landscape" if w > h * 1.02 else ("portrait" if h > w * 1.02 else "square")


def _merge_status(old: dict | None, stage_name: str, ok: bool) -> dict:
    return {**(old or {}), stage_name: "done" if ok else "failed"}


def _pikepdf_geometry(src: Path, failed: list[dict]) -> None:
    """Fallback page geometry (displayed size + rotation) for pages PyMuPDF could not load."""
    try:
        import pikepdf
    except ImportError:  # pragma: no cover
        return
    try:
        pdf = pikepdf.open(src)
    except Exception as e:  # noqa: BLE001
        log.warning("pikepdf cannot open %s: %r", src, e)
        return
    with pdf:
        for r in failed:
            try:
                pg = pdf.pages[r["index"]]
                box = [float(x) for x in (pg.cropbox if "/CropBox" in pg.obj else pg.mediabox)]
                rot, node = 0, pg.obj
                for _ in range(64):  # /Rotate is inheritable through the page tree
                    if node is None:
                        break
                    if "/Rotate" in node:
                        rot = int(node["/Rotate"]) % 360
                        break
                    node = node.get("/Parent")
                w, h = abs(box[2] - box[0]), abs(box[3] - box[1])
                if rot in (90, 270):
                    w, h = h, w
                r.update(width=round(w, 3), height=round(h, 3), rotation=rot, geometry_from="pikepdf")
            except Exception as e:  # noqa: BLE001
                r["geometry_error"] = repr(e)


def choose_pack_stamp(results: list[dict], min_share: float) -> tuple[int | None, dict]:
    """The pack stamp family = the stamp total shared by most stamped pages (e.g. 'Page X of 10705'),
    as opposed to per-document stamps ('Page 3 of 14') printed on the same pages."""
    per_page_totals = Counter()
    stamped = 0
    for r in results:
        totals = {c["total"] for c in r.get("stamps") or () if 0 < c["n"] <= c["total"]}
        if totals:
            stamped += 1
            per_page_totals.update(totals)
    if not stamped:
        return None, {"stamped_pages": 0}
    total, cnt = per_page_totals.most_common(1)[0]
    stats = {"stamped_pages": stamped, "pack_total": total, "pages_with_pack_total": cnt,
             "share": round(cnt / stamped, 3), "totals_seen": dict(per_page_totals.most_common(5))}
    return (total if cnt / stamped >= min_share else None), stats


def choose_printed_label(cands: list[dict], pack_stamp: dict | None, pack_total: int | None) -> dict | None:
    """The document's own page / sheet label: the first candidate (rule priority, then text order) that is not
    the pack stamp. Never the pack stamp itself: same number with the pack total is the pack's counter."""
    for c in cands:
        if c.get("kind") == "page" and pack_total is not None and c.get("total") == pack_total:
            continue  # the pack stamp family ('Page X of 10705'), kept in pack_page_number
        if pack_stamp is not None and c.get("n") == pack_stamp.get("n") and c.get("total") == pack_stamp.get("total"):
            continue
        return {"label": c["label"], "n": c["n"], "total": c.get("total"), "kind": c.get("kind"),
                "text": c.get("text"), "rule": c.get("rule"), "method": f"rules:printed_label/{c.get('rule')}"}
    return None


# ======================================================================================================
# 10 register_pages
# ======================================================================================================
@stage("register_pages", order=10, label="Preparing pages")
def register_pages(ctx: StageContext) -> StageResult:
    t0, started = time.time(), datetime.now(UTC)
    src, cfg, info = _source(ctx)
    n_pages, opener = count_pages(src)
    targets = [p for p in (ctx.page_numbers or range(1, n_pages + 1)) if 1 <= p <= n_pages]
    items = [{"index": p - 1, "page_number": p} for p in targets]
    results = _pool(ctx, cfg, workers.register_chunk, src, items, (cfg.stamp_rules, cfg.label_rules))

    failed = [r for r in results if not r["ok"]]
    if failed:
        _pikepdf_geometry(src, failed)

    pack_total, stamp_stats = choose_pack_stamp(results, float(cfg.triage["stamp_min_page_share"]))
    offsets = Counter()
    chosen: dict[int, dict] = {}
    for r in results:
        cands = [c for c in r.get("stamps") or () if c["total"] == pack_total and 0 < c["n"] <= c["total"]]
        if pack_total is not None and cands:
            chosen[r["page_number"]] = cands[0]
            offsets[cands[0]["n"] - r["page_number"]] += 1
    inferred_offset = None
    if offsets:
        off, cnt = offsets.most_common(1)[0]
        if cnt / max(1, len(chosen)) >= float(cfg.triage["stamp_min_page_share"]):
            inferred_offset = off
    stamp_stats["inferred_offset"] = inferred_offset
    page_offset = int(info["page_offset"])

    rows = []
    for r in results:
        pn = r["page_number"]
        w, h = float(r.get("width") or 0.0), float(r.get("height") or 0.0)
        st = chosen.get(pn)
        if st is not None:
            pack, src_kind = st["n"], "stamp"
        elif page_offset:
            pack, src_kind = page_offset + pn, "page_offset"
        elif inferred_offset is not None:
            pack, src_kind = inferred_offset + pn, "inferred_offset"
        else:
            pack, src_kind = pn, "page_number"
        tri = {"size_class": size_class(cfg, w, h), "orientation": _orientation(w, h),
               "stamp": ({"n": st["n"], "total": st["total"], "text": st["text"], "rule": st["rule"]}
                         if st else None),
               "pack_page_source": src_kind}
        others = [c for c in r.get("stamps") or () if c is not st]
        if others:
            tri["other_stamps"] = others[:10]
        lab = choose_printed_label(r.get("labels") or [], st, pack_total)
        tri["printed_label"] = lab
        if not r["ok"]:
            tri["load_error"] = r.get("error")
            if r.get("geometry_from"):
                tri["geometry_from"] = r["geometry_from"]
        rows.append({
            "document_version_id": ctx.document_version_id, "document_id": info["document_id"],
            "page_number": pn, "pdf_page_index": r["index"], "pack_page_number": pack,
            "printed_label": lab["label"] if lab else None, "width": w, "height": h, "rotation": int(r.get("rotation") or 0),
            "processing_status": "registered" if r["ok"] else "load_failed",
            "triage": tri, "stage_status": {"register_pages": "done" if r["ok"] else "failed"},
        })

    with ctx.session() as s:
        ids = upsert_pages(s, rows)
        insert_jobs(s, document_id=info["document_id"], version_id=ctx.document_version_id,
                    stage="register_pages", results=results, page_ids=ids, started=started)
        v = ctx.version(s)
        v.metadata_ = {**(v.metadata_ or {}), "page_count": n_pages, "opened_with": opener,
                       "stamp": stamp_stats}
        d = s.get(Document, info["document_id"])
        if d is not None:
            d.total_pages = n_pages

    by_size = Counter(r["triage"]["size_class"] for r in rows)
    ok = [r for r in results if r["ok"]]
    counts = {"pages": len(rows), "pages_ok": len(ok), "pages_failed": len(failed), "page_count": n_pages,
              "stamped": len(chosen), "pack_total": pack_total, "by_size": dict(by_size),
              "printed_labels": sum(1 for r in rows if r["printed_label"]),
              "seconds": round(time.time() - t0, 2)}
    return StageResult(ok=bool(ok) or not rows, counts=counts,
                       failed_pages=[r["page_number"] for r in failed],
                       message="" if ok or not rows else "no page could be loaded")


# ======================================================================================================
# 20 render
# ======================================================================================================
@stage("render", order=20, label="Preparing pages")
def render(ctx: StageContext) -> StageResult:
    t0, started = time.time(), datetime.now(UTC)
    src, cfg, info = _source(ctx)
    k = keys(ctx.document_version_id)
    pages = ctx.pages()
    items, skipped = [], 0
    for p in pages:
        if (not ctx.force and p.image_uri and p.thumb_uri and ctx.storage.exists(p.image_uri)
                and ctx.storage.exists(p.thumb_uri)):
            skipped += 1
            continue
        dpi = workers.render_dpi(max(p.width, p.height), p.width, p.height, cfg.render)
        items.append({"index": p.pdf_page_index, "page_number": p.page_number, "dpi": dpi,
                      "thumb_px": int(cfg.render["thumb_px"]),
                      "render_key": k["page_render"].format(page=p.page_number),
                      "thumb_key": k["page_thumb"].format(page=p.page_number)})
    results = _pool(ctx, cfg, workers.render_chunk, src, items, (str(ctx.storage.root),))
    by_num = {p.page_number: p for p in pages}
    upd, assets = [], []
    for r in results:
        p = by_num[r["page_number"]]
        if r["ok"]:
            upd.append({"id": p.id, "image_uri": r["render_uri"], "thumb_uri": r["thumb_uri"], "dpi": r["dpi"],
                        "processing_status": "rendered",
                        "stage_status": _merge_status(p.stage_status, "render", True)})
            base = {"rotation": r["rotation"], "page_w_pt": r["page_w"], "page_h_pt": r["page_h"]}
            for typ, uri, w, h, dpi in (("render", r["render_uri"], r["width"], r["height"], r["dpi"]),
                                        ("thumb", r["thumb_uri"], r["thumb_w"], r["thumb_h"], None)):
                sx, sy = w / max(r["page_w"], 1e-9), h / max(r["page_h"], 1e-9)
                assets.append({"page_id": p.id, "asset_type": typ, "storage_uri": uri, "mime_type": "image/png",
                               "width": w, "height": h, "dpi": dpi if dpi else round(72 * sx),
                               "transformation_metadata": {"scale_x": round(sx, 6), "scale_y": round(sy, 6),
                                                           **base}})
        else:
            upd.append({"id": p.id, "processing_status": "render_failed",
                        "stage_status": _merge_status(p.stage_status, "render", False)})
    with ctx.session() as s:
        update_pages(s, upd)
        upsert_assets(s, assets)
        insert_jobs(s, document_id=info["document_id"], version_id=ctx.document_version_id, stage="render",
                    results=results, page_ids={p.page_number: p.id for p in pages}, started=started)
    failed = [r["page_number"] for r in results if not r["ok"]]
    n_ok = len(results) - len(failed)
    counts = {"pages": len(pages), "pages_ok": n_ok, "pages_failed": len(failed), "skipped": skipped,
              "dpi": dict(Counter(r["dpi"] for r in results if r["ok"])), "seconds": round(time.time() - t0, 2)}
    return StageResult(ok=n_ok > 0 or not items, counts=counts, failed_pages=failed,
                       message="" if n_ok or not items else "no page could be rendered")


# ======================================================================================================
# 30 triage
# ======================================================================================================
def text_layer_of(m: dict, params: dict) -> str:
    chars = m["text_chars"]
    if chars == 0:
        return "none"
    if m["scan_like"]:
        return "ocr_existing"
    if chars < int(params["good_text_min_chars"]):
        return "none"
    if m["garbled_ratio"] > float(params["garbled_ratio_max"]):
        return "poor"
    return "good"


def _jsonsafe(s: str | None) -> str | None:
    return s.replace("\x00", "") if s else s


@stage("triage", order=30, label="Preparing pages")
def triage(ctx: StageContext) -> StageResult:
    t0, started = time.time(), datetime.now(UTC)
    src, cfg, info = _source(ctx)
    params = cfg.triage
    k = keys(ctx.document_version_id)
    pages = ctx.pages()
    by_num = {p.page_number: p for p in pages}
    items = [{"index": p.pdf_page_index, "page_number": p.page_number,
              "words_key": k["page_words"].format(page=p.page_number)} for p in pages]
    results = _pool(ctx, cfg, workers.triage_chunk, src, items, (str(ctx.storage.root), params))
    ok_res = [r for r in results if r["ok"]]

    # ---- boilerplate pass (repeated normalised lines in a sliding window of pages) --------------------
    bp = find_boilerplate([(r["page_number"], set(r["line_keys"])) for r in ok_res],
                          window=int(params["boilerplate_window_pages"]),
                          min_share=float(params["boilerplate_min_page_share"]),
                          min_pages=int(params["boilerplate_min_pages"]))
    toc_window = cfg.toc.get("max_toc_scan_pages")

    upd, assets = [], []
    by_family, by_layer = Counter(), Counter()
    scanned = bp_lines_total = 0
    for r in results:
        p = by_num[r["page_number"]]
        if not r["ok"]:
            upd.append({"id": p.id, "processing_status": "triage_failed",
                        "stage_status": _merge_status(p.stage_status, "triage", False),
                        "triage": {**(p.triage or {}), "triage_error": r.get("error")}})
            continue
        m = r["metrics"]
        bkeys = bp.get(r["page_number"], set())
        bp_chars = sum(r["line_keys"][key][1] for key in bkeys)
        content_chars = max(0, m["text_chars"] - bp_chars)
        layer = text_layer_of(m, params)
        w, h = r["page_w"], r["page_h"]
        sc = size_class(cfg, w, h)
        pack = p.pack_page_number or p.page_number
        data = {**m, "page_number": p.page_number, "pack_page_number": pack,
                "in_toc_window": bool(toc_window) and pack <= int(toc_window),
                "size_class": sc, "content_chars": content_chars, "text_layer": layer,
                "top_text": r["top_text"], "first_lines": r["first_lines"], "text_head": r["text_head"]}
        fam = evaluate_first(cfg.page_triage_rules, data) or {}
        family = fam.get("page_family")
        conf = fam.get("confidence")
        bp_texts = sorted({r["line_keys"][key][0] for key in bkeys})
        tri = {**(p.triage or {}), **m, "size_class": sc, "content_chars": content_chars,
               "boilerplate_lines": [_jsonsafe(x) for x in bp_texts[:100]],
               "boilerplate_chars": bp_chars, "page_family_rule": fam.get("_rule"),
               "top_text": _jsonsafe(r["top_text"][:500])}
        tri.pop("triage_error", None)
        upd.append({
            "id": p.id, "full_text": r["full_text"], "text_layer": layer, "is_scanned": bool(m["scan_like"]),
            "page_family": family, "classification_confidence": conf,
            "page_classifications": [{"family": family, "confidence": conf, "rule": fam.get("_rule"),
                                      "source": "rules:page_triage"}] if family else [],
            "triage": tri, "processing_status": "triaged",
            "stage_status": _merge_status(p.stage_status, "triage", True),
        })
        assets.append({"page_id": p.id, "asset_type": "words", "storage_uri": r["words_uri"],
                       "mime_type": "application/json", "width": None, "height": None, "dpi": None,
                       "transformation_metadata": {"coord": "pt_topleft_displayed", "page_w_pt": w,
                                                   "page_h_pt": h, "rotation": m["rotation"]}})
        by_family[family or "unknown"] += 1
        by_layer[layer] += 1
        scanned += bool(m["scan_like"])
        bp_lines_total += len(bkeys)

    with ctx.session() as s:
        update_pages(s, upd)
        upsert_assets(s, assets)
        insert_jobs(s, document_id=info["document_id"], version_id=ctx.document_version_id, stage="triage",
                    results=results, page_ids={p.page_number: p.id for p in pages}, started=started)
    failed = [r["page_number"] for r in results if not r["ok"]]
    counts = {"pages": len(pages), "pages_ok": len(ok_res), "pages_failed": len(failed),
              "by_family": dict(by_family), "text_layer": dict(by_layer), "scanned": scanned,
              "boilerplate_keys": len({key for ks in bp.values() for key in ks}),
              "boilerplate_page_lines": bp_lines_total, "seconds": round(time.time() - t0, 2)}
    return StageResult(ok=bool(ok_res) or not items, counts=counts, failed_pages=failed,
                       message="" if ok_res or not items else "no page could be triaged")
