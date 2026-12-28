"""Domain labels of evidence references, with inheritance resolved at query time.

    effective_domains(s, version_ids, refs) -> {(kind, id): [{domain, status, method, confidence, inherited_from}]}

A reference's own labels win. Without own labels the first labelled ancestor is used:
    row -> table -> object -> view region (-> parent regions) -> page -> TOC node -> parent TOC nodes
    table -> object -> ...      region -> parent regions -> page -> ...      page -> TOC node -> ...
Entities only carry their own labels. Inherited entries have method `inherited` and
inherited_from = {kind, id, method}. `unknown` / `unclassified` rows are no labels (the walk continues);
human_review rows replace the machine rows of the same unit. Unlabelled references map to [].
Read-only, a fixed number of batched queries per hop.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from eidos.db.models import (
    DomainAssignment,
    ExtractedTable,
    InformationObject,
    Page,
    Region,
    TableRow,
    TocNode,
)

_MAX_TOC_DEPTH = 12


def _uuid(x) -> uuid.UUID | None:
    if x is None:
        return None
    if isinstance(x, uuid.UUID):
        return x
    try:
        return uuid.UUID(str(x))
    except ValueError:
        return None


def _ref_pair(r) -> tuple[str, uuid.UUID | None]:
    if isinstance(r, dict):
        return str(r.get("kind")), _uuid(r.get("id"))
    if isinstance(r, (tuple, list)):
        return str(r[0]), _uuid(r[1])
    return str(r.kind), _uuid(r.id)


def _ancestors(s: Session, pairs: set[tuple[str, uuid.UUID]]) -> dict[tuple[str, uuid.UUID], list]:
    """(kind, id) -> ordered ancestor (kind, id) list (nearest first)."""
    rows_ = {i for k, i in pairs if k == "row"}
    row_table = dict(s.execute(select(TableRow.id, TableRow.table_id).where(TableRow.id.in_(rows_))).all()) \
        if rows_ else {}
    tables = {i for k, i in pairs if k == "table"} | set(row_table.values())
    table_obj = dict(s.execute(select(ExtractedTable.id, ExtractedTable.information_object_id)
                               .where(ExtractedTable.id.in_(tables))).all()) if tables else {}
    objs = {i for k, i in pairs if k == "object"} | set(table_obj.values())
    obj_info = {r.id: r for r in s.execute(select(InformationObject.id, InformationObject.region_id,
                                                  InformationObject.page_id, InformationObject.toc_node_id)
                                           .where(InformationObject.id.in_(objs)))} if objs else {}
    # regions (with parent chains)
    reg_info: dict = {}
    frontier = {i for k, i in pairs if k == "region"} | {o.region_id for o in obj_info.values() if o.region_id}
    while frontier:
        got = {r.id: r for r in s.execute(select(Region.id, Region.parent_region_id, Region.page_id,
                                                 Region.toc_node_id).where(Region.id.in_(frontier)))}
        reg_info.update(got)
        frontier = {r.parent_region_id for r in got.values() if r.parent_region_id and r.parent_region_id
                    not in reg_info}
    pages = ({i for k, i in pairs if k == "page"} | {o.page_id for o in obj_info.values() if o.page_id}
             | {r.page_id for r in reg_info.values() if r.page_id})
    page_toc = dict(s.execute(select(Page.id, Page.toc_node_id).where(Page.id.in_(pages))).all()) if pages else {}
    toc_parent: dict = {}
    frontier = ({i for k, i in pairs if k == "toc_node"} | {t for t in page_toc.values() if t}
                | {o.toc_node_id for o in obj_info.values() if o.toc_node_id}
                | {r.toc_node_id for r in reg_info.values() if r.toc_node_id})
    for _ in range(_MAX_TOC_DEPTH):
        frontier = {f for f in frontier if f not in toc_parent}
        if not frontier:
            break
        got = dict(s.execute(select(TocNode.id, TocNode.parent_id).where(TocNode.id.in_(frontier))).all())
        toc_parent.update(got)
        frontier = {p for p in got.values() if p}

    def toc_chain(t) -> list:
        out, seen = [], set()
        while t and t not in seen and len(out) < _MAX_TOC_DEPTH:
            seen.add(t)
            out.append(("toc_node", t))
            t = toc_parent.get(t)
        return out

    def page_chain(pid, toc_hint=None) -> list:
        out = [("page", pid)] if pid else []
        return out + toc_chain(page_toc.get(pid) or toc_hint)

    def region_chain(rid) -> list:
        out, seen, last = [], set(), None
        while rid and rid in reg_info and rid not in seen:
            seen.add(rid)
            out.append(("region", rid))
            last = reg_info[rid]
            rid = last.parent_region_id
        return out + (page_chain(last.page_id, last.toc_node_id) if last else [])

    def object_chain(oid) -> list:
        o = obj_info.get(oid)
        if o is None:
            return []
        out = [("object", oid)]
        if o.region_id and o.region_id in reg_info:
            return out + region_chain(o.region_id)
        return out + page_chain(o.page_id, o.toc_node_id)

    chains: dict = {}
    for kind, i in pairs:
        if kind == "object":
            ch = object_chain(i)
        elif kind == "table":
            ch = [("table", i)] + object_chain(table_obj.get(i))
        elif kind == "row":
            t = row_table.get(i)
            ch = [("row", i)] + ([("table", t)] + object_chain(table_obj.get(t)) if t else [])
        elif kind == "region":
            ch = region_chain(i)
        elif kind == "page":
            ch = page_chain(i)
        elif kind == "toc_node":
            ch = toc_chain(i)
        else:  # entity and anything else: own labels only
            ch = [(kind, i)]
        if not ch or ch[0] != (kind, i):
            ch = [(kind, i), *[c for c in ch if c != (kind, i)]]
        chains[(kind, i)] = ch
    return chains


def _labels(s: Session, version_ids: list, ids: set) -> dict[tuple[str, uuid.UUID], list[dict]]:
    if not ids:
        return {}
    q = select(DomainAssignment.target_kind, DomainAssignment.target_id, DomainAssignment.domain,
               DomainAssignment.status, DomainAssignment.method, DomainAssignment.confidence) \
        .where(DomainAssignment.target_id.in_(ids), DomainAssignment.domain != "unknown",
               DomainAssignment.status != "unclassified")
    vids = [v for v in (_uuid(x) for x in version_ids or []) if v]
    if vids:
        q = q.where(DomainAssignment.document_version_id.in_(vids))
    out: dict = {}
    for r in s.execute(q.order_by(DomainAssignment.domain)):
        out.setdefault((r.target_kind, r.target_id), []).append(
            {"domain": r.domain, "status": r.status, "method": r.method, "confidence": r.confidence})
    for key, lst in out.items():  # a human decision replaces the machine labels of the unit
        human = [x for x in lst if x["method"] == "human_review"]
        if human:
            out[key] = human
    return out


def effective_domains(s: Session, version_ids: Iterable, refs: Iterable) -> dict[tuple[str, str], list[dict]]:
    """Contract (docs/RAG_CONTRACTS.md): {(kind, id): [{domain, status, method, inherited_from}]}. Keys use the
    string id (as given by EvidenceRef.key()); refs may be EvidenceRef objects, (kind, id) tuples or dicts."""
    pairs: dict[tuple[str, uuid.UUID], tuple[str, str]] = {}
    for r in refs or []:
        kind, i = _ref_pair(r)
        if i is not None:
            pairs[(kind, i)] = (kind, str(i))
    if not pairs:
        return {}
    chains = _ancestors(s, set(pairs))
    all_ids = {i for ch in chains.values() for _k, i in ch}
    labels = _labels(s, list(version_ids or []), all_ids)
    out: dict = {}
    for pair, key in pairs.items():
        res: list[dict] = []
        for n, node in enumerate(chains.get(pair, [pair])):
            got = labels.get(node)
            if not got:
                continue
            if n == 0:
                res = [{**x, "inherited_from": None} for x in got]
            else:
                res = [{"domain": x["domain"], "status": x["status"], "method": "inherited",
                        "confidence": x["confidence"],
                        "inherited_from": {"kind": node[0], "id": str(node[1]), "method": x["method"]}} for x in got]
            break
        out[key] = res
    return out
