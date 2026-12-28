"""toc_assign: verify document nodes against their start pages, link pages to the most specific document
node (pages.toc_node_id), and fill node stats."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict

from rapidfuzz import fuzz
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from eidos.db.models import Page, PageSection, TocNode
from eidos.ids import stable_id
from eidos.pipeline.stages import StageContext, StageResult
from eidos.toc.config import TocConfig, load_config
from eidos.toc.text import SourcePdf, compact, load_page_words, norm_text

log = logging.getLogger("eidos.toc")

_STATUS_RANK = {"accepted": 0, "corrected": 0, "unverified": 1, "needs_review": 2, "rejected": 3}
REFINE_SOURCES = ("nested_toc", "headings")  # written by toc_refine (57); never primary, never verified here
STAGE = "toc_assign"
_DEFAULT_STATUS_MAP = {"accepted": "confirmed", "corrected": "confirmed", "unverified": "provisional",
                       "needs_review": "provisional", "rejected": "rejected"}
_SOURCE_RANK = {"manual": 0, "printed_toc": 1, "bookmarks": 2, "derived": 3}


class TextSource:
    def __init__(self, ctx: StageContext, pages: dict[int, Page], cfg: TocConfig, source_uri: str | None):
        self.ctx, self.pages, self.cfg = ctx, pages, cfg
        self.src = SourcePdf(ctx.storage, ctx.document_version_id, source_uri)
        self._cache: dict[int, tuple[str, str]] = {}

    def get(self, n: int) -> tuple[str, str] | None:
        """(compact upper text for doc numbers, normalised text for titles)."""
        if n not in self.pages:
            return None
        if n not in self._cache:
            p = self.pages[n]
            txt = p.full_text or ""
            if not txt.strip():
                pw = load_page_words(self.ctx.storage, self.ctx.document_version_id, n, self.src)
                txt = pw.text(float(self.cfg.p("line_y_tol_factor", 0.5))) if pw else ""
            txt = txt[: int(self.cfg.p("verify_text_max_chars", 60000))]
            self._cache[n] = (compact(txt), norm_text(txt))
        return self._cache[n]

    def close(self):
        self.src.close()


def check_page(node: TocNode, page_no: int, ts: TextSource, cfg: TocConfig) -> dict | None:
    t = ts.get(page_no)
    if t is None:
        return None
    ctext, ntext = t
    res: dict = {"page": page_no, "doc_number_found": None, "doc_number_score": None, "title_score": None}
    dn = compact(node.doc_number_normalized or node.doc_number or "")
    if dn:
        if dn in ctext:
            res["doc_number_found"], res["doc_number_score"] = True, 100.0
        else:
            sc = fuzz.partial_ratio(dn, ctext) if ctext else 0.0
            res["doc_number_score"] = round(sc, 1)
            res["doc_number_found"] = sc >= float(cfg.p("verify_doc_number_min_score", 92))
    title = node.title_normalized or ""
    if len(title) >= int(cfg.p("verify_title_min_len", 4)) and ntext:
        res["title_score"] = round(fuzz.partial_ratio(title, ntext), 1)
    title_ok = res["title_score"] is not None and res["title_score"] >= float(cfg.p("verify_title_min_score", 70))
    res["passed"] = bool(res["doc_number_found"]) or title_ok
    res["strength"] = (2 if res["doc_number_found"] else 0) + (1 if title_ok else 0)
    return res


def verify_node(node: TocNode, ts: TextSource, cfg: TocConfig, pack_of: dict[int, int]) -> tuple[str, dict]:
    meta = node.metadata_ or {}
    link_pack, printed = meta.get("link_target_pack"), meta.get("printed_page")
    link_agrees = None if link_pack is None or printed is None else link_pack == printed
    base = {"checked_page": node.start_page, "link_agrees": link_agrees}
    if meta.get("generated"):  # front matter / TOC pages built from the TOC layout itself
        st = "accepted" if meta.get("generated") == "toc_pages" else "unverified"
        return st, {**base, "reason": f"generated:{meta['generated']}"}
    if not node.in_file or node.start_page is None:
        return "unverified", {**base, "reason": "not_in_file", "doc_number_found": None, "title_score": None}
    has_title = len(node.title_normalized or "") >= int(cfg.p("verify_title_min_len", 4))
    if not (node.doc_number_normalized or has_title):
        return "unverified", {**base, "reason": "nothing_to_check"}
    r = check_page(node, node.start_page, ts, cfg) or {}
    v = {**base, "doc_number_found": r.get("doc_number_found"), "doc_number_score": r.get("doc_number_score"),
         "title_score": r.get("title_score")}
    if r.get("passed"):
        status = "accepted"
        # off-by-one hint even when accepted on title only: a neighbour carrying the doc number is better
        if not r.get("doc_number_found") and node.doc_number_normalized:
            best = _best_neighbour(node, ts, cfg, min_strength=2)
            if best:
                v["suggested_start_page"] = best["page"]
                v["suggested_pack_start_page"] = pack_of.get(best["page"])
                v["neighbour"] = best
                status = "needs_review"
        return status, v
    best = _best_neighbour(node, ts, cfg, min_strength=1)
    if best:
        v["suggested_start_page"] = best["page"]
        v["suggested_pack_start_page"] = pack_of.get(best["page"])
        v["neighbour"] = best
        v["reason"] = "start_page_offset"
    else:
        v["reason"] = "mismatch"
    if meta.get("deleted"):
        v["deleted_entry"] = True
    return "needs_review", v


def _best_neighbour(node: TocNode, ts: TextSource, cfg: TocConfig, min_strength: int) -> dict | None:
    best = None
    for off in cfg.p("verify_neighbour_offsets") or []:
        r = check_page(node, node.start_page + int(off), ts, cfg)
        if r and r["passed"] and r["strength"] >= min_strength and (best is None or r["strength"] > best["strength"]):
            best = r
    return best


def _rank(n: TocNode) -> tuple:
    length = (n.end_page - n.start_page) if n.start_page is not None and n.end_page is not None else 1 << 30
    return (length, int(bool((n.metadata_ or {}).get("deleted"))), _STATUS_RANK.get(n.verification_status, 1),
            _SOURCE_RANK.get(n.source, 5), -(n.start_page or 0))


def assign_and_verify(ctx: StageContext) -> StageResult:
    from eidos.toc.stages import profile_key_of

    with ctx.session() as s:
        v = ctx.version(s)
        if v is None:
            return StageResult(ok=False, message="document version not found")
        cfg = load_config(s, profile_key_of(s, v), ctx.options.get("toc"))
        source_uri = v.source_uri
        pages = {p.page_number: p for p in s.scalars(select(Page).where(Page.document_version_id == v.id))}
        nodes = list(s.scalars(select(TocNode).where(TocNode.document_version_id == v.id)))
    if not nodes:
        return StageResult(ok=False, message="no TOC nodes (run the toc stage first)")
    pack_of = {n: (p.pack_page_number or n) for n, p in pages.items()}
    flt = set(ctx.page_numbers) if ctx.page_numbers else None
    docs = [n for n in nodes if n.node_type in ("document", "subsection") and n.source not in REFINE_SOURCES]
    ts = TextSource(ctx, pages, cfg, source_uri)
    status_count: Counter = Counter()
    errors = 0
    updates: dict = {}
    try:
        for n in docs:
            if n.source == "manual":
                continue
            if flt is not None and n.start_page not in flt:
                continue
            try:
                st, ver = verify_node(n, ts, cfg, pack_of)
            except Exception as e:  # noqa: BLE001 - one node must not stop the stage
                log.warning("verification failed for node %s: %r", n.id, e)
                st, ver = "needs_review", {"error": repr(e)[:300]}
                errors += 1
            n.verification_status, n.verification = st, ver
            updates[n.id] = (st, ver)
            status_count[st] += 1
    finally:
        ts.close()

    # ---- page -> most specific document node
    best: dict[int, TocNode] = {}
    for n in docs:
        if not n.in_file or n.start_page is None or n.end_page is None:
            continue
        rk = _rank(n)
        for pno in range(n.start_page, n.end_page + 1):
            cur = best.get(pno)
            if cur is None or rk < _rank(cur):
                best[pno] = n
    target_pages = [pno for pno in pages if flt is None or pno in flt]
    by_node: dict = defaultdict(list)
    unassigned = []
    for pno in target_pages:
        n = best.get(pno)
        if n is None:
            unassigned.append(pages[pno].id)
        else:
            by_node[n.id].append(pages[pno].id)

    # ---- stats
    fam_of = {pno: (p.page_family or "unknown") for pno, p in pages.items()}
    assigned_pages: dict = defaultdict(list)
    for pno, n in best.items():
        if pno in pages:
            assigned_pages[n.id].append(pno)
    children: dict = defaultdict(list)
    for n in nodes:
        if n.parent_id is not None:
            children[n.parent_id].append(n)

    def stats_of(n: TocNode) -> dict:
        if n.node_type == "pack" and n.parent_id is None:
            pnos = list(pages)
        else:
            pnos = []
            stack = [n]
            while stack:
                x = stack.pop()
                pnos += assigned_pages.get(x.id, [])
                stack += children.get(x.id, [])
        fams = Counter(fam_of[p] for p in pnos)
        st = {"assigned_pages": len(pnos), "families": dict(fams.most_common())}
        if n.node_type in ("document", "subsection"):
            st["page_count"] = (n.end_page - n.start_page + 1) if n.in_file and n.start_page and n.end_page else 0
            st["pack_page_count"] = ((n.pack_end_page - n.pack_start_page + 1)
                                     if n.pack_start_page and n.pack_end_page else None)
        else:
            desc = []
            stack = list(children.get(n.id, []))
            while stack:
                x = stack.pop()
                desc.append(x)
                stack += children.get(x.id, [])
            dd = [d for d in desc if d.node_type in ("document", "subsection")]
            st["page_count"] = len(set(pnos))
            st["n_documents"] = len(dd)
            st["n_in_file"] = sum(1 for d in dd if d.in_file)
            st["verification"] = dict(Counter(updates.get(d.id, (d.verification_status,))[0] for d in dd))
        return st

    with ctx.session() as s:
        for nid, (st, ver) in updates.items():
            s.execute(update(TocNode).where(TocNode.id == nid).values(verification_status=st, verification=ver))
        for nid, pids in by_node.items():
            for i in range(0, len(pids), 5000):
                s.execute(update(Page).where(Page.id.in_(pids[i:i + 5000])).values(toc_node_id=nid))
        for i in range(0, len(unassigned), 5000):
            s.execute(update(Page).where(Page.id.in_(unassigned[i:i + 5000])).values(toc_node_id=None))
        for n in nodes:
            s.execute(update(TocNode).where(TocNode.id == n.id).values(stats=stats_of(n)))
        n_sections = write_page_sections(s, ctx.document_version_id, nodes, by_node, updates,
                                         [pages[pno].id for pno in target_pages], cfg)
    counts = {"verified": len(updates), **{f"status_{k}": v for k, v in status_count.items()},
              "pages_assigned": sum(len(v) for v in by_node.values()), "pages_unassigned": len(unassigned),
              "errors": errors, "page_sections": n_sections}
    return StageResult(ok=True, counts=counts)


def membership_status(verification_status: str | None, cfg: TocConfig) -> str:
    smap = {**_DEFAULT_STATUS_MAP, **((cfg.p("page_sections") or {}).get("status_map") or {})}
    return smap.get(verification_status or "unverified", "provisional")


def upsert_page_sections(s, rows: list[dict]) -> None:
    """Bulk upsert page_sections rows (deterministic id = stable_id("page_section", page_id, toc_node_id))."""
    t = PageSection.__table__
    for i in range(0, len(rows), 2000):
        part = rows[i:i + 2000]
        stmt = pg_insert(t).values(part)
        s.execute(stmt.on_conflict_do_update(
            index_elements=[t.c.page_id, t.c.toc_node_id],
            set_={k: getattr(stmt.excluded, k) for k in ("role", "method", "confidence", "status", "stage")}))


def section_row(version_id, page_id, node_id, role: str, method: str, status: str, confidence,
                stage: str) -> dict:
    return {"id": stable_id("page_section", page_id, node_id), "document_version_id": version_id,
            "page_id": page_id, "toc_node_id": node_id, "role": role, "method": method,
            "confidence": confidence, "status": status, "stage": stage}


def write_page_sections(s, version_id, nodes: list[TocNode], by_node: dict, updates: dict,
                        page_ids: list, cfg: TocConfig) -> int:
    """page_sections for the assigned pages: role primary for the leaf document (= pages.toc_node_id) and
    role ancestor for its section / pack parents. Method = the node's source; status from the leaf's
    verification (provisional while unverified / needs_review); pack membership is always confirmed."""
    for i in range(0, len(page_ids), 5000):
        s.execute(delete(PageSection).where(PageSection.document_version_id == version_id,
                                            PageSection.stage == STAGE,
                                            PageSection.page_id.in_(page_ids[i:i + 5000]))
                  .execution_options(synchronize_session=False))
    by_id = {n.id: n for n in nodes}
    rows: list[dict] = []
    for nid, pids in by_node.items():
        leaf = by_id[nid]
        vst = updates.get(nid, (leaf.verification_status,))[0]
        status = membership_status(vst, cfg)
        conf = leaf.confidence
        chain = []
        cur, seen = by_id.get(leaf.parent_id), {leaf.id}
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            chain.append(cur)
            cur = by_id.get(cur.parent_id)
        for pid in pids:
            rows.append(section_row(version_id, pid, leaf.id, "primary", leaf.source, status, conf, STAGE))
            for a in chain:
                root = a.parent_id is None and a.node_type == "pack"
                rows.append(section_row(version_id, pid, a.id, "ancestor", a.source,
                                        "confirmed" if root else status, 1.0 if root else conf, STAGE))
    upsert_page_sections(s, rows)
    return len(rows)
