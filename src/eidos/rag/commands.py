"""CLI plug-in of package A (loaded by eidos.cli): retrieval provenance audit and evidence coverage.

    eidos audit-retrieval VID [--n 3] [--json]
    eidos evidence-coverage VID [--config-hash H] [--json]
"""

from __future__ import annotations

import json

import typer


def register(app: typer.Typer) -> None:
    @app.command("audit-retrieval")
    def audit_retrieval(version_id: str, n: int = typer.Option(3, "--n", help="objects sampled per object type"),
                        as_json: bool = typer.Option(False, "--json", help="print the full report as JSON")):
        """Trace object -> page -> region -> evidence -> edge -> vector -> Qdrant point; report broken links and
        orphan vectors."""
        from eidos.rag.audit import trace_samples

        r = trace_samples(version_id, n)
        if as_json:
            typer.echo(json.dumps(r, indent=1, default=str))
        else:
            typer.echo(f"version {r['document_version_id']}: {r['objects_sampled']} objects of "
                       f"{r['object_types']} types sampled, {len(r['visual_samples'])} visual units")
            typer.echo("links checked: " + ", ".join(f"{k}={v}" for k, v in sorted(r["links_checked"].items())))
            typer.echo(f"broken links: {r['broken_count']}")
            for b in r["broken"][:20]:
                typer.echo(f"  - {b.get('object_id') or b.get('unit')}: {b['link']}: {b['problem']}")
            if r["gaps"]:
                typer.echo("gaps (not broken): " + ", ".join(f"{k}={v}" for k, v in sorted(r["gaps"].items())))
            for col, o in (r["orphans"] or {}).items():
                if isinstance(o, dict):
                    typer.echo(f"collection {col}: refs={o.get('postgres_refs')} points={o.get('qdrant_points')} "
                               f"points_without_ref={o.get('points_without_ref', '-')} "
                               f"refs_without_point={o.get('refs_without_point', '-')}"
                               + (f" ({o['error']})" if o.get("error") else ""))
                    for k, cause in (o.get("causes") or {}).items():
                        typer.echo(f"    {k}: {cause}")
            for col, note in (r.get("qdrant_notes") or {}).items():
                typer.echo(f"note {col}: {note}")
        raise typer.Exit(0 if r["ok"] else 1)

    @app.command("evidence-coverage")
    def evidence_coverage(version_id: str,
                          config_hash: str = typer.Option(None, "--config-hash", help="current visual config hash"),
                          as_json: bool = typer.Option(False, "--json")):
        """Text vectors, visual units (by kind / status), crops, failed / skipped / stale units per version."""
        from eidos.rag.coverage import get_coverage

        if config_hash is None:
            from eidos.rag.visual_commands import current_config_hash

            config_hash = current_config_hash(version_id)
        c = get_coverage(version_id, current_config_hash=config_hash)
        if as_json:
            typer.echo(json.dumps(c, indent=1, default=str))
            return
        t, v = c["text"], c["visual"]
        typer.echo(f"version {c['document_version_id']}: {c['pages_total']} pages")
        typer.echo(f"text: {t['points']} points, {t['pages_with_text_vectors']} pages with a text vector "
                   f"({t['pages_without_text_vectors_count']} without)")
        typer.echo(f"visual: {v['units']} units, {v['pages_with_page_image']} pages with a page image "
                   f"({v['pages_without_page_image_count']} without)")
        for unit, d in v["by_unit_kind"].items():
            typer.echo(f"  {unit}: " + ", ".join(f"{k}={n}" for k, n in d.items() if n))
        cr = c["crops"]
        typer.echo(f"crops: {cr['view_crops_indexed']} view crops indexed of {cr['view_regions']} view regions")
        typer.echo(f"failed: {c['failed']['count']}, skipped: {c['skipped']['count']}, stale: {c['stale']['count']}")
        for u in c["failed"]["units"][:10]:
            typer.echo(f"  failed p.{u['page_number']} {u['unit_kind']}: {u['last_error']}")
