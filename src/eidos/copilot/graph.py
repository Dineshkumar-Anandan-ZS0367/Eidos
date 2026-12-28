"""Per-requirement workflow (package R): a LangGraph StateGraph wiring Q's functions to R's deterministic steps.

    plan -> retrieve | orchestrate -> census -> compute_plan -> answer cache? --hit--> persist
                                                       | miss
                                                       +-- census counted tags --> compute -> validate -> persist
                                                       +-- computation planned --> compute_fill --filled--> compute
                                                       |                               | gap        | dependency pending
                                                       v                               v            v
                                                  adjudicate <-------------------------+          defer (no answer;
                                                       |                                           runner retries)
                                                       +-> (investigate: insufficient AND allowed) -> compute -> ...
                                                       +-> (nothing stated: compute_gap) --planned--> compute_fill
                                                                                          --filled--> compute (review)
                                                                                          --gap-----> gap_restore

Computation (eidos.copilot.compute, ruleset copilot_compute_policy): `compute_plan` asks the reasoning model whether
the row is computed (not for census counts); when it is not, or computation is disabled / fails, the state is
unchanged and the flow is exactly the one above without the compute nodes. `compute_fill` fills the plan's
variables (evidence extraction, attributes, other cells, constants, reference tables); a fully filled plan becomes a
calculated candidate for calc; a gap falls back to normal adjudication (a direct read still wins), and when that finds
no value either the answer records the missing inputs. A cell input whose answer is still to come defers the
requirement when the run asked for it (options.defer_dependencies): the runner retries it after the first pass.

Structured plans (Phase 5, eidos.copilot.orchestrator; plan.queries non-empty and options.orchestrator is not false):
`orchestrate` replaces `retrieve` - every query gets its own retrieval in dependency order, evidence tagged with its
query id - and adjudication is followed by `sufficiency` (sufficient / missing / conflicting / out_of_scope). On
missing / out-of-scope / conflicting it runs at most max_rounds rounds of `follow_up` queries (bounded by the
budget, eidos.copilot.budget) and adjudicates again; then the flow continues as below (investigate as the last
resort). The quantity query routes computation planning (route_compute_by_query). Plans without queries run the
legacy flow unchanged. Requirements that the applicability decision (eidos.copilot.applicability.run_action) does
not make run work are skipped with its reason.

Nothing stated (policy gap_replan): when adjudication (and investigation) found no value and no conflict, and the row
was not computed already, `compute_gap` asks the planner once more - told that no document states the value - for
the policy's gap_intents (measured quantities, never counts). A filled plan becomes the answer with a review reason
(always needs_review, never cached); a plan it cannot fill restores the original not-found adjudication.

The census (eidos.copilot.census) applies only to count requirements over tagged items: it enumerates every tag of
the documents exhaustively (no top-k), so a count is a deterministic sum with one evidence item per instrument.
When it counts nothing, or does not apply, the requirement continues exactly as before. A census failure never
fails the requirement.

Any failing node routes to `fail`, which builds a `needs_review` answer carrying the error (and whatever evidence
was found) and persists it, so `run_requirement` never raises. Requirements whose status is skipped_existing /
not_applicable, or whose target is not writable, are skipped (None).

Q's functions are imported lazily (`eidos.copilot.{planner,retrieval,adjudication,investigate}`); tests and the
fake worker hooks replace them through `OVERRIDES` (env EIDOS_COPILOT_HOOKS = modules imported by the run worker).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import traceback
from functools import lru_cache
from typing import Any, TypedDict

from eidos.copilot import answers as answers_mod
from eidos.copilot import calc, validation
from eidos.copilot.contracts import (
    AdjudicationResult,
    EngineeringAnswerModel,
    EngineeringRequirementModel,
    EvidenceItem,
    QueryPlan,
)

log = logging.getLogger("eidos.copilot.graph")

SKIP_STATUSES = frozenset({"skipped_existing", "not_applicable"})
# Q's detailed entry points first (they return the retrieval key / rejected evidence), the contract ones as fallback
_Q = {"plan": ("planner", ("plan",)), "retrieve": ("retrieval", ("retrieve_detailed", "retrieve")),
      "retrieve_visual": ("retrieval", ("retrieve_visual",)),
      "adjudicate": ("adjudication", ("adjudicate_detailed", "adjudicate")),
      "investigate": ("investigate", ("investigate_detailed", "investigate")), "census": ("census", ("census_for",)),
      "compute_plan": ("compute", ("plan_computation",)), "compute_fill": ("compute", ("fill_variables",))}
OVERRIDES: dict[str, Any] = {}  # name -> callable (tests / fake worker hooks)


def load_hooks() -> None:
    """Import the modules named in EIDOS_COPILOT_HOOKS (comma-separated); they may fill OVERRIDES."""
    for mod in (os.environ.get("EIDOS_COPILOT_HOOKS") or "").split(","):
        if mod.strip():
            importlib.import_module(mod.strip())


def q_fn(name: str):
    if name in OVERRIDES:
        return OVERRIDES[name]
    mod, names = _Q[name]
    m = importlib.import_module(f"eidos.copilot.{mod}")
    for fn in names:
        if callable(getattr(m, fn, None)):
            return getattr(m, fn)
    raise AttributeError(f"eidos.copilot.{mod} has none of {names}")


class ReqState(TypedDict, total=False):
    req: EngineeringRequirementModel
    version_ids: list[str]
    options: dict
    clients: dict
    run_id: str | None
    plan: QueryPlan
    evidence: list[EvidenceItem]
    retrieval_key: str | None
    answer_key: str | None
    adjudication: AdjudicationResult
    rejected: list[EvidenceItem]
    adjudication_llm: dict | None
    investigated: bool
    census: dict | None
    census_adjudication: AdjudicationResult | None
    compute: dict | None
    gap_tried: bool
    gap_base: dict | None
    gap_outcome: dict | None
    pending_dependency: dict | None
    answer: EngineeringAnswerModel
    cached: bool
    error: dict | None
    answer_id: str | None
    # Phase 5 (eidos.copilot.orchestrator): structured plans only
    orchestration: Any
    orch_cfg: dict | None
    orch_round: int
    budget: Any
    sufficiency: dict | None
    follow_ups: list
    rejected_candidates: list


# ---------------------------------------------------------------------------------------------- helpers
def _kw(fn, **candidates) -> dict:
    """Only the keyword arguments the function accepts (Q's signatures may grow)."""
    import inspect

    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind == p.VAR_KEYWORD for p in params.values()):
        return {k: v for k, v in candidates.items() if v is not None}
    return {k: v for k, v in candidates.items() if k in params and v is not None}


def _as_plan(p) -> QueryPlan:
    return p if isinstance(p, QueryPlan) else QueryPlan(**p)


def _as_adj(a) -> AdjudicationResult:
    return a if isinstance(a, AdjudicationResult) else AdjudicationResult(**a)


def _retrieval_key(res, plan: QueryPlan, version_ids: list[str]) -> str:
    """Q's retrieval-cache key when it exposes one; otherwise plan key + corpus snapshot (or version ids)."""
    key = getattr(res, "retrieval_key", None)
    if isinstance(key, str) and key:
        return key
    corpus: Any = sorted(str(v) for v in version_ids or [])
    try:
        from eidos.copilot import caches

        corpus = caches.corpus_snapshot(version_ids)
    except Exception as e:  # noqa: BLE001
        log.debug("corpus snapshot unavailable: %s", e)
    return hashlib.sha256(json.dumps({"plan": plan.plan_key, "corpus": corpus}, sort_keys=True,
                                     default=str).encode()).hexdigest()[:64]


def _investigate_allowed(state: ReqState) -> bool:
    opts = state.get("options") or {}
    if opts.get("investigate") is False:
        return False
    try:
        from eidos.registry import get_profile

        prof = (get_profile("generic") or {}).get("copilot") or {}
    except Exception:  # noqa: BLE001
        prof = {}
    limit = opts.get("max_vlm_calls_per_requirement", prof.get("max_vlm_calls_per_requirement", 2))
    return int(limit or 0) > 0


def _needs_investigation(adj: AdjudicationResult) -> bool:
    return bool(adj.insufficient) or not any(
        isinstance(c, dict) and (c.get("value") is not None or c.get("inputs")) for c in adj.candidates or [])


# ---------------------------------------------------------------------------------------------- nodes
def _guard(name: str):
    def deco(fn):
        def node(state: ReqState) -> dict:
            if state.get("error"):
                return {}
            try:
                return fn(state) or {}
            except Exception as e:  # noqa: BLE001 - one requirement must never break a run
                log.warning("requirement %s failed at %s: %r", getattr(state.get("req"), "id", "?"), name, e)
                return {"error": {"node": name, "error": f"{type(e).__name__}: {e}"[:500],
                                  "trace": traceback.format_exc()[-2000:]}}
        node.__name__ = f"node_{name}"
        return node
    return deco


@_guard("plan")
def n_plan(state: ReqState) -> dict:
    fn = q_fn("plan")
    clients = state.get("clients") or {}
    # the run's evidence versions name the pack memory the planner reads (memory on); unused otherwise
    plan = _as_plan(fn(state["req"], **_kw(fn, client=clients.get("client"),
                                           version_ids=list(state.get("version_ids") or []) or None)))
    out: dict = {"plan": plan}
    if plan.queries and (state.get("options") or {}).get("orchestrator") is not False:
        try:
            from eidos.copilot import orchestrator

            out["orch_cfg"] = orchestrator.settings()[0]
        except Exception as e:  # noqa: BLE001 - no settings: code defaults
            log.debug("orchestrator settings unavailable: %s", e)
    return out


@_guard("retrieve")
def n_retrieve(state: ReqState) -> dict:
    fn = q_fn("retrieve")
    clients = state.get("clients") or {}
    plan = state["plan"]
    res = fn(state["req"], plan, **_kw(fn, version_ids=list(state.get("version_ids") or []),
                                       service=clients.get("service")))
    items = res if isinstance(res, list) else getattr(res, "items", None) or []  # RetrievalOutcome or a list
    evidence = [e for e in (calc.as_evidence(x) for x in items) if e is not None]
    key = None if isinstance(res, list) else getattr(res, "key", None)
    rkey = key if isinstance(key, str) and key else _retrieval_key(res, plan, state.get("version_ids") or [])
    return {"evidence": evidence, "retrieval_key": rkey}


def _orchestrated(state: ReqState) -> bool:
    from eidos.copilot import orchestrator

    return orchestrator.orchestrated(state.get("plan"), state.get("options") or {}, state.get("orch_cfg"))


def _orch_cfg(state: ReqState) -> dict:
    cfg = state.get("orch_cfg")
    if cfg is None:
        from eidos.copilot import orchestrator

        cfg = orchestrator.settings()[0]
    return cfg


def _retrievers(state: ReqState):
    """(retrieve, retrieve_visual) callables for the orchestrator: Q's functions (or OVERRIDES) with this
    requirement, the run's versions, the per-query candidate cap and the run's cache option."""
    clients = state.get("clients") or {}
    opts = state.get("options") or {}
    vids = list(state.get("version_ids") or [])
    cfg = _orch_cfg(state)
    try:
        from eidos.copilot import caches

        qsettings = {**caches.copilot_settings(), "max_candidates": int(cfg.get("per_query_top_k") or 10)}
    except Exception:  # noqa: BLE001
        qsettings = None
    no_cache = False if opts.get("retrieval_cache") is False else None

    def wrap(name: str):
        try:
            fn = q_fn(name)
        except (AttributeError, KeyError):
            return None

        def call(sub: QueryPlan):
            return fn(state["req"], sub, **_kw(fn, version_ids=vids, service=clients.get("service"),
                                               settings=qsettings, use_cache=no_cache))
        return call
    return wrap("retrieve"), wrap("retrieve_visual")


@_guard("orchestrate")
def n_orchestrate(state: ReqState) -> dict:
    """Execute the plan's queries (dependency order, one retrieval each, evidence tagged with its query)."""
    from eidos.copilot import orchestrator

    cfg = _orch_cfg(state)
    clients = state.get("clients") or {}
    budget = state.get("budget") or orchestrator.budget_for(clients.get("budget"), req=state["req"],
                                                             run_id=state.get("run_id"))
    retrieve, retrieve_visual = _retrievers(state)
    out = orchestrator.execute(state["req"], state["plan"], list(state.get("version_ids") or []), retrieve=retrieve,
                               retrieve_visual=retrieve_visual, budget=budget, cfg=cfg)
    return {"evidence": list(out.evidence), "retrieval_key": out.retrieval_key, "orchestration": out,
            "orch_cfg": cfg, "orch_round": 0, "budget": budget}


def n_census(state: ReqState) -> dict:
    """Exhaustive tag census for count requirements; never fails the requirement."""
    if state.get("error"):
        return {}
    if _orchestrated(state) and _orch_cfg(state).get("route_census_by_query"):
        from eidos.copilot import orchestrator

        if "census" not in orchestrator.routes(state["plan"]):
            return {}
    try:
        fn = q_fn("census")
        clients = state.get("clients") or {}
        vids = list(state.get("version_ids") or [])
        creq = state["req"]
        if _orchestrated(state) and (creq.dimension or {}).get("label"):
            from eidos.copilot import planner

            if planner.location_label(creq) is None:  # a client column (MTO revision) is not an area to count in
                creq = creq.model_copy(update={"dimension": {**creq.dimension, "label": None}})
        out = fn(creq, state["plan"], vids, **_kw(fn, client=clients.get("client"),
                                                  options=state.get("options") or {}))
        from eidos.copilot import census as census_mod

        res = census_mod.to_adjudication(state["req"], out, vids) if out is not None else None
        if res is None:  # no instrument tags: tagged plan symbols read from the drawing's own legend
            plan_tags = _plan_takeoff(state, vids)
            if plan_tags is not None:
                return plan_tags
        if out is None:
            return {}
        if res is None:
            return {"census": out.summary()}
        adj, ev = res
        return {"census": out.summary(), "census_adjudication": adj,
                "evidence": [*ev, *(state.get("evidence") or [])]}
    except Exception as e:  # noqa: BLE001 - the census is an accelerator; normal adjudication still answers
        log.warning("census failed for requirement %s: %r", getattr(state.get("req"), "id", "?"), e)
        return {"census": {"error": f"{type(e).__name__}: {e}"[:300]}}


def _plan_takeoff(state: ReqState, vids: list[str]) -> dict | None:
    """Drawing take-offs when the tag census counts nothing: tagged plan symbols read from a sheet's legend
    (eidos.copilot.takeoff, location-matrix rows) and drawn P&ID symbols (eidos.copilot.pid_takeoff, items such as
    figure-8 blinds and spacers). None when neither applies (normal retrieval answers)."""
    from eidos.copilot import pid_takeoff, takeoff

    seen = None
    for mod in (takeoff, pid_takeoff):
        t = mod.takeoff_for(state["req"], state["plan"], vids)
        if t is None:
            continue
        res = mod.to_adjudication(state["req"], t, vids)
        if res is None:
            seen = seen or {"census": t.summary()}
            continue
        adj, ev = res
        return {"census": t.summary(), "census_adjudication": adj,
                "evidence": [*ev, *(state.get("evidence") or [])]}
    return seen


def n_compute_plan(state: ReqState) -> dict:
    """Computation plan (agent-planned, cached); never fails the requirement. Census counts are not computed."""
    if state.get("error") or state.get("census_adjudication") is not None:
        return {}
    opts = state.get("options") or {}
    if opts.get("compute") is False:
        return {}
    if _orchestrated(state) and _orch_cfg(state).get("route_compute_by_query", True):
        from eidos.copilot import orchestrator

        q4 = orchestrator.quantity_query(state["plan"])
        if q4 is not None and "compute" not in q4.retrieval:
            return {}  # the quantity query does not route to a computation: no planning call
    try:
        fn = q_fn("compute_plan")
        clients = state.get("clients") or {}
        out = fn(state["req"], state["plan"], **_kw(fn, client=clients.get("client")))
        if out is None:
            return {}
        d = out.as_state() if hasattr(out, "as_state") else dict(out)
        if d.get("status") in ("ready", "invalid"):
            return {"compute": d}
        return {}  # skipped / not needed / planner unavailable: today's flow, unchanged
    except Exception as e:  # noqa: BLE001 - computation is an extension; normal adjudication still answers
        log.warning("computation planning failed for requirement %s: %r", getattr(state.get("req"), "id", "?"), e)
        return {}


def _compute_ready(state: ReqState) -> bool:
    return (state.get("compute") or {}).get("status") == "ready"


def n_compute_fill(state: ReqState) -> dict:
    """Fill the plan's variables -> a calculated candidate, a recorded gap (fallback: adjudication) or a pending
    dependency (the runner retries). Never fails the requirement."""
    if state.get("error"):
        return {}
    comp = dict(state.get("compute") or {})
    try:
        from eidos.copilot import compute

        plan = compute.ComputationPlan(**comp["plan"])
        clients = state.get("clients") or {}
        rfn = q_fn("retrieve")
        vids = list(state.get("version_ids") or [])

        def retrieve(vplan):
            if not vids:
                return []
            res = rfn(state["req"], vplan, **_kw(rfn, version_ids=vids, service=clients.get("service")))
            items = res if isinstance(res, list) else getattr(res, "items", None) or []
            return [e for e in (calc.as_evidence(x) for x in items) if e is not None]

        fn = q_fn("compute_fill")
        fill = fn(state["req"], state["plan"], plan, list(state.get("evidence") or []),
                  **_kw(fn, client=clients.get("client"), retrieve=retrieve, options=state.get("options") or {}))
        if fill.pending:
            return {"pending_dependency": {"requirement_ids": sorted({p["requirement_id"] for p in fill.pending}),
                                           "cells": [p["cell"] for p in fill.pending],
                                           "variables": [p["name"] for p in fill.pending]}}
        comp.update({"gaps": fill.gaps, "fill_warnings": fill.warnings, "fill_llm": fill.llm,
                     "filled": [x["name"] for x in fill.inputs]})
        if fill.gaps:
            return {"compute": comp}
        req = state["req"]
        cand = compute.candidate(plan, fill, plan_key=comp.get("key"), target_unit=calc.target_unit(req))
        return {"compute": comp, "adjudication": compute.to_adjudication(req, cand), "rejected": []}
    except Exception as e:  # noqa: BLE001
        log.warning("computation fill failed for requirement %s: %r", getattr(state.get("req"), "id", "?"), e)
        comp["gaps"] = [{"name": "*", "source": "?", "kind": "review",
                         "reason": f"computation inputs could not be read: {type(e).__name__}: {e}"[:300]}]
        return {"compute": comp}


def n_defer(state: ReqState) -> dict:
    return {}


def _gap_policy() -> dict:
    try:
        from eidos.copilot import compute

        pol = compute.compute_policy()
        return pol if pol.get("enabled") and pol.get("gap_replan") else {}
    except Exception:  # noqa: BLE001
        return {}


def _gap_wanted(state: ReqState) -> bool:
    """Nothing stated and not computed yet: one more computation planning is worth asking for."""
    if state.get("gap_tried") or state.get("census_adjudication") is not None or state.get("census"):
        return False
    if (state.get("compute") or {}).get("status") in ("ready", "invalid"):
        return False  # the row was already planned as a computation
    if (state.get("options") or {}).get("compute") is False:
        return False
    adj = state.get("adjudication")
    if adj is None or adj.conflicts or not _needs_investigation(adj):
        return False
    pol = _gap_policy()
    intent = getattr(state.get("plan"), "intent", None)
    return bool(pol) and intent in set(pol.get("gap_intents") or [])


def n_compute_gap(state: ReqState) -> dict:
    """Nothing stated: ask the planner whether the value follows from stated quantities. Never fails the row."""
    adj = state["adjudication"]
    base = {"adjudication": adj, "rejected": list(state.get("rejected") or [])}
    try:
        fn = q_fn("compute_plan")
        clients = state.get("clients") or {}
        out = fn(state["req"], state["plan"], **_kw(fn, client=clients.get("client"),
                                                     gap={"missing_fields": list(adj.missing_fields or [])}))
        d = (out.as_state() if hasattr(out, "as_state") else dict(out)) if out is not None else {}
    except Exception as e:  # noqa: BLE001
        log.warning("gap computation planning failed for requirement %s: %r", getattr(state.get("req"), "id", "?"), e)
        d = {"status": "error", "reason": f"{type(e).__name__}: {e}"[:300]}
    outcome = {"status": d.get("status"), "reason": d.get("reason") or (d.get("plan") or {}).get("rationale"),
               "errors": d.get("errors") or []}
    if d.get("status") == "ready":
        return {"compute": {**d, "gap": True}, "gap_tried": True, "gap_base": base, "gap_outcome": outcome}
    return {"gap_tried": True, "gap_outcome": outcome}


def n_gap_restore(state: ReqState) -> dict:
    """The computation could not be filled: the original not-found adjudication stands (gaps are recorded)."""
    base = state.get("gap_base") or {}
    comp = dict(state.get("compute") or {})
    out = {"adjudication": base.get("adjudication") or state["adjudication"], "rejected": base.get("rejected") or []}
    if comp:
        out["gap_outcome"] = {**(state.get("gap_outcome") or {}), "status": "gap",
                              "gaps": [f"{g.get('name')}: {g.get('reason')}" for g in comp.get("gaps") or []][:8]}
        out["compute"] = None  # not-found stays not-found: the failed attempt is recorded in gap_outcome only
    return out


def _compute_cache_part(state: ReqState) -> tuple[str | None, bool]:
    """(plan key for the answer cache, cache readable). A computed answer also depends on the computation plan
    and the configured constants / tables; one that reads other cells is never served from the cache."""
    comp = state.get("compute") or {}
    plan = state["plan"]
    if comp.get("status") not in ("ready", "invalid"):
        return plan.plan_key, True
    from eidos.copilot import caches, compute

    key = caches.stable_hash({"plan": plan.plan_key, "computation": comp.get("key"),
                              "config": compute.config_fingerprint()})[:64]
    uses_cells = any(v.get("source") == "cell" for v in ((comp.get("plan") or {}).get("variables") or {}).values())
    return key, not uses_cells


@_guard("cache")
def n_cache(state: ReqState) -> dict:
    opts = state.get("options") or {}
    req = state["req"]
    pkey, readable = _compute_cache_part(state)
    key = answers_mod.answer_key(req, pkey, state.get("retrieval_key"), state.get("evidence"))
    census_adj = state.get("census_adjudication")
    if opts.get("force") or opts.get("use_answer_cache") is False or not readable:  # no cache read; a census
        # count still decides
        return {"answer_key": key, **({"adjudication": census_adj, "rejected": []} if census_adj is not None else {})}
    hit = answers_mod.cached_answer(req, pkey, state.get("retrieval_key"), state.get("evidence"))
    if hit is not None:
        return {"answer": hit, "answer_key": key, "cached": True}
    if census_adj is not None:  # counted by the census: deterministic, no model
        return {"answer_key": key, "adjudication": census_adj, "rejected": []}
    return {"answer_key": key}


class _BudgetBlocked:
    """Chat client used when the run's LLM budget is exhausted: adjudication falls back to its deterministic
    extraction (or insufficient) without a model call."""

    model_name = "budget-exhausted"

    def chat(self, *a, **k):
        raise RuntimeError("budget exhausted (llm)")


@_guard("adjudicate")
def n_adjudicate(state: ReqState) -> dict:
    fn = q_fn("adjudicate")
    clients = state.get("clients") or {}
    client = clients.get("client")
    budget = state.get("budget")
    blocked = False
    if budget is not None and _orchestrated(state) and not budget.charge("llm", 1):
        client, blocked = _BudgetBlocked(), True
    adj = fn(state["req"], state["plan"], list(state.get("evidence") or []), **_kw(fn, client=client))
    if isinstance(adj, (AdjudicationResult, dict)):
        return {"adjudication": _as_adj(adj), "rejected": [], "rejected_candidates": []}
    # Q's Adjudication(result, accepted, rejected, ...): rejected evidence is kept on the answer (never discarded)
    rejected = [e for e in (calc.as_evidence(x) for x in getattr(adj, "rejected", None) or []) if e is not None]
    llm = getattr(adj, "llm", None)
    llm = dict(llm) if isinstance(llm, dict) else None
    if blocked:
        llm = {**(llm or {}), "skipped": "budget exhausted (llm)"}
    rc = [{"reason": str((x or {}).get("reason") or "")[:300]} for x in getattr(adj, "rejected_candidates", None) or []
          if isinstance(x, dict)]
    return {"adjudication": _as_adj(adj.result), "rejected": rejected, "adjudication_llm": llm,
            "rejected_candidates": rc}


def _sufficiency_of(state: ReqState, adj: AdjudicationResult, round_no: int) -> dict:
    from eidos.copilot import adjudication

    return adjudication.sufficiency(state["req"], state["plan"], adj,
                                    rejected_candidates=state.get("rejected_candidates") or [],
                                    n_evidence=len(state.get("evidence") or []), round_no=round_no,
                                    cfg=_orch_cfg(state))


@_guard("sufficiency")
def n_sufficiency(state: ReqState) -> dict:
    """Explicit sufficiency decision; on missing / out-of-scope / conflicting: bounded follow-up queries."""
    from eidos.copilot import orchestrator

    cfg = _orch_cfg(state)
    sc = cfg.get("sufficiency") or {}
    rnd = int(state.get("orch_round") or 0)
    adj = state["adjudication"]
    suff = _sufficiency_of(state, adj, rnd)
    fus: list = []
    stop = None
    if suff["decision"] != "sufficient":
        budget = state.get("budget")
        orch = state.get("orchestration")
        if rnd >= int(sc.get("max_rounds") or 0):
            stop = f"max_rounds ({rnd}) reached"
        elif budget is not None and (orchestrator.exhausted(budget, "retrieval") or orchestrator.exhausted(budget, "llm")):
            stop = "budget exhausted"
        else:
            fus = orchestrator.follow_up_queries(state["req"], state["plan"], suff,
                                                 orch.executed() if orch is not None else list(state["plan"].queries),
                                                 round_no=rnd + 1, cfg=cfg)
            if not fus:
                stop = "nothing new to ask"
    suff["follow_up"] = [q.model_dump(include={"id", "intent", "text", "retrieval"}) for q in fus]
    if stop:
        suff["stopped"] = stop
    return {"adjudication": adj.model_copy(update={"sufficiency": suff}), "sufficiency": suff, "follow_ups": fus}


@_guard("follow_up")
def n_follow_up(state: ReqState) -> dict:
    """Run one round of follow-up queries and merge their evidence with the first pass (then adjudicate again)."""
    from eidos.copilot import orchestrator

    rnd = int(state.get("orch_round") or 0) + 1
    retrieve, retrieve_visual = _retrievers(state)
    prev = state.get("orchestration")
    out = orchestrator.execute(state["req"], state["plan"], list(state.get("version_ids") or []), retrieve=retrieve,
                               retrieve_visual=retrieve_visual, budget=state.get("budget"), cfg=_orch_cfg(state),
                               queries=list(state.get("follow_ups") or []), previous=prev, round_no=rnd)
    kept = [e for e in state.get("evidence") or [] if "query_id" not in (e.extracted or {})]  # census tags etc.
    return {"orchestration": out, "evidence": [*kept, *out.evidence], "orch_round": rnd, "follow_ups": []}


@_guard("investigate")
def n_investigate(state: ReqState) -> dict:
    fn = q_fn("investigate")
    clients = state.get("clients") or {}
    budget = state.get("budget") if _orchestrated(state) else None
    max_calls = None
    if budget is not None:
        try:
            max_calls = budget.remaining("vlm")
        except Exception:  # noqa: BLE001
            max_calls = None
    res = fn(state["req"], state["plan"], state["adjudication"],
             **_kw(fn, vision_client=clients.get("vision_client"), evidence=list(state.get("evidence") or []),
                   max_calls=max_calls))
    adj = getattr(res, "result", res)
    adj = _as_adj(adj) if adj is not None else state["adjudication"]
    out: dict = {"adjudication": adj, "investigated": True}
    if budget is not None:
        calls = getattr(res, "calls", None)
        budget.charge("vlm", int(calls) if isinstance(calls, int) else 1)
    if _orchestrated(state):
        suff = _sufficiency_of(state, adj, int(state.get("orch_round") or 0))
        suff["investigated"] = True
        out.update(adjudication=adj.model_copy(update={"sufficiency": suff}), sufficiency=suff)
    return out


@_guard("compute")
def n_compute(state: ReqState) -> dict:
    ans = calc.compute(state["req"], state["adjudication"])
    rejected = state.get("rejected") or []
    if rejected:  # appended after the used evidence, so calculation evidence indexes stay valid
        known = {calc.evidence_key(e) for e in ans.evidence}
        extra = [e.model_copy(update={"role": "rejected"}) for e in rejected if calc.evidence_key(e) not in known]
        ans = ans.model_copy(update={"evidence": [*ans.evidence, *extra]})
    if state.get("investigated"):
        ans = ans.model_copy(update={"validation": {**ans.validation, "investigated": True}})
    if state.get("census"):
        ans = ans.model_copy(update={"validation": {**ans.validation, "census": state["census"]}})
    if state.get("orchestration") is not None:
        ans = ans.model_copy(update={"validation": {**ans.validation, **_orchestration_view(state, ans)}})
    if state.get("compute"):
        from eidos.copilot import compute

        ans = compute.apply_to_answer(ans, state["compute"])
    if ans.basis == "calculated":
        from eidos.copilot import compute

        ans = compute.reject_echo(ans, state["req"])
    if state.get("gap_outcome"):
        v = {**ans.validation, "compute_gap": state["gap_outcome"]}
        if (state.get("compute") or {}).get("gap") and ans.value is not None:  # computed although nothing is stated
            reason = str(_gap_policy().get("gap_review_reason") or "calculated; no document states this value")
            v["review_required"] = [*(v.get("review_required") or []), reason]
            v["computed_when_not_stated"] = True
        ans = ans.model_copy(update={"validation": v})
    return {"answer": ans}


def _orchestration_view(state: ReqState, ans: EngineeringAnswerModel | None = None) -> dict:
    """What the answer records of the query execution: queries (text, pages found), rounds, budget, the
    sufficiency decision and, per answer evidence item, the queries that found it."""
    from eidos.copilot import orchestrator

    orch = state.get("orchestration")
    out: dict = {"orchestration": {**orch.trace(), **({"budget": orchestrator.budget_view(state["budget"])}
                                                     if state.get("budget") is not None else {})}}
    adj = state.get("adjudication")
    suff = (adj.sufficiency if adj is not None else None) or state.get("sufficiency")
    if suff is None and adj is not None:
        try:
            suff = _sufficiency_of(state, adj, int(state.get("orch_round") or 0))
        except Exception:  # noqa: BLE001
            suff = None
    if suff:
        out["sufficiency"] = suff
    if ans is not None and ans.evidence:
        out["evidence_query_ids"] = [list((e.extracted or {}).get("query_ids") or []) for e in ans.evidence]
    return out


@_guard("validate")
def n_validate(state: ReqState) -> dict:
    return {"answer": validation.validate(state["req"], state["answer"], state.get("plan"))}


def n_fail(state: ReqState) -> dict:
    err = state.get("error") or {"node": "?", "error": "unknown error"}
    req = state["req"]
    evidence = list(state.get("evidence") or [])
    ans = EngineeringAnswerModel(
        requirement_id=req.id, value=None, status="needs_review", basis=None, evidence=evidence,
        validation={"error": {k: err.get(k) for k in ("node", "error")}, "computed_status": "needs_review",
                    "issues": [{"check": "pipeline", "message": f"failed at {err.get('node')}: {err.get('error')}",
                                "severity": "error"}]},
        confidence=None, reasoning=f"could not be answered automatically (failed at {err.get('node')}): "
                                   f"{err.get('error')}"[:1000])
    if state.get("orchestration") is not None:
        try:
            ans = ans.model_copy(update={"validation": {**ans.validation, **_orchestration_view(state)}})
        except Exception:  # noqa: BLE001, S110 - the failure answer must always be built
            pass
    return {"answer": ans}


def n_persist(state: ReqState) -> dict:
    ans = state.get("answer")
    if ans is None:
        return {}
    plan = state.get("plan")
    models = {"plan_versions": plan.versions if plan is not None else {}, "cached": bool(state.get("cached")),
              "investigated": bool(state.get("investigated")), "provider": _reasoning_provider(),
              "adjudication": state.get("adjudication_llm") or {}}
    try:
        no_cache = state.get("error") or (state.get("compute") or {}).get("gap")  # gap computations: never cached
        aid = answers_mod.persist(ans, plan_key=plan.plan_key if plan is not None else None,
                                  retrieval_key=state.get("retrieval_key"),
                                  answer_key=None if no_cache else state.get("answer_key"),
                                  models=models, run_id=state.get("run_id"))
        return {"answer_id": aid}
    except Exception as e:
        log.exception("could not persist the answer of requirement %s", ans.requirement_id)
        v = {**(ans.validation or {}), "error": {"node": "persist", "error": f"{type(e).__name__}: {e}"[:500]}}
        return {"answer": ans.model_copy(update={"status": "needs_review", "validation": v}), "answer_id": None}


def _reasoning_provider() -> str | None:
    """The configured reasoning provider key (recorded in the cell provenance's model block)."""
    try:
        from eidos.copilot import caches

        return caches.copilot_settings().get("reasoning_provider")
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------------------------- routing
def _after(nxt: str):
    def route(state: ReqState) -> str:
        return "fail" if state.get("error") else nxt
    return route


def _after_cache(state: ReqState) -> str:
    if state.get("error"):
        return "fail"
    if state.get("cached"):
        return "persist"
    if state.get("census_adjudication") is not None:
        return "compute"
    return "compute_fill" if _compute_ready(state) else "adjudicate"


def _fallback_adjudicate() -> bool:
    try:
        from eidos.copilot import compute

        return bool(compute.compute_policy().get("fallback_adjudicate_on_gap", True))
    except Exception:  # noqa: BLE001
        return True


def _after_compute_fill(state: ReqState) -> str:
    if state.get("error"):
        return "fail"
    if state.get("pending_dependency"):
        return "defer"
    if (state.get("compute") or {}).get("gaps"):
        if state.get("gap_tried"):  # the nothing-stated computation could not be filled: keep the not-found read
            return "gap_restore"
        if _fallback_adjudicate():
            return "adjudicate"
        return "compute_empty"
    return "compute" if state.get("adjudication") is not None else "adjudicate"


def n_compute_empty(state: ReqState) -> dict:
    """No fallback adjudication: an empty adjudication, so compute records the computation's gaps."""
    return {"adjudication": AdjudicationResult(requirement_id=state["req"].id, candidates=[], insufficient=True),
            "rejected": []}


def _after_adjudicate(state: ReqState) -> str:
    if state.get("error"):
        return "fail"
    if _needs_investigation(state["adjudication"]) and _investigate_allowed(state):
        budget = state.get("budget")
        if budget is None or state.get("orchestration") is None:
            return "investigate"
        from eidos.copilot import orchestrator

        if not orchestrator.exhausted(budget, "vlm"):
            return "investigate"
    return "compute_gap" if _gap_wanted(state) else "compute"


def _after_plan(state: ReqState) -> str:
    if state.get("error"):
        return "fail"
    return "orchestrate" if _orchestrated(state) else "retrieve"


def _after_adjudicate_orch(state: ReqState) -> str:
    if state.get("error"):
        return "fail"
    return "sufficiency" if state.get("orchestration") is not None else _after_adjudicate(state)


def _after_sufficiency(state: ReqState) -> str:
    if state.get("error"):
        return "fail"
    return "follow_up" if state.get("follow_ups") else _after_adjudicate(state)


def _after_investigate(state: ReqState) -> str:
    if state.get("error"):
        return "fail"
    return "compute_gap" if _gap_wanted(state) else "compute"


def _after_compute_gap(state: ReqState) -> str:
    if state.get("error"):
        return "fail"
    return "compute_fill" if (state.get("compute") or {}).get("gap") else "compute"


def _staged(name: str, fn):
    """Every node runs inside its usage stage (eidos.copilot.budget.stage; ruleset copilot_status
    usage_stage_of_node), so model calls and retrievals are attributed to query generation / retrieval / reasoning /
    vision / calculation."""
    def node(state: ReqState) -> dict:
        from eidos.copilot import orchestrator

        with orchestrator.stage(name):
            return fn(state)
    node.__name__ = getattr(fn, "__name__", f"node_{name}")
    return node


@lru_cache(maxsize=1)
def build_graph():
    from langgraph.graph import END, START, StateGraph

    g = StateGraph(ReqState)
    for name, fn in (("plan", n_plan), ("retrieve", n_retrieve), ("orchestrate", n_orchestrate),
                     ("sufficiency", n_sufficiency), ("follow_up", n_follow_up), ("census", n_census),
                     ("compute_plan", n_compute_plan), ("cache", n_cache), ("compute_fill", n_compute_fill),
                     ("compute_empty", n_compute_empty), ("defer", n_defer), ("adjudicate", n_adjudicate),
                     ("investigate", n_investigate), ("compute_gap", n_compute_gap), ("gap_restore", n_gap_restore),
                     ("compute", n_compute), ("validate", n_validate),
                     ("fail", n_fail), ("persist", n_persist)):
        g.add_node(name, _staged(name, fn))
    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", _after_plan, ["retrieve", "orchestrate", "fail"])
    g.add_conditional_edges("retrieve", _after("census"), ["census", "fail"])
    g.add_conditional_edges("orchestrate", _after("census"), ["census", "fail"])
    g.add_conditional_edges("census", _after("compute_plan"), ["compute_plan", "fail"])
    g.add_conditional_edges("compute_plan", _after("cache"), ["cache", "fail"])
    g.add_conditional_edges("cache", _after_cache, ["persist", "compute", "compute_fill", "adjudicate", "fail"])
    g.add_conditional_edges("compute_fill", _after_compute_fill,
                            ["compute", "adjudicate", "compute_empty", "gap_restore", "defer", "fail"])
    g.add_conditional_edges("compute_gap", _after_compute_gap, ["compute_fill", "compute", "fail"])
    g.add_edge("gap_restore", "compute")
    g.add_edge("compute_empty", "compute")
    g.add_edge("defer", END)
    g.add_conditional_edges("adjudicate", _after_adjudicate_orch,
                            ["sufficiency", "investigate", "compute_gap", "compute", "fail"])
    g.add_conditional_edges("sufficiency", _after_sufficiency,
                            ["follow_up", "investigate", "compute_gap", "compute", "fail"])
    g.add_conditional_edges("follow_up", _after("adjudicate"), ["adjudicate", "fail"])
    g.add_conditional_edges("investigate", _after_investigate, ["compute_gap", "compute", "fail"])
    g.add_conditional_edges("compute", _after("validate"), ["validate", "fail"])
    g.add_conditional_edges("validate", _after("persist"), ["persist", "fail"])
    g.add_edge("fail", "persist")
    g.add_edge("persist", END)
    return g.compile()


# ---------------------------------------------------------------------------------------------- entry
RUN_ACTIONS = frozenset({"extract", "calculate", "validate_existing"})


def _applicability_skip(req: EngineeringRequirementModel) -> str | None:
    """The applicability decision (Phase 3, eidos.copilot.applicability.run_action) when it says the cell is not
    run work (keep / not_applicable / review, with its reason). Absent module or no decision: run work."""
    try:
        from eidos.copilot.applicability import run_action
    except Exception:  # noqa: BLE001 - Phase 3 not installed: every requirement is run work
        return None
    try:
        why = run_action(req)
    except Exception as e:  # noqa: BLE001 - a broken decision never blocks a requirement
        log.warning("applicability decision failed for %s: %r", req.id, e)
        return None
    if why is None or str(why).strip() in RUN_ACTIONS or not str(why).strip():
        return None
    return str(why)[:300]


def skip_reason(req: EngineeringRequirementModel) -> str | None:
    if req.status in SKIP_STATUSES:
        return req.status
    if not (req.target or {}).get("writable", True):
        return "not_writable"
    if not (req.target or {}).get("cell"):
        return "no_target_cell"
    return _applicability_skip(req)


def run_requirement_state(req: Any, version_ids: list | None = None, *, options: dict | None = None,
                          clients: dict | None = None, run_id=None) -> dict:
    """Full final state (answer, answer_id, cached, investigated, error, skipped). Never raises."""
    try:
        if not isinstance(req, EngineeringRequirementModel):
            req = answers_mod.load_requirement(req) if isinstance(req, str) else EngineeringRequirementModel(**req)
    except Exception as e:  # noqa: BLE001
        return {"answer": None, "skipped": None, "error": {"node": "load", "error": repr(e)[:500]}}
    why = skip_reason(req)
    if why:
        return {"answer": None, "skipped": why, "req": req}
    state: ReqState = {"req": req, "version_ids": [str(v) for v in version_ids or []], "options": options or {},
                       "clients": clients or {}, "run_id": str(run_id) if run_id else None, "error": None,
                       "cached": False, "investigated": False}
    try:
        out = build_graph().invoke(state)
    except Exception as e:
        log.exception("graph failed for requirement %s", req.id)
        out = {**state, "error": {"node": "graph", "error": f"{type(e).__name__}: {e}"[:500]}}
        out.update(n_fail(out))
        out.update(n_persist(out))
    out["skipped"] = None
    if out.get("pending_dependency") and out.get("answer") is None:
        out["deferred"] = True  # nothing persisted: the runner retries after the cells it reads are answered
    return out


def run_requirement(req: Any, version_ids: list | None = None, *, options: dict | None = None,
                    clients: dict | None = None, run_id=None) -> EngineeringAnswerModel | None:
    """plan -> retrieve -> adjudicate -> (investigate) -> compute -> validate -> persist. Returns the persisted
    answer, or None when the requirement is skipped (existing value / not writable). Never raises."""
    return run_requirement_state(req, version_ids, options=options, clients=clients, run_id=run_id).get("answer")
