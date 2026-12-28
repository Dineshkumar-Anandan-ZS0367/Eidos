"""Stage 96 `visual_index` (background, preset `evidence`): ColQwen multivectors of page images and drawing views.

Units per page (profile visual.units):
  page_image  the stored render (`pages/{n}/render.png`, never re-rendered when present; rendered from the source
              PDF only when missing), downscaled to visual.page_max_side
  view_crop   drawing_extract `view` regions chosen by ruleset `visual_units` (min area, max per page, text panels
              such as legend / notes / title block skipped), cropped with vlm_stage.make_crop at
              visual.view_dpi capped by visual.view_max_side
Per unit: ColQwen embed_image -> point (named vectors pooled + colqwen, see rag.visual_store) with the leaf's graph
metadata as payload -> ledger row in vector_index_references (vector_type visual, one row per unit + model:
indexed | failed, attempts, last_error, config_hash, content_hash, vector_count/dim, source_asset_uri).

Idempotent and resumable:
- point id = qdrant_store.point_id(namespace, collection, unit_kind, unit_id, model);
- config_hash = sha256(model, pooling path, dim, image sizes, crop policy, payload_version); content_hash =
  sha256(png, config_hash). A page whose units are all `indexed` with the current config_hash (same crop geometry,
  no leftover rows) is skipped without touching an image; an unchanged unit on a re-processed page is not
  re-embedded; points / rows of the page that are no longer produced (view geometry changed, model changed) are
  purged.
- one failing unit never stops the page; one failing page never stops the stage (ctx.page_job). The stage always
  returns ok=True with failed_pages; it never changes version.status (background stage).
Skipped cleanly (ok=True, counts.skipped=1) when profile visual.enabled is false or the `visual_embedding` role
(provider visual.provider_key) is inactive / not configured.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime

import numpy as np
from qdrant_client import models
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import load_only

from eidos.db.models import InformationObject, Page, Region, TocNode, VectorIndexReference
from eidos.db.session import session_scope
from eidos.extract.readers._layout import params as rule_params
from eidos.extract.readers._persist import PdfCache, profile_for_version, source_path
from eidos.index.qdrant_store import get_client, make_filter, match, point_id, scroll_ids
from eidos.pipeline.stages import RunInterrupt, StageContext, StageResult, stage
from eidos.rag.visual_store import MULTI, POOLED, VECTOR_TYPE, ensure_visual_collection, visual_settings
from eidos.registry import get_provider, get_ruleset
from eidos.registry.rules import evaluate_first
from eidos.storage import keys

STAGE = "visual_index"
SOURCE_STAGE = "drawing_extract"
UNIT_DEFAULTS = {"min_view_area_frac": 0.03, "max_views_per_page": 12, "skip_nested_in_selected": False}
UNIT_PROFILE_KEYS = ("min_view_area_frac", "max_views_per_page")
FULL = {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}
PAGE_COLUMNS = (Page.id, Page.document_id, Page.document_version_id, Page.toc_node_id, Page.page_number,
                Page.pdf_page_index, Page.pack_page_number, Page.printed_label, Page.width, Page.height,
                Page.rotation, Page.dpi, Page.image_uri, Page.page_family, Page.page_classifications,
                Page.stage_status)
log = logging.getLogger(__name__)


@dataclass(eq=False)
class Unit:
    kind: str  # page_image | view_crop
    unit_id: str
    point_id: str
    bbox: dict
    source_asset_uri: str
    region: dict | None = None
    payload: dict = field(default_factory=dict)
    png: bytes | None = None
    content_hash: str | None = None
    vecs: np.ndarray | None = None
    error: str | None = None


# ---------------------------------------------------------------------------------------------- helpers
def config_hash(model: str, enc, cfg: dict, unit_p: dict, unit_rules: list[dict]) -> str:
    """Everything that changes the vectors or the unit set: model, pooling path, dim, sizes, crop policy, payload."""
    rules = [r for r in unit_rules if r.get("kind") != "params"]
    raw = {"model": model, "pooling_path": getattr(enc, "path", None), "dim": getattr(enc, "dim", None),
           "page_max_side": int(cfg["page_max_side"]), "view_max_side": int(cfg["view_max_side"]),
           "view_dpi": int(cfg["view_dpi"]), "units": sorted(cfg.get("units") or []),
           "crop_policy": {k: unit_p.get(k) for k in sorted(unit_p)}, "unit_rules": rules,
           "payload_version": int(cfg["payload_version"])}
    return hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()


def _mark_other_collections_stale(version_id, col: str) -> int:
    """The visual collection was renamed (Admin / profile): this version's units recorded in another collection are
    no longer searched, so they are `stale`, never counted as indexed (`eidos visual-reconcile` purges them)."""
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        return s.execute(text(
            "UPDATE vector_index_references SET indexing_status = 'stale', "
            "last_error = 'visual collection changed to ' || :col, updated_at = now() "
            "WHERE document_version_id = :v AND vector_type = 'visual' AND qdrant_collection <> :col "
            "AND indexing_status <> 'stale'"), {"v": str(version_id), "col": col}).rowcount or 0


def content_hash(png: bytes, chash: str) -> str:
    return hashlib.sha256(png + chash.encode()).hexdigest()


def _area(b: dict) -> float:
    return max(0.0, b["x1"] - b["x0"]) * max(0.0, b["y1"] - b["y0"])


def _valid(b) -> bool:
    try:
        return isinstance(b, dict) and b["x1"] > b["x0"] and b["y1"] > b["y0"]
    except (KeyError, TypeError):
        return False


def select_views(page, regions: list[dict], rules: list[dict], unit_p: dict) -> tuple[list[dict], int]:
    """View regions that become view_crop units (largest first) + number skipped."""
    from eidos.extract.vlm_stage import page_drawing_type

    choice_rules = [r for r in rules if r.get("kind") != "params"]
    min_area = float(unit_p.get("min_view_area_frac", 0.03))
    out, skipped = [], 0
    dtype = page_drawing_type(page)
    for r in regions:
        bn = r["bbox_normalized"]
        if not _valid(bn):
            skipped += 1
            continue
        a = _area(bn)
        data = {"region_subtype": r["region_subtype"], "area_frac": a, "status": r.get("status"),
                "drawing_type": dtype, "page_family": page.page_family, "depth": r.get("depth"),
                "label": r.get("label")}
        res = evaluate_first(choice_rules, data) if choice_rules else {"include": True}
        if a < min_area or not (res or {}).get("include", True):
            skipped += 1
            continue
        out.append({**r, "area": a})
    if unit_p.get("skip_nested_in_selected"):
        chosen = {c["id"] for c in out}
        parent = {r["id"]: r.get("parent_region_id") for r in regions}

        def covered(rid) -> bool:
            cur, n = parent.get(rid), 0
            while cur is not None and n < 20:
                if cur in chosen:
                    return True
                cur, n = parent.get(cur), n + 1
            return False

        kept = [c for c in out if not covered(c["id"])]
        skipped += len(out) - len(kept)
        out = kept
    out.sort(key=lambda c: (-c["area"], str(c["id"])))
    cap = int(unit_p.get("max_views_per_page", 12))
    skipped += max(0, len(out) - cap)
    return out[:cap], skipped


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def page_image_png(storage, pdf: PdfCache, page, max_side: int) -> bytes:
    """The stored render downscaled to max_side; rendered from the source PDF only when no render exists."""
    from PIL import Image

    if page.image_uri and storage.exists(page.image_uri):
        img = Image.open(io.BytesIO(storage.get_bytes(page.image_uri)))
        img.load()
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        if max(img.size) > max_side:
            img.thumbnail((max_side, max_side), Image.LANCZOS)
        return _png(img)
    d = pdf.doc() if pdf else None
    if d is None or page.pdf_page_index >= len(d):
        raise FileNotFoundError("no rendered page image and no source PDF for this page")
    pg = d[page.pdf_page_index]
    long_pt = max(pg.rect.width, pg.rect.height, 1.0)
    pix = pg.get_pixmap(dpi=max(18, int(max_side * 72 / long_pt)))  # displayed orientation
    return pix.tobytes("png")


def view_png(storage, pdf: PdfCache, page, bn: dict, cfg: dict) -> bytes:
    from eidos.extract.vlm_stage import make_crop

    png, _ = make_crop(pdf, page, bn, storage, int(cfg["view_dpi"]), int(cfg["view_max_side"]))
    return png


def _trunc(t: str | None, n: int) -> str | None:
    if t is None:
        return None
    t = " ".join(str(t).split())
    return t if len(t) <= n else t[: n - 1] + "…"


class _Upserter:
    """Qdrant upserts (wait=True), over gRPC when configured and reachable (big multivectors), else REST."""

    def __init__(self, cfg: dict):
        self.rest = get_client()
        self.grpc = None
        if cfg.get("prefer_grpc"):
            try:
                from qdrant_client import QdrantClient

                from eidos.settings import get_settings

                self.grpc = QdrantClient(url=get_settings().qdrant_url, prefer_grpc=True,
                                         grpc_port=int(cfg.get("grpc_port", 6334)), timeout=120)
            except Exception as e:  # noqa: BLE001
                log.info("visual index: gRPC client unavailable (%s), using REST", e)

    def upsert(self, collection: str, points: list[models.PointStruct]) -> None:
        if self.grpc is not None:
            try:
                self.grpc.upsert(collection, points=points, wait=True)
                return
            except Exception as e:  # noqa: BLE001 - port closed / proxy: fall back for the rest of the run
                log.warning("visual index: gRPC upsert failed (%s); falling back to REST", str(e)[:200])
                self.grpc = None
        self.rest.upsert(collection, points=points, wait=True)


# ---------------------------------------------------------------------------------------------- stage
@stage(STAGE, order=96, label="Indexing page images", background=True)
def run(ctx: StageContext) -> StageResult:
    with ctx.session() as s:
        v = ctx.version(s)
        if v is None:
            return StageResult(ok=False, message=f"document version {ctx.document_version_id} not found")
        prof = profile_for_version(s, v)
        opts = ctx.options.get("visual") if isinstance(ctx.options.get("visual"), dict) else None
        cfg = visual_settings(s, version_id=v.id, overrides=opts)
        if not cfg.get("enabled", True):
            return StageResult(ok=True, counts={"skipped": 1}, message="visual index disabled (profile visual.enabled)")
        from eidos.providers.resolve import api_style_of

        provider = get_provider(cfg["provider_key"], s)
        if provider is None or api_style_of(provider) != "colqwen_pooling" or not provider.base_url \
                or not provider.model_name:
            return StageResult(ok=True, counts={"skipped": 1},
                               message=f"visual embedding role ({cfg['provider_key']}) inactive or not configured")
        if provider in s:
            s.expunge(provider)
        unit_rules = get_ruleset("visual_units", s)
        unit_p = {**UNIT_DEFAULTS, **rule_params(unit_rules)}
        unit_p.update({k: cfg[k] for k in UNIT_PROFILE_KEYS if k in cfg})
        nodes = list(s.scalars(select(TocNode).where(TocNode.document_version_id == v.id)))
        stmt = select(Page).options(load_only(*PAGE_COLUMNS)).where(Page.document_version_id == v.id)
        if ctx.page_numbers:
            stmt = stmt.where(Page.page_number.in_(ctx.page_numbers))
        pages = list(s.scalars(stmt.order_by(Page.page_number)))
        for p in pages:
            s.expunge(p)
        views_by_page: dict = {}
        if "view_crop" in (cfg.get("units") or []):
            rq = select(Region.id, Region.page_id, Region.region_subtype, Region.label, Region.bbox_normalized,
                        Region.parent_region_id, Region.metadata_).where(
                Region.document_version_id == v.id, Region.region_type == "view",
                Region.metadata_["stage"].astext == SOURCE_STAGE)
            if ctx.page_numbers:
                rq = rq.where(Region.page_id.in_([p.id for p in pages]))
            for rid, pid, sub, label, bn, parent, md in s.execute(rq.order_by(Region.page_id, Region.id)):
                md = md or {}
                views_by_page.setdefault(pid, []).append(
                    {"id": rid, "region_subtype": sub, "label": label, "bbox_normalized": bn,
                     "parent_region_id": parent, "status": md.get("status"), "depth": md.get("depth")})
        ledger: dict[str, dict] = {}
        rows_by_page: dict = {}
        for r in s.execute(select(VectorIndexReference.qdrant_point_id, VectorIndexReference.page_id,
                                  VectorIndexReference.indexing_status, VectorIndexReference.config_hash,
                                  VectorIndexReference.content_hash, VectorIndexReference.source_asset_uri,
                                  VectorIndexReference.attempts, VectorIndexReference.vector_count).where(
                VectorIndexReference.document_version_id == v.id, VectorIndexReference.vector_type == VECTOR_TYPE,
                VectorIndexReference.qdrant_collection == cfg["collection"])):
            ledger[str(r[0])] = {"page_id": r[1], "status": r[2], "config_hash": r[3], "content_hash": r[4],
                                 "source_asset_uri": r[5], "attempts": r[6] or 0, "vector_count": r[7] or 0}
            rows_by_page.setdefault(r[1], set()).add(str(r[0]))
        src = source_path(ctx.storage, v)
        meta = {"document_id": str(v.document_id), "document_version_id": str(v.id),
                "page_offset": int(v.page_offset or 0), "source_uri": v.source_uri}
        conc = int((prof.get("concurrency") or {}).get("visual_pages") or cfg.get("page_workers") or 8)

    from eidos.api.common import crop_url
    from eidos.index.enrich import _node_pages
    from eidos.index.indexer import TocIndex
    from eidos.providers import colqwen

    enc = colqwen.client_for(provider)
    model = provider.model_name
    chash = config_hash(model, enc, cfg, unit_p, unit_rules)
    col = cfg["collection"]
    ensure_visual_collection(get_client(), col, int(getattr(enc, "dim", 320)))
    _mark_other_collections_stale(ctx.document_version_id, col)
    toc = TocIndex(nodes)
    page_node = _node_pages(nodes, [(p.id, p.page_number, p.toc_node_id) for p in pages])
    ns = cfg["point_namespace"]
    kinds = set(cfg.get("units") or [])

    counts = {"pages": 0, "pages_skipped_done": 0, "units": 0, "embedded": 0, "unchanged": 0, "failed_units": 0,
              "upserted": 0, "vectors": 0, "views_skipped": 0, "stale_deleted": 0, "page_image": 0,
              "view_crop": 0}
    plans = []
    for page in pages:
        units: list[Unit] = []
        if "page_image" in kinds:
            units.append(Unit("page_image", str(page.id), point_id(ns, col, "page_image", page.id, model), FULL,
                              page.image_uri or f"{meta['source_uri']}#page={page.page_number}"))
        sel, n_skip = select_views(page, views_by_page.get(page.id, []), unit_rules, unit_p) \
            if "view_crop" in kinds else ([], 0)
        for r in sel:
            bn = {k: round(float(r["bbox_normalized"][k]), 5) for k in ("x0", "y0", "x1", "y1")}
            units.append(Unit("view_crop", str(r["id"]), point_id(ns, col, "view_crop", r["id"], model), bn,
                              crop_url(str(page.id), bn, int(cfg["view_max_side"])), region=r))
        done = not ctx.force and units and all(
            (lr := ledger.get(u.point_id)) is not None and lr["status"] == "indexed"
            and lr["config_hash"] == chash and lr["source_asset_uri"] == u.source_asset_uri for u in units) \
            and rows_by_page.get(page.id, set()) <= {u.point_id for u in units}
        if done:
            counts["pages_skipped_done"] += 1
            continue
        plans.append((page, units, n_skip))

    shared = {"cfg": cfg, "chash": chash, "model": model, "col": col, "meta": meta, "toc": toc,
              "page_node": page_node, "ledger": ledger, "pdf": PdfCache(src), "enc": enc,
              "upserter": _Upserter(cfg), "unit_parallel": max(1, min(int(cfg.get("unit_parallel", 4)),
                                                                      int(provider.max_concurrency or 1)))}
    workers = max(1, min(int(provider.max_concurrency or 1), conc, 16))
    failed: list[int] = []

    stop: list[str] = []  # set by the first pause / kill: queued pages are not started

    def one(plan):
        page, units, n_skip = plan
        if stop:
            raise RunInterrupt(stop[0])
        ok, res = False, None
        try:
            with ctx.page_job(page):
                res = process_page(ctx, shared, page, units)
                ok = True
        except RunInterrupt as e:
            stop.append(e.request)
            raise
        return page.page_number, ok, res, n_skip

    with ThreadPoolExecutor(max_workers=workers) as ex:
        try:
            for n, ok, res, n_skip in ex.map(one, plans):
                counts["views_skipped"] += n_skip
                if not ok:
                    failed.append(n)
                    continue
                counts["pages"] += 1
                for k in ("units", "embedded", "unchanged", "failed_units", "upserted", "vectors",
                          "stale_deleted", "page_image", "view_crop"):
                    counts[k] += res.get(k, 0)
                if res.get("failed_units"):
                    failed.append(n)
        except BaseException:  # pause / kill: pages not started yet stay queued for the resume
            ex.shutdown(wait=True, cancel_futures=True)
            raise
    counts.update({"model": model, "collection": col, "config_hash": chash[:12], "page_workers": workers})
    msg = (f"Visual index: {counts['pages']} pages processed ({counts['embedded']} units embedded, "
           f"{counts['unchanged']} unchanged, {counts['failed_units']} failed), "
           f"{counts['pages_skipped_done']} pages already indexed.")
    return StageResult(ok=True, counts=counts, failed_pages=sorted(set(failed)), message=msg)


# ---------------------------------------------------------------------------------------------- per page
def _payload(sh: dict, page, nid) -> dict:
    from eidos.extract.vlm_stage import page_drawing_type

    cfg, toc, meta = sh["cfg"], sh["toc"], sh["meta"]
    chain = toc.chain(nid) if nid else []
    doc = toc.doc_node(nid) if nid else None
    node = chain[0] if chain else None
    tmax = int(cfg.get("max_title_chars", 160))
    sp = [_trunc(n.title, tmax) for n in reversed(chain) if n.title][-int(cfg.get("max_section_path", 6)):]
    return {"document_id": meta["document_id"], "document_version_id": meta["document_version_id"],
            "page_id": str(page.id), "page_number": page.page_number,
            "pack_page_number": page.pack_page_number or (meta["page_offset"] + page.page_number),
            "printed_label": page.printed_label, "page_family": page.page_family,
            "toc_node_id": str(node.id) if node else None, "toc_node_ids": toc.ids(nid) if nid else [],
            "section_path": sp, "doc_number": doc.doc_number if doc else None,
            "doc_kind": next((n.doc_kind for n in chain if n.doc_kind), None),
            "discipline": next((n.discipline for n in chain if n.discipline), None),
            "drawing_type": page_drawing_type(page), "coordinate_system": "norm_tl",
            "model_name": sh["model"], "config_hash": sh["chash"], "payload_version": int(cfg["payload_version"])}


def _objects_by_region(page, region_ids: list, limit: int) -> dict:
    if not region_ids:
        return {}
    out: dict = {}
    with session_scope() as s:
        rows = s.execute(select(InformationObject.id, InformationObject.region_id, InformationObject.object_type)
                         .where(InformationObject.page_id == page.id,
                                InformationObject.region_id.in_(region_ids))
                         .order_by(InformationObject.region_id, InformationObject.id))
        for oid, rid, otype in rows:
            out.setdefault(rid, []).append((otype != "drawing_view", str(oid)))
    return {rid: [o for _, o in sorted(v)][:limit] for rid, v in out.items()}


def _embed(sh: dict, u: Unit, storage) -> None:
    cfg = sh["cfg"]
    if cfg.get("cache_vectors"):
        key = keys(sh["meta"]["document_version_id"])["visual_vectors"].format(content_hash=u.content_hash)
        if storage.exists(key):
            u.vecs = np.load(io.BytesIO(storage.get_bytes(key))).astype(np.float32)
            return
        u.vecs = np.asarray(sh["enc"].embed_image(u.png), dtype=np.float32)
        buf = io.BytesIO()
        np.save(buf, u.vecs.astype(np.float16))
        storage.put_bytes(key, buf.getvalue())
        return
    u.vecs = np.asarray(sh["enc"].embed_image(u.png), dtype=np.float32)


def process_page(ctx: StageContext, sh: dict, page, units: list[Unit]) -> dict:
    cfg, chash, col, ledger = sh["cfg"], sh["chash"], sh["col"], sh["ledger"]
    out = {"units": len(units), "embedded": 0, "unchanged": 0, "failed_units": 0, "upserted": 0, "vectors": 0,
           "stale_deleted": 0, "page_image": 0, "view_crop": 0}
    nid = sh["page_node"].get(page.id)
    base = _payload(sh, page, nid)
    objs = _objects_by_region(page, [u.region["id"] for u in units if u.region],
                              int(cfg.get("max_object_ids", 20)))
    # 1. images + hashes + payloads (a failing image is a failed unit, not a failed page)
    for u in units:
        reg = u.region or {}
        u.payload = {**base, "unit_kind": u.kind, "region_id": str(reg["id"]) if reg else None,
                     "region_subtype": reg.get("region_subtype"), "view_label": reg.get("label"),
                     "bbox_normalized": u.bbox, "object_ids": objs.get(reg.get("id"), []) if reg else [],
                     "source_asset_uri": u.source_asset_uri}
        try:
            u.png = page_image_png(ctx.storage, sh["pdf"], page, int(cfg["page_max_side"])) \
                if u.kind == "page_image" else view_png(ctx.storage, sh["pdf"], page, u.bbox, cfg)
            u.content_hash = content_hash(u.png, chash)
        except Exception as e:  # noqa: BLE001 - recorded on the unit
            u.error = f"image: {type(e).__name__}: {str(e)[:300]}"
    todo = []
    for u in units:
        if u.error:
            continue
        lr = ledger.get(u.point_id)
        if (not ctx.force and lr and lr["status"] == "indexed" and lr["config_hash"] == chash
                and lr["content_hash"] == u.content_hash):
            out["unchanged"] += 1
            continue
        todo.append(u)

    # 2. embeddings (in parallel; the provider semaphore caps the calls in flight across pages)
    def emb(u: Unit) -> None:
        try:
            _embed(sh, u, ctx.storage)
        except Exception as e:  # noqa: BLE001 - recorded on the unit (RunInterrupt propagates)
            u.error = f"embed: {type(e).__name__}: {str(e)[:300]}"

    if len(todo) > 1 and sh["unit_parallel"] > 1:
        with ThreadPoolExecutor(max_workers=min(sh["unit_parallel"], len(todo))) as ex:
            list(ex.map(emb, todo))
    else:
        for u in todo:
            emb(u)

    # 3. upserts (batched by vector count; wait=True so the ledger never claims an unwritten point)
    from eidos.providers.colqwen import ColQwenClient

    ready = [u for u in todo if not u.error and u.vecs is not None]
    batch: list[Unit] = []
    nvec = 0
    cap = int(cfg.get("upsert_max_vectors", 6000))

    def flush(b: list[Unit]) -> None:
        if not b:
            return
        pts = [models.PointStruct(id=u.point_id, vector={POOLED: ColQwenClient.pooled(u.vecs).tolist(),
                                                         MULTI: u.vecs.tolist()},
                                  payload={**u.payload, "n_vectors": int(u.vecs.shape[0])}) for u in b]
        try:
            sh["upserter"].upsert(col, pts)
            out["upserted"] += len(b)
        except Exception as e:  # noqa: BLE001
            for u in b:
                u.error = f"upsert: {type(e).__name__}: {str(e)[:300]}"

    for u in ready:
        if batch and nvec + u.vecs.shape[0] > cap:
            flush(batch)
            batch, nvec = [], 0
        batch.append(u)
        nvec += int(u.vecs.shape[0])
    flush(batch)

    # 4. ledger rows (indexed | failed) for every unit that was attempted or failed
    now = datetime.now(UTC)
    rows = []
    attempted = {id(u) for u in todo}
    for u in units:
        if id(u) not in attempted and not u.error:
            continue  # unchanged
        lr = ledger.get(u.point_id) or {}
        ok = not u.error
        reg = u.region or {}
        rows.append({
            "id": uuid.uuid4(), "qdrant_collection": col, "qdrant_point_id": uuid.UUID(u.point_id),
            "vector_type": VECTOR_TYPE, "representation": u.kind, "unit_kind": u.kind, "model_name": sh["model"],
            "payload_version": int(cfg["payload_version"]), "content_hash": u.content_hash,
            "indexing_status": "indexed" if ok else "failed", "indexed_at": now, "updated_at": now,
            "document_version_id": uuid.UUID(sh["meta"]["document_version_id"]), "page_id": page.id,
            "region_id": reg.get("id"), "toc_node_id": nid, "information_object_id": None, "entity_id": None,
            "attempts": int(lr.get("attempts") or 0) + 1, "last_error": None if ok else u.error,
            "config_hash": chash, "vector_count": int(u.vecs.shape[0]) if ok else None,
            "vector_dim": int(u.vecs.shape[1]) if ok else None, "source_asset_uri": u.source_asset_uri})
        if ok:
            out["embedded"] += 1
            out["vectors"] += int(u.vecs.shape[0])
            out[u.kind] += 1
        else:
            out["failed_units"] += 1
    expected = {u.point_id for u in units}
    with session_scope() as s:
        if rows:
            stmt = pg_insert(VectorIndexReference).values(rows)
            s.execute(stmt.on_conflict_do_update(
                index_elements=["qdrant_collection", "qdrant_point_id"],
                set_={k: getattr(stmt.excluded, k) for k in rows[0] if k != "id"}))
        # 5. stale units of this page (view removed / geometry -> new region, model changed): points + rows
        client = get_client()
        flt = make_filter([match("document_version_id", sh["meta"]["document_version_id"]),
                           match("page_id", str(page.id))])
        stale = sorted(scroll_ids(client, col, flt) - expected)
        if stale:
            client.delete(col, points_selector=models.PointIdsList(points=stale), wait=True)
        res = s.execute(delete(VectorIndexReference).where(
            VectorIndexReference.page_id == page.id, VectorIndexReference.vector_type == VECTOR_TYPE,
            VectorIndexReference.qdrant_collection == col,
            VectorIndexReference.qdrant_point_id.notin_([uuid.UUID(x) for x in expected] or [uuid.uuid4()])))
        out["stale_deleted"] = max(len(stale), int(res.rowcount or 0))
        # 6. coverage (one row per page and stage)
        from eidos.graph.api import upsert_coverage

        n_ok = sum(1 for u in units if not u.error)
        gaps = [{"kind": "visual_unit_failed", "unit_kind": u.kind, "region_id": u.payload.get("region_id"),
                 "detail": u.error} for u in units if u.error]
        detected = {k: sum(1 for u in units if u.kind == k and not u.error) for k in ("page_image", "view_crop")}
        vectors = sum(int(u.vecs.shape[0]) if u.vecs is not None else int((ledger.get(u.point_id) or {}).get(
            "vector_count") or 0) for u in units if not u.error)
        state = "complete" if not gaps else ("failed" if n_ok == 0 else "partial")
        upsert_coverage(s, version_id=uuid.UUID(sh["meta"]["document_version_id"]), page_id=page.id, stage=STAGE,
                        state=state, expected_kinds=sorted({u.kind for u in units}), detected_counts=detected,
                        metrics={"units": len(units), "indexed": n_ok, "failed": len(gaps),
                                 "embedded_now": out["embedded"], "unchanged": out["unchanged"],
                                 "vectors": vectors, "model": sh["model"], "config_hash": chash[:12]},
                        gaps=gaps)
    return out
