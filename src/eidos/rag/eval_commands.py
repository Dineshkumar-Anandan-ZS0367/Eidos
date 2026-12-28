"""CLI: `eidos rag-eval --set eval.yaml --version VID [--modes lexical,text,visual,graph,combined,agent,agent_v2]
[--k 10] [--json] [--out report.json]` (gold-set format: eidos.rag.eval / docs/DOMAIN_KB.md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer


def register(app: typer.Typer) -> None:
    @app.command("rag-eval")
    def _rag_eval(gold_set: Annotated[Path, typer.Option("--set", exists=True, dir_okay=False, help="gold YAML")],
                  version: Annotated[str, typer.Option("--version", help="document version id")],
                  modes: str = typer.Option("lexical,text,visual,graph,combined,agent", "--modes"),
                  k: int = typer.Option(10, "--k", min=1),
                  as_json: bool = typer.Option(False, "--json", help="JSON report on stdout"),
                  out: Annotated[Path | None, typer.Option("--out", help="also write the JSON report here")] = None):
        """Evaluate retrieval modes and the evidence agent on a gold question set."""
        from eidos.rag.eval import format_report, load_gold, run_eval

        try:
            gold = load_gold(gold_set)
            report = run_eval(gold, version, [m.strip() for m in modes.split(",") if m.strip()], k=k)
        except ValueError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2) from e
        if out:
            out.write_text(json.dumps(report, indent=2, default=str))
        typer.echo(json.dumps(report, indent=2, default=str) if as_json else format_report(report))
