"""Eidos CLI.

  eidos db-init                       create tables/extensions
  eidos db-migrate                    bring an existing database up to date (new tables/columns/graph view)
  eidos docling-check [--pages 6 --parallel 2]   reachability, version, API key, speed (synthetic pages only)
  eidos seed [--overwrite]            load config/seed/**.yaml into PostgreSQL
  eidos register FILE [--page-offset N] [--profile generic]
  eidos process VERSION_ID [--stages toc,toc_assign] [--pages 1-200] [--force]
  eidos run-worker RUN_ID [--attempt N]   background run worker (started by the API / eidos.runs)
  eidos status VERSION_ID
  eidos ask "question" [--version VERSION_ID]
  eidos export VERSION_ID --out DIR [--cypher] [--include-structural/--no-include-structural]
  eidos api [--host 0.0.0.0 --port 8600 --reload]   Eidos API v1 (web frontend + OpenAI-compatible chat)
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(add_completion=False, no_args_is_help=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@app.command("db-init")
def db_init():
    from eidos.db.session import init_db

    init_db()
    typer.echo("database ready")


@app.command("db-migrate")
def db_migrate():
    """Idempotent upgrade: creates new tables, adds missing columns, rebuilds indexes and the graph view."""
    from eidos.db.session import init_db

    added = init_db()
    typer.echo(f"database up to date; columns added: {', '.join(added) if added else 'none'}")


@app.command("docling-check")
def docling_check(pages: int = 6, parallel: int = 1, sheet: bool = False,
                  preset: str = "granite_docling_v2_500m"):
    """Check the Docling Serve this Eidos uses (local or another machine) and time it on SYNTHETIC pages.

    No real document is sent: a PDF with generated text + table pages is built in memory."""
    import concurrent.futures as cf
    import time

    import pymupdf

    from eidos.docling.client import DoclingClient

    client = DoclingClient()
    h = client.health()
    typer.echo(f"Docling Serve : {h['url']}  (from {h.get('url_source')})")
    if not h.get("ok"):
        typer.echo(f"  NOT reachable: {h.get('error') or h.get('status')}")
        raise typer.Exit(1)
    ver = (h.get("version") or {})
    typer.echo(f"  version     : docling-serve {ver.get('docling-serve')} / docling {ver.get('docling')}")
    typer.echo(f"  latency     : {h.get('latency_ms')} ms   API key sent: {'yes' if h.get('api_key') else 'no'}")
    cap = client.capabilities() or {}
    stages = cap.get("stages") or {}
    if isinstance(stages, dict) and stages:
        typer.echo("  model stages: " + ", ".join(f"{k}={(v or {}).get('default')}" for k, v in stages.items()))
    if (cap.get("features") or {}).get("api_key_required") and not h.get("api_key"):
        typer.echo("  WARNING: the server requires an API key - set EIDOS_DOCLING_API_KEY")

    if sheet:  # accuracy on a synthetic engineering sheet: standard vs VLM pipeline
        from collections import Counter

        from eidos.docling.selftest import found, sheet_pdf

        pdf_s = sheet_pdf()
        for name, extra in (("standard", None), (f"vlm:{preset}", {"pipeline": "vlm", "vlm_pipeline_preset": preset})):
            t = time.time()
            try:
                res = client.convert(pdf_s, "eidos-sheet-check.pdf", do_ocr=False, extra=extra)
            except Exception as e:  # noqa: BLE001
                typer.echo(f"  {name:32s} FAILED: {e}")
                continue
            d = res.document or {}
            hits = found(d)
            ok = sum(f for v in hits.values() for _, f in v)
            total = sum(len(v) for v in hits.values())
            labels = Counter(x.get("label") for x in d.get("texts", []))
            typer.echo(f"  {name:32s} {time.time() - t:5.1f}s  found {ok}/{total}  tables={len(d.get('tables', []))} "
                       f"pictures={len(d.get('pictures', []))} texts={dict(labels)}")
            for part, probes in hits.items():
                miss = [p for p, f in probes if not f]
                typer.echo(f"      {'ok  ' if not miss else 'MISS'} {part}{': missing ' + ', '.join(miss) if miss else ''}")
        return

    doc = pymupdf.open()
    for i in range(max(1, pages)):
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((50, 60), f"{i + 1}.0 SYNTHETIC SECTION {i + 1}", fontsize=13)
        y = 90
        for k in range(18):
            pg.insert_text((50, y), f"{i + 1}.{k + 1} The contractor shall verify synthetic requirement {k + 1}.",
                           fontsize=9)
            y += 16
        for r in range(8):
            for x0, x1 in ((50, 200), (200, 400), (400, 545)):
                pg.draw_rect(pymupdf.Rect(x0, y + r * 18, x1, y + r * 18 + 18))
                pg.insert_text((x0 + 4, y + r * 18 + 13), f"cell {r}-{x0}", fontsize=8)
    pdf = doc.tobytes()

    def one(_):
        t = time.time()
        res = client.convert(pdf, "eidos-docling-check.pdf", do_ocr=False)
        return time.time() - t, res.status

    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=max(1, parallel)) as ex:
        runs = list(ex.map(one, range(max(1, parallel))))
    wall = time.time() - t0
    total_pages = pages * len(runs)
    typer.echo(f"  conversion  : {len(runs)} x {pages} synthetic pages -> "
               + ", ".join(f"{s} {sec:.1f}s" for sec, s in runs))
    typer.echo(f"  throughput  : {total_pages / wall:.2f} pages/s ({wall / total_pages:.2f} s/page) "
               f"with {parallel} request(s) in parallel")
    typer.echo("  tip: raise profile concurrency.docling (Admin -> Profiles) up to the server's "
               "DOCLING_SERVE_ENG_LOC_NUM_WORKERS while pages/s keeps improving")


@app.command()
def seed(overwrite: bool = False):
    from eidos.registry import load_seed

    typer.echo(json.dumps(load_seed(overwrite=overwrite)))


@app.command()
def register(file: Path, page_offset: int = 0, profile: str = "generic", title: str | None = None):
    from eidos.ingest import register_document  # owned by ingest module

    vid = register_document(file, page_offset=page_offset, profile_key=profile, title=title)
    typer.echo(str(vid))


@app.command()
def process(version_id: str, stages: str | None = None, pages: str | None = None, force: bool = False,
            workers: int = 4):
    from eidos.pipeline.runner import parse_pages, run_pipeline

    res = run_pipeline(uuid.UUID(version_id), stages.split(",") if stages else None, parse_pages(pages),
                       force=force, workers=workers)
    for name, r in res.items():
        typer.echo(f"{name:16s} ok={r.ok} failed_pages={len(r.failed_pages)} {r.counts} {r.message}")


@app.command("run-worker")
def run_worker(run_id: str, attempt: int = 1):
    """Execute a background run (started by the API through eidos.runs; not meant to be called by hand)."""
    from eidos import usage
    from eidos.runs.worker import main

    usage.set_default(source="pipeline", run_id=run_id)  # usage telemetry of this worker process
    raise typer.Exit(main(run_id, attempt))


@app.command()
def status(version_id: str):
    from eidos.db.models import DocumentVersion
    from eidos.db.session import session_scope

    with session_scope() as s:
        v = s.get(DocumentVersion, uuid.UUID(version_id))
        typer.echo(json.dumps({"status": v.status, "stages": v.stage_status}, indent=2, default=str))


@app.command()
def stages():
    from eidos.pipeline.stages import registered_stages

    for d in registered_stages():
        typer.echo(f"{d.order:3d} {d.name:16s} {d.label}")


@app.command()
def ask(question: str, version: str | None = None, no_llm: bool = False, top_k: int | None = None):
    from eidos.query import ask as _ask  # owned by query module

    res = _ask(question, version_id=uuid.UUID(version) if version else None,
               use_llm=False if no_llm else None, top_k=top_k)
    typer.echo(json.dumps(res, indent=2, default=str))


@app.command()
def export(version_id: str,
           out: Annotated[Path, typer.Option("--out", help="Output directory (created if missing)")],
           cypher: Annotated[bool, typer.Option("--cypher", help="Also write graph.cypher (idempotent MERGE)")] = False,
           include_structural: Annotated[bool, typer.Option(
               "--include-structural/--no-include-structural",
               help="Include FK-implied structural edges in edges.jsonl")] = True):
    """Write the required outputs (manifests, TOC, nodes/edges, evidence, coverage, validation, review queue)."""
    from eidos.export import export_version

    res = export_version(uuid.UUID(version_id), out, cypher=cypher, include_structural=include_structural)
    typer.echo(json.dumps({"out_dir": res["out_dir"], "ok": res["ok"], "schema_errors": res["schema_errors"],
                           "files": {k: v.get("records") for k, v in res["files"].items()}}, indent=2))


@app.command("api")
def api(host: str | None = None, port: int | None = None, reload: bool = False):
    """Start the Eidos API (uploads, processing, graph, page images, OpenAI-compatible chat) - default :8600."""
    import uvicorn

    from eidos.api.settings import get_api_settings

    s = get_api_settings()
    uvicorn.run("eidos.api.app:create_app", factory=True, host=host or s.api_host, port=port or s.api_port,
                reload=reload)


# ---- Evidence RAG command modules (each defines register(app: typer.Typer)); a module not built yet is skipped
for _mod in ("eidos.rag.commands", "eidos.rag.visual_commands", "eidos.rag.eval_commands",
             "eidos.domain.commands", "eidos.kb.commands",
             "eidos.copilot.commands"):
    try:
        import importlib as _il

        _il.import_module(_mod).register(app)
    except ModuleNotFoundError as _e:
        if not (_e.name and (_mod == _e.name or _mod.startswith(_e.name + "."))):
            raise


if __name__ == "__main__":
    app()
