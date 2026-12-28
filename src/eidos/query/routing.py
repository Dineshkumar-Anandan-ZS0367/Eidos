"""Stage A - route the question to TOC nodes.

Signals (each scored 0..1, weights from query.routing.signals):
  doc_number  exact / contained normalized document number
  trigram     pg_trgm similarity of the question keywords vs toc_nodes.title_normalized
  fuzzy_title rapidfuzz token matching of keywords vs title tokens (TOC titles contain typos)
  key_terms   keywords / identifiers vs enriched key_terms (finds documents whose title doesn't mention it)
  semantic    Qdrant TOC collection (title + doc number + key terms + summary)
Fused score = max(weight_i * score_i) + agreement_bonus * (n_signals - 1), times node_type_weight.
"""

from __future__ import annotations

import logging
import math
import uuid
from collections import defaultdict
from dataclasses import dataclass

from rapidfuzz import fuzz, process
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from eidos.db.models import TocNode
from eidos.index.config import normalize_identifier, ruleset_words
from eidos.index.qdrant_store import make_filter, match
from eidos.index.text import tokens, words
from eidos.query.vscope import veq, vsql

log = logging.getLogger(__name__)


@dataclass
class _NodeView:
    id: uuid.UUID
    version_id: uuid.UUID
    parent_id: uuid.UUID | None
    node_type: str
    title: str
    doc_number: str | None
    doc_norm: str
    doc_kind: str | None
    section_key: str | None
    start_page: int | None
    end_page: int | None
    pack_start_page: int | None
    title_tokens: list[str]
    kt_tokens: list[str]
    kt_ids: set[str]


def load_nodes(s: Session, version_id, node_types: list[str], stop=frozenset()) -> list[_NodeView]:
    q = select(TocNode).where(TocNode.node_type.in_(node_types))
    if version_id is not None:
        q = q.where(veq(TocNode.document_version_id, version_id))
    out = []
    for n in s.scalars(q):
        kt = [str(k) for k in (n.key_terms or [])]
        out.append(_NodeView(
            n.id, n.document_version_id, n.parent_id, n.node_type, n.title or "", n.doc_number,
            n.doc_number_normalized and normalize_identifier(n.doc_number_normalized) or normalize_identifier(n.doc_number),
            n.doc_kind, n.section_key, n.start_page, n.end_page, n.pack_start_page,
            list(dict.fromkeys(t for t in tokens(n.title) if t not in stop and len(t) > 1)),
            list(dict.fromkeys(w for k in kt for w in words(k) if w not in stop)),
            {normalize_identifier(k) for k in kt if len(normalize_identifier(k)) >= 3},
        ))
    return out


def _best(kw: str, cands: list[str], cand_set: set[str], min_ratio: float, min_len: int):
    if kw in cand_set:
        return 1.0, kw
    if len(kw) < min_len or not cands:
        return 0.0, None
    b = process.extractOne(kw, cands, scorer=fuzz.ratio, score_cutoff=min_ratio)
    return (b[1] / 100.0, b[0]) if b else (0.0, None)


def route(s: Session, qi, version_id, cfg: dict, icfg: dict, embedder=None, client=None,
          qvec: list[float] | None = None) -> tuple[list[dict], dict]:
    rc = cfg.get("routing") or {}
    sig = rc.get("signals") or {}
    node_types = rc.get("node_types") or ["document"]
    nodes = load_nodes(s, version_id, node_types, ruleset_words(("search_stopwords",), s))
    info: dict = {"nodes_considered": len(nodes), "signals": {}}
    if not nodes:
        return [], info
    by_id = {n.id: n for n in nodes}
    scores: dict[uuid.UUID, dict[str, float]] = defaultdict(dict)
    reasons: dict[uuid.UUID, list[str]] = defaultdict(list)

    # 1. document numbers
    c = sig.get("doc_number") or {}
    for ident in qi.identifiers:
        norm = ident["normalized"]
        for n in nodes:
            if not n.doc_norm:
                continue
            if n.doc_norm == norm:
                scores[n.id]["doc_number"] = 1.0
                reasons[n.id].append(f"document number {n.doc_number} matches '{ident['text']}'")
            elif (len(norm) >= 6 and (norm in n.doc_norm or n.doc_norm in norm)
                  and scores[n.id].get("doc_number", 0) < float(c.get("contained_score", 0.9))):
                scores[n.id]["doc_number"] = float(c.get("contained_score", 0.9))
                reasons[n.id].append(f"document number {n.doc_number} partly matches '{ident['text']}'")
    info["signals"]["doc_number"] = sum(1 for v in scores.values() if "doc_number" in v)

    # 2. pg_trgm on titles
    kw_text = " ".join(qi.keywords)
    c = sig.get("trigram") or {}
    if kw_text:
        params = {"q": kw_text, "types": node_types, "n": int(rc.get("candidate_limit", 50))}
        where = "node_type = ANY(:types)"
        if version_id is not None:
            where += " AND " + vsql("document_version_id", version_id, params)
        rows = s.execute(text(f"""
            SELECT id, GREATEST(similarity(:q, t), word_similarity(:q, t)) AS sc FROM (
              SELECT id, coalesce(nullif(title_normalized, ''), lower(title)) AS t FROM toc_nodes WHERE {where}
            ) x ORDER BY sc DESC LIMIT :n"""), params).all()
        hits = 0
        for nid, sc in rows:
            if nid in by_id and sc is not None and sc >= float(c.get("min", 0.35)):
                scores[nid]["trigram"] = round(float(sc), 4)
                reasons[nid].append(f"title trigram similarity {sc:.2f}")
                hits += 1
        info["signals"]["trigram"] = hits

    # 3/4. fuzzy title + key terms. Keyword coverage counts only "routable" keywords (those matching at least
    # one node for that signal) and is damped by the share of routable keywords; title coverage is IDF-weighted.
    if qi.keywords:
        ft, kt = sig.get("fuzzy_title") or {}, sig.get("key_terms") or {}
        n_nodes = len(nodes)
        tdf: dict[str, int] = defaultdict(int)
        for n in nodes:
            for t in set(n.title_tokens):
                tdf[t] += 1
        t_idf = {t: math.log(1 + n_nodes / c) for t, c in tdf.items()}
        for name, conf, attr in (("fuzzy_title", ft, "title_tokens"), ("key_terms", kt, "kt_tokens")):
            per_node: dict = {}
            df: dict[str, int] = defaultdict(int)
            for n in nodes:
                toks = getattr(n, attr)
                tset = set(toks)
                m = {}
                for kw in qi.keywords:
                    sc, tok = _best(kw, toks, tset, float(conf.get("min_token_ratio", 80)),
                                    int(conf.get("min_fuzzy_len", 4)))
                    if tok:
                        m[kw] = (sc, tok)
                        df[kw] += 1
                if m:
                    per_node[n.id] = m
            routable = [kw for kw in qi.keywords if df[kw]]
            if not routable:
                info["signals"][name] = 0
                continue
            idf = {kw: math.log(1 + n_nodes / df[kw]) for kw in routable}
            idf_sum = sum(idf.values()) or 1.0
            damp = 0.5 + 0.5 * len(routable) / len(qi.keywords)
            hits = 0
            for nid, m in per_node.items():
                n = by_id[nid]
                q_cov = damp * sum(idf[kw] * sc for kw, (sc, _) in m.items()) / idf_sum
                if name == "fuzzy_title":
                    matched_t = {tok for _, tok in m.values()}
                    tot = sum(t_idf.get(t, 1.0) for t in set(n.title_tokens)) or 1.0
                    t_cov = sum(t_idf.get(t, 1.0) for t in matched_t) / tot
                    score = 0.5 * (q_cov + t_cov)
                    why = "title matches "
                else:
                    score = q_cov
                    why = "content key terms: "
                if score >= float(conf.get("min", 0.25)):
                    scores[nid][name] = round(min(1.0, score), 4)
                    reasons[nid].append(why + ", ".join(kw if kw == tok else f"{kw}~{tok}" for kw, (_, tok) in m.items()))
                    hits += 1
            info["signals"][name] = hits
    # identifiers found inside a document's content (tags, referenced numbers)
    for ident in qi.identifiers:
        for n in nodes:
            if ident["normalized"] in n.kt_ids:
                if scores[n.id].get("key_terms", 0) < 0.95:
                    scores[n.id]["key_terms"] = 0.95
                reasons[n.id].append(f"identifier {ident['text']} appears in this document")

    # 5. semantic over the TOC collection
    c = sig.get("semantic") or {}
    if client is not None and qvec is not None:
        try:
            if client.collection_exists(icfg["toc_collection"]):
                must = [match("node_type", node_types)]
                if version_id is not None:
                    must.append(match("document_version_id", version_id))
                pts = client.query_points(icfg["toc_collection"], query=qvec, query_filter=make_filter(must),
                                          limit=int(c.get("limit", 30)), with_payload=["toc_node_id"]).points
                hits = 0
                for p in pts:
                    try:
                        nid = uuid.UUID(str((p.payload or {}).get("toc_node_id")))
                    except ValueError:
                        continue
                    sc = max(0.0, float(p.score))
                    if nid in by_id and sc >= float(c.get("min", 0.2)):
                        scores[nid]["semantic"] = round(sc, 4)
                        reasons[nid].append(f"semantic similarity {sc:.2f}")
                        hits += 1
                info["signals"]["semantic"] = hits
            else:
                info["signals"]["semantic"] = "toc collection missing - run the index stage"
        except Exception as e:  # noqa: BLE001 - semantic routing is one signal among several
            info["signals"]["semantic"] = f"error: {e}"

    # fuse
    bonus = float(rc.get("agreement_bonus", 0.05))
    ntw = rc.get("node_type_weight") or {}
    cands = []
    for nid, sigs in scores.items():
        n = by_id.get(nid)
        if n is None or not sigs:
            continue
        weighted = {k: float((sig.get(k) or {}).get("weight", 1.0)) * v for k, v in sigs.items()}
        fused = min(1.0, max(weighted.values()) + bonus * (len(weighted) - 1))
        fused *= float(ntw.get(n.node_type, 1.0))
        cands.append({"toc_node_id": str(n.id), "document_version_id": str(n.version_id), "title": n.title,
                      "doc_number": n.doc_number, "node_type": n.node_type, "doc_kind": n.doc_kind,
                      "section_key": n.section_key, "start_page": n.start_page, "end_page": n.end_page,
                      "pack_start_page": n.pack_start_page, "score": round(fused, 4),
                      "signals": {k: round(v, 4) for k, v in sigs.items()}, "reasons": reasons[nid]})
    cands.sort(key=lambda c: (-c["score"], -len(c["signals"]), c["title"]))
    # a section is dropped when one of its own documents is also a candidate (the more specific node wins)
    if rc.get("prefer_specific_nodes", True):
        cand_ids = {c["toc_node_id"] for c in cands}
        covered: set[str] = set()
        for c in cands:
            cur, guard = by_id.get(uuid.UUID(c["toc_node_id"])), 0
            while cur is not None and cur.parent_id and guard < 50:
                if str(cur.parent_id) in cand_ids:
                    covered.add(str(cur.parent_id))
                cur, guard = by_id.get(cur.parent_id), guard + 1
        if covered:
            info["dropped_ancestors"] = sorted(covered)
            cands = [c for c in cands if c["toc_node_id"] not in covered]
    min_score = float(rc.get("min_score", 0.0))
    if cands:
        min_score = max(min_score, cands[0]["score"] * float(rc.get("relative_min", 0.0)))
    cands = [c for c in cands if c["score"] >= min_score]
    return cands, info
