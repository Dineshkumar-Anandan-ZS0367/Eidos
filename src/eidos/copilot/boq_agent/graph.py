"""The row-level BOQ agent graph (LangGraph StateGraph over RowState).

    resolve_row -> plan_queries -> [Send per worker] retrieve_worker -> merge_evidence -> eval_retrieval
      eval_retrieval --route=retrieve--> targeted_queries -> [Send] retrieve_worker ...      (loop 1, bounded rounds)
                     --route=answer----> compute_fields -> validate_fields -> eval_answers
      eval_answers   --route=retrieve--> targeted_queries ... -> compute_fields(pending fields only)
                     --route=recompute-> compute_fields(pending fields + dependents)          (loop 2, bounded)
                     --route=finalize--> finalize -> persist_row -> END
    any node error -> fail -> persist_row (every field NEEDS_REVIEW with the error)

Budgets (copilot_boq_agent.budgets) bound queries, retrieval rounds, recomputes per field, model calls, tokens and
wall time; an exhausted budget ends the loop with the best validated result and an explicit unresolved status -
never an acceptance. Model clients live outside the state (runtime); the state is JSON (checkpointable).
"""

from __future__ import annotations

import logging
import threading
import time
import traceback
from functools import lru_cache

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from eidos.copilot.boq_agent import (
    answer_agent,
    evaluator,
    evidence_bundle,
    query_plan,
    runtime,
    validators,
    workers,
)
from eidos.copilot.boq_agent import config as bcfg
from eidos.copilot.boq_agent.rows import BoqRow
from eidos.copilot.boq_agent.state import RowQueryPlan, RowState

log = logging.getLogger(__name__)

ACCEPTED = ("FOUND", "CALCULATED", "NOT_APPLICABLE")


def _row(state: RowState) -> BoqRow:
    return BoqRow.from_dict(state["row"])


def _cfgs(state: RowState) -> tuple[dict, dict, dict]:
    opts = state.get("options") or {}
    acfg = opts.get("_acfg") or bcfg.agent_settings()[0]
    disc = (state.get("row") or {}).get("discipline")
    qcfg = opts.get("_qcfg") or bcfg.query_settings(disc)[0]
    vcfg = opts.get("_vcfg") or bcfg.validation_settings(disc)[0]
    return acfg, qcfg, vcfg


def _guard(name: str):
    def deco(fn):
        def node(state: RowState) -> dict:
            if state.get("error"):
                return {}
            t0 = time.perf_counter()
            try:
                out = fn(state) or {}
            except Exception as e:  # noqa: BLE001 - one row must never break a run
                log.warning("boq row %s failed at %s: %r", (state.get("row") or {}).get("row"), name, e)
                return {"error": {"node": name, "error": f"{type(e).__name__}: {e}"[:500],
                                  "trace": traceback.format_exc()[-2000:]}}
            out.setdefault("trace", [])
            out["trace"] = [*out["trace"], {"node": name, "ms": round((time.perf_counter() - t0) * 1000, 1),
                                            **({"route": out["route"]} if out.get("route") else {})}]
            return out
        node.__name__ = f"node_{name}"
        return node
    return deco


# ---------------------------------------------------------------------------------------------- nodes
@_guard("resolve_row")
def n_resolve_row(state: RowState) -> dict:
    row = _row(state)
    acfg, _q, _v = _cfgs(state)
    opts = state.get("options") or {}
    targets = [f for f in (opts.get("fields") or row.target_fields) if f in row.fields]
    now = time.time()
    budget_s = (acfg.get("budgets") or {}).get("max_seconds_per_row")
    ccfg, _ = bcfg.commercial_settings()
    return {"workbook_id": row.workbook_id, "sheet_name": row.sheet_name, "row_id": row.row,
            "boq_item_id": row.boq_item_id, "parent_section": row.parent_section,
            "parent_description": row.parent_description, "item_description": row.description,
            "target_fields": targets, "started_at": now, "deadline": now + float(budget_s) if budget_s else None,
            "retry_count": {"retrieval": 0, "fields": {}}, "token_usage": state.get("token_usage") or {},
            "computed_fields": {}, "retrieval_round": 0, "evidence_bundle": [],
            "commercial_versions": workers.commercial_versions(list(state.get("document_id") or []), ccfg)}


@_guard("plan_queries")
def n_plan_queries(state: RowState) -> dict:
    row = _row(state)
    acfg, qcfg, _v = _cfgs(state)
    meter = runtime.Meter()
    budget = runtime.budget_of(state, acfg)
    want_model = (acfg.get("queries") or {}).get("refine_with_model", True) and \
        (state.get("options") or {}).get("refine_queries", True)
    client = runtime.reasoning_client(meter, budget.allows) if want_model else None
    plan = query_plan.plan_row(row, state.get("target_fields"), client=client, use_model=bool(client),
                               qcfg=qcfg, acfg=acfg)
    cap = int((acfg.get("budgets") or {}).get("max_queries_per_row") or 14)
    queries = [q.model_dump(mode="json") for q in plan.applicable][:cap]
    return {"query_plan": plan.model_dump(mode="json"), "pending_queries": queries, "executed_queries": queries,
            "token_usage": runtime.merge_usage(state.get("token_usage"), meter)}


def dispatch(state: RowState):
    """Send one retrieve_worker task per worker of the pending queries (none -> straight to merge)."""
    if state.get("error"):
        return "fail"
    by_worker = workers.tasks(state.get("pending_queries") or [])
    if not by_worker:
        return "merge_evidence"
    base = {"row": state["row"], "document_id": list(state.get("document_id") or []),
            "options": state.get("options") or {}, "retrieval_round": int(state.get("retrieval_round") or 0),
            "commercial_versions": list(state.get("commercial_versions") or [])}
    return [Send("retrieve_worker", {**base, "_worker": w, "_queries": qs}) for w, qs in by_worker.items()]


def n_retrieve_worker(state: dict) -> dict:
    """One worker's retrieval (a Send task: its own input, its result appended to retrieval_results)."""
    acfg, qcfg, _v = _cfgs(state)
    opts = state.get("options") or {}
    res = workers.run_worker(state["_worker"], state["_queries"], state["row"], list(state.get("document_id") or []),
                             acfg=acfg, qcfg=qcfg, commercial_vids=list(state.get("commercial_versions") or []),
                             round_no=int(state.get("retrieval_round") or 0),
                             use_cache=False if opts.get("use_cache") is False else None)
    res["query_defs"] = [{"query_id": q["query_id"], "target_fields": q.get("target_fields")}
                         for q in state["_queries"]]
    return {"retrieval_results": [res]}


@_guard("merge_evidence")
def n_merge_evidence(state: RowState) -> dict:
    acfg, qcfg, vcfg = _cfgs(state)
    rnd = int(state.get("retrieval_round") or 0)
    results = [r for r in state.get("retrieval_results") or [] if int(r.get("round") or 0) == rnd]
    plan = RowQueryPlan(**state["query_plan"])
    new, m = evidence_bundle.build(state["row"], plan, results, vcfg=vcfg, acfg=acfg,
                                   patterns=qcfg.get("spec_token_patterns"))
    cap = int((acfg.get("retrieval") or {}).get("max_evidence") or 48)
    bundle = evidence_bundle.merge(state.get("evidence_bundle") or [], new, cap)
    metrics = dict(state.get("retrieval_metrics") or {})
    metrics[f"round_{rnd}"] = {**m, "workers": {r["worker"]: {"items": len(r.get("items") or []),
                                                              "skipped": r.get("skipped"), "error": r.get("error"),
                                                              "ms": r.get("ms")} for r in results}}
    metrics["bundle"] = len(bundle)
    return {"evidence_bundle": bundle, "retrieval_metrics": metrics, "pending_queries": []}


def _max_rounds(acfg: dict) -> int:
    return int((acfg.get("budgets") or {}).get("max_retrieval_rounds") or 0)


@_guard("eval_retrieval")
def n_eval_retrieval(state: RowState) -> dict:
    row = _row(state)
    acfg, _q, _v = _cfgs(state)
    fields = list(state.get("target_fields") or [])
    pending = list(state.get("pending_fields") or [])
    cov, fbs = evaluator.retrieval(row, state["query_plan"], state.get("evidence_bundle") or [],
                                   pending or fields, round_no=int(state.get("retrieval_round") or 0),
                                   commercial_versions=list(state.get("commercial_versions") or []))
    budget = runtime.budget_of(state, acfg)
    retry = [f for f in fbs if f["decision"] == "retry_retrieval"]
    rounds_left = int((state.get("retry_count") or {}).get("retrieval") or 0) < _max_rounds(acfg)
    route = "retrieve" if retry and rounds_left and budget.allows("queries") and not budget.timed_out() else "answer"
    return {"evidence_coverage": {**(state.get("evidence_coverage") or {}), **cov}, "open_feedback": fbs,
            "evaluator_feedback": fbs, "route": route}


@_guard("targeted_queries")
def n_targeted_queries(state: RowState) -> dict:
    row = _row(state)
    acfg, qcfg, _v = _cfgs(state)
    budget = runtime.budget_of(state, acfg)
    rnd = int(state.get("retrieval_round") or 0) + 1
    limit = min(budget.remaining("queries") or 0, int((acfg.get("queries") or {}).get("max_targeted_per_round")
                                                      or 4))
    qs = query_plan.targeted_queries(row, RowQueryPlan(**state["query_plan"]), state.get("open_feedback") or [],
                                     state.get("executed_queries") or [], rnd, qcfg=qcfg, limit=max(0, limit))
    rc = dict(state.get("retry_count") or {})
    rc["retrieval"] = int(rc.get("retrieval") or 0) + 1
    fields = sorted({f["field"] for f in state.get("open_feedback") or [] if f.get("decision") == "retry_retrieval"})
    out = {"retry_count": rc, "retrieval_round": rnd,
           "pending_queries": [q.model_dump(mode="json") for q in qs],
           "executed_queries": [q.model_dump(mode="json") for q in qs]}
    if state.get("computed_fields"):  # after answers: recompute only the fields that asked for more evidence
        out["pending_fields"] = _with_dependents(fields, acfg, state.get("target_fields") or [])
    return out


def _with_dependents(fields: list[str], acfg: dict, targets: list[str]) -> list[str]:
    return answer_agent.ordered([f for f in bcfg.dependents(set(fields), acfg) if f in fields or f in targets])


@_guard("compute_fields")
def n_compute_fields(state: RowState) -> dict:
    row = _row(state)
    acfg, _q, vcfg = _cfgs(state)
    meter = runtime.Meter()
    budget = runtime.budget_of(state, acfg)
    fields = list(state.get("pending_fields") or state.get("target_fields") or [])
    allow_vlm = bool((acfg.get("answer") or {}).get("investigate", True)) and budget.allows("vlm") and \
        (state.get("options") or {}).get("investigate", True) is not False
    rc = state.get("retry_count") or {}
    results = answer_agent.compute(
        row, state.get("evidence_bundle") or [], fields, state.get("computed_fields") or {},
        client=runtime.reasoning_client(meter, budget.allows),
        vision_client=runtime.vision_client(meter, budget.allows) if allow_vlm else None, allow_vlm=allow_vlm,
        vcfg=vcfg, commercial_versions=list(state.get("commercial_versions") or []),
        attempts={f: (state.get("computed_fields") or {}).get(f, {}).get("attempts") or 0 for f in fields})
    return {"computed_fields": results, "token_usage": runtime.merge_usage(state.get("token_usage"), meter),
            "retry_count": rc, "answer_metrics": {**(state.get("answer_metrics") or {}),
                                                  "computed": [*((state.get("answer_metrics") or {})
                                                                 .get("computed") or []), fields]}}


@_guard("validate_fields")
def n_validate_fields(state: RowState) -> dict:
    row = _row(state)
    _a, _q, vcfg = _cfgs(state)
    by_id = {b["evidence_id"]: b for b in state.get("evidence_bundle") or []}
    results = dict(state.get("computed_fields") or {})
    checks = dict(state.get("validation_results") or {})
    for f in list(state.get("pending_fields") or state.get("target_fields") or []):
        if f not in results:
            continue
        c = validators.validate_field(results[f], row, by_id, results, vcfg)
        checks[f] = c
        results[f] = {**results[f], "checks": c}
    return {"validation_results": checks, "computed_fields": results}


@_guard("eval_answers")
def n_eval_answers(state: RowState) -> dict:
    row = _row(state)
    acfg, _q, vcfg = _cfgs(state)
    meter = runtime.Meter()
    budget = runtime.budget_of(state, acfg)
    fields = list(state.get("pending_fields") or state.get("target_fields") or [])
    critic, cinfo = (None, {})
    if (acfg.get("critic") or {}).get("enabled", True) and (state.get("options") or {}).get("critic", True):
        critic, cinfo = runtime.critic_client(meter, acfg.get("critic") or {}, budget.allows)
    rnd = int(state.get("retrieval_round") or 0)
    fbs, info = evaluator.answers(row, state["query_plan"], state.get("computed_fields") or {},
                                  state.get("validation_results") or {}, state.get("evidence_bundle") or [],
                                  round_no=rnd, critic_client=critic, critic_info=cinfo, acfg=acfg, vcfg=vcfg,
                                  fields=fields)
    usage = runtime.merge_usage(state.get("token_usage"), meter)
    st = {**state, "token_usage": usage}
    budget = runtime.budget_of(st, acfg)
    rc = dict(state.get("retry_count") or {})
    per_field = dict(rc.get("fields") or {})
    max_re = int((acfg.get("budgets") or {}).get("max_recompute_per_field") or 0)
    retry = [f for f in fbs if f["decision"] == "retry_retrieval"]
    recompute = [f["field"] for f in fbs if f["decision"] == "recompute"
                 and int(per_field.get(f["field"]) or 0) < max_re]
    rounds_left = int(rc.get("retrieval") or 0) < _max_rounds(acfg)
    route = "finalize"
    pending: list[str] = []
    if budget.timed_out():
        route = "finalize"
    elif retry and rounds_left and budget.allows("queries"):
        route = "retrieve"
    elif recompute and budget.allows("llm"):
        route = "recompute"
        pending = _with_dependents(sorted(set(recompute)), acfg, state.get("target_fields") or [])
        for f in pending:
            per_field[f] = int(per_field.get(f) or 0) + 1
        rc["fields"] = per_field
    am = {**(state.get("answer_metrics") or {}), "critic": info.get("critic")}
    ff = dict(state.get("field_feedback") or {})
    for f in fields:
        ff[f] = [x for x in fbs if x.get("field") == f]
    return {"evaluator_feedback": fbs, "open_feedback": fbs, "field_feedback": ff, "route": route,
            "pending_fields": pending, "retry_count": rc, "token_usage": usage, "answer_metrics": am}


@_guard("finalize")
def n_finalize(state: RowState) -> dict:
    row = _row(state)
    acfg, _q, _v = _cfgs(state)
    results = {f: dict(r) for f, r in (state.get("computed_fields") or {}).items()}
    open_fb = [x for fl in (state.get("field_feedback") or {}).values() for x in fl if x.get("decision") != "accept"]
    budget = runtime.budget_of(state, acfg)
    probe_cache: dict = {}
    for f, r in results.items():
        mine = [x for x in open_fb if x.get("field") == f]
        if mine and r.get("status") in ("FOUND", "CALCULATED", "AMBIGUOUS", "CONFLICTING", "NEEDS_REVIEW"):
            why = "; ".join(f"{x['failure_type']}: {x.get('missing_requirement') or ''}".strip() for x in mine)
            r["status"] = "CONFLICTING" if r.get("status") == "CONFLICTING" else "NEEDS_REVIEW"
            r["reason"] = (f"unresolved ({'budget exhausted' if budget.timed_out() else 'evaluator'}): {why}; "
                           + (r.get("reason") or ""))[:1000]
        if r.get("status") == "NOT_FOUND":
            proof = evaluator.absence_proof(row, f, state.get("query_plan") or {}, state.get("executed_queries") or [],
                                            state.get("evidence_bundle") or [], list(state.get("document_id") or []),
                                            acfg, probe_cache=probe_cache)
            r["absence_proof"] = {**proof, **(r.get("absence_proof") or {})}  # a specific proof keeps its kind
            if not proof.get("valid"):
                r["status"] = "NEEDS_REVIEW"
                r["reason"] = (proof.get("review") or "the field was not searched for") + "; " + (r.get("reason")
                                                                                                  or "")
    statuses = [r.get("status") for r in results.values()]
    if statuses and all(s in ACCEPTED for s in statuses):
        final = "complete"
    elif any(s in ("NEEDS_REVIEW", "AMBIGUOUS", "CONFLICTING") for s in statuses):
        final = "needs_review"
    elif any(s in ("FOUND", "CALCULATED") for s in statuses):
        final = "partial"
    else:
        final = "not_found"
    record = {"boq_item_id": row.boq_item_id, "workbook_id": row.workbook_id, "sheet_name": row.sheet_name,
              "row": row.row, "serial": row.serial, "description": row.description, "unit": row.unit_raw,
              "parent_section": row.parent_section, "parent_description": row.parent_description,
              "fields": {f: {k: r.get(k) for k in ("cell", "value", "unit", "status", "confidence", "evidence_ids",
                                                    "reason")} for f, r in results.items()}}
    return {"computed_fields": results, "final_status": final, "final_boq_record": record,
            "execution_time": round(time.time() - float(state.get("started_at") or time.time()), 3)}


def n_fail(state: RowState) -> dict:
    err = state.get("error") or {"node": "?", "error": "unknown error"}
    try:
        row = _row(state)
    except Exception:  # noqa: BLE001 - nothing to write without a row
        return {"final_status": "failed"}
    results = dict(state.get("computed_fields") or {})
    for f in state.get("target_fields") or row.target_fields:
        req = row.fields.get(f) or {}
        results[f] = {**(results.get(f) or {}), "field_name": f, "cell": (req.get("target") or {}).get("cell"),
                      "requirement_id": req.get("id"), "status": "NEEDS_REVIEW", "value": None,
                      "normalized_value": None, "answer": None,
                      "reason": f"could not be answered automatically (failed at {err.get('node')}): "
                                f"{err.get('error')}"[:1000]}
    return {"computed_fields": results, "final_status": "failed",
            "execution_time": round(time.time() - float(state.get("started_at") or time.time()), 3)}


def n_persist_row(state: RowState) -> dict:
    if (state.get("options") or {}).get("persist") is False:
        return {"persisted": {"skipped": "persist disabled"}}
    from eidos.copilot.boq_agent import writer

    try:
        return {"persisted": writer.persist_row(state)}
    except Exception as e:
        log.exception("could not persist BOQ row %s", (state.get("row") or {}).get("row"))
        return {"persisted": {"error": f"{type(e).__name__}: {e}"[:500]}}


# ---------------------------------------------------------------------------------------------- routing
def _route(*allowed: str):
    def r(state: RowState) -> str:
        if state.get("error"):
            return "fail"
        route = state.get("route")
        return route if route in allowed else allowed[-1]
    return r


@lru_cache(maxsize=4)
def _compiled():
    return build_row_graph().compile()


_SAVERS: dict[str, object] = {}
_COMPILED_WITH: dict[str, object] = {}
_SAVER_LOCK = threading.Lock()


def checkpointer():
    """PostgresSaver on the application database (one connection pool per database URL); tables created once."""
    from eidos.settings import get_settings

    url = str(get_settings().database_url).replace("postgresql+psycopg://", "postgresql://")
    with _SAVER_LOCK:
        saver = _SAVERS.get(url)
        if saver is None:
            from langgraph.checkpoint.postgres import PostgresSaver
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            pool = ConnectionPool(url, min_size=0, max_size=8, open=True,
                                  kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
            saver = PostgresSaver(pool)
            saver.setup()
            _SAVERS[url] = saver
            _COMPILED_WITH[url] = build_row_graph().compile(checkpointer=saver)
        return saver, _COMPILED_WITH[url]


def _checkpointing(options: dict, run_id: str | None) -> bool:
    if not run_id or (options or {}).get("checkpoint") is False:
        return False
    acfg = (options or {}).get("_acfg") or bcfg.agent_settings()[0]
    return bool((acfg.get("checkpoint") or {}).get("enabled", True))


def build_row_graph() -> StateGraph:
    g = StateGraph(RowState)
    for name, fn in (("resolve_row", n_resolve_row), ("plan_queries", n_plan_queries),
                     ("retrieve_worker", n_retrieve_worker), ("merge_evidence", n_merge_evidence),
                     ("eval_retrieval", n_eval_retrieval), ("targeted_queries", n_targeted_queries),
                     ("compute_fields", n_compute_fields), ("validate_fields", n_validate_fields),
                     ("eval_answers", n_eval_answers), ("finalize", n_finalize), ("fail", n_fail),
                     ("persist_row", n_persist_row)):
        g.add_node(name, fn)
    g.add_edge(START, "resolve_row")
    g.add_conditional_edges("resolve_row", lambda s: "fail" if s.get("error") else "plan_queries",
                            ["plan_queries", "fail"])
    g.add_conditional_edges("plan_queries", dispatch, ["retrieve_worker", "merge_evidence", "fail"])
    g.add_conditional_edges("targeted_queries", dispatch, ["retrieve_worker", "merge_evidence", "fail"])
    g.add_edge("retrieve_worker", "merge_evidence")
    g.add_conditional_edges("merge_evidence", lambda s: "fail" if s.get("error") else "eval_retrieval",
                            ["eval_retrieval", "fail"])
    g.add_conditional_edges("eval_retrieval", _route("retrieve", "answer"),
                            {"retrieve": "targeted_queries", "answer": "compute_fields", "fail": "fail"})
    g.add_conditional_edges("compute_fields", lambda s: "fail" if s.get("error") else "validate_fields",
                            ["validate_fields", "fail"])
    g.add_conditional_edges("validate_fields", lambda s: "fail" if s.get("error") else "eval_answers",
                            ["eval_answers", "fail"])
    g.add_conditional_edges("eval_answers", _route("retrieve", "recompute", "finalize"),
                            {"retrieve": "targeted_queries", "recompute": "compute_fields", "finalize": "finalize",
                             "fail": "fail"})
    g.add_conditional_edges("finalize", lambda s: "fail" if s.get("error") else "persist_row", ["persist_row", "fail"])
    g.add_edge("fail", "persist_row")
    g.add_edge("persist_row", END)
    return g


def run_row(row: BoqRow | dict, version_ids: list[str] | None = None, *, options: dict | None = None,
            run_id: str | None = None, graph=None) -> dict:
    """Run one row through the agent -> the final RowState. Never raises (an Exception; a process kill is a
    BaseException and leaves the checkpoint).

    With a run id the graph is checkpointed in PostgreSQL (thread `run_id:boq_item_id`): a run resumed after a kill
    continues the row from its last completed node (retrieval already done is not repeated); a finished row's
    thread is deleted."""
    row_d = row.as_dict() if isinstance(row, BoqRow) else dict(row)
    state: RowState = {"row": row_d, "document_id": [str(v) for v in version_ids or []], "options": options or {},
                       "run_id": run_id, "token_usage": {}}
    limit = int((options or {}).get("recursion_limit") or 80)
    config: dict = {"recursion_limit": limit}
    saver = None
    g = graph
    if g is None and _checkpointing(options or {}, run_id):
        try:
            saver, g = checkpointer()
            config["configurable"] = {"thread_id": f"{run_id}:{row_d.get('boq_item_id')}"}
        except Exception as e:  # noqa: BLE001 - no checkpointing: the row still runs (resume restarts it)
            log.warning("BOQ agent checkpointer unavailable: %r", e)
            saver, g = None, None
    g = g or _compiled()
    try:
        if saver is not None:
            snap = g.get_state(config)
            if snap is not None and snap.next:  # an interrupted run of this row: continue it
                log.info("boq row %s: resuming at %s", row_d.get("row"), list(snap.next))
                out = g.invoke(None, config)
            else:
                out = g.invoke(state, config)
            try:
                saver.delete_thread(config["configurable"]["thread_id"])
            except Exception as e:  # noqa: BLE001
                log.debug("checkpoint cleanup failed: %s", e)
            return out
        return g.invoke(state, config)
    except Exception as e:
        log.exception("boq row %s: graph failed", row_d.get("row"))
        if saver is not None:  # a failed row restarts on the next run instead of resuming into the failure
            try:
                saver.delete_thread(config["configurable"]["thread_id"])
            except Exception:  # noqa: BLE001, S110
                pass
        st = {**state, "error": {"node": "graph", "error": f"{type(e).__name__}: {e}"[:500]}}
        st.update(n_fail(st))
        st.update(n_persist_row(st))
        return st


__all__ = ["build_row_graph", "dispatch", "run_row"]
