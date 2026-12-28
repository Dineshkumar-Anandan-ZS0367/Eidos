"""CLI for the visual (ColQwen) index (loaded by eidos.cli through register(app)).

    eidos visual-status VID                       ledger counts (by unit kind / status / stale), Qdrant points, coverage
    eidos visual-reconcile VID [--dry-run]        ledger <-> Qdrant: orphan points deleted, rows whose point is
                                                  missing or whose config_hash is outdated marked `stale`
    eidos visual-reindex VID [--stale-only] [--pages 1-50,90]
                                                  runs the `visual_index` stage in this process; --stale-only
                                                  re-embeds only units that are not indexed with the current
                                                  config (the resume behaviour), otherwise every unit is re-embedded
"""

from __future__ import annotations

import json
import uuid

import typer


def _current_hash(vid: uuid.UUID) -> tuple[dict, str | None]:
    """(visual settings, current config_hash or None when the role is not configured)."""
    from eidos.db.session import session_scope
    from eidos.extract.readers._layout import params as rule_params
    from eidos.providers import colqwen
    from eidos.rag.visual_stage import UNIT_DEFAULTS, UNIT_PROFILE_KEYS, config_hash
    from eidos.rag.visual_store import visual_settings
    from eidos.registry import get_provider, get_ruleset

    with session_scope() as s:
        cfg = visual_settings(s, version_id=vid)
        rules = get_ruleset("visual_units", s)
        prov = get_provider(cfg["provider_key"], s)
    if prov is None or not prov.model_name:
        return cfg, None
    unit_p = {**UNIT_DEFAULTS, **rule_params(rules)}
    unit_p.update({k: cfg[k] for k in UNIT_PROFILE_KEYS if k in cfg})
    return cfg, config_hash(prov.model_name, colqwen.client_for(prov), cfg, unit_p, rules)


def current_config_hash(vid) -> str | None:
    """The visual config hash new units would get now (None when the visual role is not configured): ledger
    rows with another hash are stale."""
    try:
        return _current_hash(uuid.UUID(str(vid)))[1]
    except Exception:  # noqa: BLE001 - coverage must not fail because the visual role is misconfigured
        return None


def visual_status(vid: uuid.UUID) -> dict:
    from sqlalchemy import func, select

    from eidos.db.models import PageCoverage, VectorIndexReference
    from eidos.db.session import session_scope
    from eidos.index.qdrant_store import count, get_client, make_filter, match
    from eidos.rag.visual_stage import STAGE
    from eidos.rag.visual_store import VECTOR_TYPE

    cfg, chash = _current_hash(vid)
    R = VectorIndexReference
    with session_scope() as s:
        by = [{"unit_kind": k, "status": st, "current_config": (h == chash) if chash else None, "units": n,
               "vectors": int(nv or 0)}
              for k, st, h, n, nv in s.execute(
                  select(R.unit_kind, R.indexing_status, R.config_hash, func.count(), func.sum(R.vector_count))
                  .where(R.document_version_id == vid, R.vector_type == VECTOR_TYPE)
                  .group_by(R.unit_kind, R.indexing_status, R.config_hash))]
        cov = dict(s.execute(select(PageCoverage.state, func.count()).where(
            PageCoverage.document_version_id == vid, PageCoverage.stage == STAGE).group_by(PageCoverage.state)).all())
        failed = [{"page_id": str(p), "unit_kind": k, "error": (e or "")[:200]} for p, k, e in s.execute(
            select(R.page_id, R.unit_kind, R.last_error).where(
                R.document_version_id == vid, R.vector_type == VECTOR_TYPE, R.indexing_status == "failed").limit(20))]
    points = None
    try:
        c = get_client()
        if c.collection_exists(cfg["collection"]):
            points = count(c, cfg["collection"], make_filter([match("document_version_id", vid)]))
    except Exception:  # noqa: BLE001 - Qdrant down
        points = None
    return {"version_id": str(vid), "collection": cfg["collection"], "enabled": bool(cfg.get("enabled", True)),
            "config_hash": chash, "ledger": by, "qdrant_points": points, "coverage": cov, "failed_sample": failed}


def visual_reconcile(vid: uuid.UUID, dry_run: bool = False) -> dict:
    from qdrant_client import models
    from sqlalchemy import select, update

    from eidos.db.models import VectorIndexReference
    from eidos.db.session import session_scope
    from eidos.index.qdrant_store import get_client, make_filter, match, scroll_ids
    from eidos.rag.visual_store import VECTOR_TYPE

    cfg, chash = _current_hash(vid)
    col = cfg["collection"]
    R = VectorIndexReference
    c = get_client()
    points = scroll_ids(c, col, make_filter([match("document_version_id", vid)])) if c.collection_exists(col) else set()
    with session_scope() as s:
        rows = {str(pid): (st, h) for pid, st, h in s.execute(
            select(R.qdrant_point_id, R.indexing_status, R.config_hash).where(
                R.document_version_id == vid, R.vector_type == VECTOR_TYPE, R.qdrant_collection == col))}
    orphans = sorted(points - set(rows))
    missing = sorted(p for p, (st, _) in rows.items() if st == "indexed" and p not in points)
    outdated = sorted(p for p, (st, h) in rows.items() if st == "indexed" and chash and h != chash
                      and p not in missing)
    if not dry_run:
        if orphans:
            for i in range(0, len(orphans), 1000):
                c.delete(col, points_selector=models.PointIdsList(points=orphans[i:i + 1000]), wait=True)
        with session_scope() as s:
            for ids, why in ((missing, "reconcile: point missing in Qdrant"),
                             (outdated, "reconcile: indexed with an older config")):
                for i in range(0, len(ids), 1000):
                    s.execute(update(R).where(R.qdrant_collection == col, R.qdrant_point_id.in_(
                        [uuid.UUID(x) for x in ids[i:i + 1000]])).values(indexing_status="stale", last_error=why))
    return {"version_id": str(vid), "collection": col, "points": len(points), "ledger_rows": len(rows),
            "orphan_points_deleted" if not dry_run else "orphan_points": len(orphans),
            "missing_points_marked_stale" if not dry_run else "missing_points": len(missing),
            "outdated_marked_stale" if not dry_run else "outdated": len(outdated), "dry_run": dry_run}


def register(app: typer.Typer) -> None:
    @app.command("visual-status")
    def status_cmd(version_id: str):
        """Visual (ColQwen) index status of a version: ledger, Qdrant points, coverage, failures."""
        typer.echo(json.dumps(visual_status(uuid.UUID(version_id)), indent=2, default=str))

    @app.command("visual-reconcile")
    def reconcile_cmd(version_id: str, dry_run: bool = typer.Option(False, "--dry-run", help="Only report")):
        """Repair ledger <-> Qdrant drift: orphan points deleted, missing / outdated units marked stale."""
        typer.echo(json.dumps(visual_reconcile(uuid.UUID(version_id), dry_run=dry_run), indent=2))

    @app.command("visual-reindex")
    def reindex_cmd(version_id: str,
                    stale_only: bool = typer.Option(False, "--stale-only",
                                                    help="Only units not indexed with the current config"),
                    pages: str | None = typer.Option(None, "--pages", help="e.g. 1-200,350"),
                    workers: int = typer.Option(4, "--workers")):
        """Run the visual_index stage now (in this process); without --stale-only every unit is re-embedded."""
        from eidos.pipeline.runner import parse_pages, run_pipeline

        res = run_pipeline(uuid.UUID(version_id), ["visual_index"], parse_pages(pages), force=not stale_only,
                           workers=workers)
        for name, r in res.items():
            typer.echo(f"{name:16s} ok={r.ok} failed_pages={len(r.failed_pages)} {r.counts} {r.message}")
