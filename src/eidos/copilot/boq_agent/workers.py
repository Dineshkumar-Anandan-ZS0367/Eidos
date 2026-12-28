"""Agent B - retrieval workers over the existing EIDOS retrieval (no second index, no new ingestion).

    exact       identifier + lexical stages (document / tag numbers, exact words)
    semantic    lexical + dense text (fulltext, table rows, Qdrant text vectors)
    table       lexical + text, table rows / tables ranked first (schedules, BOMs, data-sheet tables)
    visual      ColQwen page / drawing-view retrieval (retrieval.retrieve_visual)
    tag_ref     identifier + text + graph expansion (drawing references, tags, schedule cross-references)
    parent      the parent description's own query; evidence is tagged parent scope (applies to the row only once
                the evaluator / answer agent establishes it)
    commercial  the same channels restricted to APPROVED commercial source documents (none -> no retrieval, the
                absence is recorded: prices are never read from technical documents)

Each worker turns its CategoryQuery list into PlannedQuery sub-plans and runs them through
eidos.copilot.orchestrator.execute (parallel within the worker, one retrieval per query, merged with the query ids
that found every item); retrieval itself is eidos.copilot.retrieval.retrieve_detailed / retrieve_visual (or the
graph.OVERRIDES used by tests). Results are cached per query by the retrieval cache, so rows asking the same
question share it.
"""

from __future__ import annotations

import logging
import time

from eidos.copilot.boq_agent.rows import BoqRow
from eidos.copilot.boq_agent.state import CategoryQuery
from eidos.copilot.contracts import PlannedQuery, QueryPlan

log = logging.getLogger(__name__)

INTENT_OF = {"Q1": "identification", "Q2": "attributes", "Q3": "quantity", "Q4": "scope", "Q5": "validation",
             "Q6": "scope", "Q7": "identification", "Q8": "scope", "Q9": "scope", "Q10": "scope"}


def commercial_versions(version_ids: list[str], ccfg: dict) -> list[str]:
    """The run's document versions that are approved commercial sources (metadata flag or listed id)."""
    listed = {str(v) for v in ccfg.get("version_ids") or []}
    key = str(ccfg.get("metadata_key") or "commercial_source")
    out = [v for v in version_ids if str(v) in listed]
    try:
        import uuid

        from sqlalchemy import select

        from eidos.db.models import DocumentVersion
        from eidos.db.session import session_scope

        ids = [uuid.UUID(str(v)) for v in version_ids if str(v) not in listed]
        if ids:
            with session_scope() as s:
                for dv in s.scalars(select(DocumentVersion).where(DocumentVersion.id.in_(ids))):
                    meta = getattr(dv, "metadata_", None) or {}
                    if isinstance(meta, dict) and meta.get(key):
                        out.append(str(dv.id))
    except Exception as e:  # noqa: BLE001 - no metadata: only the listed ids count
        log.debug("commercial source lookup failed: %s", e)
    return list(dict.fromkeys(out))


def base_plan(row: BoqRow) -> tuple[object, QueryPlan]:
    """(requirement, deterministic QueryPlan) of the row's quantity cell (or first field): the identity / unit
    constraints every worker query is retrieved with."""
    from eidos.copilot import planner

    req = row.requirement("qty") or next(row.requirement(f) for f in row.fields)
    pcfg, _ = planner.planner_settings()
    return req, planner.deterministic_plan(req, pcfg, plan_key=f"boqrow:{row.boq_item_id}")


def planned(q: CategoryQuery, worker: str, wcfg: dict) -> PlannedQuery:
    modes = list((wcfg.get(worker) or {}).get("retrieval") or ["lexical", "text"])
    filters = {"identifiers": list(q.identifiers)} if q.identifiers and "identifier" in modes else {}
    return PlannedQuery(id=f"{q.query_id}@{worker}", intent=INTENT_OF.get(q.category, "follow_up"), text=q.text,
                        evidence_type=", ".join(q.evidence_types) or None, retrieval=modes, filters=filters,
                        category=q.category, optional=False)


def _retrievers(req, version_ids: list[str], acfg: dict, use_cache: bool | None):
    from eidos.copilot import caches
    from eidos.copilot.graph import _kw, q_fn

    rcfg = acfg.get("retrieval") or {}
    qsettings = {**caches.copilot_settings(), "max_candidates": int(rcfg.get("per_query_top_k") or 8),
                 "retrieval_overrides": rcfg.get("overrides") or None}

    def wrap(name: str):
        try:
            fn = q_fn(name)
        except (AttributeError, KeyError):
            return None

        def call(sub: QueryPlan):
            return fn(req, sub, **_kw(fn, version_ids=version_ids, settings=qsettings,
                                      use_cache=False if use_cache is False else None))
        return call
    return wrap("retrieve"), wrap("retrieve_visual")


def _rank(items: list, prefer: list[str]) -> list:
    if not prefer:
        return items
    first = [e for e in items if (e.source_type or "") in prefer]
    return first + [e for e in items if (e.source_type or "") not in prefer]


def run_worker(worker: str, queries: list[dict], row: BoqRow | dict, version_ids: list[str], *, acfg: dict,
               qcfg: dict, commercial_vids: list[str] | None = None, round_no: int = 0,
               use_cache: bool | None = None) -> dict:
    """Run one worker's queries -> {worker, round, items: [{query_id, worker, item}], runs, skipped, ms}.
    Never raises (a failing query is recorded on its run)."""
    from eidos.copilot import orchestrator

    t0 = time.perf_counter()
    row = row if isinstance(row, BoqRow) else BoqRow.from_dict(row)
    qs = [q if isinstance(q, CategoryQuery) else CategoryQuery(**q) for q in queries]
    wcfg = qcfg.get("workers") or {}
    spec = wcfg.get(worker) or {}
    out: dict = {"worker": worker, "round": round_no, "items": [], "runs": [], "skipped": None,
                 "queries": [q.query_id for q in qs]}
    vids = list(version_ids or [])
    if spec.get("commercial_only"):
        vids = list(commercial_vids or [])
        if not vids:
            out["skipped"] = "no approved commercial source among the run's documents"
            out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
            return out
    if not vids:
        out["skipped"] = "no evidence document versions"
        return out
    try:
        req, plan = base_plan(row)
        rcfg = acfg.get("retrieval") or {}
        cfg = {"concurrency": int(rcfg.get("concurrency") or 4), "per_query_top_k": rcfg.get("per_query_top_k"),
               "max_evidence": 10_000, "merge_priority": [], "dependency_documents": 0, "execute_optional": True}
        retrieve, retrieve_visual = _retrievers(req, vids, acfg, use_cache)
        pq = [planned(q, worker, wcfg) for q in qs]
        orch = orchestrator.execute(req, plan, vids, retrieve=retrieve, retrieve_visual=retrieve_visual, cfg=cfg,
                                    queries=pq, round_no=round_no)
    except Exception as e:  # noqa: BLE001 - a worker never fails the row
        log.warning("worker %s failed for row %s: %r", worker, row.row, e)
        out["error"] = f"{type(e).__name__}: {e}"[:300]
        out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return out
    prefer = list(spec.get("prefer") or [])
    for r in orch.runs:
        qid = r.query.id.split("@", 1)[0]
        out["runs"].append({**r.summary(), "query_id": qid})
        for rank, e in enumerate(_rank(r.items, prefer), start=1):
            out["items"].append({"query_id": qid, "worker": worker, "rank": rank,
                                 "commercial": bool(spec.get("commercial_only")),
                                 "scope": spec.get("scope") or "item", "item": e.model_dump(mode="json")})
    out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


def tasks(queries: list[dict]) -> dict[str, list[dict]]:
    """worker -> its queries (a query with two workers runs in both)."""
    out: dict[str, list[dict]] = {}
    for q in queries:
        for w in q.get("workers") or ["semantic"]:
            out.setdefault(w, []).append(q)
    return out


__all__ = ["INTENT_OF", "base_plan", "commercial_versions", "planned", "run_worker", "tasks"]
