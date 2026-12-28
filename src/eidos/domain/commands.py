"""CLI: `eidos domain-status VERSION_ID [--json]` - stored domain labels of a version (counts by domain,
status, method and unit level) and the last domain_classify stage summary."""

from __future__ import annotations

import json
import uuid

import typer


def domain_status(version_id: str) -> dict:
    from sqlalchemy import func, select

    from eidos.db.models import DocumentVersion, DomainAssignment
    from eidos.db.session import session_scope

    vid = uuid.UUID(version_id)
    with session_scope() as s:
        v = s.get(DocumentVersion, vid)
        if v is None:
            raise ValueError(f"document version {version_id} not found")
        rows = s.execute(select(DomainAssignment.target_kind, DomainAssignment.domain, DomainAssignment.status,
                                DomainAssignment.method, func.count())
                         .where(DomainAssignment.document_version_id == vid)
                         .group_by(DomainAssignment.target_kind, DomainAssignment.domain, DomainAssignment.status,
                                   DomainAssignment.method)).all()
        stage = (v.stage_status or {}).get("domain_classify")
    by: dict = {"domain": {}, "status": {}, "method": {}, "level": {}}
    for kind, dom, st, meth, n in rows:
        for k, val in (("domain", dom), ("status", st), ("method", meth), ("level", kind)):
            by[k][val] = by[k].get(val, 0) + n
    return {"version_id": version_id, "rows": sum(r[4] for r in rows), **{f"by_{k}": v for k, v in by.items()},
            "stage": stage}


def register(app: typer.Typer) -> None:
    @app.command("domain-status")
    def _domain_status(version_id: str, as_json: bool = typer.Option(False, "--json", help="JSON output")):
        """Engineering-domain labels of a version (stage domain_classify)."""
        try:
            out = domain_status(version_id)
        except ValueError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(1) from e
        if as_json:
            typer.echo(json.dumps(out, indent=2, default=str))
            return
        typer.echo(f"version {version_id}: {out['rows']} domain rows")
        for k in ("domain", "status", "method", "level"):
            vals = out[f"by_{k}"]
            typer.echo(f"  {k:<7} " + (", ".join(f"{a}={b}" for a, b in sorted(vals.items())) or "-"))
        st = out.get("stage") or {}
        if st:
            typer.echo(f"  last run: ok={st.get('ok')} at {st.get('at')} - {st.get('message', '')}")
        else:
            typer.echo("  domain_classify has not run on this version (run preset `evidence`)")
