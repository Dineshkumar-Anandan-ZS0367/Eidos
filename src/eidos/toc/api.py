"""Read API over the TOC backbone (for query / UI / extract agents).

    get_tree(version_id)                        -> nested dict (pack -> sections -> documents)
    list_documents(version_id, in_file_only)    -> flat list of document node dicts in TOC order
                                                   (include_subsections=True adds toc_refine subsections)
    find_nodes_by_doc_number(version_id, text)  -> exact + prefix/contains + fuzzy matches, best first
    node_for_page(version_id, page_number)      -> DEEPEST node holding the page (page_sections: nested /
                                                   derived subsection > primary document), with
                                                   "document_node_id" = the primary (pages.toc_node_id)
    sections_of_page(version_id, page_number)   -> every page_sections membership, deepest first
"""

from __future__ import annotations

import uuid

from rapidfuzz import fuzz, process
from sqlalchemy import select
from sqlalchemy.orm import Session

from eidos.db.models import Page, PageSection, TocNode
from eidos.db.session import session_scope
from eidos.toc.text import norm_doc_number

_FIELDS = ("node_type", "order_index", "depth", "doc_number", "doc_number_normalized", "revision", "title",
           "title_normalized", "doc_kind", "discipline", "section_key", "start_page", "end_page",
           "pack_start_page", "pack_end_page", "in_file", "source", "toc_page_number", "toc_bbox_normalized",
           "confidence", "verification_status", "verification", "summary", "key_terms", "stats")


def node_dict(n: TocNode) -> dict:
    d = {"id": str(n.id), "parent_id": str(n.parent_id) if n.parent_id else None}
    d.update({f: getattr(n, f) for f in _FIELDS})
    d["metadata"] = n.metadata_ or {}
    return d


def _uuid(v) -> uuid.UUID:
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


def _with_session(fn, s: Session | None):
    if s is not None:
        return fn(s)
    with session_scope() as sess:
        return fn(sess)


def _nodes(s: Session, version_id) -> list[TocNode]:
    return list(s.scalars(select(TocNode).where(TocNode.document_version_id == _uuid(version_id))))


def get_tree(version_id, s: Session | None = None) -> list[dict]:
    """Root nodes (normally one "pack") with nested "children", ordered by order_index."""
    def q(sess):
        nodes = [node_dict(n) for n in _nodes(sess, version_id)]
        by_parent: dict = {}
        for n in nodes:
            n["children"] = []
            by_parent.setdefault(n["parent_id"], []).append(n)
        for n in nodes:
            n["children"] = sorted(by_parent.get(n["id"], []),
                                   key=lambda c: (c["order_index"], c["pack_start_page"] or 0))
        ids = {n["id"] for n in nodes}
        roots = [n for n in nodes if n["parent_id"] is None or n["parent_id"] not in ids]
        return sorted(roots, key=lambda r: (r["node_type"] != "pack", r["order_index"]))
    return _with_session(q, s)


REFINE_SOURCES = ("nested_toc", "headings")


def list_documents(version_id, in_file_only: bool = False, s: Session | None = None,
                   include_subsections: bool = False) -> list[dict]:
    def q(sess):
        out = [node_dict(n) for n in _nodes(sess, version_id) if n.node_type in ("document", "subsection")
               and (include_subsections or n.source not in REFINE_SOURCES)]
        if in_file_only:
            out = [d for d in out if d["in_file"]]
        return sorted(out, key=lambda d: ((d["metadata"] or {}).get("toc_order", -1), d["pack_start_page"] or 0,
                                          d["start_page"] or 0))
    return _with_session(q, s)


def find_nodes_by_doc_number(version_id, text: str, limit: int = 10, min_score: float = 80.0,
                             s: Session | None = None) -> list[dict]:
    """Exact normalised match first (score 100), then prefix/contains (95/90), then fuzzy ratio."""
    key = norm_doc_number(text)
    if not key:
        return []

    def q(sess):
        nodes = [n for n in _nodes(sess, version_id) if n.doc_number_normalized]
        scored: dict = {}
        for n in nodes:
            dn = n.doc_number_normalized
            if dn == key:
                scored[n.id] = (100.0, "exact", n)
            elif dn.startswith(key) or key.startswith(dn):
                scored[n.id] = (95.0, "prefix", n)
            elif key in dn:
                scored[n.id] = (90.0, "contains", n)
        choices = {n.id: n.doc_number_normalized for n in nodes if n.id not in scored}
        for _, sc, nid in process.extract(key, choices, scorer=fuzz.ratio, limit=limit * 2, score_cutoff=min_score):
            scored[nid] = (float(sc), "fuzzy", next(n for n in nodes if n.id == nid))
        ranked = sorted(scored.values(), key=lambda t: (-t[0], t[2].pack_start_page or 0))[:limit]
        return [{**node_dict(n), "match_score": sc, "match_type": mt} for sc, mt, n in ranked]
    return _with_session(q, s)


_ROLE_RANK = {"nested": 0, "derived": 1, "primary": 2, "ancestor": 3}


def sections_of_page(version_id, page_number: int, s: Session | None = None) -> list[dict]:
    """All TOC memberships of a page (page_sections), deepest / most specific first."""
    def q(sess):
        vid = _uuid(version_id)
        rows = sess.execute(select(PageSection, TocNode).join(TocNode, TocNode.id == PageSection.toc_node_id)
                            .join(Page, Page.id == PageSection.page_id)
                            .where(Page.document_version_id == vid, Page.page_number == page_number)).all()
        out = []
        for ps, n in sorted(rows, key=lambda r: _membership_key(r[0], r[1])):
            out.append({**node_dict(n), "role": ps.role, "method": ps.method, "membership_status": ps.status,
                        "membership_confidence": ps.confidence})
        return out
    return _with_session(q, s)


def _membership_key(ps: PageSection, n: TocNode) -> tuple:
    span = (n.end_page - n.start_page) if n.start_page is not None and n.end_page is not None else 1 << 30
    return (ps.status == "rejected", -(n.depth or 0), span, _ROLE_RANK.get(ps.role, 9))


def node_for_page(version_id, page_number: int, s: Session | None = None) -> dict | None:
    """The deepest node holding a file page: a nested / heading-derived subsection when toc_refine found one,
    else the primary document (pages.toc_node_id after toc_assign), else the smallest covering document
    range. "document_node_id" is always the primary document node (or None)."""
    def q(sess):
        vid = _uuid(version_id)
        p = sess.scalar(select(Page).where(Page.document_version_id == vid, Page.page_number == page_number))
        primary = str(p.toc_node_id) if p is not None and p.toc_node_id else None
        if p is not None:
            rows = sess.execute(select(PageSection, TocNode).join(TocNode, TocNode.id == PageSection.toc_node_id)
                                .where(PageSection.page_id == p.id, PageSection.status != "rejected",
                                       PageSection.role != "ancestor")).all()
            if rows:
                ps, n = min(rows, key=lambda r: _membership_key(r[0], r[1]))
                return {**node_dict(n), "document_node_id": primary or (str(n.id) if ps.role == "primary"
                                                                         else None), "role": ps.role}
            if p.toc_node_id:
                n = sess.get(TocNode, p.toc_node_id)
                if n is not None:
                    return {**node_dict(n), "document_node_id": primary, "role": "primary"}
        cands = list(sess.scalars(select(TocNode).where(
            TocNode.document_version_id == vid, TocNode.node_type.in_(("document", "subsection")),
            TocNode.in_file.is_(True), TocNode.start_page <= page_number, TocNode.end_page >= page_number)))
        if not cands:
            return None
        cands.sort(key=lambda n: (-(n.depth or 0), n.end_page - n.start_page, n.verification_status != "accepted"))
        doc = next((c for c in cands if c.source not in REFINE_SOURCES), None)
        return {**node_dict(cands[0]), "document_node_id": str(doc.id) if doc else None, "role": "range"}
    return _with_session(q, s)
