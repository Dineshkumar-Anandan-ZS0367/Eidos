"""Evidence RAG retrieval service (package A): typed, read-only, bounded operations over the processed evidence of
a fixed set of document versions. Every operation is version-isolated (SQL, Qdrant payload filter and a final
check on the resolved candidate) and returns Candidates (eidos.rag.evidence) with exact locations.

Channels (signals inside) - fused by weighted RRF over canonical evidence keys (eidos.rag.fusion):
    lexical     fulltext (GIN tsvector over objects), table_row (row_data)
    text        semantic (text collection, bge-small)
    identifier  identifier (ILIKE pattern), entity (canonical identifier), toc_node (TOC doc_number)
    visual      visual (ColQwen page / view units via eidos.rag.visual_store, package V),
                visual_grounded (top objects of the top visual units, ranked by query-term overlap)

filters = {toc_node_ids, page_range: [a, b], unit_kinds, domains, object_types, strict_domains}. Domains are a
soft boost unless strict_domains (eidos.domain.lookup.effective_domains, package D; ignored when absent);
unclassified evidence is never hidden."""

from __future__ import annotations

import contextvars
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text
from sqlalchemy.orm import Session

from eidos import usage
from eidos.db.session import session_scope
from eidos.index.config import area_settings, find_identifiers, identifier_patterns, normalize_identifier
from eidos.query import retrieval as R
from eidos.query.vscope import contains, normalize, vsql
from eidos.rag import fusion
from eidos.rag.evidence import Candidate, EvidenceRef, resolve

log = logging.getLogger(__name__)

VISUAL_SIGNALS = ("visual", "visual_grounded")
EVIDENCE_KINDS = ("object", "row", "entity", "page", "region", "toc_node", "table")


def _ref_of_hit(h: R.Hit) -> EvidenceRef | None:
    kind, ident = h.key
    if kind == "row":
        return EvidenceRef("row", ident)
    if kind == "ent":
        return EvidenceRef("entity", ident)
    if kind == "obj":
        return EvidenceRef("object", h.object_id or ident)
    return None


def _refs(hits: list[R.Hit]) -> list[tuple[EvidenceRef, float]]:
    out = []
    for h in hits:
        r = _ref_of_hit(h)
        if r is not None:
            out.append((r, float(h.raw or 0.0)))
    return out


class RetrievalService:
    """RetrievalService(version_ids, options={"rag": {...rag_retrieval overrides}, "query": {...}, "index": {...},
    "embedder": Embedder, "client": QdrantClient, "strict_domains": bool})."""

    def __init__(self, version_ids: list[str], *, options: dict | None = None):
        ids = [x for x in (version_ids or []) if x]
        if not ids:
            raise ValueError("RetrievalService needs at least one document version id (version isolation)")
        self.options = options or {}
        self.vfilter, self.single = normalize(None, ids)
        self.version_ids = [str(v) for v in (self.vfilter if isinstance(self.vfilter, list) else [self.vfilter])]
        with session_scope() as s:
            self.cfg = fusion.settings(s, self.options.get("rag"), version_id=self.single)
            self.qcfg = area_settings("query", s, version_id=self.single, overrides=self.options.get("query"))
            self.icfg = area_settings("index", s, version_id=self.single, overrides=self.options.get("index"))
            from eidos.query.engine import graph_settings

            self.gcfg = graph_settings(s, self.qcfg)
        self.notes: dict = {}
        self._qvecs: dict[str, object] = {}
        self._emb = None
        self._view_types = self.gcfg.get("view_region_types")

    # ------------------------------------------------------------------------------------------- helpers
    @property
    def _snip(self) -> int:
        return int(self.cfg.get("snippet_chars", 500))

    @property
    def _per(self) -> int:
        return int(self.cfg.get("per_signal_limit", 50))

    def _client(self):
        c = self.options.get("client")
        if c is not None:
            return c
        from eidos.index.qdrant_store import get_client

        return get_client()

    def _qvec(self, query: str):
        if query not in self._qvecs:
            from eidos.query.engine import _embed

            opts = {"embedder": self._emb} if self._emb is not None else self.options
            self._emb, self._qvecs[query] = _embed(opts, self.icfg, query, self.notes)
        return self._qvecs[query]

    def _text_model(self) -> str | None:
        return getattr(self._emb, "model_name", None)

    def _in_scope(self, vid) -> bool:
        return bool(vid) and contains(self.vfilter, vid)

    def _intent(self, s: Session, query: str):
        from eidos.query.intent import classify

        return classify(query, s, self.qcfg)

    def _filters(self, s: Session, filters: dict | None) -> dict:
        f = filters or {}
        scope = R.build_scope(s, list(f.get("toc_node_ids") or [])) if f.get("toc_node_ids") else None
        page_ids = None
        if f.get("page_range"):
            a, b = f["page_range"]
            params: dict = {"a": int(a), "b": int(b)}
            cond = vsql("document_version_id", self.vfilter, params)
            page_ids = [r[0] for r in s.execute(text(
                f"SELECT id FROM pages WHERE {cond} AND page_number BETWEEN :a AND :b"), params)]
        ot = list(f.get("object_types") or []) or None
        return {"scope": scope, "page_ids": page_ids, "object_types": ot}

    # ------------------------------------------------------------------------------------------- signals
    def _signals(self, names, query: str, filters: dict | None, *, identifiers=None, representation_types=None,
                 limit: int | None = None) -> tuple[dict[str, list[tuple[EvidenceRef, float]]], dict]:
        """Run the named non-visual signals (own session). Returns ({signal: [(ref, raw)]}, info)."""
        names = [n for n in names if n not in VISUAL_SIGNALS]
        per = int(limit or self._per)
        out: dict[str, list] = {}
        info: dict = {}
        if not names:
            return out, info
        qvec = self._qvec(query) if "semantic" in names else None
        with session_scope() as s:
            qi = self._intent(s, query)
            ids = identifiers if identifiers is not None else qi.identifiers
            f = self._filters(s, filters)
            common = {"version_id": self.vfilter, "scope": f["scope"], "object_types": f["object_types"]}
            for n in names:
                t = time.perf_counter()
                try:
                    if n == "semantic":
                        hits, note = R.signal_semantic(self._client(), self.icfg["text_collection"], qvec,
                                                       self.vfilter, f["scope"], f["object_types"], per,
                                                       page_ids=f["page_ids"], representations=representation_types)
                        if note:
                            info.setdefault("notes", {})[n] = note
                        out[n] = _refs(hits)
                    elif n == "fulltext":
                        out[n] = _refs(R.signal_fulltext(s, qi.keywords, limit=per, page_ids=f["page_ids"], **common))
                    elif n == "table_row":
                        out[n] = _refs(R.signal_table_rows(s, qi.keywords, ids, limit=per, page_ids=f["page_ids"],
                                                           **common))
                    elif n == "identifier":
                        out[n] = _refs(R.signal_identifier(s, ids, limit=per, page_ids=f["page_ids"], **common))
                    elif n == "entity":
                        out[n] = _refs(R.signal_entity(s, ids, limit=per, page_ids=f["page_ids"], **common))
                    elif n == "toc_node":
                        out[n] = self._signal_toc(s, ids, f["scope"], per)
                    else:
                        info.setdefault("notes", {})[n] = "unknown signal"
                        continue
                except Exception as e:  # noqa: BLE001 - one failing signal never fails the search
                    s.rollback()
                    out[n] = []
                    info.setdefault("notes", {})[n] = f"error: {e}"
                info.setdefault("ms", {})[n] = round((time.perf_counter() - t) * 1000, 1)
            info["keywords"], info["identifiers"] = qi.keywords, [i["text"] for i in ids]
        info["hits"] = {k: len(v) for k, v in out.items()}
        usage.record_retrieval(info["hits"], ms=info.get("ms"), engine="evidence", notes=info.get("notes"))
        return out, info

    def _signal_toc(self, s: Session, identifiers, scope, limit: int) -> list[tuple[EvidenceRef, float]]:
        norms = [i["normalized"] for i in identifiers if i.get("normalized")]
        if not norms:
            return []
        params: dict = {"norms": norms, "n": limit}
        cond = vsql("t.document_version_id", self.vfilter, params)
        extra = ""
        if scope is not None and scope.active:
            extra = " AND t.id = ANY(:scope_nodes)"
            params["scope_nodes"] = scope.all_node_ids
        rows = s.execute(text(f"""
            SELECT t.id FROM toc_nodes t WHERE {cond}{extra}
              AND (t.doc_number_normalized = ANY(:norms)
                   OR upper(regexp_replace(coalesce(t.doc_number, ''), '[^A-Za-z0-9]', '', 'g')) = ANY(:norms))
            ORDER BY t.depth DESC, t.id LIMIT :n"""), params).all()
        return [(EvidenceRef("toc_node", r[0]), 1.0) for r in rows]

    def _visual_signals(self, query: str, filters: dict | None, top_k: int, text_page_ids, grounded: bool = True
                        ) -> tuple[dict[str, list], dict, dict]:
        """({visual: [(ref, raw)], visual_grounded: [...]}, info, per-key extras)."""
        info: dict = {}
        extras: dict[tuple, dict] = {}
        try:
            from eidos.rag.visual_store import search_visual as _search_visual
        except ImportError as e:
            info["note"] = f"visual index unavailable: {e}"
            return {}, info, extras
        t = time.perf_counter()
        vf = {k: v for k, v in (filters or {}).items() if k not in ("domains", "strict_domains")}
        try:
            hits = _search_visual(query, version_ids=list(self.version_ids), filters=vf or None, top_k=int(top_k),
                                  text_page_ids=[str(p) for p in text_page_ids] if text_page_ids else None) or []
        except Exception as e:  # noqa: BLE001 - visual is an extra channel, never a reason to fail
            info["note"] = f"visual search failed: {e}"
            usage.record("retrieval", name="visual", count=0, latency_ms=(time.perf_counter() - t) * 1000, ok=False,
                         error=str(e), signals={"visual": 0}, engine="evidence")
            return {}, info, extras
        info["ms"] = round((time.perf_counter() - t) * 1000, 1)
        vis: list[tuple[EvidenceRef, float]] = []
        dropped = 0
        for h in hits:
            if not self._in_scope(h.get("document_version_id")):
                dropped += 1
                continue
            rid, pid = h.get("region_id"), h.get("page_id")
            if not (rid or pid):
                continue
            ref = EvidenceRef("region", rid) if rid else EvidenceRef("page", pid)
            if any(r == ref for r, _ in vis):
                continue
            vis.append((ref, float(h.get("score") or 0.0)))
            pl = h.get("payload") or {}
            extras[ref.key()] = {"visual": {"unit_kind": h.get("unit_kind"), "point_id": h.get("point_id"),
                                            "page_id": pid, "region_id": rid},
                                 "visual_model": pl.get("model") or pl.get("embedding_model")}
        info.update(hits=len(vis), dropped_other_versions=dropped)
        out = {"visual": vis}
        if grounded and vis:
            g = self._ground(query, [r for r, _ in vis], filters)
            out["visual_grounded"] = [(r, raw) for r, raw, _ in g]
            for r, _raw, src in g:
                extras.setdefault(r.key(), {})["grounded_from"] = str(src)
            info["grounded"] = len(g)
        usage.record_retrieval({k: len(v) for k, v in out.items()}, ms={"visual": info["ms"]}, engine="evidence")
        return out, info, extras

    def _ground(self, query: str, units: list[EvidenceRef], filters: dict | None
                ) -> list[tuple[EvidenceRef, float, EvidenceRef]]:
        """Top objects on each of the top visual units (page or view region), ranked by query-term overlap."""
        gc = self.cfg.get("visual_grounding") or {}
        units = units[: int(gc.get("top_units", 5))]
        per, min_ov = int(gc.get("per_unit", 2)), int(gc.get("min_overlap", 1))
        excl = list(gc.get("exclude_object_types") or [])
        out: list[tuple[EvidenceRef, float, EvidenceRef]] = []
        seen: set = set()
        with session_scope() as s:
            qi = self._intent(s, query)
            terms = [k.lower() for k in qi.keywords]
            idents = [i["normalized"] for i in qi.identifiers if i.get("normalized")]
            ot = list((filters or {}).get("object_types") or [])
            for u in units:
                params: dict = {"id": u.id, "excl": excl or ["__none__"]}
                vcond = vsql("o.document_version_id", self.vfilter, params)
                tcond = " AND o.object_type = ANY(:ot)" if ot else ""
                if ot:
                    params["ot"] = ot
                if u.kind == "page":
                    rows = s.execute(text(f"""
                        SELECT o.id, o.title, o.content_text, o.bbox_normalized FROM information_objects o
                        WHERE o.page_id = :id AND {vcond} AND o.object_type <> ALL(:excl){tcond} LIMIT 5000"""),
                        params).all()
                else:
                    reg = s.execute(text("SELECT page_id, bbox_normalized FROM regions WHERE id = :id"),
                                    {"id": u.id}).first()
                    if reg is None:
                        continue
                    params["page"] = reg[0]
                    rows = s.execute(text(f"""
                        WITH RECURSIVE d AS (SELECT id FROM regions WHERE id = :id
                                             UNION SELECT r.id FROM regions r JOIN d ON r.parent_region_id = d.id)
                        SELECT o.id, o.title, o.content_text, o.bbox_normalized, (o.region_id IN (SELECT id FROM d))
                        FROM information_objects o
                        WHERE o.page_id = :page AND {vcond} AND o.object_type <> ALL(:excl){tcond} LIMIT 5000"""),
                        params).all()
                    rows = [r[:4] for r in rows if r[4] or _center_in(r[3], reg[1])]
                scored = []
                for oid, title, content, _bbox in rows:
                    body = f"{title or ''} {content or ''}"
                    low, norm = body.lower(), normalize_identifier(body)
                    ov = sum(1 for t in terms if t in low) + sum(1 for i in idents if i in norm)
                    if ov >= min_ov:
                        scored.append((ov, len(body), str(oid)))
                scored.sort(key=lambda x: (-x[0], x[1], x[2]))
                for ov, _n, oid in scored[:per]:
                    ref = EvidenceRef("object", oid)
                    if ref in seen:
                        continue
                    seen.add(ref)
                    out.append((ref, float(ov), u))
        return out

    # ------------------------------------------------------------------------------------------- fusion
    def _finalize(self, sig: dict[str, list[tuple[EvidenceRef, float]]], top_k: int, filters: dict | None,
                  extras: dict | None = None, trace: dict | None = None) -> list[Candidate]:
        weights = self.cfg.get("weights") or {}
        fused = fusion.fuse_refs({n: [(r.key(), raw) for r, raw in items] for n, items in sig.items()},
                                 weights, int(self.cfg.get("rrf_k", 60)))
        want = max(1, int(top_k))
        # resolve a margin above top_k (stale index entries and other-version rows are dropped after resolving)
        head = fused[: want * 2 + 10]
        with session_scope() as s:
            cands = resolve(s, [EvidenceRef(k[0], k[1]) for k in (f["key"] for f in head)],
                            snippet_chars=self._snip, view_types=self._view_types)
            by_key = {c.key(): c for c in cands}
            out: list[Candidate] = []
            dropped = 0
            for f in head:
                c = by_key.get(f["key"])
                if c is None:
                    continue
                if not self._in_scope(c.document_version_id):
                    dropped += 1
                    continue
                c.channels = f["channels"]
                c.fused_score = float(f["score"])
                chans = set(c.channels)
                if chans and chans <= {"visual"}:
                    c.origin = "visual"
                elif chans and chans <= set(VISUAL_SIGNALS):
                    c.origin = "visual_grounded"
                ex = (extras or {}).get(c.key()) or {}
                if ex.get("visual_model"):
                    c.models["visual_model"] = ex["visual_model"]
                if ex.get("visual"):
                    c.extra["visual"] = ex["visual"]
                if ex.get("grounded_from"):
                    c.extra["grounded_from"] = ex["grounded_from"]
                if "semantic" in chans and self._text_model():
                    c.models["text_model"] = self._text_model()
                out.append(c)
            out = self._apply_domains(s, out, filters, trace)
        if trace is not None:
            trace.update(fused=len(fused), resolved=len(out), dropped_other_versions=dropped)
        return out[:want]

    def _apply_domains(self, s: Session, cands: list[Candidate], filters: dict | None,
                       trace: dict | None) -> list[Candidate]:
        want = {str(d).lower() for d in ((filters or {}).get("domains") or [])}
        if not want or not cands:
            return cands
        strict = bool((filters or {}).get("strict_domains", self.options.get("strict_domains", False)))
        info: dict = {"domains": sorted(want), "strict": strict}
        try:
            from eidos.domain.lookup import effective_domains
        except ImportError:
            info["note"] = "domain lookup unavailable - filter ignored"
            if trace is not None:
                trace["domains"] = info
            return cands
        try:
            m = effective_domains(s, list(self.version_ids), [c.ref for c in cands])
        except Exception as e:  # noqa: BLE001
            s.rollback()
            info["note"] = f"domain lookup failed - filter ignored: {e}"
            if trace is not None:
                trace["domains"] = info
            return cands
        boost = float(self.cfg.get("domain_boost", 0.15))
        out, boosted, removed = [], 0, 0
        for c in cands:
            labels = m.get(c.key()) or m.get((c.ref.kind, c.ref.id)) or []
            doms = {str(x.get("domain")).lower() for x in labels if x.get("domain")}
            c.extra["domains"] = sorted(doms)
            if doms & want:
                c.fused_score = round(c.fused_score * (1 + boost), 6)
                boosted += 1
            elif strict and doms:  # unclassified evidence is never hidden
                removed += 1
                continue
            out.append(c)
        out.sort(key=lambda c: (-c.fused_score, c.key()))
        info.update(boosted=boosted, removed=removed)
        if trace is not None:
            trace["domains"] = info
        return out

    # ------------------------------------------------------------------------------------------- search API
    def search_text(self, query, filters=None, top_k=10, representation_types=None) -> list[Candidate]:
        sig, _ = self._signals(("semantic", "fulltext", "table_row"), query, filters,
                               representation_types=representation_types)
        return self._finalize(sig, top_k, filters)

    def search_exact_identifier(self, identifier, filters=None, top_k=10) -> list[Candidate]:
        with session_scope() as s:
            ids = find_identifiers(identifier, identifier_patterns(s))
        norm = normalize_identifier(identifier)
        if norm and not any(i["normalized"] == norm for i in ids):
            ids = [{"text": identifier.strip(), "normalized": norm, "kind": "identifier", "rule": "literal"}, *ids]
        sig, _ = self._signals(("identifier", "entity", "toc_node"), identifier, filters, identifiers=ids)
        return self._finalize(sig, top_k, filters)

    def search_visual(self, query, filters=None, top_k=10, text_page_ids=None, grounded: bool = True
                      ) -> list[Candidate]:
        sig, _info, extras = self._visual_signals(query, filters, top_k, text_page_ids, grounded)
        if not sig:
            return []
        n_vis = len(sig.get("visual") or [])
        n_g = len(sig.get("visual_grounded") or [])
        vis = self._finalize({"visual": sig.get("visual") or []}, top_k, filters, extras)
        if not n_g:
            return vis[:n_vis]
        gr = self._finalize({"visual_grounded": sig["visual_grounded"]}, n_g, filters, extras)
        return vis + gr

    def hybrid(self, query, filters=None, top_k=20, channels=("lexical", "text", "identifier", "visual")
               ) -> tuple[list[Candidate], dict]:
        t0 = time.perf_counter()
        groups = self.cfg.get("channels") or fusion.DEFAULTS["channels"]
        channels = [c for c in dict.fromkeys(channels or ()) if c in groups]
        trace: dict = {"query": query, "version_ids": list(self.version_ids), "channels": {},
                       "weights": self.cfg.get("weights"), "rrf_k": self.cfg.get("rrf_k"),
                       "filters": filters or {}, "top_k": top_k}
        sig: dict[str, list] = {}
        pre = [c for c in channels if c != "visual"]
        if "text" in pre:
            self._qvec(query)  # embed once, before the threads

        def run(ch):
            t = time.perf_counter()
            res, info = self._signals(groups[ch], query, filters)
            info["ms_total"] = round((time.perf_counter() - t) * 1000, 1)
            return ch, res, info

        if self.cfg.get("parallel", True) and len(pre) > 1:
            ctxs = [contextvars.copy_context() for _ in pre]  # usage attribution follows into the threads
            with ThreadPoolExecutor(max_workers=len(pre), thread_name_prefix="rag-chan") as ex:
                results = list(ex.map(lambda c, ch: c.run(run, ch), ctxs, pre))
        else:
            results = [run(c) for c in pre]
        for ch, res, info in results:
            sig.update(res)
            trace["channels"][ch] = info
        extras: dict = {}
        if "visual" in channels:
            text_pages = self._pages_of([r for n in ("semantic", "fulltext", "table_row", "identifier", "entity")
                                         for r, _ in sig.get(n, [])])
            trace["text_page_ids"] = len(text_pages)
            vsig, vinfo, extras = self._visual_signals(query, filters, max(int(top_k), 10), text_pages,
                                                       "visual_grounded" in groups.get("visual", []))
            for n in groups.get("visual", []):
                if n in vsig:
                    sig[n] = vsig[n]
            trace["channels"]["visual"] = vinfo
        if self.notes:
            trace["notes"] = dict(self.notes)
        cands = self._finalize(sig, top_k, filters, extras, trace)
        trace["signals"] = {n: len(v) for n, v in sig.items()}
        trace["returned"] = len(cands)
        trace["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return cands, trace

    def _pages_of(self, refs: list[EvidenceRef], cap: int = 50) -> list[str]:
        """Page ids of text hits in rank order (objects, rows via their table object, entities via occurrence)."""
        if not refs:
            return []
        objs = [r.id for r in refs if r.kind == "object"]
        rows = [r.id for r in refs if r.kind == "row"]
        ents = [r.id for r in refs if r.kind == "entity"]
        page: dict = {}
        with session_scope() as s:
            if objs:
                page.update({("object", a): b for a, b in s.execute(text(
                    "SELECT id, page_id FROM information_objects WHERE id = ANY(:ids)"), {"ids": objs})})
            if rows:
                page.update({("row", a): b for a, b in s.execute(text(
                    "SELECT r.id, t.page_id FROM table_rows r JOIN extracted_tables t ON t.id = r.table_id "
                    "WHERE r.id = ANY(:ids)"), {"ids": rows})})
            if ents:
                page.update({("entity", a): b for a, b in s.execute(text(
                    "SELECT DISTINCT ON (oe.entity_id) oe.entity_id, o.page_id FROM object_entities oe "
                    "JOIN information_objects o ON o.id = oe.information_object_id WHERE oe.entity_id = ANY(:ids) "
                    "ORDER BY oe.entity_id, o.page_id"), {"ids": ents})})
        out: list[str] = []
        for r in refs:
            p = page.get((r.kind, r.id))
            if p is not None and str(p) not in out:
                out.append(str(p))
            if len(out) >= cap:
                break
        return out

    # ------------------------------------------------------------------------------------------- graph
    def get_graph_neighbors(self, ref, relationship_types=None, depth=1, limits=None, intent: str | None = None
                            ) -> dict:
        """Bounded typed traversal from one evidence ref over graph_edges_all. relationship_types: list of edge
        types, or an intent name of ruleset query_graph_expansion (legend_symbol, cross_page_trace,
        table_continuation, connectivity, default, ...). Containment edges (never_expand) are never followed.
        Returns {seed, nodes: [Candidate], edges: [...], truncated: reason | None, rel_types, ...}."""
        from eidos.graph import neighbors

        ref = EvidenceRef.parse(ref)
        lim = {**(self.cfg.get("graph") or {}), **(limits or {})}
        if isinstance(relationship_types, str):
            intent, relationship_types = relationship_types, None
        intents = self.gcfg.get("intents") or {}
        rel = list(relationship_types) if relationship_types else list(intents.get(intent or "default")
                                                                         or intents.get("default") or [])
        never = set(self.gcfg.get("never_expand") or [])
        ignored = [r for r in rel if r in never]
        rel = [r for r in dict.fromkeys(rel) if r not in never]
        depth = max(1, min(2, int(depth or 1), int(lim.get("max_depth", 2))))
        out: dict = {"seed": None, "nodes": [], "edges": [], "truncated": None, "rel_types": rel,
                     "ignored_rel_types": ignored, "depth": depth, "intent": intent, "hubs": [], "other_nodes": []}
        with session_scope() as s:
            seeds_c = resolve(s, [ref], snippet_chars=self._snip, view_types=self._view_types)
            if not seeds_c or not self._in_scope(seeds_c[0].document_version_id):
                out["error"] = "reference not found in the selected documents"
                return out
            seed = seeds_c[0]
            out["seed"] = seed
            if not rel:
                return out
            vid = uuid.UUID(seed.document_version_id)
            seeds = R._seeds(s, [{**seed.result, "score": 1.0}], {**self.gcfg, "from_top_hits": 1})
            if ref.kind in ("page", "toc_node", "table") or not seeds:
                seeds[(ref.kind, ref.id)] = {"score": 1.0, "n": 0}
            gcfg = {**self.gcfg, "max_depth": depth}
            hub = R.hub_threshold(s, vid, gcfg)
            max_nodes = int(lim.get("max_nodes", 60))
            nb = neighbors(s, list(seeds), version_id=vid, rel_types=rel, depth=depth, max_nodes=max_nodes,
                           statuses=tuple(gcfg.get("statuses") or ("confirmed", "candidate", "needs_review")),
                           hub_max_degree=hub)
            best = R._paths(nb, seeds, gcfg)
            emeta = {str(e["id"]): e for e in nb["edges"]}
            seed_ids = {k[1] for k in seeds}
            reached = [(nid, p) for nid, p in best.items() if nid not in seed_ids]
            reached.sort(key=lambda t: (-t[1]["score"], t[1]["uncertain"], str(t[0])))
            ev = [(nid, p) for nid, p in reached if p.get("kind") in EVIDENCE_KINDS]
            out["other_nodes"] = [{"kind": p.get("kind"), "id": str(nid), "depth": p["depth"]}
                                  for nid, p in reached if p.get("kind") not in EVIDENCE_KINDS][:50]
            max_res = int(lim.get("max_results", 25))
            reasons = []
            if nb["truncated"]:
                reasons.append(f"max_nodes ({max_nodes}) reached")
            hubs = [str(n) for n, d in nb["nodes"].items() if d.get("hub")]
            if hubs:
                reasons.append(f"hub_skip: {len(hubs)} node(s) above degree {hub} not expanded")
            if len(ev) > max_res:
                reasons.append(f"max_results ({max_res}): {len(ev) - max_res} more not returned")
                ev = ev[:max_res]
            out["hubs"] = hubs
            always_unc = set(self.gcfg.get("always_uncertain_intents") or [])
            cands = {c.key(): c for c in resolve(s, [EvidenceRef(p["kind"], nid) for nid, p in ev],
                                                 snippet_chars=self._snip, view_types=self._view_types)}
            for nid, p in ev:
                c = cands.get((p["kind"], str(nid)))
                if c is None or not self._in_scope(c.document_version_id):
                    continue
                c.origin = "graph_expanded"
                c.fused_score = round(float(p["score"]), 4)
                c.via = [{"edge_id": h["edge_id"], "rel_type": h["rel_type"], "tier": h.get("tier"),
                          "status": h.get("status"), "method": (emeta.get(h["edge_id"]) or {}).get("method"),
                          "confidence": h.get("confidence"), "direction": h.get("direction")} for h in p["via"]]
                c.uncertain = bool(p["uncertain"]) or c.uncertain or (intent in always_unc)
                c.channels = {"graph": {"rank": len(out["nodes"]) + 1, "raw": c.fused_score}}
                c.extra["graph"] = {"depth": p["depth"], "seed": p["seed"]}
                out["nodes"].append(c)
            out["edges"] = [{"id": str(e["id"]), "rel_type": e["rel_type"], "tier": e.get("tier"),
                             "status": e.get("status"), "method": e.get("method"), "confidence": e.get("confidence"),
                             "origin": e.get("origin"), "src": {"kind": e["src_kind"], "id": str(e["src_id"])},
                             "tgt": {"kind": e["tgt_kind"], "id": str(e["tgt_id"])}}
                            for e in sorted(nb["edges"], key=lambda e: (e["rel_type"], str(e["id"])))]
            out["truncated"] = "; ".join(reasons) or None
        usage.record("retrieval", name="graph", count=len(out["nodes"]), signals={"graph": len(out["nodes"])},
                     engine="evidence",
                     depth=depth, truncated=bool(out["truncated"]))
        return out

    # ------------------------------------------------------------------------------------------- lookups
    def get_object_evidence(self, ref) -> dict:
        """The candidate plus every evidence record behind it (object_evidence rows; table row cells; entity
        occurrences)."""
        ref = EvidenceRef.parse(ref)
        with session_scope() as s:
            cs = resolve(s, [ref], snippet_chars=self._snip, view_types=self._view_types)
            if not cs or not self._in_scope(cs[0].document_version_id):
                return {"error": "reference not found in the selected documents", "ref": ref.to_dict()}
            c = cs[0]
            out: dict = {"candidate": c, "evidence": [], "occurrences": [], "cells": []}
            oid = c.extra.get("object_id")
            if oid:
                for r in s.execute(text("""
                        SELECT e.id, e.evidence_type, e.page_id, p.page_number, e.region_id, e.bbox_normalized,
                               left(e.source_text, :n), e.source_crop_uri, e.source_asset_uri, e.extraction_method,
                               e.confidence
                        FROM object_evidence e JOIN pages p ON p.id = e.page_id
                        WHERE e.information_object_id = :o ORDER BY e.created_at, e.id LIMIT 20"""),
                        {"o": uuid.UUID(oid), "n": self._snip}):
                    out["evidence"].append({
                        "id": str(r[0]), "evidence_type": r[1], "page_id": str(r[2]), "page_number": r[3],
                        "region_id": str(r[4]) if r[4] else None, "bbox": r[5], "source_text": r[6],
                        "source_crop_uri": r[7], "source_asset_uri": r[8], "extraction_method": r[9],
                        "confidence": r[10]})
            if ref.kind == "row":
                out["cells"] = [{"row_index": r[0], "column_index": r[1], "header_path": r[2], "value": r[3],
                                 "unit": r[4], "bbox": r[5]} for r in s.execute(text("""
                        SELECT row_index, column_index, header_path, value_raw, unit, bbox_normalized FROM table_cells
                        WHERE table_row_id = :r ORDER BY column_index LIMIT 100"""), {"r": ref.id})]
            if ref.kind == "entity":
                for r in s.execute(text("""
                        SELECT o.id, o.object_type, p.id, p.page_number, o.bbox_normalized, oe.association_type
                        FROM object_entities oe JOIN information_objects o ON o.id = oe.information_object_id
                        JOIN pages p ON p.id = o.page_id WHERE oe.entity_id = :e
                        ORDER BY p.page_number, o.id LIMIT 30"""), {"e": ref.id}):
                    out["occurrences"].append({"object_id": str(r[0]), "object_type": r[1], "page_id": str(r[2]),
                                               "page_number": r[3], "bbox": r[4], "association": r[5]})
        return out

    def get_page_or_crop(self, page_id, region_id=None, query=None) -> dict:
        """{page, page_candidate, region, image_url, crop_url, objects: [Candidate]} - objects of the page (or of the
        region and its sub-regions), ranked by query-term overlap when a query is given, else reading position."""
        from eidos.api.common import crop_url, image_url

        with session_scope() as s:
            refs = [EvidenceRef("page", page_id)] + ([EvidenceRef("region", region_id)] if region_id else [])
            cs = {c.ref.kind: c for c in resolve(s, refs, snippet_chars=self._snip, view_types=self._view_types)}
            page = cs.get("page")
            if page is None or not self._in_scope(page.document_version_id):
                return {"error": "page not found in the selected documents", "page": None, "objects": []}
            region = cs.get("region")
            params: dict = {"p": uuid.UUID(str(page_id)), "n": 5000}
            rows = s.execute(text("""
                SELECT o.id, o.title, o.content_text, o.bbox_normalized, o.region_id, o.object_type
                FROM information_objects o WHERE o.page_id = :p LIMIT :n"""), params).all()
            if region is not None:
                sub = {r[0] for r in s.execute(text("""
                    WITH RECURSIVE d AS (SELECT id FROM regions WHERE id = :r
                                         UNION SELECT x.id FROM regions x JOIN d ON x.parent_region_id = d.id)
                    SELECT id FROM d"""), {"r": region.ref.id})}
                rows = [r for r in rows if r[4] in sub or _center_in(r[3], region.bbox)]
            excl = set((self.cfg.get("visual_grounding") or {}).get("exclude_object_types") or [])
            rows = [r for r in rows if r[5] not in excl]
            if query:
                qi = self._intent(s, query)
                terms = [k.lower() for k in qi.keywords]
                idents = [i["normalized"] for i in qi.identifiers]

                def ov(r):
                    body = f"{r[1] or ''} {r[2] or ''}"
                    return (sum(1 for t in terms if t in body.lower())
                            + sum(1 for i in idents if i in normalize_identifier(body)))
                rows.sort(key=lambda r: (-ov(r), _pos(r[3]), str(r[0])))
            else:
                rows.sort(key=lambda r: (_pos(r[3]), str(r[0])))
            lim = int(self.cfg.get("page_objects_limit", 40))
            objs = resolve(s, [EvidenceRef("object", r[0]) for r in rows[:lim]], snippet_chars=self._snip,
                           view_types=self._view_types)
        return {"page": page.to_dict(), "page_candidate": page, "region": region,
                "image_url": image_url(page.page_id), "crop_url": crop_url(page.page_id, region.bbox) if region else None,
                "objects": objs, "objects_total": len(rows), "truncated": len(rows) > lim}

    def get_section_pages(self, section_id, page_window=None) -> dict:
        """The TOC node (with descendants) and its pages. page_window: n (first n pages) or [a, b] (page-number
        bounds); always capped at section_pages.max_window."""
        cap = int((self.cfg.get("section_pages") or {}).get("max_window", 50))
        with session_scope() as s:
            sec = resolve(s, [EvidenceRef("toc_node", section_id)], snippet_chars=self._snip)
            if not sec or not self._in_scope(sec[0].document_version_id):
                return {"error": "section not found in the selected documents", "section": None, "pages": []}
            scope = R.build_scope(s, [section_id])
            rows = s.execute(text("SELECT id, page_number FROM pages WHERE id = ANY(:ids) ORDER BY page_number"),
                             {"ids": scope.page_ids or [uuid.uuid4()]}).all()
            total = len(rows)
            n = cap
            if isinstance(page_window, (list, tuple)) and len(page_window) == 2:
                a, b = int(page_window[0]), int(page_window[1])
                rows = [r for r in rows if a <= r[1] <= b]
            elif page_window:
                n = min(cap, int(page_window))
            sel = rows[: min(n, cap)]
            pages = resolve(s, [EvidenceRef("page", r[0]) for r in sel], snippet_chars=self._snip)
            children = [{"id": str(r[0]), "title": r[1], "doc_number": r[2], "start_page": r[3], "end_page": r[4]}
                        for r in s.execute(text("""
                            SELECT id, title, doc_number, start_page, end_page FROM toc_nodes WHERE parent_id = :p
                            ORDER BY order_index, start_page NULLS LAST, id LIMIT 100"""), {"p": sec[0].ref.id})]
        return {"section": sec[0], "pages": pages, "total_pages": total, "page_numbers": R._ranges(scope.pages),
                "children": children, "truncated": len(rows) > len(sel)}

    def get_coverage(self, scope=None) -> dict:
        from eidos.rag.coverage import get_coverage

        per = {vid: get_coverage(vid, scope) for vid in self.version_ids}
        summ = {"pages_total": sum(c["pages_total"] for c in per.values()),
                "text_points": sum(c["text"]["points"] for c in per.values()),
                "pages_with_text_vectors": sum(c["text"]["pages_with_text_vectors"] for c in per.values()),
                "visual_units": sum(c["visual"]["units"] for c in per.values()),
                "pages_with_page_image": sum(c["visual"]["pages_with_page_image"] for c in per.values()),
                "failed": sum(c["failed"]["count"] for c in per.values()),
                "skipped": sum(c["skipped"]["count"] for c in per.values()),
                "stale": sum(c["stale"]["count"] for c in per.values())}
        return {"summary": summ, "versions": per}


def _center_in(bbox, box) -> bool:
    try:
        cx, cy = (bbox["x0"] + bbox["x1"]) / 2, (bbox["y0"] + bbox["y1"]) / 2
        return box["x0"] <= cx <= box["x1"] and box["y0"] <= cy <= box["y1"]
    except (TypeError, KeyError):
        return False


def _pos(bbox) -> tuple:
    try:
        return (round(float(bbox["y0"]), 3), round(float(bbox["x0"]), 3))
    except (TypeError, KeyError):
        return (9.0, 9.0)
