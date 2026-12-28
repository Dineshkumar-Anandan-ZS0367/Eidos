"""TOC-first query engine.

ask():  intent -> (list_all/aggregate: structured SQL) | (Stage A TOC routing -> Stage B scoped hybrid retrieval
        -> global fallback when routing is weak or the scope is empty -> bounded graph expansion over
        graph_edges_all (depth <= 2, per-intent edge allowlist, hub skip, context budget; uncertain links flagged)
        -> document-reference hop) -> answer (LLM with citations, else extractive) -> QueryLog.
        Every result / citation carries section path, physical page, printed label, drawing view and bbox.
search(): Stage B only (optionally inside given TOC nodes) for the UI.

Per-call overrides: options={"query": {...}, "index": {...}, "embedder": <Embedder>}.

Scope: version_id (one document version), or version_ids (several: a chat's attachments + its project's files;
one id behaves exactly like version_id), else all documents. instructions (a project's custom instructions) are
passed to the answer prompt (answer_synthesis v3, variable project_instructions).
"""

from __future__ import annotations

import logging
import time
import uuid

from eidos import usage
from eidos.db.models import QueryLog
from eidos.db.session import session_scope
from eidos.index.config import area_settings, deep_merge, ruleset_defaults
from eidos.index.embedder import get_embedder
from eidos.index.qdrant_store import get_client
from eidos.index.text import truncate
from eidos.query import answer as ans
from eidos.query.intent import QueryIntent, classify, llm_plan
from eidos.query.retrieval import (
    Scope,
    build_scope,
    expand_references,
    graph_expand,
    hydrate,
    retrieve,
    toc_node_results,
)
from eidos.query.routing import route
from eidos.query.structured import list_all, structured_answer
from eidos.query.vscope import contains, is_multi, normalize

log = logging.getLogger(__name__)


def _uuid(v) -> uuid.UUID | None:
    if v is None or isinstance(v, uuid.UUID):
        return v
    return uuid.UUID(str(v))


class _Timer:
    def __init__(self):
        self.steps: list[dict] = []
        self.t0 = time.perf_counter()

    def step(self, name: str, t: float, **kw):
        self.steps.append({"step": name, "ms": round((time.perf_counter() - t) * 1000, 1), **kw})

    @property
    def total_ms(self) -> int:
        return int((time.perf_counter() - self.t0) * 1000)


def _embed(options: dict, icfg: dict, text: str, notes: dict):
    emb = options.get("embedder")
    if emb is None:
        try:
            emb = get_embedder(icfg.get("embedding_provider", "default_embedding"))
        except Exception as e:  # noqa: BLE001 - semantic signals become unavailable, others still work
            notes["embedder"] = f"unavailable: {e}"
            return None, None
    t = time.perf_counter()
    try:
        vec = emb.embed_query(text)
    except Exception as e:  # noqa: BLE001
        notes["embedder"] = f"failed: {e}"
        usage.record("embedding", role="embedding", provider=icfg.get("embedding_provider", "default_embedding"),
                     model=getattr(emb, "model_name", None), latency_ms=(time.perf_counter() - t) * 1000, ok=False,
                     error=str(e), input="query", api="text_embedding")
        return emb, None
    usage.record("embedding", role="embedding", provider=icfg.get("embedding_provider", "default_embedding"),
                 model=getattr(emb, "model_name", None), latency_ms=(time.perf_counter() - t) * 1000, count=1,
                 input="query", api="text_embedding")
    return emb, vec


def _llm_client(provider_key: str, notes: dict):
    try:
        from eidos.providers import get_chat_client

        return get_chat_client(provider_key)
    except Exception as e:  # noqa: BLE001
        notes["llm"] = f"provider unavailable: {e}"
        return None


def graph_settings(s, cfg: dict) -> dict:
    """query_graph_expansion ruleset < profile/call overrides under query.graph_expansion."""
    return deep_merge(ruleset_defaults("query_graph_expansion", s), cfg.get("graph_expansion") or {})


def _result_key(r: dict) -> tuple:
    return (r.get("object_type"), r.get("object_id"), r.get("table_row_id"), r.get("entity_id"),
            (r.get("toc_node") or {}).get("id") if r.get("object_type") == "toc_node" else None)


def ask(question: str, version_id=None, *, version_ids: list | None = None, instructions: str | None = None,
        options: dict | None = None, use_llm: bool | None = None, top_k: int | None = None) -> dict:
    options = options or {}
    vfilter, version_id = normalize(version_id, version_ids)  # vfilter: None | UUID | [UUID, ...]
    multi = is_multi(vfilter)
    tm = _Timer()
    notes: dict = {}
    with session_scope() as s:
        cfg = area_settings("query", s, version_id=version_id, overrides=options.get("query"))
        icfg = area_settings("index", s, version_id=version_id, overrides=options.get("index"))
        gcfg = graph_settings(s, cfg)
        t = time.perf_counter()
        qi: QueryIntent = classify(question, s, cfg)
        tm.step("intent", t, intent=qi.intent, rule=qi.rule)

    want_llm = bool(cfg.get("use_llm_answer", True)) if use_llm is None else bool(use_llm)
    llm = None
    if want_llm or (cfg.get("use_llm_planning") and use_llm is not False):
        llm = _llm_client(cfg.get("llm_provider", "default_llm"), notes)
    if cfg.get("use_llm_planning") and llm is not None and use_llm is not False:
        t = time.perf_counter()
        qi = llm_plan(qi, cfg, llm)
        tm.step("llm_planning", t, intent=qi.intent, subqueries=len(qi.subqueries))

    limit = int(top_k or cfg.get("scoped_top_k", 20))
    plan: dict = {"intent_rule": qi.rule, "intent_source": qi.source, "toc_candidates": [], "routing_confidence": None,
                  "scope": Scope().to_dict(), "fallback_used": False, "fallback_reason": None, "steps": tm.steps,
                  "expansion": None, "graph_expansion": None, "subqueries": qi.subqueries, "notes": notes}
    results: list[dict] = []
    aggregate = None
    answer_mode = None
    answer_text = None
    citations: list[dict] = []
    llm_meta: dict = {}

    client = get_client()
    t = time.perf_counter()
    emb, qvec = _embed(options, icfg, question, notes)
    tm.step("embed_query", t, ok=qvec is not None)

    with session_scope() as s:
        if qi.intent in ("list_all", "aggregate"):
            scope = None
            if qi.scope:
                t = time.perf_counter()
                sq = classify(qi.scope, s, cfg)
                _, svec = _embed({"embedder": emb} if emb else options, icfg, qi.scope, notes)
                cands, _ = route(s, sq, vfilter, cfg, icfg, client=client, qvec=svec)
                top = [c for c in cands if c["score"] >= float(cfg.get("global_fallback_min_score", 0.45))]
                if top:
                    scope = build_scope(s, [c["toc_node_id"] for c in top[: int(cfg.get("toc_top_k", 5))]])
                    plan["toc_candidates"] = top[: int(cfg.get("toc_top_k", 5))]
                    plan["scope"] = scope.to_dict()
                tm.step("scope_routing", t, candidates=len(cands), scoped=scope is not None)
            t = time.perf_counter()
            results, aggregate = list_all(s, qi.target or "", vfilter, cfg, scope)
            tm.step("structured_query", t, results=len(results), total=aggregate.get("total"))
            if aggregate.get("total"):
                answer_mode = "structured"
                answer_text = structured_answer(qi.intent, qi.target or "", aggregate, results)
                citations = [{"n": i + 1, "object_id": r.get("object_id"), "entity_id": r.get("entity_id"),
                              "object_type": r.get("object_type"), "page_number": r.get("page_number"),
                              "pack_page_number": r.get("pack_page_number"), "bbox": r.get("bbox"),
                              "toc_node": r.get("toc_node"), "snippet": truncate(r.get("text"), 200)}
                             for i, r in enumerate(results[:limit])]
            else:
                plan["notes"]["structured"] = "no structured matches - falling back to search"
                qi.intent = "semantic_question"

        if answer_mode is None:
            # ---- Stage A: TOC routing
            t = time.perf_counter()
            cands, rinfo = route(s, qi, vfilter, cfg, icfg, client=client, qvec=qvec)
            top_k_nodes = int(cfg.get("toc_top_k", 5))
            selected = cands[:top_k_nodes]
            confidence = selected[0]["score"] if selected else 0.0
            plan.update({"toc_candidates": selected, "routing_confidence": confidence, "routing": rinfo})
            tm.step("toc_routing", t, candidates=len(cands), confidence=confidence)
            threshold = float(cfg.get("global_fallback_min_score", 0.45))
            extra_vecs = []
            if qi.subqueries and emb is not None:
                try:
                    extra_vecs = [emb.embed_query(q) for q in qi.subqueries]
                except Exception as e:  # noqa: BLE001
                    notes["subqueries"] = f"embedding failed: {e}"
            common = {"keywords": qi.keywords, "identifiers": qi.identifiers, "query_text": question,
                      "version_id": vfilter, "object_types": options.get("object_types"), "cfg": cfg,
                      "icfg": icfg, "client": client, "qvec": qvec, "limit": limit, "extra_vectors": extra_vecs}
            scope = Scope()
            fused: list[dict] = []
            if selected and confidence >= threshold:
                t = time.perf_counter()
                scope = build_scope(s, [c["toc_node_id"] for c in selected])
                plan["scope"] = scope.to_dict()
                fused, sinfo = retrieve(s, scope=scope, **common)
                tm.step("scoped_retrieval", t, results=len(fused), signals=sinfo.get("hits"))
                plan["retrieval"] = sinfo
                if not fused:
                    plan["fallback_reason"] = "no results inside the routed documents"
            else:
                plan["fallback_reason"] = (f"routing confidence {confidence:.2f} below {threshold:.2f}" if selected
                                           else "no TOC document matched the question")
            if not fused:
                t = time.perf_counter()
                fused, ginfo = retrieve(s, scope=None, **common)
                plan["fallback_used"] = True
                plan["retrieval"] = ginfo
                tm.step("global_retrieval", t, results=len(fused), signals=ginfo.get("hits"))
            rc = cfg.get("retrieval") or {}
            vtypes = gcfg.get("view_region_types")
            results = hydrate(s, fused, int(rc.get("snippet_chars", 500)), vtypes)
            if qi.intent in (rc.get("toc_node_result_for") or []) and selected and not plan["fallback_used"]:
                cand_map = {c["toc_node_id"]: c for c in selected}
                strong = [c["toc_node_id"] for c in selected if c["score"] >= threshold]
                results = toc_node_results(s, strong, cand_map) + results

            # ---- graph expansion (bounded traversal from the top hits; never a whole section)
            if gcfg.get("enabled", True) and results:
                t = time.perf_counter()
                try:
                    linked, ginfo = graph_expand(s, results, version_id=version_id, intent=qi.intent, gcfg=gcfg,
                                                 snippet_chars=int(rc.get("snippet_chars", 500)),
                                                 view_types=vtypes)
                    if multi:  # traversal is not version-filtered: keep linked context inside the scope
                        linked = [r for r in linked if contains(vfilter, r.get("document_version_id"))]
                except Exception as e:  # noqa: BLE001 - expansion is an extra, never a reason to fail
                    log.warning("graph expansion failed: %s", e)
                    s.rollback()
                    linked, ginfo = [], {"error": str(e)}
                results.extend(linked)
                plan["graph_expansion"] = ginfo
                tm.step("graph_expansion", t, seeds=ginfo.get("seeds"), added=ginfo.get("added"),
                        uncertain=ginfo.get("uncertain_added"))

            # ---- reference expansion (one hop, bounded)
            ec = cfg.get("expansion") or {}
            if ec.get("enabled", True) and results:
                t = time.perf_counter()
                exp = expand_references(s, results, scope, cfg)
                added = 0
                seen = {_result_key(r) for r in results}
                for nid in exp["referenced_node_ids"]:
                    rscope = build_scope(s, [nid])
                    rf, _ = retrieve(s, scope=rscope, **{**common, "limit": int(ec.get("per_reference_hits", 2)),
                                                         "extra_vectors": []})
                    for r in hydrate(s, rf, int(rc.get("snippet_chars", 500)), vtypes):
                        if _result_key(r) in seen:
                            continue
                        r["score"] = round(r["score"] * float(ec.get("score_decay", 0.5)), 4)
                        r["signals"]["reference"] = {"from_toc_node_id": nid}
                        results.append(r)
                        seen.add(_result_key(r))
                        added += 1
                plan["expansion"] = {**exp, "added_results": added}
                tm.step("reference_expansion", t, referenced_nodes=len(exp["referenced_node_ids"]), added=added)

    # ---- answer
    ac = cfg.get("answer") or {}
    if answer_mode is None:
        ev = ans.evidence_block(results, int(ac.get("max_evidence", 8)), int(ac.get("max_evidence_chars", 900)),
                                graph_slots=int(gcfg.get("evidence_slots", 4)))
        if want_llm and llm is not None and ev:
            t = time.perf_counter()
            try:
                out = ans.synthesize(question, qi.intent, ev, llm, instructions=instructions)
                answer_text, citations, answer_mode = out["answer"], out["citations"], "llm"
                llm_meta = {k: out[k] for k in ("insufficient_evidence", "invalid_citations", "uncited", "prompt",
                                                "model", "latency_s", "uncertain_citations")}
                if cfg.get("validate_citations_with_llm"):
                    try:
                        llm_meta["citation_check"] = ans.validate_citations_llm(answer_text, ev, llm)
                    except Exception as e:  # noqa: BLE001
                        llm_meta["citation_check"] = {"error": str(e)}
                tm.step("answer_llm", t)
            except Exception as e:  # noqa: BLE001 - unreachable / bad output -> extractive
                notes["llm"] = f"answer synthesis failed, extractive answer used: {e}"
                tm.step("answer_llm_failed", t)
        if answer_mode is None:
            answer_text, citations = ans.extractive(question, ev, int(ac.get("extractive_snippets", 5)))
            answer_mode = "extractive"

    plan["answer_mode"] = answer_mode
    if multi:
        plan["version_ids"] = [str(v) for v in vfilter]
    if llm_meta:
        plan["llm"] = llm_meta
    out = {
        "question": question,
        "intent": qi.intent,
        "identifiers": qi.identifiers,
        "keywords": qi.keywords,
        "version_id": str(version_id) if version_id else None,
        "version_ids": [str(v) for v in vfilter] if multi else None,
        "plan": plan,
        "results": results,
        "aggregate": aggregate,
        "answer": answer_text,
        "answer_mode": answer_mode,
        "citations": citations,
        "uncertain": [c["n"] for c in citations if c.get("uncertain")],
        "latency_ms": tm.total_ms,
    }
    out["query_log_id"] = _log(out, version_id, int(cfg.get("log_results_limit", 50)))
    return out


def _log(out: dict, version_id, n: int) -> str | None:
    try:
        slim = [{"object_id": r.get("object_id"), "object_type": r.get("object_type"), "score": r.get("score"),
                 "page_number": r.get("page_number"), "toc_node_id": (r.get("toc_node") or {}).get("id"),
                 "signals": r.get("signals"), "text": truncate(r.get("text"), 200)} for r in out["results"][:n]]
        with session_scope() as s:
            row = QueryLog(document_version_id=version_id, query_text=out["question"],
                           plan={**out["plan"], "intent": out["intent"], "identifiers": out["identifiers"],
                                 "aggregate": out.get("aggregate")},
                           results=slim, answer=out["answer"], latency_ms=out["latency_ms"])
            s.add(row)
            s.flush()
            return str(row.id)
    except Exception as e:  # noqa: BLE001 - logging must never break answering
        log.warning("query log write failed: %s", e)
        return None


def search(query: str, version_id=None, toc_node_ids=None, object_types=None, limit: int = 20, *,
           options: dict | None = None) -> dict:
    """Hybrid search (semantic + full-text + identifier + entity + table rows), optionally inside TOC nodes."""
    options = options or {}
    version_id = _uuid(version_id)
    tm = _Timer()
    notes: dict = {}
    with session_scope() as s:
        cfg = area_settings("query", s, version_id=version_id, overrides=options.get("query"))
        icfg = area_settings("index", s, version_id=version_id, overrides=options.get("index"))
        vtypes = graph_settings(s, cfg).get("view_region_types")
        qi = classify(query, s, cfg)
    _, qvec = _embed(options, icfg, query, notes)
    with session_scope() as s:
        scope = build_scope(s, list(toc_node_ids or []))
        fused, info = retrieve(s, keywords=qi.keywords, identifiers=qi.identifiers, query_text=query,
                               version_id=version_id, scope=scope if scope.active else None,
                               object_types=list(object_types) if object_types else None, cfg=cfg, icfg=icfg,
                               client=get_client(), qvec=qvec, limit=int(limit))
        results = hydrate(s, fused, int((cfg.get("retrieval") or {}).get("snippet_chars", 500)), vtypes)
    return {"query": query, "version_id": str(version_id) if version_id else None,
            "identifiers": qi.identifiers, "keywords": qi.keywords, "scope": scope.to_dict(),
            "signals": info, "notes": notes, "results": results, "took_ms": tm.total_ms}
