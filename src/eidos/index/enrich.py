"""toc_enrich: content-aware TOC nodes (key_terms, stats, summary) so routing can find documents whose TOC
title does not mention what the question asks about.

Per document-level TOC node (profile toc_enrich.node_types):
  key_terms = identifiers (title-block / datasheet fields, entities, references, identifier patterns in text)
              + headings + frequent significant terms (TF-IDF across the version's nodes; stopword rulesets)
  stats     = pages, objects by type, tables, entities, references
  summary   = deterministic template (optional LLM via DB prompt "toc_node_summary" when toc_enrich.use_llm)
Section / pack nodes are rolled up from their children. Re-running overwrites (idempotent).
"""

from __future__ import annotations

import logging
import math
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime

from sqlalchemy import select

from eidos.db.models import (
    DocumentReference,
    DocumentVersion,
    Entity,
    ExtractedTable,
    ExtractionRun,
    InformationObject,
    ObjectEntity,
    Page,
    TocNode,
)
from eidos.db.session import session_scope
from eidos.index.config import (
    area_settings,
    find_identifiers,
    identifier_patterns,
    normalize_identifier,
    ruleset_words,
)
from eidos.index.text import render, truncate, words
from eidos.pipeline.stages import StageResult
from eidos.registry import get_prompt, get_taxonomy

log = logging.getLogger(__name__)


class _Acc:
    """Per-node accumulator (streamed, bounded)."""

    def __init__(self):
        self.terms: Counter = Counter()
        self.identifiers: Counter = Counter()
        self.id_display: dict[str, str] = {}
        self.id_priority: dict[str, int] = {}
        self.headings: list[str] = []
        self.objects_by_type: Counter = Counter()
        self.pages: set[int] = set()
        self.text_chars = 0
        self.sample: list[str] = []
        self.entities: Counter = Counter()
        self.references = 0
        self.tables = 0

    def add_identifier(self, value: str, priority: int):
        norm = normalize_identifier(value)
        if len(norm) < 3:
            return
        self.identifiers[norm] += 1
        self.id_display.setdefault(norm, value.strip())
        self.id_priority[norm] = min(self.id_priority.get(norm, 99), priority)


def _node_pages(nodes: list[TocNode], pages: list[tuple]) -> dict[uuid.UUID, uuid.UUID]:
    """page_id -> toc_node_id (pages.toc_node_id first, else the deepest node whose range covers it)."""
    out: dict = {}
    ranged = sorted([n for n in nodes if n.start_page and n.end_page and n.in_file],
                    key=lambda n: -n.depth)
    for pid, pno, tid in pages:
        if tid:
            out[pid] = tid
            continue
        for n in ranged:
            if n.start_page <= pno <= n.end_page:
                out[pid] = n.id
                break
    return out


def enrich_version(version_id: uuid.UUID, overrides: dict | None = None) -> StageResult:
    with session_scope() as s:
        cfg = area_settings("toc_enrich", s, version_id=version_id, overrides=overrides)
        stop = ruleset_words(("search_stopwords", "toc_enrich_stopwords"), s)
        patterns = identifier_patterns(s, cfg.get("identifier_ruleset", "identifier_patterns"))
        kind_labels = {t["key"]: t["label"] for t in get_taxonomy("doc_kind", s)}
        v = s.get(DocumentVersion, version_id)
        if v is None:
            return StageResult(ok=False, message=f"document version {version_id} not found")
        nodes = list(s.scalars(select(TocNode).where(TocNode.document_version_id == version_id)
                               .order_by(TocNode.depth, TocNode.order_index, TocNode.start_page, TocNode.id)))
        if not nodes:
            return StageResult(ok=True, counts={"toc_nodes": 0},
                               message="No TOC nodes yet - nothing to enrich (run the toc stage first).")
        by_id = {n.id: n for n in nodes}
        page_rows = s.execute(select(Page.id, Page.page_number, Page.toc_node_id)
                              .where(Page.document_version_id == version_id)).all()
        page_no = {pid: pno for pid, pno, _ in page_rows}
        page_node = _node_pages(nodes, page_rows)
        leaf_types = set(cfg.get("node_types") or ["document"])
        accs: dict[uuid.UUID, _Acc] = defaultdict(_Acc)
        heading_types = set(cfg.get("heading_object_types") or [])
        tb_types = set(cfg.get("title_block_object_types") or [])
        ds_types = set(cfg.get("datasheet_object_types") or [])
        id_fields = {f.lower() for f in cfg.get("identifier_fields") or []}
        max_chars = int(cfg.get("max_chars_per_node", 200000))
        min_len = int(cfg.get("min_term_len", 3))

        def node_of(tid, pid):
            n = tid or page_node.get(pid)
            return n if n in by_id else None

        # ---- pass 1: information objects (streamed in page order)
        q = (select(InformationObject.toc_node_id, InformationObject.page_id, InformationObject.object_type,
                    InformationObject.title, InformationObject.content_text, InformationObject.structured_content)
             .join(Page, Page.id == InformationObject.page_id)
             .where(InformationObject.document_version_id == version_id)
             .order_by(Page.page_number, InformationObject.created_at, InformationObject.id))
        for tid, pid, otype, title, text, structured in s.execute(q).yield_per(2000):
            nid = node_of(tid, pid)
            if nid is None:
                continue
            a = accs[nid]
            a.objects_by_type[otype] += 1
            a.pages.add(page_no.get(pid))
            body = " ".join(x for x in (title, text) if x)
            if otype in heading_types and body.strip() and len(a.headings) < 4 * int(cfg.get("max_headings", 8)):
                h = truncate(" ".join(body.split()), 90)
                if h.lower() not in (x.lower() for x in a.headings):
                    a.headings.append(h)
            if a.text_chars < max_chars and body:
                a.text_chars += len(body)
                for w in words(body):
                    if len(w) >= min_len and w not in stop:
                        a.terms[w] += 1
                for ident in find_identifiers(body, patterns):
                    a.add_identifier(ident["text"], 5)
                if len(a.sample) < 12 and otype not in tb_types:
                    a.sample.append(truncate(body, 300))
            if structured and (otype in tb_types or otype in ds_types or id_fields):
                prio = 1 if otype in tb_types else 2 if otype in ds_types else 4
                for k, val in _iter_fields(structured):
                    if k.lower() in id_fields and isinstance(val, (str, int)) and str(val).strip():
                        a.add_identifier(str(val), prio)

        # ---- pass 2: page text for nodes without extracted objects
        if cfg.get("use_page_text_when_no_objects", True):
            empty_pages = [pid for pid, nid in page_node.items()
                           if nid in by_id and by_id[nid].node_type in leaf_types and not accs[nid].objects_by_type]
            for i in range(0, len(empty_pages), 500):
                for pid, txt in s.execute(select(Page.id, Page.full_text).where(Page.id.in_(empty_pages[i:i + 500]))):
                    a = accs[page_node[pid]]
                    a.pages.add(page_no.get(pid))
                    if txt and a.text_chars < max_chars:
                        a.text_chars += len(txt)
                        for w in words(txt):
                            if len(w) >= min_len and w not in stop:
                                a.terms[w] += 1
                        for ident in find_identifiers(txt, patterns):
                            a.add_identifier(ident["text"], 6)
                        if len(a.sample) < 4:
                            a.sample.append(truncate(txt, 400))

        for pid, nid in page_node.items():  # page counts even when nothing was extracted
            if nid in by_id:
                accs[nid].pages.add(page_no.get(pid))

        # ---- entities, references, tables
        ent_q = (select(InformationObject.toc_node_id, InformationObject.page_id, Entity.entity_type,
                        Entity.canonical_identifier, Entity.canonical_name)
                 .join(ObjectEntity, ObjectEntity.information_object_id == InformationObject.id)
                 .join(Entity, Entity.id == ObjectEntity.entity_id)
                 .where(InformationObject.document_version_id == version_id))
        for tid, pid, etype, ident, name in s.execute(ent_q.order_by(Entity.canonical_identifier, Entity.id)).yield_per(2000):
            nid = node_of(tid, pid)
            if nid is None:
                continue
            accs[nid].entities[etype] += 1
            accs[nid].add_identifier(ident or name or "", 3)
        ref_q = (select(DocumentReference.source_toc_node_id, DocumentReference.source_page_id,
                        DocumentReference.referenced_identifier)
                 .join(Page, Page.id == DocumentReference.source_page_id)
                 .where(Page.document_version_id == version_id))
        for tid, pid, ident in s.execute(ref_q.order_by(DocumentReference.referenced_identifier,
                                                          DocumentReference.id)).yield_per(2000):
            nid = node_of(tid, pid)
            if nid is None:
                continue
            accs[nid].references += 1
            accs[nid].add_identifier(ident or "", 7)
        tab_q = (select(InformationObject.toc_node_id, InformationObject.page_id)
                 .join(ExtractedTable, ExtractedTable.information_object_id == InformationObject.id)
                 .where(InformationObject.document_version_id == version_id))
        for tid, pid in s.execute(tab_q):
            nid = node_of(tid, pid)
            if nid is not None:
                accs[nid].tables += 1

        # ---- TF-IDF over leaf nodes
        leaf_nodes = [n for n in nodes if n.node_type in leaf_types]
        df: Counter = Counter()
        for n in leaf_nodes:
            df.update(set(accs[n.id].terms))
        n_docs = max(1, len(leaf_nodes))

        run = ExtractionRun(document_id=v.document_id, document_version_id=v.id, stage="toc_enrich",
                            provider="rules", configuration_snapshot={"toc_enrich": cfg}, status="running")
        s.add(run)
        s.flush()
        run_id = run.id
        now = datetime.now(UTC).isoformat()
        llm_jobs = []
        for n in leaf_nodes:
            a = accs[n.id]
            own_title = {w for w in words(n.title)}
            scored = []
            for t, c in a.terms.items():
                if c < int(cfg.get("min_term_count", 2)) or t in own_title:
                    continue
                scored.append((c * math.log(1 + n_docs / df[t]), t))
            frequent = [t for _, t in sorted(scored, key=lambda x: (-x[0], x[1]))][: int(cfg.get("max_frequent_terms", 12))]
            ids = sorted(a.identifiers, key=lambda k: (a.id_priority[k], -a.identifiers[k], k))
            ids = [a.id_display[k] for k in ids if k != normalize_identifier(n.doc_number)]
            ids = ids[: int(cfg.get("max_identifiers", 15))]
            headings = a.headings[: int(cfg.get("max_headings", 8))]
            key_terms = _dedupe(ids + headings + frequent)[: int(cfg.get("max_key_terms", 30))]
            stats = {
                "pages": len({p for p in a.pages if p}),
                "page_range": [min((p for p in a.pages if p), default=None), max((p for p in a.pages if p), default=None)],
                "objects": sum(a.objects_by_type.values()),
                "objects_by_type": dict(a.objects_by_type.most_common()),
                "tables": a.tables,
                "entities": sum(a.entities.values()),
                "entities_by_type": dict(a.entities.most_common()),
                "references": a.references,
                "identifiers": len(a.identifiers),
                "text_chars": a.text_chars,
                "content_source": "objects" if a.objects_by_type else ("page_text" if a.text_chars else "none"),
                "key_terms_by_source": {"identifiers": ids, "headings": headings, "frequent_terms": frequent},
                "enriched_at": now,
            }
            label = kind_labels.get(n.doc_kind or "", (n.doc_kind or "document").replace("_", " "))
            label = label[:1].upper() + label[1:]
            summary = render(cfg.get("summary_template", "{title}"), {
                "doc_kind_label": label,
                "doc_number_part": f" {n.doc_number}" if n.doc_number else "",
                "title": " ".join((n.title or "").split()),
                "n_pages": stats["pages"],
                "objects_part": (f", {stats['objects']} extracted items" if stats["objects"] else ""),
                "headings_part": (" Headings: " + "; ".join(headings[:5]) + "." if headings else ""),
                "key_terms_part": (" Key terms: " + ", ".join(ids[:6] + frequent[:6]) + "." if (ids or frequent) else ""),
            })
            n.key_terms = key_terms
            n.stats = stats
            n.summary = summary
            n.metadata_ = {**(n.metadata_ or {}), "toc_enrich": {"run_id": str(run_id), "at": now,
                                                                  "summary_source": "rules"}}
            if cfg.get("use_llm"):
                llm_jobs.append((n, headings, a.sample))

        # ---- roll up sections / pack (deepest first)
        children: dict = defaultdict(list)
        for n in nodes:
            if n.parent_id:
                children[n.parent_id].append(n)
        roll_types = set(cfg.get("rollup_node_types") or ["section", "pack"])
        for n in sorted([n for n in nodes if n.node_type in roll_types], key=lambda n: -n.depth):
            kids = children.get(n.id, [])
            term_count: Counter = Counter()
            kinds: Counter = Counter()
            agg = Counter()
            obj_types: Counter = Counter()
            for c in kids:
                for i, t in enumerate(c.key_terms or []):
                    term_count[t] += 1.0 / (1 + 0.05 * i)
                if c.doc_kind:
                    kinds[c.doc_kind] += 1
                st = c.stats or {}
                for k in ("pages", "objects", "tables", "entities", "references"):
                    agg[k] += int(st.get(k) or 0)
                obj_types.update(st.get("objects_by_type") or {})
            own = accs.get(n.id)
            if own is not None:
                agg["pages"] += len({p for p in own.pages if p})
                agg["objects"] += sum(own.objects_by_type.values())
            ranked = sorted(term_count.items(), key=lambda kv: (-kv[1], kv[0].lower()))
            key_terms = [t for t, _ in ranked[: int(cfg.get("max_key_terms", 30))]]
            n.key_terms = key_terms
            n.stats = {**{k: agg[k] for k in ("pages", "objects", "tables", "entities", "references")},
                       "children": len(kids), "doc_kinds": dict(kinds.most_common()),
                       "objects_by_type": dict(obj_types.most_common()), "enriched_at": now, "rollup": True}
            n.summary = render(cfg.get("rollup_summary_template", "{title}"), {
                "node_type_label": (n.node_type or "section").capitalize(),
                "title": " ".join((n.title or "").split()),
                "n_children": len(kids), "n_pages": agg["pages"],
                "kinds_part": (" Contains: " + ", ".join(f"{c} {k.replace('_', ' ')}" for k, c in kinds.most_common(6)) + "."
                               if kinds else ""),
                "key_terms_part": (" Key terms: " + ", ".join(key_terms[:10]) + "." if key_terms else ""),
            })
            n.metadata_ = {**(n.metadata_ or {}), "toc_enrich": {"run_id": str(run_id), "at": now,
                                                                  "summary_source": "rollup"}}
        s.flush()
        enriched = len(leaf_nodes)
        rolled = len([n for n in nodes if n.node_type in roll_types])
        llm_inputs = [(n.id, n.doc_number, n.title, n.doc_kind, list(n.key_terms), h, dict(n.stats), smp)
                      for n, h, smp in llm_jobs]

    llm_ok = llm_fail = 0
    if llm_inputs:
        llm_ok, llm_fail = _llm_summaries(llm_inputs, cfg)
    with session_scope() as s:
        r = s.get(ExtractionRun, run_id)
        r.status, r.completed_at = "done", datetime.now(UTC)
        r.metrics = {"enriched": enriched, "rolled_up": rolled, "llm_summaries": llm_ok, "llm_failures": llm_fail}
    msg = f"Enriched {enriched} documents and {rolled} sections with key terms and summaries"
    if llm_inputs:
        msg += f" ({llm_ok} LLM summaries, {llm_fail} fell back to rule summaries)"
    return StageResult(ok=True, counts={"enriched": enriched, "rolled_up": rolled, "llm_summaries": llm_ok,
                                        "llm_failures": llm_fail}, message=msg)


def _llm_summaries(items: list[tuple], cfg: dict) -> tuple[int, int]:
    from eidos.providers import get_chat_client

    ok = fail = 0
    try:
        client = get_chat_client(cfg.get("llm_provider", "default_llm"))
    except Exception as e:  # noqa: BLE001 - provider missing -> keep rule summaries
        log.warning("toc_enrich: LLM provider unavailable: %s", e)
        return 0, len(items)
    for nid, doc_number, title, kind, key_terms, headings, stats, sample in items:
        try:
            p = get_prompt("toc_node_summary", {
                "doc_number": doc_number or "", "title": title, "doc_kind": kind or "",
                "key_terms": ", ".join(key_terms), "headings": "; ".join(headings),
                "stats": {k: stats.get(k) for k in ("pages", "objects", "tables", "entities", "objects_by_type")},
                "sample_text": "\n".join(sample)[:4000],
            })
            if p is None:
                return ok, fail + len(items) - ok
            res = client.chat([{"role": "system", "content": p.system_prompt},
                               {"role": "user", "content": p.user_prompt}],
                              json_schema=p.output_schema or None, schema_name="toc_node_summary")
            text = (res.parsed or {}).get("summary") if isinstance(res.parsed, dict) else None
            text = (text or res.content or "").strip()
            if not text:
                raise ValueError("empty summary")
            with session_scope() as s:
                n = s.get(TocNode, nid)
                n.stats = {**(n.stats or {}), "summary_rules": n.summary}
                n.summary = text
                md = dict(n.metadata_ or {})
                md["toc_enrich"] = {**md.get("toc_enrich", {}), "summary_source": "llm",
                                    "prompt_template_id": p.template_id, "prompt_version": p.version}
                n.metadata_ = md
            ok += 1
        except Exception as e:  # noqa: BLE001 - per-node isolation
            log.warning("toc_enrich: LLM summary failed for %s: %s", nid, e)
            fail += 1
    return ok, fail


def _iter_fields(value, prefix: str = ""):
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, (dict, list)):
                yield from _iter_fields(v, str(k))
            else:
                yield str(k), v
    elif isinstance(value, list):
        for x in value:
            if isinstance(x, dict) and {"key", "value"} <= set(x):
                yield str(x["key"]).lower().replace(" ", "_").replace(".", ""), x["value"]
            else:
                yield from _iter_fields(x, prefix)


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for it in items:
        k = " ".join(str(it).lower().split())
        if k and k not in seen:
            seen.add(k)
            out.append(str(it))
    return out

