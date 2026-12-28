"""Retrieval orchestrator (package Q): QueryPlan -> evidence, over eidos.rag.retrieval_service.RetrievalService.

    retrieve(req, plan, *, version_ids, service=None, use_cache=True) -> list[EvidenceItem]
    retrieve_detailed(...) -> RetrievalOutcome(items, key, cached, trace, corpus)

Staged policy (ruleset `copilot_retrieval_policy`, review §9). Stage rules are evaluated in priority order against
facts that are updated after every stage (has_identifiers, has_location, location_resolved, n_evidence,
n_fact_evidence, doc_hits, intent, discipline, strategy_<name>), so a stage can depend on what earlier ones found:

    doc_number  identifier -> toc_nodes.doc_number_normalized (exact, then suffix) -> that document's TOC entry,
                tables, best table rows (term overlap) and first pages
    identifier  RetrievalService.search_exact_identifier (tags, entities, TOC doc numbers)
    structured  location resolution (eidos.copilot.location) -> hybrid search scoped to the location's documents
                (+ doc-kind hints); fewer than min_hits -> the scope is relaxed (recorded), never "absent"
    hybrid      RetrievalService.hybrid over lexical + text (+ identifier) channels, discipline as a soft domain boost
    graph       RetrievalService.get_graph_neighbors from the top fact items (relationship allowlist)
    visual      RetrievalService.search_visual (ColQwen) when the policy says

Results are fused by weighted reciprocal rank over canonical evidence keys (the same fact found by two channels is
one item; its methods are merged), bounded by profile copilot.max_candidates, and returned as EvidenceItems with
full provenance. Cached per review §8B (eidos.copilot.caches)."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from eidos.copilot import caches
from eidos.copilot.contracts import EvidenceItem, QueryPlan
from eidos.copilot.location import LocationResolution, location_match, resolve_location
from eidos.copilot.planner import as_requirement

log = logging.getLogger(__name__)

CONFIG_CODE_VERSION = 1

# Identical to config/seed/copilot/query.yaml (ruleset copilot_retrieval_policy).
DEFAULT_RULES: list[dict] = [
    {"id": "settings", "priority": 0, "then": {
        "kind": "settings",
        "config_version": 1,
        "rrf_k": 60,
        "stage_weights": {"doc_number": 2.0, "identifier": 1.5, "structured": 1.3, "hybrid": 1.0, "graph": 0.6,
                          "visual": 0.8},
        "min_hits_before_relax": 3,
        "fact_kinds": ["object", "row", "entity", "table"],
        "doc_number": {"max_identifiers": 30, "match": ["exact", "suffix"], "min_suffix_chars": 6,
                       "max_nodes_per_identifier": 3, "tables": 6, "rows": 12, "pages": 2, "row_scan_limit": 400},
        "identifier": {"max_identifiers": 12, "top_k": 6},
        "structured": {"top_k": 15, "channels": ["lexical", "text", "identifier"], "doc_kind_scope": True},
        "hybrid": {"top_k": 20, "channels": ["lexical", "text", "identifier"], "location_in_query_when_unresolved": True},
        "graph": {"seeds": 3, "per_seed": 4, "depth": 1,
                  "relationship_types": ["IN_VIEW", "DEPICTED_IN", "MENTIONED_IN", "SPECIFIED_BY", "CONTINUES_ON",
                                         "FRAGMENT_OF_TABLE", "APPLIES_TO", "REFERENCES_NOTE", "DEFINED_IN_TABLE",
                                         "SAME_ENTITY_AS", "IDENTIFIES_ENTITY", "CAPTION_OF", "FOOTNOTE_OF"]},
        "visual": {"top_k": 6},
        "domains_soft": True,
        "query_attribute_values": True,
        "location": {},
        "method_names": {"fulltext": "lexical", "table_row": "lexical", "semantic": "text", "identifier": "identifier",
                         "entity": "identifier", "toc_node": "identifier", "visual": "visual",
                         "visual_grounded": "visual", "graph": "graph"},
        "max_method_chars": 32,
        "source_text_chars": 600,
        "row_data_chars": 1500,
    }},
    {"id": "stage_doc_number", "priority": 10, "when": {"field": "has_identifiers", "eq": True},
     "then": {"kind": "stage", "stage": "doc_number"}},
    {"id": "stage_identifier", "priority": 15, "when": {"field": "has_identifiers", "eq": True},
     "then": {"kind": "stage", "stage": "identifier"}},
    {"id": "stage_structured", "priority": 20, "when": {"field": "has_location", "eq": True},
     "then": {"kind": "stage", "stage": "structured"}},
    {"id": "stage_hybrid", "priority": 30, "then": {"kind": "stage", "stage": "hybrid"}},
    {"id": "stage_graph", "priority": 40,
     "when": {"all": [{"field": "strategy_graph", "eq": True}, {"field": "n_fact_evidence", "gte": 1}]},
     "then": {"kind": "stage", "stage": "graph"}},
    {"id": "stage_visual", "priority": 50,
     "when": {"all": [{"field": "strategy_visual", "eq": True},
                      {"any": [{"field": "n_fact_evidence", "lt": 3}, {"field": "intent", "in": ["count"]}]}]},
     "then": {"kind": "stage", "stage": "visual"}},
    # §9 decisions, used after adjudication (eidos.copilot.adjudication / investigate)
    {"id": "decide_disagreement", "priority": 60, "when": {"field": "event", "eq": "text_visual_disagree"},
     "then": {"kind": "decision", "action": "reasoning"}},
    {"id": "decide_aggregation", "priority": 61, "when": {"field": "event", "eq": "aggregation"},
     "then": {"kind": "decision", "action": "calculation"}},
    {"id": "decide_insufficient", "priority": 62,
     "when": {"all": [{"field": "event", "eq": "insufficient"}, {"field": "strategy_vlm", "eq": True},
                      {"field": "n_image_evidence", "gte": 1}]},
     "then": {"kind": "decision", "action": "vlm_investigation"}},
    {"id": "decide_no_evidence", "priority": 63, "when": {"field": "event", "in": ["no_evidence", "insufficient"]},
     "then": {"kind": "decision", "action": "not_found"}},
]


def _defaults_settings() -> dict:
    t = dict(DEFAULT_RULES[0]["then"])
    t.pop("kind", None)
    return t


# ---------------------------------------------------------------------------------------------- policy
@dataclass
class Policy:
    settings: dict
    rules: list[dict]
    version: int | None
    config_hash: str

    def stages(self) -> list[dict]:
        return sorted([r for r in self.rules if (r.get("then") or {}).get("kind") == "stage"],
                      key=lambda r: r.get("priority", 100))

    def decide(self, facts: dict) -> list[dict]:
        """Matching §9 decision rules (priority order) for facts like {event, strategy_vlm, n_image_evidence}."""
        from eidos.registry.rules import matches

        out = []
        for r in sorted(self.rules, key=lambda r: r.get("priority", 100)):
            t = r.get("then") or {}
            if t.get("kind") == "decision" and matches(r.get("when"), facts):
                out.append({**t, "rule": r.get("id")})
        return out


def load_policy(s=None) -> Policy:
    """Code DEFAULT_RULES, replaced by the ruleset copilot_retrieval_policy when it exists (settings rules are
    merged over the code settings so missing keys keep their defaults)."""
    from eidos.index.config import deep_merge

    rules, version = caches.ruleset_rules("copilot_retrieval_policy", s)
    if not rules:
        rules = DEFAULT_RULES
    settings = _defaults_settings()
    for r in sorted(rules, key=lambda r: r.get("priority", 100)):
        t = dict(r.get("then") or {})
        if t.get("kind") == "settings":
            t.pop("kind", None)
            settings = deep_merge(settings, t)
    try:
        from eidos.rag import fusion

        rag_cfg = fusion.settings(s) if s is not None else None
    except Exception:  # noqa: BLE001
        rag_cfg = None
    h = caches.stable_hash({"rules": rules, "settings": settings, "version": version, "code": CONFIG_CODE_VERSION,
                            "rag_retrieval": rag_cfg})
    return Policy(settings=settings, rules=rules, version=version, config_hash=h)


def with_overrides(policy: Policy, overrides: dict | None) -> Policy:
    """The policy with per-call settings overrides deep-merged (e.g. the row-level BOQ agent's
    {"doc_number": {"max_candidates": 3}}); the config hash changes with them, so cache keys stay separate."""
    if not overrides:
        return policy
    from eidos.index.config import deep_merge

    settings = deep_merge(dict(policy.settings), overrides)
    return Policy(settings=settings, rules=policy.rules, version=policy.version,
                  config_hash=caches.stable_hash({"base": policy.config_hash, "overrides": overrides}))


# ---------------------------------------------------------------------------------------------- outcome
@dataclass
class RetrievalOutcome:
    items: list[EvidenceItem]
    key: str
    cached: bool
    trace: dict = field(default_factory=dict)
    corpus: dict = field(default_factory=dict)


@dataclass
class _Entry:
    cand: Any
    methods: list[str] = field(default_factory=list)
    ranks: dict = field(default_factory=dict)  # stage -> best rank (1-based)
    raw: dict = field(default_factory=dict)  # stage -> raw score
    seed: str | None = None


# ---------------------------------------------------------------------------------------------- helpers
def plan_hash(plan: QueryPlan) -> str:
    return caches.stable_hash(plan.model_dump(exclude={"requirement_id"}))


def _uuid_list(version_ids) -> list[uuid.UUID]:
    out = []
    for v in version_ids or []:
        try:
            out.append(uuid.UUID(str(v)))
        except (TypeError, ValueError):
            continue
    return out


def _query_text(plan: QueryPlan, cfg: dict, *, with_location: bool = False) -> str:
    parts = [plan.normalized_description]
    if cfg.get("query_attribute_values", True):
        for v in (plan.attribute_constraints or {}).values():
            if isinstance(v, dict) and v.get("role") == "specification":
                continue  # specification values (material, schedule ...) describe the item, they don't find it
            val = v.get("value") if isinstance(v, dict) else v
            if val not in (None, "") and str(val).lower() not in plan.normalized_description.lower():
                parts.append(str(val))
    if with_location and (plan.location_constraints or {}).get("label"):
        parts.append(str(plan.location_constraints["label"]))
    return " ".join(p for p in parts if p).strip()[:600]


def _terms(plan: QueryPlan) -> list[str]:
    from eidos.copilot.location import norm_phrase

    words = norm_phrase(plan.normalized_description).split()
    stop = {"AND", "OR", "OF", "THE", "FOR", "WITH", "TO", "IN", "ON", "A", "AN", "BY", "AS", "PER", "ALL"}
    out = [w for w in words if len(w) > 2 and w not in stop]
    for f in plan.expected_fields:
        out += [w for w in norm_phrase(f).split() if len(w) > 2]
    for v in (plan.attribute_constraints or {}).values():
        if isinstance(v, dict) and v.get("role") == "specification":
            continue
        val = v.get("value") if isinstance(v, dict) else v
        out += [w for w in norm_phrase(val).split() if w]
    return list(dict.fromkeys(out))[:40]


def _source_type(c) -> str:
    kind = c.ref.kind
    if kind == "row":
        return "table_row"
    if kind == "table":
        return "table"
    if kind == "page":
        return "page_image"
    if kind == "toc_node":
        return "toc_entry"
    if kind == "region":
        return "drawing_view"
    if kind == "entity":
        return "entity"
    return str(c.object_type or "text")[:32]


# ---------------------------------------------------------------------------------------------- stages
class _Run:
    def __init__(self, req, plan: QueryPlan, version_ids: list[str], service, policy: Policy, max_candidates: int):
        self.req, self.plan, self.version_ids, self.svc = req, plan, version_ids, service
        self.policy, self.cfg = policy, policy.settings
        self.max_candidates = max_candidates
        self.entries: dict[tuple, _Entry] = {}
        self.order: list[tuple] = []
        self.trace: dict = {"stages": [], "relaxed": [], "policy_version": policy.version}
        self.loc: LocationResolution | None = None
        self.doc_hits = 0

    # -- bookkeeping
    def add(self, stage: str, cands: list, method: str | None = None, *, seed: str | None = None) -> int:
        names = self.cfg.get("method_names") or {}
        n = 0
        for rank, c in enumerate(cands or [], start=1):
            if c is None or not getattr(c, "ref", None):
                continue
            if str(getattr(c, "document_version_id", "") or "") not in self.version_ids:
                continue  # version isolation (the service checks too; doc lookups are ours)
            k = c.key()
            e = self.entries.get(k)
            if e is None:
                e = _Entry(cand=c, seed=seed)
                self.entries[k] = e
                self.order.append(k)
                n += 1
            elif c.via and not e.cand.via:
                e.cand.via, e.cand.origin = c.via, c.origin
            if method:
                ms = [method]
            else:
                ms = [names.get(ch, ch) for ch in (getattr(c, "channels", None) or {})] or [stage]
            for m in ms:
                if m not in e.methods:
                    e.methods.append(m)
            if stage not in e.ranks or rank < e.ranks[stage]:
                e.ranks[stage] = rank
                e.raw[stage] = float(getattr(c, "fused_score", 0.0) or 0.0)
        return n

    def facts(self) -> dict:
        fk = set(self.cfg.get("fact_kinds") or [])
        f = {"has_identifiers": bool(self.plan.identifiers), "has_location": bool(
            (self.plan.location_constraints or {}).get("label")), "has_attributes": bool(self.plan.attribute_constraints),
            "intent": self.plan.intent, "discipline": getattr(self.req, "discipline", None),
            "n_evidence": len(self.entries), "n_fact_evidence": sum(1 for k in self.entries if k[0] in fk),
            "doc_hits": self.doc_hits, "location_resolved": bool(self.loc and self.loc.resolved)}
        for st in ("identifier", "structured", "lexical", "text", "graph", "visual", "vlm"):
            f[f"strategy_{st}"] = st in (self.plan.strategy or [])
        return f

    def _filters(self, extra: dict | None = None) -> dict | None:
        f: dict = dict(extra or {})
        disc = getattr(self.req, "discipline", None)
        if disc and self.cfg.get("domains_soft", True):
            f["domains"] = [str(disc).lower()]
            f["strict_domains"] = False
        return f or None

    # -- stages
    def stage_doc_number(self, rule_cfg: dict) -> dict:
        from eidos.db.session import session_scope
        from eidos.index.config import normalize_identifier
        from eidos.rag.evidence import EvidenceRef, resolve

        c = {**(self.cfg.get("doc_number") or {}), **rule_cfg}
        vids = _uuid_list(self.version_ids)
        terms = _terms(self.plan)
        info: dict = {"identifiers": 0, "nodes": 0}
        refs: list[EvidenceRef] = []
        with session_scope() as s:
            for ident in self.plan.identifiers[: int(c.get("max_identifiers", 30))]:
                norm = normalize_identifier(ident)
                if not norm:
                    continue
                info["identifiers"] += 1
                nodes = []
                if "exact" in (c.get("match") or []):
                    nodes = s.execute(text("""
                        SELECT id, document_version_id, start_page, end_page FROM toc_nodes
                        WHERE document_version_id = ANY(:v) AND (doc_number_normalized = :n
                              OR upper(regexp_replace(coalesce(doc_number, ''), '[^A-Za-z0-9]', '', 'g')) = :n)
                        ORDER BY depth DESC, id LIMIT :k"""),
                        {"v": vids, "n": norm, "k": int(c.get("max_nodes_per_identifier", 3))}).all()
                if not nodes and "suffix" in (c.get("match") or []) and len(norm) >= int(c.get("min_suffix_chars", 6)):
                    nodes = s.execute(text("""
                        SELECT id, document_version_id, start_page, end_page FROM toc_nodes
                        WHERE document_version_id = ANY(:v) AND (doc_number_normalized LIKE :p
                              OR upper(regexp_replace(coalesce(doc_number, ''), '[^A-Za-z0-9]', '', 'g')) LIKE :p)
                        ORDER BY depth DESC, id LIMIT :k"""),
                        {"v": vids, "p": "%" + norm, "k": int(c.get("max_nodes_per_identifier", 3))}).all()
                for nid, vid, a, b in nodes:
                    info["nodes"] += 1
                    refs.append(EvidenceRef("toc_node", nid))
                    page_cond = "p.document_version_id = :vid AND (p.toc_node_id = :nid" + (
                        " OR p.page_number BETWEEN :a AND :b)" if a is not None and b is not None else ")")
                    params = {"vid": vid, "nid": nid, "a": a, "b": b}
                    tabs = s.execute(text(f"""
                        SELECT et.id FROM extracted_tables et JOIN pages p ON p.id = et.page_id WHERE {page_cond}
                        ORDER BY p.page_number, et.id LIMIT :k"""), {**params, "k": int(c.get("tables", 6))}).all()
                    refs += [EvidenceRef("table", t[0]) for t in tabs]
                    rows = s.execute(text(f"""
                        SELECT r.id, r.row_data::text FROM table_rows r JOIN extracted_tables et ON et.id = r.table_id
                        JOIN pages p ON p.id = et.page_id WHERE {page_cond} AND r.row_type <> 'header'
                        ORDER BY p.page_number, et.id, r.row_index LIMIT :k"""),
                        {**params, "k": int(c.get("row_scan_limit", 400))}).all()
                    scored = []
                    for rid, body in rows:
                        up = (body or "").upper()
                        ov = sum(1 for t in terms if t in up)
                        if ov > 0:
                            scored.append((-ov, str(rid)))
                    scored.sort()
                    refs += [EvidenceRef("row", r) for _, r in scored[: int(c.get("rows", 12))]]
                    pages = s.execute(text(f"""
                        SELECT p.id FROM pages p WHERE {page_cond} ORDER BY p.page_number LIMIT :k"""),
                        {**params, "k": int(c.get("pages", 2))}).all()
                    refs += [EvidenceRef("page", p[0]) for p in pages]
            cands = resolve(s, refs, snippet_chars=int(self.cfg.get("source_text_chars", 600))) if refs else []
        cap = c.get("max_candidates")
        if cap is not None and len(cands) > int(cap):
            # the doc_number stage must not crowd out every other stage (audit R9): rows that print the plan's
            # terms first (already ranked by overlap), then the TOC entry, tables and pages
            order = {"row": 0, "toc_node": 1, "table": 2, "page": 3}
            cands = sorted(cands, key=lambda cd: order.get(getattr(cd.ref, "kind", ""), 4))[: int(cap)]
            info["capped"] = int(cap)
        for cd in cands:
            cd.channels = {"doc_number": {"rank": 1, "raw": 1.0}}
            cd.fused_score = 1.0
        self.doc_hits = info["nodes"]
        info["added"] = self.add("doc_number", cands, "doc_number")
        return info

    def stage_identifier(self, rule_cfg: dict) -> dict:
        c = {**(self.cfg.get("identifier") or {}), **rule_cfg}
        info = {"identifiers": 0, "added": 0}
        for ident in self.plan.identifiers[: int(c.get("max_identifiers", 12))]:
            info["identifiers"] += 1
            try:
                res = self.svc.search_exact_identifier(ident, filters=None, top_k=int(c.get("top_k", 6)))
            except Exception as e:  # noqa: BLE001
                info.setdefault("errors", []).append(str(e)[:200])
                continue
            info["added"] += self.add("identifier", res)
        return info

    def _location(self) -> LocationResolution:
        if self.loc is None:
            lc = self.plan.location_constraints or {}
            self.loc = resolve_location(lc.get("label"), version_ids=self.version_ids,
                                        plan_aliases=lc.get("aliases") or [], service=self.svc,
                                        cfg=self.cfg.get("location") or None)
        return self.loc

    def _doc_kind_nodes(self) -> list[str]:
        hints = [str(h).strip().lower() for h in (self.plan.location_constraints or {}).get("doc_hints") or [] if h]
        if not hints:
            return []
        from eidos.db.session import session_scope

        with session_scope() as s:
            rows = s.execute(text("SELECT id FROM toc_nodes WHERE document_version_id = ANY(:v) "
                                  "AND lower(coalesce(doc_kind, '')) = ANY(:h) LIMIT 500"),
                             {"v": _uuid_list(self.version_ids), "h": hints}).all()
        return [str(r[0]) for r in rows]

    def stage_structured(self, rule_cfg: dict) -> dict:
        c = {**(self.cfg.get("structured") or {}), **rule_cfg}
        loc = self._location()
        info: dict = {"location": {"label": loc.label, "method": loc.method, "toc_nodes": len(loc.toc_node_ids),
                                   "pages": len(loc.page_ids), "matches": loc.matches[:10]}}
        q = _query_text(self.plan, self.cfg)
        min_hits = int(self.cfg.get("min_hits_before_relax", 3))
        scope = list(loc.toc_node_ids)
        if c.get("doc_kind_scope", True):
            kinds = self._doc_kind_nodes()
            if kinds and scope:
                inter = [n for n in scope if n in set(kinds)]
                if inter:
                    scope = inter
                    info["doc_kind_scope"] = len(inter)
        if not scope:
            self.trace["relaxed"].append({"stage": "structured", "dropped": "location_scope",
                                          "reason": "location not resolved to documents"})
            info["scoped"] = False
            return info
        if not loc.resolved:
            self.trace["relaxed"].append({"stage": "structured", "dropped": "location_metadata",
                                          "reason": "no exact / alias match; semantic neighbourhood used as scope"})
        try:
            cands, _tr = self.svc.hybrid(q, filters=self._filters({"toc_node_ids": scope}),
                                         top_k=int(c.get("top_k", 15)), channels=tuple(c.get("channels") or ()))
        except Exception as e:  # noqa: BLE001
            info["error"] = str(e)[:200]
            cands = []
        info["scoped"] = True
        info["hits"] = len(cands)
        info["added"] = self.add("structured", cands)
        if len(cands) < min_hits:
            self.trace["relaxed"].append({"stage": "structured", "dropped": "location_scope",
                                          "reason": f"{len(cands)} hit(s) < {min_hits}"})
        return info

    def stage_hybrid(self, rule_cfg: dict) -> dict:
        c = {**(self.cfg.get("hybrid") or {}), **rule_cfg}
        with_loc = bool(c.get("location_in_query_when_unresolved", True)) and bool(
            (self.plan.location_constraints or {}).get("label")) and not (self.loc and self.loc.resolved)
        q = _query_text(self.plan, self.cfg, with_location=with_loc)
        try:
            cands, tr = self.svc.hybrid(q, filters=self._filters(), top_k=int(c.get("top_k", 20)),
                                        channels=tuple(c.get("channels") or ()))
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)[:200], "added": 0}
        return {"query": q, "hits": len(cands), "added": self.add("hybrid", cands),
                "signals": (tr or {}).get("signals")}

    def stage_graph(self, rule_cfg: dict) -> dict:
        c = {**(self.cfg.get("graph") or {}), **rule_cfg}
        fk = set(self.cfg.get("fact_kinds") or [])
        seeds = [k for k in self._ranked_keys() if k[0] in fk][: int(c.get("seeds", 3))]
        info = {"seeds": len(seeds), "added": 0, "truncated": []}
        for k in seeds:
            e = self.entries[k]
            try:
                res = self.svc.get_graph_neighbors(e.cand.ref, relationship_types=list(c.get("relationship_types") or [])
                                                   or None, depth=int(c.get("depth", 1)),
                                                   limits={"max_results": int(c.get("per_seed", 4))})
            except Exception as ex:  # noqa: BLE001
                info.setdefault("errors", []).append(str(ex)[:200])
                continue
            nodes = list((res or {}).get("nodes") or [])[: int(c.get("per_seed", 4))]
            info["added"] += self.add("graph", nodes, "graph", seed=f"{k[0]}:{k[1]}")
            if (res or {}).get("truncated"):
                info["truncated"].append(res["truncated"])
        return info

    def stage_visual(self, rule_cfg: dict) -> dict:
        c = {**(self.cfg.get("visual") or {}), **rule_cfg}
        loc = self.loc
        filters = {"toc_node_ids": loc.toc_node_ids} if loc and loc.toc_node_ids else None
        q = _query_text(self.plan, self.cfg, with_location=bool(loc and loc.label and not loc.resolved))
        try:
            cands = self.svc.search_visual(q, filters=filters, top_k=int(c.get("top_k", 6)))
            if not cands and filters:  # scoped visual search found nothing: relax
                self.trace["relaxed"].append({"stage": "visual", "dropped": "location_scope", "reason": "no hits"})
                cands = self.svc.search_visual(q, filters=None, top_k=int(c.get("top_k", 6)))
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)[:200], "added": 0}
        return {"hits": len(cands), "added": self.add("visual", cands)}

    # -- fusion
    def _score(self, e: _Entry) -> float:
        w = self.cfg.get("stage_weights") or {}
        k = float(self.cfg.get("rrf_k", 60))
        return sum(float(w.get(st, 1.0)) / (k + r) for st, r in e.ranks.items())

    def _ranked_keys(self) -> list[tuple]:
        return sorted(self.entries, key=lambda k: (-round(self._score(self.entries[k]), 12), k))

    def run(self) -> list[EvidenceItem]:
        from eidos.registry.rules import matches

        t0 = time.perf_counter()
        for rule in self.policy.stages():
            facts = self.facts()
            if not matches(rule.get("when"), facts):
                self.trace["stages"].append({"stage": rule["then"].get("stage"), "rule": rule.get("id"),
                                             "skipped": True})
                continue
            stage = rule["then"].get("stage")
            fn = getattr(self, f"stage_{stage}", None)
            if fn is None:
                self.trace["stages"].append({"stage": stage, "rule": rule.get("id"), "error": "unknown stage"})
                continue
            t = time.perf_counter()
            rcfg = {k: v for k, v in (rule.get("then") or {}).items() if k not in ("kind", "stage")}
            try:
                info = fn(rcfg)
            except Exception as e:  # noqa: BLE001 - one failing stage never fails retrieval
                log.warning("copilot retrieval stage %s failed: %s", stage, e)
                info = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
            info.update(stage=stage, rule=rule.get("id"), ms=round((time.perf_counter() - t) * 1000, 1))
            self.trace["stages"].append(info)
        if (self.plan.location_constraints or {}).get("label") and self.loc is None:
            self._location()
        keys = self._ranked_keys()
        self.trace.update(found=len(keys), returned=min(len(keys), self.max_candidates),
                          ms=round((time.perf_counter() - t0) * 1000, 1))
        return self._items(keys[: self.max_candidates])

    # -- EvidenceItems
    def _items(self, keys: list[tuple]) -> list[EvidenceItem]:
        from eidos.db.session import session_scope

        entries = [self.entries[k] for k in keys]
        rev_node, rev_doc, row_data, page_node = {}, {}, {}, {}
        node_ids = {(e.cand.extra.get("toc_node") or {}).get("id") for e in entries
                    if isinstance(e.cand.extra.get("toc_node"), dict)}
        node_ids |= {str(e.cand.ref.id) for e in entries if e.cand.ref.kind == "toc_node"}
        node_ids.discard(None)
        docs = {e.cand.doc_number for e in entries if e.cand.doc_number}
        rows = [e.cand.ref.id for e in entries if e.cand.ref.kind == "row"]
        pages = {e.cand.page_id for e in entries if e.cand.page_id}
        with session_scope() as s:
            if node_ids:
                rev_node = {str(a): b for a, b in s.execute(text(
                    "SELECT id, revision FROM toc_nodes WHERE id = ANY(:ids)"),
                    {"ids": [uuid.UUID(x) for x in node_ids]})}
            if docs:
                for vid, dno, rev in s.execute(text(
                        "SELECT document_version_id, doc_number, revision FROM toc_nodes WHERE "
                        "document_version_id = ANY(:v) AND doc_number = ANY(:d) AND revision IS NOT NULL"),
                        {"v": _uuid_list(self.version_ids), "d": list(docs)}):
                    rev_doc.setdefault((str(vid), dno), rev)
            if rows:
                row_data = {str(a): b for a, b in s.execute(text(
                    "SELECT id, row_data FROM table_rows WHERE id = ANY(:ids)"), {"ids": rows})}
            if pages:
                page_node = {str(a): (str(b) if b else None) for a, b in s.execute(text(
                    "SELECT id, toc_node_id FROM pages WHERE id = ANY(:ids)"),
                    {"ids": [uuid.UUID(str(p)) for p in pages]})}
        out = []
        maxm = int(self.cfg.get("max_method_chars", 32))
        for e in entries:
            c = e.cand
            node = c.extra.get("toc_node") if isinstance(c.extra.get("toc_node"), dict) else {}
            nid = str(c.ref.id) if c.ref.kind == "toc_node" else (node.get("id") or page_node.get(str(c.page_id)))
            revision = rev_node.get(str(nid)) if nid else None
            revision = revision or rev_doc.get((str(c.document_version_id), c.doc_number))
            method = "+".join(e.methods)
            if len(method) > maxm:
                method = (e.methods[0] + "+multi")[:maxm]
            text_ = (c.text or "")[: int(self.cfg.get("source_text_chars", 600))]
            loc = location_match(" ".join([text_, c.title or "", c.document_title or "", " ".join(c.section_path)]),
                                 c.page_id, nid, c.document_version_id, self.loc)
            meta = {"title": c.title, "document_title": c.document_title, "section_path": c.section_path,
                    "object_type": c.object_type, "origin": c.origin, "status": c.status, "uncertain": c.uncertain,
                    "channels": c.channels, "stage_ranks": e.ranks, "retrieval_methods": e.methods,
                    "image_url": c.image_url, "pack_page_number": c.pack_page_number,
                    "printed_label": c.printed_label, "missing": c.missing, "toc_node_id": nid,
                    "object_id": c.extra.get("object_id"), "entity_id": c.extra.get("entity_id"),
                    "table_row_id": c.extra.get("table_row_id") or (str(c.ref.id) if c.ref.kind == "row" else None),
                    "evidence_ref": c.evidence_ref, "view": c.extra.get("view"), "models": c.models}
            if c.ref.kind == "row" and str(c.ref.id) in row_data:
                rd = row_data[str(c.ref.id)]
                if len(str(rd)) <= int(self.cfg.get("row_data_chars", 1500)):
                    meta["row_data"] = rd
            via = list(c.via or [])
            out.append(EvidenceItem(
                ref_kind=c.ref.kind, ref_id=str(c.ref.id), document_version_id=c.document_version_id or None,
                doc_number=c.doc_number, revision=revision, page_id=str(c.page_id) if c.page_id else None,
                page_number=c.page_number, region_id=c.region_id, bbox=c.bbox, source_type=_source_type(c),
                source_text=text_ or None,
                graph_node_ids=list(dict.fromkeys([f"{c.ref.kind}:{c.ref.id}"] + ([e.seed] if e.seed else []))),
                graph_edge_ids=[str(v.get("edge_id")) for v in via if isinstance(v, dict) and v.get("edge_id")],
                retrieval_method=method, score=round(self._score(e), 6), role="support",
                extracted={"location": loc, "meta": {k: v for k, v in meta.items() if v not in (None, [], {})}}))
        return out


# ---------------------------------------------------------------------------------------------- entry points
def retrieval_cache_key(plan: QueryPlan, version_ids, policy: Policy | None = None, *,
                        max_candidates: int | None = None, fresh: bool = False) -> tuple[str, dict]:
    """(§8B key, corpus snapshot)."""
    from eidos.db.session import session_scope

    if policy is None:
        with session_scope() as s:
            policy = load_policy(s)
    corpus = caches.corpus_snapshot(version_ids, fresh=fresh)
    cfg_version = caches.stable_hash({"policy": policy.config_hash, "max_candidates": max_candidates})
    return caches.retrieval_key(plan_hash(plan), corpus, cfg_version), corpus


def retrieve_detailed(req, plan: QueryPlan, *, version_ids, service=None, use_cache: bool = True,
                      settings: dict | None = None, fresh_snapshot: bool = False) -> RetrievalOutcome:
    from eidos.db.session import session_scope

    req = as_requirement(req)
    vids = [str(v) for v in dict.fromkeys(str(v) for v in version_ids or [] if v)]
    if not vids:
        raise ValueError("retrieve needs at least one evidence document version id")
    settings = settings or caches.copilot_settings()
    max_c = max(1, int(settings.get("max_candidates") or 20))
    with session_scope() as s:
        policy = with_overrides(load_policy(s), settings.get("retrieval_overrides"))
    key, corpus = retrieval_cache_key(plan, vids, policy, max_candidates=max_c, fresh=fresh_snapshot)
    if use_cache:
        hit = caches.get_retrieval(key)
        if hit is not None:
            try:
                return RetrievalOutcome(items=[EvidenceItem(**d) for d in hit], key=key, cached=True,
                                        trace={"cache": "hit"}, corpus=corpus)
            except Exception as e:  # noqa: BLE001
                log.warning("retrieval cache entry %s invalid: %s", key[:12], e)
    if service is None:
        from eidos.rag.retrieval_service import RetrievalService

        service = RetrievalService(vids)
    run = _Run(req, plan, vids, service, policy, max_c)
    items = run.run()
    run.trace["cache"] = "miss"
    if run.loc is not None:
        run.trace["location"] = {"label": run.loc.label, "method": run.loc.method, "resolved": run.loc.resolved,
                                 "terms": run.loc.terms}
    if use_cache:
        caches.put_retrieval(key, plan.plan_key, corpus, [i.model_dump(mode="json") for i in items])
    return RetrievalOutcome(items=items, key=key, cached=False, trace=run.trace, corpus=corpus)


def retrieve_visual(req, plan: QueryPlan, *, version_ids, service=None, use_cache: bool = True,
                    settings: dict | None = None) -> RetrievalOutcome:
    """Visual (ColQwen) retrieval only - the visual stage of the policy run unconditionally, scoped to the plan's
    location when it resolves. Used by the query orchestrator for queries that need drawing / page evidence
    independent of the text channels (eidos.copilot.orchestrator). Cached like retrieve_detailed (own key)."""
    from eidos.db.session import session_scope

    req = as_requirement(req)
    vids = [str(v) for v in dict.fromkeys(str(v) for v in version_ids or [] if v)]
    if not vids:
        raise ValueError("retrieve needs at least one evidence document version id")
    settings = settings or caches.copilot_settings()
    max_c = max(1, int(settings.get("max_candidates") or 20))
    with session_scope() as s:
        policy = with_overrides(load_policy(s), settings.get("retrieval_overrides"))
    base_key, corpus = retrieval_cache_key(plan, vids, policy, max_candidates=max_c)
    key = caches.stable_hash({"visual_only": base_key})[:64]
    if use_cache:
        hit = caches.get_retrieval(key)
        if hit is not None:
            try:
                return RetrievalOutcome(items=[EvidenceItem(**d) for d in hit], key=key, cached=True,
                                        trace={"cache": "hit", "visual_only": True}, corpus=corpus)
            except Exception as e:  # noqa: BLE001
                log.warning("retrieval cache entry %s invalid: %s", key[:12], e)
    if service is None:
        from eidos.rag.retrieval_service import RetrievalService

        service = RetrievalService(vids)
    run = _Run(req, plan, vids, service, policy, max_c)
    if (plan.location_constraints or {}).get("label"):
        run._location()
    t = time.perf_counter()
    try:
        info = run.stage_visual({})
    except Exception as e:  # noqa: BLE001
        info = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    info.update(stage="visual", rule="visual_only", ms=round((time.perf_counter() - t) * 1000, 1))
    run.trace["stages"].append(info)
    keys = run._ranked_keys()
    items = run._items(keys[:max_c])
    run.trace.update(found=len(keys), returned=len(items), cache="miss", visual_only=True)
    if use_cache:
        caches.put_retrieval(key, plan.plan_key, corpus, [i.model_dump(mode="json") for i in items])
    return RetrievalOutcome(items=items, key=key, cached=False, trace=run.trace, corpus=corpus)


def retrieve(req, plan: QueryPlan, *, version_ids, service=None, use_cache: bool = True) -> list[EvidenceItem]:
    """Contract entry point: the evidence list (cached per §8B). Use retrieve_detailed for the key and trace."""
    return retrieve_detailed(req, plan, version_ids=version_ids, service=service, use_cache=use_cache).items


__all__ = ["DEFAULT_RULES", "Policy", "RetrievalOutcome", "load_policy", "plan_hash", "retrieval_cache_key",
           "retrieve", "retrieve_detailed", "retrieve_visual", "with_overrides"]
