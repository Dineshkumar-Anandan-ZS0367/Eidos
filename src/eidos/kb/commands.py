"""CLI: `eidos kb-list VERSION_ID [--conflicts] [--kind K] [--limit N] [--json]` and
`eidos kb-lookup TERM --version VID [--other-versions] [--json]`."""

from __future__ import annotations

import json
import uuid
from typing import Annotated

import typer


def kb_list(version_id: str, conflicts: bool = False, kind: str | None = None, limit: int = 200) -> list[dict]:
    from sqlalchemy import func, select

    from eidos.db.models import KbConcept, KbSource
    from eidos.db.session import session_scope

    vid = uuid.UUID(version_id)
    with session_scope() as s:
        q = (select(KbConcept, func.count(KbSource.id)).outerjoin(KbSource, KbSource.concept_id == KbConcept.id)
             .where(KbConcept.scope_id == vid).group_by(KbConcept.id))
        if conflicts:
            q = q.where(KbConcept.status == "conflicting")
        if kind:
            q = q.where(KbConcept.kind == kind)
        rows = s.execute(q.order_by(KbConcept.kind, KbConcept.normalized_label).limit(limit)).all()
        return [{"id": str(c.id), "kind": c.kind, "label": c.label, "status": c.status, "domains": c.domains,
                 "aliases": c.aliases, "sources": n, "applicability": c.applicability} for c, n in rows]


def register(app: typer.Typer) -> None:
    @app.command("kb-list")
    def _kb_list(version_id: str,
                 conflicts: bool = typer.Option(False, "--conflicts", help="only conflicting concepts"),
                 kind: str = typer.Option(None, "--kind", help="legend_symbol | abbreviation | term"),
                 limit: int = typer.Option(200, "--limit"),
                 as_json: bool = typer.Option(False, "--json", help="JSON output")):
        """Knowledge-base concepts of a version (stage kb_build)."""
        rows = kb_list(version_id, conflicts, kind, limit)
        if as_json:
            typer.echo(json.dumps(rows, indent=2, default=str))
            return
        if not rows:
            typer.echo("no knowledge-base concepts" + (" in conflict" if conflicts else "")
                       + " (run preset `evidence` / stage kb_build)")
            return
        for r in rows:
            flag = " [CONFLICTING]" if r["status"] == "conflicting" else ""
            dom = f" {','.join(r['domains'])}" if r["domains"] else ""
            typer.echo(f"{r['kind']:<14} {r['label'][:60]:<60} sources={r['sources']}{dom}{flag}")

    @app.command("kb-lookup")
    def _kb_lookup(term: str,
                   version: Annotated[list[str], typer.Option("--version", help="version id (repeatable)")],
                   other_versions: bool = typer.Option(False, "--other-versions",
                                                       help="also other versions (candidate references)"),
                   limit: int = typer.Option(10, "--limit"),
                   as_json: bool = typer.Option(False, "--json", help="JSON output")):
        """Look a term up in the knowledge base, with its sources."""
        from eidos.kb.lookup import kb_lookup

        res = kb_lookup(term, version, include_other_versions=other_versions, limit=limit)
        if as_json:
            typer.echo(json.dumps(res, indent=2, default=str))
            return
        for e in res:
            tag = " (candidate reference)" if e["candidate_reference"] else ""
            typer.echo(f"{e['concept']} [{e['kind']}, {e['status']}]{tag}")
            for d in e["definitions"]:
                src = d["source"]
                typer.echo(f"    - {d['text']}  (page {src['page_number']}, object {src['object_id']})")
