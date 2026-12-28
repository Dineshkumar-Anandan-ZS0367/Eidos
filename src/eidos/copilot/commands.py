"""BOQ Copilot CLI (`eidos copilot-*`), registered by eidos.cli through `register(app)`.

  eidos copilot-upload PATH... [--project ID]        store original workbook(s) (W)
  eidos copilot-profile WB                           deterministic profile (W)
  eidos copilot-propose WB [--reasoning PROVIDER]    schema proposal (W; LLM)
  eidos copilot-approve WB [--proposal FILE] [--note TEXT] [--actor NAME] [--workflow boq_agent [--sheets S,...]]
                                                     HITL #1 (W); boq_agent: the row-level BOQ agent fills every
                                                     BOQ column (qty, scope, rate, words, amount, contingency, remarks)
  eidos copilot-normalize WB                         requirements from the approved schema (W)
  eidos copilot-run WB [--versions VID,...] [--sheets S,...] [--force] [--wait] [--workflow cell] [--no-critic]
                                                     fill run (R); boq_agent sheets run row by row unless
                                                     --workflow cell
  eidos copilot-commercial-source VERSION [--off]    flag a document version as an approved commercial source
                                                     (BOQ agent prices / amounts come only from such sources)
  eidos copilot-status WB                            status mix + runs (R)
  eidos copilot-spec-propose WB [--reasoning P]     spec check: agent mapping proposal
  eidos copilot-spec-approve WB [--mapping FILE]     spec check: HITL approval of the mapping
  eidos copilot-spec-check WB [--report FILE]        spec check: deterministic check of every row
  eidos copilot-export WB [--draft] [--out DIR]      filled copy with evidence sheet (R)
  eidos copilot-report WB                            evidence report json/md/html (R)
  eidos copilot-eval WB --key FILE [--domain D] [--run RUN] [--out REPORT.md] [--json OUT]   accuracy vs a key
  eidos copilot-eval WB --key FILE --metrics boq [--split dev|heldout] [--no-ragas]   BOQ agent metrics + RAGAS
  eidos copilot-boq-bench WB --key FILE [--patch FILE] [--limit N] [--out MD]   offline benchmark round (no
                                                     answers written; candidate rulesets staged inactive)
  eidos copilot-boq-promote BENCH_ID --approve-by NAME   activate a passed round (refused on an unverified key)
  eidos copilot-boq-rollback [BENCH_ID]              re-activate the versions active before the last promotion
  eidos copilot-run-worker RUN_ID [--attempt N]      background worker (started by the runner)

WB is a workbook id, or a file name (the most recent upload with that name). W's functions are resolved lazily so a
package not built yet only disables its own command.
"""

from __future__ import annotations

import importlib
import json
import uuid
from pathlib import Path
from typing import Annotated

import typer

_W_MODULES = ("eidos.copilot.workbook", "eidos.copilot.workbook.parser", "eidos.copilot.workbook.profiler",
              "eidos.copilot.workbook.schema_agent", "eidos.copilot.requirements")


def w_fn(name: str):
    """W's function `name` from whichever of its modules defines it."""
    for mod in _W_MODULES:
        try:
            m = importlib.import_module(mod)
        except ModuleNotFoundError:
            continue
        fn = getattr(m, name, None)
        if callable(fn):
            return fn
    raise typer.BadParameter(f"{name} is not available yet (workbook package not built)")


def _echo(obj) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str, ensure_ascii=False))


def _dump(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, list):
        return [_dump(x) for x in obj]
    if hasattr(obj, "__table__"):
        return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}
    return obj


def resolve_workbook(ref: str) -> str:
    from sqlalchemy import select

    from eidos.db.models import Workbook
    from eidos.db.session import session_scope

    try:
        return str(uuid.UUID(ref))
    except ValueError:
        pass
    with session_scope() as s:
        wid = s.scalar(select(Workbook.id).where(Workbook.filename == ref).order_by(Workbook.created_at.desc())
                       .limit(1))
    if wid is None:
        raise typer.BadParameter(f"no workbook with id or file name {ref!r}")
    return str(wid)


def register(app: typer.Typer) -> None:
    @app.command("copilot-upload")
    def copilot_upload(paths: list[Path], project: str | None = None):
        """Store original workbook(s) (read-only copies; the files themselves are never modified)."""
        store = w_fn("store_workbook")
        for p in paths:
            kw = {"project_id": project} if project else {}
            wb = store(str(p), p.name, **kw)
            typer.echo(f"{getattr(wb, 'id', wb)}  {p.name}")

    @app.command("copilot-profile")
    def copilot_profile(wb: str):
        """Deterministic workbook profile."""
        res = w_fn("profile_workbook")(resolve_workbook(wb))
        body = getattr(res, "body", None)
        _echo({"id": str(getattr(res, "id", "")), "kind": getattr(res, "kind", None),
               "sheets": [x.get("sheet_name") or x.get("name") for x in (body or {}).get("sheets", [])]
               if isinstance(body, dict) else None} if body is not None else _dump(res))

    @app.command("copilot-propose")
    def copilot_propose(wb: str, reasoning: Annotated[str | None, typer.Option(
            help="provider key for the proposal's reasoning model (default: the copilot setting)")] = None):
        """Schema proposal (reasoning model; reuses an approved template with the same header signature)."""
        from eidos.copilot.caches import set_run_overrides

        if reasoning:
            set_run_overrides({"reasoning_provider": reasoning})
        _echo(_dump(w_fn("propose_schema")(resolve_workbook(wb))))

    @app.command("copilot-approve")
    def copilot_approve(wb: str, proposal: Annotated[Path | None, typer.Option(help="JSON proposal file")] = None,
                        note: str = "approved from the CLI", actor: str = "cli",
                        workflow: Annotated[str | None, typer.Option(
                            help="boq_agent: map every BOQ column to its field and run the row-level agent")] = None,
                        sheets: Annotated[str | None, typer.Option(help="--workflow: these sheets only")] = None):
        """HITL #1: approve the latest proposal (or the edited one in --proposal)."""
        from sqlalchemy import select

        from eidos.copilot.contracts import WorkbookSchemaProposal
        from eidos.db.models import WorkbookProfile
        from eidos.db.session import session_scope

        wid = resolve_workbook(wb)
        approved = None
        if proposal is None and workflow:  # switching workflow keeps the engineer's approved schema (edits kept)
            _row, approved = w_fn("approved_schema")(wid)
        if proposal is not None:
            body = json.loads(proposal.read_text())
        elif approved is not None:
            body = approved.model_dump(mode="json")
        else:
            with session_scope() as s:
                row = s.scalar(select(WorkbookProfile).where(WorkbookProfile.workbook_id == uuid.UUID(wid),
                                                             WorkbookProfile.kind == "proposal")
                               .order_by(WorkbookProfile.created_at.desc()).limit(1))
                if row is None:
                    raise typer.BadParameter("no proposal yet: run copilot-propose first")
                body = dict(row.body or {})
        prop = WorkbookSchemaProposal(**body)
        if workflow:
            if workflow != "boq_agent":
                raise typer.BadParameter("--workflow: boq_agent is the only row-level workflow")
            from eidos.copilot.boq_agent.schema import apply_workflow

            prop, changes = apply_workflow(prop, sheets=[x.strip() for x in sheets.split(",")] if sheets else None)
            _echo({"workflow": workflow, "columns": changes})
            note = f"{note} (workflow {workflow})"
        res = w_fn("approve_schema")(wid, prop, actor, note)
        typer.echo(f"approved: {getattr(res, 'id', res)}")

    @app.command("copilot-normalize")
    def copilot_normalize(wb: str):
        """Requirements (one per target cell) from the approved schema."""
        from collections import Counter

        reqs = w_fn("normalize")(resolve_workbook(wb))
        by_sheet = Counter(getattr(r, "sheet_name", None) for r in reqs)
        by_status = Counter(getattr(r, "status", None) for r in reqs)
        _echo({"total": len(reqs), "by_sheet": dict(by_sheet), "by_status": dict(by_status)})

    @app.command("copilot-run")
    def copilot_run(wb: str, versions: Annotated[str | None, typer.Option(help="evidence version ids, comma-sep.")]
                    = None, sheets: str | None = None, force: bool = False, concurrency: int | None = None,
                    wait: Annotated[bool, typer.Option("--wait", help="run in the foreground until done")] = False,
                    reasoning: Annotated[str | None, typer.Option(help="provider key for this run's reasoning "
                                                                  "(planner, census, adjudication)")] = None,
                    vision: Annotated[str | None, typer.Option(help="provider key for this run's vision "
                                                               "investigation")] = None,
                    gap_reasoning: Annotated[str | None, typer.Option(
                        help="provider key for the 'nothing stated' computation planner (e.g. a thinking model)")]
                    = None,
                    census_reasoning: Annotated[str | None, typer.Option(
                        help="provider key for the census spec + allocation judgment calls (e.g. a thinking model)")]
                    = None,
                    workflow: Annotated[str | None, typer.Option(
                        help="cell: answer boq_agent sheets cell by cell (per-cell graph) instead of row by row")]
                    = None,
                    critic: Annotated[bool, typer.Option(help="BOQ agent: independent critic (verifier_llm)")]
                    = True):
        """Fill run over the workbook's requirements (background unless --wait)."""
        from eidos.copilot import runner

        opts = {"force": force}
        if workflow:
            opts["workflow"] = workflow
        if not critic:
            opts["critic"] = False
        st = {k: v for k, v in (("reasoning_provider", reasoning), ("vision_provider", vision),
                                ("gap_reasoning_provider", gap_reasoning),
                                ("census_provider", census_reasoning)) if v}
        if st:  # this run only; the app's profile models are unchanged
            opts["settings"] = st
            if wait:
                raise typer.BadParameter("--reasoning/--vision/--gap-reasoning need a background run (no --wait)")
        if versions:
            opts["version_ids"] = [v.strip() for v in versions.split(",") if v.strip()]
        if sheets:
            opts["sheets"] = [v.strip() for v in sheets.split(",") if v.strip()]
        if concurrency:
            opts["concurrency"] = concurrency
        try:
            run = runner.start_run(resolve_workbook(wb), opts, launch="inline" if wait else "process")
        except runner.RunError as e:
            raise typer.BadParameter(str(e)) from None
        if wait:
            run = runner.get_run(run["id"], events=False)
        _echo({k: run.get(k) for k in ("id", "state", "progress", "error")})

    @app.command("copilot-commercial-source")
    def copilot_commercial_source(version: str, off: Annotated[bool, typer.Option(
            "--off", help="remove the flag")] = False, actor: str = "cli"):
        """Flag a document version as an APPROVED commercial source (price schedule, priced BOQ, offer): the BOQ
        agent reads unit rates / amounts / contingency only from flagged versions."""
        from eidos.audit import record
        from eidos.copilot.boq_agent import config as bcfg
        from eidos.db.models import DocumentVersion
        from eidos.db.session import session_scope

        key = str(bcfg.commercial_settings()[0].get("metadata_key") or "commercial_source")
        with session_scope() as s:
            dv = s.get(DocumentVersion, uuid.UUID(version))
            if dv is None:
                raise typer.BadParameter(f"document version not found: {version}")
            before = dict(dv.metadata_ or {})
            meta = dict(before)
            if off:
                meta.pop(key, None)
            else:
                meta[key] = {"by": actor}
            dv.metadata_ = meta
            record(s, "copilot.commercial_source_" + ("off" if off else "on"), "document_version", dv.id,
                   f"commercial source {'removed' if off else 'approved'}", {"before": before, "after": meta},
                   actor=actor)
        _echo({"document_version_id": version, key: not off})

    @app.command("copilot-status")
    def copilot_status(wb: str):
        """Status mix per sheet and the workbook's runs."""
        from eidos.copilot import answers, runner

        wid = resolve_workbook(wb)
        _echo({"workbook_id": wid, **answers.status_counts(wid),
               "runs": [{k: r.get(k) for k in ("id", "state", "progress", "created_at")}
                        for r in runner.list_runs(workbook_id=wid, limit=5)]})

    @app.command("copilot-export")
    def copilot_export(wb: str, draft: Annotated[bool, typer.Option("--draft", help="all answers, status colours")]
                       = False, out: Path | None = None):
        """Filled copy of the original (approved values only unless --draft) + Copilot Evidence sheet."""
        from eidos.copilot import writeback

        try:
            res = writeback.export_detail(resolve_workbook(wb), approved_only=not draft, out_dir=out, actor="cli")
        except writeback.ExportIntegrityError as e:
            _echo({"error": str(e), "mismatches": e.mismatches[:20]})
            raise typer.Exit(1) from None
        except writeback.ExportError as e:
            raise typer.BadParameter(str(e)) from None
        _echo({"path": res["path"], "written": len(res["written"]), "skipped": len(res["skipped"]),
               "notes": res["notes"]})

    @app.command("copilot-report")
    def copilot_report(wb: str):
        """Evidence report (JSON + Markdown + HTML)."""
        from eidos.copilot import report

        p = report.evidence_report(resolve_workbook(wb))
        typer.echo(f"{p}\n{p.with_suffix('.md')}\n{p.with_suffix('.html')}")

    @app.command("copilot-spec-propose")
    def copilot_spec_propose(wb: str, reasoning: Annotated[str | None, typer.Option(
            help="provider key for the mapping agent (default: the copilot reasoning provider)")] = None,
                             versions: Annotated[str | None, typer.Option(help="evidence version ids, comma-sep.")]
                             = None):
        """Specification check, step 1: the agent proposes the spec mapping (engineer approves it next)."""
        from eidos.copilot import spec_check
        from eidos.copilot.caches import set_run_overrides

        if reasoning:
            set_run_overrides({"reasoning_provider": reasoning})
        body = spec_check.propose_mapping(resolve_workbook(wb), version_ids=[v.strip() for v in versions.split(",")]
                                          if versions else None)
        _echo({"mapping": body["mapping"], "errors": body["errors"], "repaired": body["repaired"],
               "model": body["model"]})

    @app.command("copilot-spec-approve")
    def copilot_spec_approve(wb: str, mapping: Annotated[Path | None, typer.Option(help="edited mapping JSON")] = None,
                             note: str = "approved from the CLI", actor: str = "cli"):
        """Specification check, HITL: approve the proposed (or an edited) spec mapping."""
        from eidos.copilot import spec_check

        m = json.loads(mapping.read_text()) if mapping is not None else None
        typer.echo(f"approved: {spec_check.approve_mapping(resolve_workbook(wb), m, actor=actor, note=note)}")

    @app.command("copilot-spec-check")
    def copilot_spec_check(wb: str, report: Annotated[Path | None, typer.Option(help="write a markdown report")]
                           = None, xlsx: Annotated[Path | None, typer.Option(help="write a review workbook")] = None):
        """Specification check, step 2: deterministic check of every row against the approved mapping."""
        from eidos.copilot import spec_check

        res = spec_check.run_check(resolve_workbook(wb))
        if report is not None:
            report.write_text(spec_check.report_markdown(res))
        if xlsx is not None:
            spec_check.report_xlsx(res, xlsx)
        _echo(res["summary"])

    @app.command("copilot-pid-index")
    def copilot_pid_index(version: Annotated[str, typer.Argument(help="document version id of the pack")],
                          pages: Annotated[str | None, typer.Option(help="page numbers / ranges, e.g. "
                                                                         "7377-7389,995 (default: every drawing page)")]
                          = None,
                          refresh: Annotated[bool, typer.Option(help="re-index pages already indexed")] = False):
        """P&ID symbol index (figure-8 blinds, spacers with their line numbers), built once per version and cached
        per page; Piping count rows use it at answer time."""
        from eidos.copilot import pid_takeoff

        sel = None
        if pages:
            sel = []
            for part in pages.split(","):
                a, _, b = part.strip().partition("-")
                sel += list(range(int(a), int(b or a) + 1))
        last = {"n": 0}

        def progress(d):
            n = d["indexed"] + d["cached"] + d["failed"]
            if n - last["n"] >= 10 or n == d["pages"]:
                last["n"] = n
                typer.echo(f"  {n}/{d['pages']} pages, {d['symbols']} symbols, {d['failed']} failed")

        res = pid_takeoff.build_index(version, pages=sel, refresh=refresh, progress=progress)
        typer.echo(json.dumps(res, indent=2))

    @app.command("copilot-eval")
    def copilot_eval(wb: str, key: Annotated[Path, typer.Option(help="answer key: CSV / YAML / xlsx (wide)")],
                     domain: Annotated[str | None, typer.Option(help="domain of every key cell (else the key's "
                                                                     "domain column / the requirement discipline)")]
                     = None,
                     run: Annotated[str | None, typer.Option(help="evaluate this run's answers instead of the "
                                                                  "current ones")] = None,
                     out: Annotated[Path | None, typer.Option(help="write a markdown report")] = None,
                     json_out: Annotated[Path | None, typer.Option("--json", help="write the full result as JSON")]
                     = None,
                     metrics: Annotated[str | None, typer.Option(
                         help="boq: BOQ agent metrics (answerable vs abstention, coverage, attribution, cost) + RAGAS")]
                     = None,
                     split: Annotated[str | None, typer.Option(help="--metrics boq: key rows of this split only "
                                                                    "(dev / heldout)")] = None,
                     ragas: Annotated[bool, typer.Option(help="--metrics boq: RAGAS with the verifier_llm judge")]
                     = True):
        """Accuracy of the workbook's answers against an answer key, per domain (read-only)."""
        from eidos.copilot import evaluation

        if not key.exists():
            raise typer.BadParameter(f"key file not found: {key}")
        if metrics == "boq":
            from eidos.copilot.boq_agent.metrics import report as boq_report

            res = boq_report.run(resolve_workbook(wb), key, run_id=run, split=split, ragas=ragas)
            if out is not None:
                out.write_text(boq_report.markdown(res))
            if json_out is not None:
                json_out.write_text(boq_report.to_json(res))
            _echo({"overall": res["overall"], "costs": res["costs"],
                   "ragas": {k: (m.get("mean") if m.get("computed") else "not computed")
                             for k, m in (res["ragas"].get("metrics") or {}).items()},
                   "key_unverified_rows": res["key_unverified_rows"]})
            return
        if metrics:
            raise typer.BadParameter("--metrics: boq is the only metric set")
        try:
            res = evaluation.evaluate_workbook(resolve_workbook(wb), key, domain=domain, run_id=run)
        except evaluation.KeyError_ as e:
            raise typer.BadParameter(str(e)) from None
        if out is not None:
            out.write_text(evaluation.report_markdown(res))
        if json_out is not None:
            json_out.write_text(evaluation.to_json(res))
        _echo({"workbook_id": res["workbook_id"], "run_id": res["run_id"], "key_cells": res["key_cells"],
               "domains": {d: {k: m[k] for k in ("key_cells", "matched", "cell_accuracy_exact",
                                                 "cell_accuracy_tolerance", "value", "unsupported_answer_rate",
                                                 "not_found", "existing_preservation", "unit_accuracy",
                                                 "calculation_accuracy", "applicability",
                                                 "traceability_completeness", "human_review_rate")}
                           for d, m in res["domains"].items()}})

    @app.command("copilot-boq-bench")
    def copilot_boq_bench(wb: str, key: Annotated[Path, typer.Option(help="BOQ answer key CSV (split + verified "
                                                                          "columns)")],
                          patch: Annotated[Path | None, typer.Option(
                              help="candidate config patch (YAML / JSON: {ruleset_key: then-block}); default: "
                                   "proposed from the dev failure groups")] = None,
                          no_candidate: Annotated[bool, typer.Option(
                              "--baseline-only", help="only measure the baseline (no candidate staged)")] = False,
                          limit: Annotated[int | None, typer.Option(help="rows per split (cost bound)")] = None,
                          concurrency: Annotated[int, typer.Option(help="rows run in parallel")] = 4,
                          noise_check: Annotated[bool, typer.Option(
                              help="run the dev baseline twice; a gain must exceed the spread of the two runs")]
                          = True,
                          critic: Annotated[bool | None, typer.Option("--critic/--no-critic")] = None,
                          out: Annotated[Path | None, typer.Option(help="write a markdown report")] = None,
                          json_out: Annotated[Path | None, typer.Option("--json", help="write the result as JSON")]
                          = None, actor: str = "cli"):
        """Offline benchmark round of the BOQ agent: dev baseline -> failure groups -> candidate rulesets (staged
        INACTIVE) -> dev / held-out comparison. Writes no answers. Promote with copilot-boq-promote."""
        from eidos.copilot.boq_agent import benchmark

        if not key.exists():
            raise typer.BadParameter(f"key file not found: {key}")
        given = None
        if patch is not None:
            import yaml

            given = yaml.safe_load(patch.read_text()) or {}
            if not isinstance(given, dict) or not all(isinstance(v, dict) for v in given.values()):
                raise typer.BadParameter("--patch: a mapping {ruleset_key: {setting: value}}")
        opts = {"critic": critic} if critic is not None else {}
        res = benchmark.bench(resolve_workbook(wb), key, patch=given, auto=not no_candidate, limit=limit,
                              options=opts, actor=actor, concurrency=concurrency,
                              noise_check=noise_check)
        if out is not None:
            out.write_text(benchmark.markdown(res))
        if json_out is not None:
            json_out.write_text(json.dumps(res, indent=2, default=str))
        _echo({"bench_id": res["bench_id"], "passed": res["passed"], "staged": res["staged"],
               "reasons": res["reasons"], "gate": res["gate"],
               "baseline_dev": res["baseline"]["dev"]["metrics"], "key_unverified_cells": res["key_unverified_cells"]})

    @app.command("copilot-boq-promote")
    def copilot_boq_promote(bench_id: str, approve_by: Annotated[str, typer.Option(
            help="the engineer approving the configuration change")],
                            key: Annotated[Path | None, typer.Option(help="re-check this key file is verified")]
                            = None):
        """Activate a passed bench round's staged rulesets (refused while the key has unverified cells)."""
        from eidos.copilot.boq_agent import benchmark

        try:
            _echo(benchmark.promote(bench_id, approve_by=approve_by, key_path=key))
        except benchmark.BenchBlocked as e:
            raise typer.BadParameter(str(e)) from None

    @app.command("copilot-boq-rollback")
    def copilot_boq_rollback(bench_id: Annotated[str | None, typer.Argument()] = None, actor: str = "cli"):
        """Re-activate the ruleset versions that were active before the last (or the given) bench promotion."""
        from eidos.copilot.boq_agent import benchmark

        try:
            _echo(benchmark.rollback(bench_id, actor=actor))
        except benchmark.BenchBlocked as e:
            raise typer.BadParameter(str(e)) from None

    @app.command("copilot-run-worker", hidden=True)
    def copilot_run_worker(run_id: str, attempt: int = 1):
        """Execute a copilot run (started by eidos.copilot.runner; not meant to be called by hand)."""
        from eidos.copilot.runner import worker_main

        raise typer.Exit(worker_main(run_id, attempt))
