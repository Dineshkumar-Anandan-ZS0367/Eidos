"""Query execution orchestrator + evidence sufficiency loop (Phase 5 of docs/Accuracy-Enrich/copilot-evidence.md).

    out = execute(req, plan, version_ids, retrieve=fn, retrieve_visual=fn, budget=b)   # plan.queries -> evidence
    fus = follow_up_queries(req, plan, sufficiency, executed, round_no=1)                # bounded follow-ups
    out2 = execute(req, plan, version_ids, queries=fus, previous=out, ...)              # merged with the first pass

1. The plan's queries (eidos.copilot.planner.build_queries, refined by the model) run in dependency order: one level
   at a time, the queries of a level in parallel (bounded by `concurrency`). Every query gets ONE retrieval with its
   own text and filters (a sub-plan for eidos.copilot.retrieval.retrieve_detailed: identity attributes and at most a
   few identifiers as soft hints, the location only when the query names it, specification values never); a
   visual-only query uses retrieval.retrieve_visual. A dependent query also receives the document numbers its
   dependencies found (soft identifiers: the doc_number stage then reads those documents' tables).
2. Every evidence item is tagged with the query that found it (extracted.query_id / query_ids); items found by
   several queries are merged once. The merged list interleaves the queries (merge_priority, per-query cap), so the
   quantity evidence is never crowded out by identification hits.
3. census / compute / vlm in a query's retrieval are routes, not retrievals: the graph's census, computation and
   investigation nodes are the tools (eidos.copilot.graph decides with `routes(plan)`).
4. After adjudication, eidos.copilot.adjudication.sufficiency decides sufficient / missing / conflicting /
   out_of_scope. On missing (and out_of_scope) the graph asks `follow_up_queries` for at most
   `max_follow_ups_per_round` new queries (missing fields, then a change of modality to the drawings), runs them and
   adjudicates again - at most `max_rounds` rounds, never past the budget, stopping as soon as the evidence is
   sufficient or nothing new can be asked. Absence stays absence: not_found / needs more evidence, never zero.

Budgets (eidos.copilot.budget, Phase 6; a no-op stub when absent): every retrieval charges `retrieval`, every
adjudication `llm`, every investigation `vlm`. An exhausted budget skips the remaining queries (recorded) and ends
the loop. Settings: ruleset copilot_orchestrator (config/seed/copilot/orchestrator.yaml == DEFAULTS)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from eidos.copilot import caches
from eidos.copilot.contracts import EvidenceItem, PlannedQuery, QueryPlan

log = logging.getLogger("eidos.copilot.orchestrator")

RULESET_KEY = "copilot_orchestrator"
STRATEGIES = ("identifier", "structured", "lexical", "text", "graph", "visual", "vlm")
TEXT_MODES = ("identifier", "structured", "lexical", "text", "table", "graph")
ROUTES = ("census", "compute", "vlm")

# Identical to config/seed/copilot/orchestrator.yaml (ruleset copilot_orchestrator).
DEFAULTS: dict = {
    "enabled": True,  # plans with queries run through the orchestrator (options.orchestrator=false: legacy flow)
    "concurrency": 3,  # parallel retrievals within one dependency level (per requirement)
    "per_query_top_k": 10,  # max_candidates of each query's retrieval
    "max_evidence": 40,  # merged evidence handed to census / computation / adjudication (adjudication caps again)
    "merge_priority": ["quantity", "follow_up", "identification", "scope", "attributes", "validation"],
    "dependency_documents": 2,  # document numbers a dependency found, passed on as soft identifiers
    "execute_optional": False,  # optional queries (validation) run only as a follow-up
    "route_compute_by_query": True,  # computation planning only when the quantity query routes to compute
    "route_census_by_query": False,  # census only when the quantity query routes to census
    "sufficiency": {
        "max_rounds": 2,
        "max_follow_ups_per_round": 2,
        "follow_up_on": ["missing", "out_of_scope"],
        "conflict_follow_up": True,  # a conflict runs the plan's (optional) validation query once
        "follow_up_text": "{field} {subject} {identity} {scope}",
        "follow_up_retrieval": ["lexical", "text"],
        "modality_switch": True,  # after the text channels: a visual-only query for the quantity text
        "generic_fields": ["unit", "value", "quantity", "count", "location"],  # field names that add no search words
        # a missing field becomes a follow-up only when it names a measure or a computation input (not the item's
        # name, tag or description, which identification already searched)
        "field_terms": ["WEIGHT", "MASS", "LENGTH", "WIDTH", "HEIGHT", "DEPTH", "DIAMETER", "THICKNESS", "AREA",
                        "VOLUME", "COUNT", "QTY", "QUANTITY", "TOTAL", "DENSITY", "SUMMARY", "SCHEDULE", "TABLE"],
        "out_of_scope_reasons": ["scope_mismatch", "location_mismatch", "subject_unclear"],
    },
}


def settings(s=None) -> tuple[dict, int | None]:
    cfg, _rules, version = caches.ruleset_config(RULESET_KEY, DEFAULTS, s)
    return cfg, version


# ---------------------------------------------------------------------------------------------- budget
class _NoBudget:
    """Stand-in for eidos.copilot.budget.Budget (Phase 6) while it is absent: never exhausted."""

    def charge(self, kind: str, n: int = 1) -> bool:
        return True

    def remaining(self, kind: str) -> int | None:
        return None


def budget_for(existing=None, settings_: dict | None = None, *, req=None, run_id=None):
    """The run's budget object (clients["budget"]) or this requirement's budget within its row, target column and
    workbook run (eidos.copilot.budget.Budget.for_run; the workbook scope is keyed by the run id, so two runs never
    share counters); a no-op stub when the budget module is not installed or fails."""
    if existing is not None:
        return existing
    try:
        from eidos.copilot.budget import Budget  # Phase 6 (optional)
    except Exception:  # noqa: BLE001
        return _NoBudget()
    try:
        st = dict(settings_ or caches.copilot_settings())
        if run_id and not st.get("run_id"):
            st["run_id"] = str(run_id)
        kw: dict = {}
        if req is not None:
            sheet = getattr(req, "sheet_name", None)
            kw = {"workbook_id": getattr(req, "workbook_id", None), "requirement_id": getattr(req, "id", None),
                  "row": (sheet, getattr(req, "source_row", None)),
                  "column": (sheet, (getattr(req, "dimension", None) or {}).get("column"))}
        return Budget.for_run(st, **kw)
    except Exception as e:  # noqa: BLE001
        log.warning("budget unavailable, unbounded: %s", e)
        return _NoBudget()


def stage(name: str):
    """Usage stage tag (eidos.copilot.budget.stage: every model / retrieval event inside carries extra.stage)."""
    import contextlib

    try:
        from eidos.copilot.budget import stage as _stage

        return _stage(name)
    except Exception:  # noqa: BLE001
        return contextlib.nullcontext()


def exhausted(budget, kind: str) -> bool:
    try:
        r = budget.remaining(kind)
    except Exception:  # noqa: BLE001
        return False
    return r is not None and r <= 0


def budget_view(budget) -> dict:
    out = {}
    for k in ("llm", "vlm", "retrieval"):
        try:
            out[k] = budget.remaining(k)
        except Exception:  # noqa: BLE001
            out[k] = None
    return out


# ---------------------------------------------------------------------------------------------- plan helpers
def orchestrated(plan: QueryPlan | None, options: dict | None = None, cfg: dict | None = None) -> bool:
    if plan is None or not plan.queries or (options or {}).get("orchestrator") is False:
        return False
    cfg = cfg if cfg is not None else settings()[0]
    return bool(cfg.get("enabled", True))


def quantity_query(plan: QueryPlan) -> PlannedQuery | None:
    return next((q for q in plan.queries if q.intent == "quantity"), None)


def routes(plan: QueryPlan) -> set[str]:
    """census / compute / vlm routes declared by the plan's queries."""
    return {m for q in plan.queries for m in q.retrieval if m in ROUTES}


def levels(queries: list[PlannedQuery]) -> list[list[PlannedQuery]]:
    """Dependency levels (unknown dependencies ignored; a cycle is broken by plan order)."""
    ids = {q.id for q in queries}
    done: set[str] = set()
    left = list(queries)
    out: list[list[PlannedQuery]] = []
    while left:
        lvl = [q for q in left if all(d in done or d not in ids for d in q.depends_on)]
        if not lvl:
            lvl = [left[0]]
        out.append(lvl)
        done |= {q.id for q in lvl}
        left = [q for q in left if q.id not in done]
    return out


def query_retrieval_plan(plan: QueryPlan, q: PlannedQuery, extra_identifiers: list[str] | None = None) -> QueryPlan:
    """The sub-plan one query is retrieved with: its own text, identity constraints only, at most its own (soft)
    identifiers plus documents its dependencies found, the location only when the query names it. The key depends
    on the query content only, so rows that ask the same question share the retrieval cache."""
    from eidos.index.config import normalize_identifier

    ids: list[str] = []
    seen: set[str] = set()
    for x in [*(q.filters.get("identifiers") or []), *(extra_identifiers or [])]:
        n = normalize_identifier(str(x))
        if n and n not in seen:
            seen.add(n)
            ids.append(str(x))
    identity = q.filters.get("identity") or {}
    attrs = {k: v for k, v in (plan.attribute_constraints or {}).items() if k in identity}
    loc = dict(plan.location_constraints or {}) if q.filters.get("location") else {}
    strategy = [m for m in STRATEGIES if m in q.retrieval or (m == "structured" and "table" in q.retrieval
                                                               and loc.get("label"))]
    if ids and "identifier" not in strategy:
        strategy.insert(0, "identifier")
    if not ids:
        strategy = [m for m in strategy if m != "identifier"]
    for m in ("lexical", "text"):  # the text channels always run (strategy_always)
        if m not in strategy:
            strategy.append(m)
    expected = list(plan.expected_fields) if q.intent in ("quantity", "follow_up", "validation") else []
    body = {"text": q.text, "intent": plan.intent, "ids": ids, "loc": loc, "attrs": attrs, "strategy": strategy,
            "expected": expected, "unit": plan.unit_constraints}
    return plan.model_copy(update={
        "plan_key": "q:" + caches.stable_hash(body)[:60], "normalized_description": q.text, "sub_questions": [q.text],
        "expected_fields": expected, "identifiers": ids, "location_constraints": loc, "attribute_constraints": attrs,
        "strategy": strategy, "queries": [], "versions": {"query_schema": 1}}, deep=True)


def _visual_only(q: PlannedQuery) -> bool:
    return "visual" in q.retrieval and not any(m in TEXT_MODES for m in q.retrieval)


# ---------------------------------------------------------------------------------------------- execution
@dataclass
class QueryRun:
    query: PlannedQuery
    items: list[EvidenceItem] = field(default_factory=list)
    key: str | None = None
    cached: bool = False
    skipped: str | None = None
    error: str | None = None
    round: int = 0
    extra_identifiers: list[str] = field(default_factory=list)

    def summary(self, pages: int = 5) -> dict:
        top = []
        for e in self.items[:pages]:
            meta = (e.extracted or {}).get("meta") or {}
            top.append({"doc": e.doc_number, "page": meta.get("pack_page_number") or e.page_number,
                        "kind": e.ref_kind})
        return {k: v for k, v in {
            "id": self.query.id, "intent": self.query.intent, "text": self.query.text,
            "retrieval": self.query.retrieval, "round": self.round, "n": len(self.items), "top": top,
            "key": (self.key or "")[:16] or None, "cached": self.cached or None, "skipped": self.skipped,
            "error": self.error, "via_documents": self.extra_identifiers or None}.items() if v not in (None, [], "")}


@dataclass
class Orchestration:
    runs: list[QueryRun] = field(default_factory=list)
    evidence: list[EvidenceItem] = field(default_factory=list)
    retrieval_key: str | None = None
    rounds: int = 0

    def executed(self) -> list[PlannedQuery]:
        return [r.query for r in self.runs if r.skipped is None]

    def trace(self) -> dict:
        return {"queries": [r.summary() for r in self.runs], "rounds": self.rounds,
                "evidence": len(self.evidence)}


def _items_of(res) -> tuple[list[EvidenceItem], str | None, bool]:
    from eidos.copilot.calc import as_evidence

    raw = res if isinstance(res, list) else getattr(res, "items", None) or []
    items = [e for e in (as_evidence(x) for x in raw) if e is not None]
    key = None if isinstance(res, list) else getattr(res, "key", None)
    return items, key if isinstance(key, str) else None, bool(getattr(res, "cached", False))


def _confirms(e: EvidenceItem, q: PlannedQuery, subject: list[str], acfg: dict) -> bool:
    """The evidence names the item: one of its subject words and every identity value of the query."""
    from eidos.copilot.adjudication import _item_text, match_attribute

    txt = _item_text(e)
    up = txt.upper()
    if subject and not any(w in up for w in subject if len(w) >= 3):
        return False
    return all(match_attribute(k, v, txt, acfg)[0] == "match"
               for k, v in (q.filters.get("identity") or {}).items() if v not in (None, ""))


def _dependency_documents(runs: dict[str, QueryRun], q: PlannedQuery, n: int, subject: list[str] | None = None,
                          acfg: dict | None = None) -> list[str]:
    """Document numbers of dependency evidence that confirms the item (subject word + identity values): a
    dependency's top hit that only shares words with the row never steers the dependent query."""
    if n <= 0:
        return []
    out: list[str] = []
    for d in q.depends_on:
        r = runs.get(d)
        for e in (r.items if r else []):
            if not e.doc_number or e.doc_number in out:
                continue
            if acfg is not None and not _confirms(e, q, subject or [], acfg):
                continue
            out.append(e.doc_number)
            if len(out) >= n:
                return out
    return out


def merge(runs: list[QueryRun], cfg: dict) -> list[EvidenceItem]:
    """Interleave the queries' results (merge_priority, then plan order), one item per evidence key, tagged with
    every query that found it; at most max_evidence."""
    from eidos.copilot.calc import evidence_key

    prio = {p: i for i, p in enumerate(cfg.get("merge_priority") or [])}
    ordered = sorted([r for r in runs if r.items], key=lambda r: (prio.get(r.query.intent, len(prio)), r.round))
    found: dict[str, EvidenceItem] = {}
    order: list[str] = []
    depth = max((len(r.items) for r in ordered), default=0)
    for i in range(depth):
        for r in ordered:
            if i >= len(r.items):
                continue
            e = r.items[i]
            k = evidence_key(e)
            if k in found:
                ex = found[k].extracted
                if r.query.id not in ex["query_ids"]:
                    ex["query_ids"].append(r.query.id)
                continue
            item = e.model_copy(deep=True)
            item.extracted = {**(item.extracted or {}), "query_id": r.query.id, "query_ids": [r.query.id]}
            found[k] = item
            order.append(k)
    return [found[k] for k in order][: int(cfg.get("max_evidence") or 40)]


def _identity_context(req) -> tuple[list[str], dict | None]:
    try:
        from eidos.copilot import adjudication, planner

        dcfg, _ = planner.decomposition_settings()
        return planner.subject_terms(planner.as_requirement(req), dcfg), adjudication.adjudication_settings()
    except Exception as e:  # noqa: BLE001 - no confirmation possible: dependency documents are not passed on
        log.debug("identity context unavailable: %s", e)
        return [], None


def execute(req, plan: QueryPlan, version_ids: list[str], *, retrieve: Callable, retrieve_visual: Callable | None = None,
            budget=None, cfg: dict | None = None, queries: list[PlannedQuery] | None = None,
            previous: Orchestration | None = None, round_no: int = 0) -> Orchestration:
    """Run `queries` (default: the plan's; optional ones only when execute_optional) in dependency order and merge
    with `previous`. `retrieve(sub_plan) -> RetrievalOutcome | list` and `retrieve_visual(sub_plan)` are the graph's
    retrieval callables (overridable). Never raises for one failing query (recorded on its run)."""
    cfg = cfg if cfg is not None else settings()[0]
    budget = budget if budget is not None else _NoBudget()
    out = Orchestration(runs=list(previous.runs) if previous else [], rounds=round_no)
    todo = list(queries if queries is not None else plan.queries)
    by_id: dict[str, QueryRun] = {r.query.id: r for r in out.runs}
    lock = threading.Lock()
    conc = max(1, int(cfg.get("concurrency") or 1))
    subject, acfg = _identity_context(req)

    def run_one(r: QueryRun, sub: QueryPlan) -> None:
        try:
            fn = retrieve_visual if (_visual_only(r.query) and retrieve_visual is not None) else retrieve
            with stage("execute_queries"):  # worker threads do not inherit the caller's usage context
                r.items, r.key, r.cached = _items_of(fn(sub))
        except Exception as e:  # noqa: BLE001 - one query never fails the requirement
            log.warning("query %s of requirement %s failed: %r", r.query.id, getattr(req, "id", "?"), e)
            r.error = f"{type(e).__name__}: {e}"[:300]

    for lvl in levels(todo):
        jobs: list[tuple[QueryRun, QueryPlan]] = []
        for q in lvl:
            r = QueryRun(query=q, round=round_no)
            with lock:
                out.runs.append(r)
                by_id[q.id] = r
            if q.optional and queries is None and not cfg.get("execute_optional"):
                r.skipped = "optional (runs as a follow-up)"
                continue
            if not version_ids:
                r.skipped = "no evidence versions"
                continue
            if not budget.charge("retrieval", 1):
                r.skipped = "budget exhausted (retrieval)"
                continue
            r.extra_identifiers = _dependency_documents(by_id, q, int(cfg.get("dependency_documents") or 0),
                                                        subject, acfg)
            jobs.append((r, query_retrieval_plan(plan, q, r.extra_identifiers)))
        if len(jobs) <= 1 or conc <= 1:
            for r, sub in jobs:
                run_one(r, sub)
        else:
            with ThreadPoolExecutor(max_workers=min(conc, len(jobs)), thread_name_prefix="cop-q") as ex:
                list(ex.map(lambda j: run_one(*j), jobs))
    out.evidence = merge(out.runs, cfg)
    keys = sorted(f"{r.query.id}:{r.key}" for r in out.runs if r.key)
    out.retrieval_key = caches.stable_hash({"plan": plan.plan_key, "queries": keys})[:64]
    return out


# ---------------------------------------------------------------------------------------------- follow-ups
def follow_up_queries(req, plan: QueryPlan, sufficiency: dict, executed: list[PlannedQuery], *, round_no: int,
                      cfg: dict | None = None) -> list[PlannedQuery]:
    """At most max_follow_ups_per_round NEW queries for a missing / out-of-scope / conflicting decision: the plan's
    unexecuted validation query on a conflict; otherwise one per missing field (its words + the item's subject,
    identity and scope) and, once, a visual-only query for the quantity text. A query already asked (same text and
    modality) is never repeated, so the loop stops when nothing new can be asked."""
    from eidos.copilot import planner

    cfg = cfg if cfg is not None else settings()[0]
    sc = cfg.get("sufficiency") or {}
    decision = (sufficiency or {}).get("decision")
    limit = int(sc.get("max_follow_ups_per_round") or 0)
    if limit <= 0 or decision in (None, "sufficient"):
        return []
    def key(q: PlannedQuery) -> tuple:  # same words in any order and the same modality = the same question
        return frozenset(caches.norm_text(q.text).replace("_", " ").split()), _visual_only(q)
    asked = {key(q) for q in executed}
    out: list[PlannedQuery] = []

    def add(q: PlannedQuery) -> None:
        k = key(q)
        if k not in asked and q.text.strip() and len(out) < limit:
            asked.add(k)
            out.append(q)
    done_ids = {q.id for q in executed}
    if decision == "conflicting":
        if sc.get("conflict_follow_up", True):
            for q in plan.queries:
                if q.intent == "validation" and q.id not in done_ids:
                    add(q.model_copy(update={"id": f"F{round_no}.{len(out) + 1}", "optional": False}))
        return out
    if decision not in set(sc.get("follow_up_on") or []):
        return out
    q4 = quantity_query(plan)
    anchor = q4 or (plan.queries[0] if plan.queries else None)
    filters = {k: v for k, v in (anchor.filters if anchor else {}).items() if k in ("identity", "location",
                                                                                    "identifiers")}
    dcfg, _ = planner.decomposition_settings()
    vals = {"subject": " ".join(planner.subject_terms(planner.as_requirement(req), dcfg)),
            "identity": " ".join(str(v) for v in (filters.get("identity") or {}).values() if v not in (None, "")),
            "scope": str(filters.get("location") or "")}
    generic = {caches.norm_text(x) for x in sc.get("generic_fields") or []}
    modes = [m for m in sc.get("follow_up_retrieval") or ["lexical", "text"]]
    if filters.get("identifiers"):
        modes = ["identifier", *modes]
    if filters.get("location") and "structured" not in modes:
        modes.append("structured")
    for f in (sufficiency or {}).get("missing") or []:
        f = " ".join(str(f).replace("_", " ").split())
        fn = caches.norm_text(f)
        if not fn or fn in generic:
            continue
        terms = [str(t).upper() for t in sc.get("field_terms") or []]
        if terms and not any(t in f.upper().split() for t in terms):
            continue
        text_ = planner._fill(str(sc.get("follow_up_text") or "{field} {subject}"), {**vals, "field": f})
        add(PlannedQuery(id=f"F{round_no}.{len(out) + 1}", intent="follow_up", text=text_[:300], retrieval=modes,
                         filters=filters, expected_unit=anchor.expected_unit if anchor else None,
                         acceptance=[f"states {f}"], stop_when="sufficient"))
    if sc.get("modality_switch", True) and anchor is not None and not any(_visual_only(q) for q in executed):
        add(PlannedQuery(id=f"F{round_no}.{len(out) + 1}", intent="follow_up", text=anchor.text, retrieval=["visual"],
                         filters={k: v for k, v in filters.items() if k != "identifiers"},
                         expected_unit=anchor.expected_unit, acceptance=list(anchor.acceptance),
                         stop_when="sufficient"))
    return out


__all__ = [
    "DEFAULTS",
    "Orchestration",
    "QueryRun",
    "budget_for",
    "budget_view",
    "execute",
    "exhausted",
    "follow_up_queries",
    "levels",
    "merge",
    "orchestrated",
    "quantity_query",
    "query_retrieval_plan",
    "routes",
    "settings",
    "stage",
]
