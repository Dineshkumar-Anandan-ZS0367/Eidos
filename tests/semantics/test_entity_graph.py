"""Entities stage graph layer on synthetic rows: page mentions, DEPICTED_IN, rule-based aliases with the
co-occurrence veto, VLM rewire onto canonical entities, specifications + conflicts, idempotent re-runs."""

from __future__ import annotations

from sqlalchemy import select, text

from eidos.db.models import (
    Entity,
    EntityResolution,
    ExtractedTable,
    GraphEdge,
    ObjectEntity,
    Page,
    Relationship,
    ReviewItem,
    TableCell,
    TableRow,
)
from eidos.db.session import session_scope
from eidos.extract import graph_stage
from eidos.extract.common import add_object, add_region
from eidos.graph import add_edge
from eidos.ids import stable_id
from eidos.pipeline.stages import StageContext

V1 = {"x0": 0.05, "y0": 0.10, "x1": 0.45, "y1": 0.60}
V2 = {"x0": 0.50, "y0": 0.10, "x1": 0.90, "y1": 0.60}


def _box(x, y, w=0.04, h=0.02):
    return {"x0": x, "y0": y, "x1": x + w, "y1": y + h}


def _finding(s, page, tag, etype, bbox=None):
    return add_object(s, page, stage="drawing_extract", object_type="finding", extraction_method="rules",
                      content_text=tag, title=tag, structured={"tag": tag, "entity_type": etype}, bbox=bbox,
                      confidence=0.8)


def build_scenario(make_rows_version) -> dict:
    ver = make_rows_version(7, texts={3: "Isolation valve XV-2003 to be provided at the battery limit."})
    vid, pids = ver["vid"], ver["pages"]
    ids: dict = {"vid": vid, "pages": pids}
    with session_scope() as s:
        pg = {n: s.get(Page, pid) for n, pid in pids.items()}
        did = pg[1].document_id
        # ---- page 1: two views; P-101 (IN_VIEW edge) / P-102 (inside V2 by geometry) / PUMP P-102 (IN_VIEW, V2)
        v1 = add_region(s, pg[1], stage="drawing_extract", region_type="view", region_subtype="plan", bbox=V1,
                        detector="test", label="PLAN")
        v2 = add_region(s, pg[1], stage="drawing_extract", region_type="view", region_subtype="section", bbox=V2,
                        detector="test", label="SECTION A-A")
        ids["v1"], ids["v2"] = v1.id, v2.id
        f1 = _finding(s, pg[1], "P-101", "pump", _box(0.10, 0.20))
        _finding(s, pg[1], "P-102", "pump", _box(0.60, 0.20))
        f3 = _finding(s, pg[1], "PUMP P-102", "pump", _box(0.95, 0.90))  # outside both boxes, but IN_VIEW V2
        _finding(s, pg[1], "P-101A", "pump", _box(0.15, 0.30))
        _finding(s, pg[1], "P-101B", "pump", _box(0.20, 0.30))
        for o, v in ((f1, v1), (f3, v2)):
            add_edge(s, version_id=vid, rel_type="IN_VIEW", src=("object", o.id), tgt=("region", v.id),
                     stage="drawing_extract", method="deterministic", page_id=pg[1].id)
        # VLM components + candidate entities + a FEEDS connection (as the vlm_diagrams stage writes them)
        d1 = add_object(s, pg[1], stage="vlm_diagrams", object_type="diagram_component", extraction_method="vlm",
                        content_text="P-101", structured={"tag": "P-101", "entity_type": "pump"},
                        bbox=_box(0.11, 0.25), confidence=0.85)
        d2 = add_object(s, pg[1], stage="vlm_diagrams", object_type="diagram_component", extraction_method="vlm",
                        content_text="XV-201", structured={"tag": "XV-201", "entity_type": "valve"},
                        bbox=_box(0.30, 0.25), confidence=0.85)
        d3 = add_object(s, pg[1], stage="vlm_diagrams", object_type="diagram_component", extraction_method="vlm",
                        content_text="PUMP P-106", structured={"tag": "PUMP P-106", "entity_type": "unknown"},
                        bbox=_box(0.93, 0.70), confidence=0.7)
        k1 = add_object(s, pg[1], stage="vlm_diagrams", object_type="connection", extraction_method="vlm",
                        content_text="process line", structured={"relationship_type": "FEEDS"},
                        bbox=_box(0.15, 0.25, 0.15), confidence=0.8)
        cands = {}
        for o, tag, et in ((d1, "P-101", "pump"), (d2, "XV-201", "valve"), (d3, "PUMP P-106", "unknown")):
            e = Entity(id=stable_id("entity_candidate", o.id), document_version_id=vid, entity_type=et,
                       canonical_name=tag, canonical_identifier=tag, resolution_status="candidate",
                       occurrence_count=1, metadata_={"stage": "vlm_diagrams", "information_object_id": str(o.id)})
            s.add(e)
            s.flush()
            s.add(ObjectEntity(information_object_id=o.id, entity_id=e.id, association_type="depicts"))
            cands[tag] = e.id
        rel = Relationship(id=stable_id("relationship", k1.id), source_entity_id=cands["P-101"],
                           target_entity_id=cands["XV-201"], relationship_type="FEEDS",
                           attributes={"stage": "vlm_diagrams"}, source_information_object_id=k1.id,
                           document_id=did, document_version_id=vid, page_id=pg[1].id, region_id=v1.id,
                           extraction_method="vlm", confidence=0.8)
        s.add(rel)
        ids.update(rel=rel.id, k1=k1.id, cands=cands)
        # ---- page 2: PUMP P-101 (alias of P-101, no shared object / view / row); P-106 pump
        _finding(s, pg[2], "PUMP P-101", "pump")
        _finding(s, pg[2], "P-106", "pump")
        # ---- page 3: P-106 as a valve (a second canonical P-106) + XV-2003 only in the text layer
        _finding(s, pg[3], "P-106", "valve")
        # ---- page 4: datasheet for P-101
        ds = add_object(s, pg[4], stage="drawing_extract", object_type="datasheet", extraction_method="rules",
                        title="Datasheet", structured={"header": {"item_no": "P-101"}})
        df1 = add_object(s, pg[4], stage="drawing_extract", object_type="datasheet_field", extraction_method="rules",
                         title="CAPACITY", content_text="CAPACITY: 150 m3/h", parent_object_id=ds.id,
                         structured={"key": "capacity", "label": "CAPACITY", "value": "150", "unit": "m3/h"},
                         bbox=_box(0.1, 0.3))
        df2 = add_object(s, pg[4], stage="drawing_extract", object_type="datasheet_field", extraction_method="rules",
                         title="DESIGN PRESSURE", content_text="DESIGN PRESSURE: 10 bar", parent_object_id=ds.id,
                         structured={"key": "design_pressure", "label": "DESIGN PRESSURE", "value": "10",
                                     "unit": "bar"}, bbox=_box(0.1, 0.35))
        ids.update(df1=df1.id, df2=df2.id)
        # ---- page 5: equipment table: P-101 capacity 165 (conflict), 1000 kPa (= 10 bar, no conflict);
        #      a row naming both PUMP P-103 and P-103 (row veto)
        tob = add_object(s, pg[5], stage="docling_extract", object_type="table", extraction_method="docling",
                         title="Pump list")
        t = ExtractedTable(id=stable_id("table", tob.id), information_object_id=tob.id, page_id=pg[5].id,
                           n_rows=3, n_cols=3)
        s.add(t)
        s.flush()
        grid = [["TAG", "CAPACITY (m3/h)", "DESIGN PRESSURE (kPa)"], ["P-101", "165", "1000"],
                ["PUMP P-103", "P-103", ""]]
        headers = grid[0]
        cells = {}
        for ri, row in enumerate(grid):
            tr = TableRow(id=stable_id("row", t.id, ri), table_id=t.id, row_index=ri,
                          row_type="header" if ri == 0 else "body")
            s.add(tr)
            s.flush()
            for ci, val in enumerate(row):
                c = TableCell(id=stable_id("cell", t.id, ri, ci), table_row_id=tr.id, table_id=t.id, row_index=ri,
                              column_index=ci, header_path=[headers[ci]] if ri else [], value_raw=val or None,
                              cell_type="header" if ri == 0 else ("data" if val else "empty"),
                              bbox_normalized=_box(0.1 + 0.2 * ci, 0.1 + 0.05 * ri))
                s.add(c)
                cells[(ri, ci)] = c.id
        ids["cells"] = cells
        # ---- pages 6 / 7: P-103 and PUMP P-103 elsewhere (they would be aliases without the row veto)
        _finding(s, pg[6], "P-103", "pump")
        _finding(s, pg[7], "PUMP P-103", "pump")
    return ids


def _run(vid):
    res = graph_stage.run_entities(StageContext(vid, "entities"))
    assert res.ok, res
    return res


def _canon(s, vid) -> dict:
    return {(e.metadata_ or {}).get("group") + ":" + e.canonical_identifier: e for e in s.scalars(
        select(Entity).where(Entity.document_version_id == vid, Entity.metadata_["stage"].astext == "entities"))}


def _edges(s, vid, rel) -> list[GraphEdge]:
    return list(s.scalars(select(GraphEdge).where(GraphEdge.document_version_id == vid, GraphEdge.rel_type == rel)))


def _snapshot(vid) -> dict:
    with session_scope() as s:
        return {
            "entities": {e.id for e in s.scalars(select(Entity).where(Entity.document_version_id == vid))},
            "edges": {(e.id, e.tier, e.status) for e in s.scalars(select(GraphEdge).where(
                GraphEdge.document_version_id == vid, GraphEdge.stage == "entities"))},
            "resolutions": {r.id for r in s.scalars(select(EntityResolution).join(
                Entity, Entity.id == EntityResolution.candidate_entity_id).where(Entity.document_version_id == vid))},
            "reviews": {r.id for r in s.scalars(select(ReviewItem).where(ReviewItem.document_version_id == vid,
                                                                         ReviewItem.stage == "entities"))},
            "links": {r.id for r in s.scalars(select(ObjectEntity).join(Entity, Entity.id == ObjectEntity.entity_id)
                                               .where(Entity.document_version_id == vid,
                                                      Entity.metadata_["stage"].astext == "entities"))},
        }


def test_entity_graph_layer(make_rows_version):
    ids = build_scenario(make_rows_version)
    vid = ids["vid"]
    res = _run(vid)
    assert res.counts["alias_proposed"] == 1
    assert res.counts["alias_vetoed"] >= 2
    with session_scope() as s:
        canon = _canon(s, vid)
        eid = {k: e.id for k, e in canon.items()}

        # ---- page-level MENTIONED_IN for an identifier held by no object
        pm = [e for e in _edges(s, vid, "MENTIONED_IN") if e.src_id == eid["valve:XV-2003"]]
        assert len(pm) == 1 and pm[0].tgt_kind == "page" and pm[0].tgt_id == ids["pages"][3]
        assert pm[0].tier == "EXTRACTED" and pm[0].stage == "entities"

        # ---- DEPICTED_IN: IN_VIEW edge, view geometry, IN_VIEW to a second view
        dep = {(e.src_id, e.tgt_id): e for e in _edges(s, vid, "DEPICTED_IN")}
        assert (eid["equipment:P-101"], ids["v1"]) in dep
        assert dep[(eid["equipment:P-101"], ids["v1"])].attributes["rule"] in ("in_view_edge", "view_contains")
        assert dep[(eid["equipment:P-102"], ids["v2"])].tier == "EXTRACTED"
        assert dep[(eid["equipment:PUMPP-102"], ids["v2"])].attributes["rule"] == "in_view_edge"
        assert (eid["equipment:P-101"], ids["v2"]) not in dep

        # ---- aliases: PUMP P-101 -> P-101 (candidate); never P-101A <-> P-101B or P-101 <-> P-101A
        same = {(e.src_id, e.tgt_id): e for e in _edges(s, vid, "SAME_ENTITY_AS")}
        e = same[(eid["equipment:PUMPP-101"], eid["equipment:P-101"])]
        assert (e.tier, e.status, e.method) == ("INFERRED", "candidate", "deterministic")
        er = s.get(EntityResolution, stable_id("entity_resolution", eid["equipment:PUMPP-101"],
                                               eid["equipment:P-101"], "alias_containment"))
        assert er is not None and er.verification_status == "unverified" and er.evidence["base"] == "P-101"
        fam = {eid["equipment:P-101"], eid["equipment:P-101A"], eid["equipment:P-101B"]}
        assert not [k for k in same if set(k) <= fam]
        # co-occurrence veto: same view (P-102) and same table row (P-103)
        assert (eid["equipment:PUMPP-102"], eid["equipment:P-102"]) not in same
        assert (eid["equipment:PUMPP-103"], eid["equipment:P-103"]) not in same
        # several canonicals compete (unknown VLM type vs pump P-106 and valve P-106) -> AMBIGUOUS + reviews
        amb = [v for k, v in same.items() if k[0] == eid["unknown:PUMPP-106"]]
        assert {a.tgt_id for a in amb} == {eid["equipment:P-106"], eid["valve:P-106"]}
        assert all(a.tier == "AMBIGUOUS" and a.status == "needs_review" for a in amb)
        assert all(s.scalar(select(ReviewItem).where(ReviewItem.target_id == a.id, ReviewItem.state == "open"))
                   for a in amb)
        # nothing is physically merged
        assert eid["equipment:PUMPP-101"] != eid["equipment:P-101"]

        # ---- VLM rewire: candidate FEEDS -> canonical CONNECTED_TO (qualifier = original type), originals kept
        rw = [e for e in _edges(s, vid, "CONNECTED_TO") if e.method == "vlm"]
        assert len(rw) == 1
        assert (rw[0].src_id, rw[0].tgt_id) == (eid["equipment:P-101"], eid["valve:XV-201"])
        assert (rw[0].tier, rw[0].status, rw[0].qualifier) == ("INFERRED", "candidate", "FEEDS")
        assert rw[0].attributes["connection_object_id"] == str(ids["k1"])
        assert s.get(Relationship, ids["rel"]) is not None

        # ---- specifications + conflicts
        spec = {(e.src_id, e.tgt_kind, e.tgt_id): e for e in _edges(s, vid, "SPECIFIED_BY")}
        cap_ds = spec[(eid["equipment:P-101"], "object", ids["df1"])]
        assert cap_ds.attributes["property"] == "capacity" and cap_ds.attributes["value_normalized"] == "150 m3/h"
        cap_tab = spec[(eid["equipment:P-101"], "cell", ids["cells"][(1, 1)])]
        assert cap_tab.attributes["value_normalized"] == "165 m3/h" and cap_tab.attributes["unit"] == "m3/h"
        dp_tab = spec[(eid["equipment:P-101"], "cell", ids["cells"][(1, 2)])]
        assert dp_tab.attributes["property"] == "design_pressure" and dp_tab.attributes["value_normalized"] == "10 bar"
        conf = _edges(s, vid, "CONFLICTS_WITH")
        assert len(conf) == 1  # capacity differs; 10 bar == 1000 kPa is not a conflict
        c = conf[0]
        assert {(c.src_kind, c.src_id), (c.tgt_kind, c.tgt_id)} == {("object", ids["df1"]),
                                                                    ("cell", ids["cells"][(1, 1)])}
        assert c.qualifier == "capacity" and len(c.attributes["values"]) == 2
        rv = s.scalar(select(ReviewItem).where(ReviewItem.target_id == c.id, ReviewItem.issue_type == "spec_conflict"))
        assert rv is not None and rv.state == "open"

        # ---- the unified view still works
        n = s.execute(text("SELECT count(*) FROM graph_edges_all WHERE document_version_id = :v"),
                      {"v": vid}).scalar()
        assert n > 0


def test_entity_graph_rerun_is_idempotent(make_rows_version):
    ids = build_scenario(make_rows_version)
    _run(ids["vid"])
    first = _snapshot(ids["vid"])
    _run(ids["vid"])
    second = _snapshot(ids["vid"])
    assert first == second
    assert first["edges"] and first["resolutions"] and first["reviews"]
