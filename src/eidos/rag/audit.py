"""Retrieval provenance audit (Phase 0 gate): every vector must resolve to stable evidence ids.

trace_samples(version_id, n_per_type) follows, for a sample of objects of every object type:

    object -> page -> region -> object_evidence -> graph_edges_all -> vector_index_references -> Qdrant point

and checks each link: the row exists, belongs to the same version / page, and the Qdrant point's payload carries
the same ids (information_object_id, document_version_id, page_id). Visual ledger units (unit_kind not null) are
traced page/region -> point the same way. Orphans are counted per collection: Qdrant points with payload
document_version_id = v that have no ledger row, and ledger rows whose point is gone - each with the likely cause.

A *broken* link is a referential failure (an id that points nowhere or at another page / version). A *gap* is
missing optional evidence (no bbox, no object_evidence row, no vector because the index rules skip the type) -
reported, not counted as broken."""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict

from sqlalchemy import text
from sqlalchemy.orm import Session

from eidos.graph import NODE_KINDS

ORPHAN_CAUSES = {
    "points_without_ref": "points of an earlier run that were not purged (objects re-extracted with new ids) or "
                          "written by another database - re-run the index / visual_index stage (purges stale points)",
    "refs_without_point": "ledger rows whose point was deleted (collection dropped or recreated, manual delete) - "
                          "re-run the stage with force to re-embed",
}


def _uuid(v) -> uuid.UUID:
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


def _version_refs(s: Session, v: uuid.UUID) -> dict[str, set[str]]:
    """collection -> point ids of ledger rows of this version (text rows via object / toc node / entity, visual
    rows via document_version_id)."""
    out: dict[str, set[str]] = defaultdict(set)
    for col, pid in s.execute(text("""
            SELECT r.qdrant_collection, r.qdrant_point_id::text FROM vector_index_references r
            LEFT JOIN information_objects io ON io.id = r.information_object_id
            LEFT JOIN toc_nodes t ON t.id = r.toc_node_id
            LEFT JOIN entities e ON e.id = r.entity_id
            WHERE (r.unit_kind IS NOT NULL AND r.document_version_id = :v AND r.indexing_status IN ('indexed', 'stale'))
               OR (r.unit_kind IS NULL AND (io.document_version_id = :v
                   OR (r.information_object_id IS NULL AND t.document_version_id = :v)
                   OR (r.information_object_id IS NULL AND r.toc_node_id IS NULL AND e.document_version_id = :v)))
            """), {"v": v}):
        out[col].add(pid)
    return out


def _retrieve(client, col: str, ids: list[str]) -> tuple[dict[str, dict], str | None]:
    if client is None:
        return {}, "no Qdrant client"
    try:
        if not client.collection_exists(col):
            return {}, f"collection {col} missing"
        found = {}
        for i in range(0, len(ids), 256):
            for p in client.retrieve(col, ids=ids[i:i + 256], with_payload=True, with_vectors=False):
                found[str(p.id)] = p.payload or {}
        return found, None
    except Exception as e:  # noqa: BLE001 - qdrant down: points unchecked, not broken
        return {}, f"Qdrant error: {e}"


def trace_samples(version_id, n_per_type: int = 3, *, client=None, s: Session | None = None,
                  max_scroll: int = 200000) -> dict:
    if s is None:
        from eidos.db.session import session_scope

        with session_scope() as sess:
            return trace_samples(version_id, n_per_type, client=client, s=sess, max_scroll=max_scroll)
    if client is None:
        try:
            from eidos.index.qdrant_store import get_client

            client = get_client()
        except Exception:  # noqa: BLE001
            client = None
    v = _uuid(version_id)
    broken: list[dict] = []
    gaps: Counter = Counter()
    links = Counter()

    def brk(sample: dict, link: str, problem: str, **kw):
        b = {"object_id": sample.get("object_id"), "unit": sample.get("unit"), "link": link, "problem": problem, **kw}
        sample["broken"].append(b)
        broken.append(b)

    objs = s.execute(text("""
        SELECT o.id, o.object_type, o.page_id, o.region_id, o.bbox_normalized, o.document_version_id FROM (
          SELECT io.*, row_number() OVER (PARTITION BY io.object_type ORDER BY io.id) AS rn
          FROM information_objects io WHERE io.document_version_id = :v) o
        WHERE o.rn <= :n ORDER BY o.object_type, o.id"""), {"v": v, "n": int(n_per_type)}).all()
    oids = [o[0] for o in objs]
    pages = {r[0]: r for r in s.execute(text(
        "SELECT id, document_version_id, page_number FROM pages WHERE id = ANY(:ids)"),
        {"ids": list({o[2] for o in objs}) or [uuid.uuid4()]})}
    regions = {r[0]: r for r in s.execute(text(
        "SELECT id, page_id, document_version_id FROM regions WHERE id = ANY(:ids)"),
        {"ids": list({o[3] for o in objs if o[3]}) or [uuid.uuid4()]})}
    evidence: dict = defaultdict(list)
    for oid, eid, pid, vid in s.execute(text(
            "SELECT information_object_id, id, page_id, document_version_id FROM object_evidence "
            "WHERE information_object_id = ANY(:ids)"), {"ids": oids or [uuid.uuid4()]}):
        evidence[oid].append((eid, pid, vid))
    edges: dict = defaultdict(list)
    for row in s.execute(text("""
            SELECT id, rel_type, src_kind, src_id, tgt_kind, tgt_id, document_version_id, origin FROM graph_edges_all
            WHERE src_id = ANY(:ids) UNION ALL
            SELECT id, rel_type, src_kind, src_id, tgt_kind, tgt_id, document_version_id, origin FROM graph_edges_all
            WHERE tgt_id = ANY(:ids)"""), {"ids": oids or [uuid.uuid4()]}).mappings():
        for end in ("src_id", "tgt_id"):
            if row[end] in set(oids):
                edges[row[end]].append(dict(row))
    refs: dict = defaultdict(list)
    for oid, col, pid, rep, st in s.execute(text(
            "SELECT information_object_id, qdrant_collection, qdrant_point_id::text, representation, indexing_status "
            "FROM vector_index_references WHERE information_object_id = ANY(:ids)"), {"ids": oids or [uuid.uuid4()]}):
        refs[oid].append((col, pid, rep, st))

    # other endpoints of the sampled objects' stored edges: must exist
    ends: dict[str, set] = defaultdict(set)
    for es in edges.values():
        for e in es:
            for end, kind in (("src_id", "src_kind"), ("tgt_id", "tgt_kind")):
                ends[e[kind]].add(e[end])
    existing: set = set()
    for kind, ids in ends.items():
        table = NODE_KINDS.get(kind)
        if table:
            existing |= {r[0] for r in s.execute(text(f"SELECT id FROM {table} WHERE id = ANY(:ids)"),
                                                 {"ids": list(ids)})}

    # Qdrant points of the sampled refs (one retrieve per collection)
    want: dict[str, list[str]] = defaultdict(list)
    for rs in refs.values():
        for col, pid, _, st in rs:
            if st == "indexed":
                want[col].append(pid)
    points: dict[str, dict[str, dict]] = {}
    qnotes: dict[str, str] = {}
    for col, ids in want.items():
        points[col], note = _retrieve(client, col, ids)
        if note:
            qnotes[col] = note

    samples: dict[str, list[dict]] = defaultdict(list)
    for oid, otype, pid, rid, bbox, ovid in objs:
        smp = {"object_id": str(oid), "object_type": otype, "page_id": str(pid), "region_id": str(rid) if rid else None,
               "links": {}, "broken": [], "gaps": []}
        samples[otype].append(smp)
        page = pages.get(pid)
        links["page"] += 1
        if page is None:
            brk(smp, "page", "page row missing")
        elif page[1] != v:
            brk(smp, "page", "page belongs to another version", page_version=str(page[1]))
        else:
            smp["links"]["page_number"] = page[2]
        if bbox is None:
            smp["gaps"].append("no_bbox")
        if rid:
            links["region"] += 1
            reg = regions.get(rid)
            if reg is None:
                brk(smp, "region", "region row missing")
            elif reg[1] != pid:
                brk(smp, "region", "region lies on another page", region_page=str(reg[1]))
            elif reg[2] != v:
                brk(smp, "region", "region belongs to another version")
        evs = evidence.get(oid, [])
        smp["links"]["object_evidence"] = len(evs)
        if not evs:
            smp["gaps"].append("no_object_evidence")
        for eid, epid, evid in evs:
            links["object_evidence"] += 1
            if epid != pid:
                brk(smp, "object_evidence", "evidence on another page", evidence_id=str(eid))
            elif evid != v:
                brk(smp, "object_evidence", "evidence of another version", evidence_id=str(eid))
        es = edges.get(oid, [])
        smp["links"]["edges"] = dict(Counter(e["rel_type"] for e in es))
        for e in es:
            links["edge"] += 1
            if e["document_version_id"] != v:
                brk(smp, "edge", "edge of another version", edge_id=str(e["id"]), rel_type=e["rel_type"])
            for end in ("src_id", "tgt_id"):
                if e[end] not in existing and e[end] != oid:
                    brk(smp, "edge", f"{end[:3]} endpoint missing", edge_id=str(e["id"]), rel_type=e["rel_type"])
        rs = refs.get(oid, [])
        smp["links"]["vectors"] = [{"collection": c, "point_id": p, "representation": r, "status": st}
                                   for c, p, r, st in rs]
        if not rs:
            smp["gaps"].append("no_vector")
        for col, ptid, _rep, st in rs:
            if st != "indexed" or col in qnotes:
                continue
            links["vector_point"] += 1
            pl = points.get(col, {}).get(ptid)
            if pl is None:
                brk(smp, "qdrant_point", "point missing in Qdrant", collection=col, point_id=ptid)
                continue
            for k, want_v in (("information_object_id", str(oid)), ("document_version_id", str(v)),
                              ("page_id", str(pid))):
                if str(pl.get(k)) != want_v:
                    brk(smp, "qdrant_point", f"payload {k} mismatch", collection=col, point_id=ptid,
                        payload=pl.get(k), expected=want_v)
        for g in smp["gaps"]:
            gaps[g] += 1

    visual = _trace_visual(s, v, n_per_type, client, brk, links)
    orphans = _orphans(s, v, client, max_scroll)
    return {
        "document_version_id": str(v), "n_per_type": n_per_type,
        "objects_sampled": len(objs), "object_types": len(samples), "samples": dict(samples),
        "visual_samples": visual, "links_checked": dict(links), "broken": broken, "broken_count": len(broken),
        "gaps": dict(gaps), "orphans": orphans, "qdrant_notes": qnotes,
        "ok": not broken,
    }


def _trace_visual(s: Session, v: uuid.UUID, n: int, client, brk, links: Counter) -> list[dict]:
    rows = s.execute(text("""
        SELECT r.unit_kind, r.qdrant_collection, r.qdrant_point_id::text, r.page_id, r.region_id, p.document_version_id,
               g.page_id AS region_page FROM (
          SELECT x.*, row_number() OVER (PARTITION BY x.unit_kind ORDER BY x.qdrant_point_id) AS rn
          FROM vector_index_references x
          WHERE x.document_version_id = :v AND x.unit_kind IS NOT NULL AND x.indexing_status = 'indexed') r
        LEFT JOIN pages p ON p.id = r.page_id LEFT JOIN regions g ON g.id = r.region_id
        WHERE r.rn <= :n ORDER BY r.unit_kind, r.qdrant_point_id"""), {"v": v, "n": int(n)}).all()
    by_col: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        by_col[r[1]].append(r[2])
    pts, notes = {}, {}
    for col, ids in by_col.items():
        pts[col], note = _retrieve(client, col, ids)
        if note:
            notes[col] = note
    out = []
    for unit, col, ptid, pid, rid, pvid, rpage in rows:
        smp = {"unit": unit, "point_id": ptid, "page_id": str(pid) if pid else None,
               "region_id": str(rid) if rid else None, "broken": []}
        out.append(smp)
        links["visual_page"] += 1
        if pid is None or pvid is None:
            brk(smp, "page", "visual unit without an existing page")
        elif pvid != v:
            brk(smp, "page", "visual unit page of another version")
        if rid is not None:
            links["visual_region"] += 1
            if rpage is None:
                brk(smp, "region", "visual unit region missing")
            elif rpage != pid:
                brk(smp, "region", "visual unit region lies on another page")
        if col in notes:
            smp["note"] = notes[col]
            continue
        links["visual_point"] += 1
        pl = pts.get(col, {}).get(ptid)
        if pl is None:
            brk(smp, "qdrant_point", "point missing in Qdrant", collection=col, point_id=ptid)
            continue
        for k, want_v in (("document_version_id", str(v)), ("page_id", str(pid) if pid else None),
                          ("region_id", str(rid) if rid else None)):
            got = pl.get(k)
            if (str(got) if got is not None else None) != want_v:
                brk(smp, "qdrant_point", f"payload {k} mismatch", collection=col, point_id=ptid, payload=got,
                    expected=want_v)
    return out


def _orphans(s: Session, v: uuid.UUID, client, max_scroll: int) -> dict:
    from eidos.index.qdrant_store import count, make_filter, match, scroll_ids

    refs = _version_refs(s, v)
    out: dict = {}
    if client is None:
        return {"error": "no Qdrant client"}
    for col in sorted(refs):
        entry: dict = {"postgres_refs": len(refs[col])}
        try:
            if not client.collection_exists(col):
                out[col] = {**entry, "exists": False, "refs_without_point": len(refs[col]),
                            "cause": ORPHAN_CAUSES["refs_without_point"]}
                continue
            flt = make_filter([match("document_version_id", v)])
            n = count(client, col, flt)
            entry.update(exists=True, qdrant_points=n)
            if n > max_scroll:
                entry["note"] = f"{n} points > max_scroll {max_scroll}: not compared"
            else:
                ids = scroll_ids(client, col, flt)
                pw, rw = sorted(ids - refs[col]), sorted(refs[col] - ids)
                entry.update(points_without_ref=len(pw), refs_without_point=len(rw),
                             examples={"points_without_ref": pw[:10], "refs_without_point": rw[:10]})
                causes = {k: ORPHAN_CAUSES[k] for k, n_ in (("points_without_ref", len(pw)),
                                                             ("refs_without_point", len(rw))) if n_}
                if causes:
                    entry["causes"] = causes
        except Exception as e:  # noqa: BLE001
            entry["error"] = f"Qdrant error: {e}"
        out[col] = entry
    return out
