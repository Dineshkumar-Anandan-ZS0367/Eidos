"""Classified graph API (agent G): outline, TOC pages, classified page tree (placement, provenance, links, caps)
and node info for every kind, over the synthetic version of classified_synth.py."""

from __future__ import annotations

import pytest
from classified_synth import N_BODY_ROWS, N_EXTRA_TAGS

LIMIT = 5


def _walk(node, path=()):
    yield node, path
    for c in node.get("children") or []:
        yield from _walk(c, (*path, node))


def find(tree: dict, ref_id) -> tuple[dict, tuple]:
    """Tree node (by id or ref id) + its path of ancestors (page, category, group, ...)."""
    rid = str(ref_id)
    for n, path in _walk(tree["page"]):
        if n["id"] == rid or (n.get("ref") or {}).get("id") == rid:
            return n, path
    raise AssertionError(f"{rid} not in tree")


def placement(tree, ref_id) -> list[str]:
    """Labels of category / group / item ancestors (page excluded) + the node's own group label."""
    _, path = find(tree, ref_id)
    return [p["label"] for p in path[1:]]


@pytest.fixture(scope="module")
def tree1(cv):
    from eidos.ui_data import classified as cg

    return cg.page_tree(str(cv["pages"][1]), LIMIT)


@pytest.fixture(scope="module")
def tree_api(cv):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        r = c.get(f"/api/graph/page/{cv['pages'][1]}/tree", params={"limit_per_group": LIMIT})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------------------------- placement
def test_categories_in_meta_graph_order(tree1):
    cats = tree1["page"]["children"]
    assert [c["label"] for c in cats] == ["Text objects", "Table objects", "Drawing objects",
                                          "Document metadata objects", "Engineering entities", "Residual & coverage"]
    assert all(c["kind"] == "category" and c["id"].startswith("cat:") for c in cats)
    assert tree1["meta"]["config_source"] == "seed"
    assert tree1["meta"]["counts_by_category"] == {c["subtype"]: c["count"] for c in cats}
    assert tree1["page"]["count"] == sum(c["count"] for c in cats)


@pytest.mark.parametrize("key, expected", [
    ("page_header", ["Text objects", "Header"]),
    ("heading", ["Text objects", "Section heading"]),
    ("paragraph", ["Text objects", "Paragraph"]),
    ("page_number", ["Text objects", "Footer / page number"]),
    ("list_a", ["Text objects", "Numbered or lettered list", "a) align b) grout", "List item"]),
    ("caption", ["Table objects", "Table", "PUMP SCHEDULE", "Table title"]),
    ("rev_a", ["Table objects", "Revision table", "Revision table", "Revision entry"]),
    ("tag_loose", ["Drawing objects", "Equipment tag"]),
    ("dimension", ["Drawing objects", "Drawing region / View", "DRAWING AREA", "Drawing region / View",
                   "SECTION A-A", "Dimension / Level annotation"]),
    ("pump", ["Drawing objects", "Drawing region / View", "DRAWING AREA", "Drawing region / View", "PLAN",
              "Drawing region / View", "PLAN (diagram crop)", "Symbol / Equipment symbol"]),
    ("line", [..., "PLAN (diagram crop)", "Line / Pipe"]),
    ("opc", [..., "PLAN (diagram crop)", "Connection / Junction"]),
    ("connection", [..., "PLAN (diagram crop)", "Connection / Junction"]),
    ("diagram_summary", [..., "PLAN (diagram crop)", "Diagram summary"]),
    ("legend_entry", ["Drawing objects", "Legend / Symbol key", "LEGEND", "Legend entry"]),
    ("title_block", ["Document metadata objects", "Title block"]),
    ("doc_meta", ["Document metadata objects", "Page metadata summary"]),
    ("ref_entry", ["Document metadata objects", "Reference to another drawing"]),
])
def test_category_and_group_placement(cv, tree1, key, expected):
    ref = cv["cg"]["objects"].get(key) or cv["cg"]["regions"].get(key)
    got = placement(tree1, ref)
    if expected[0] is ...:
        assert got[-2:] == expected[1:], got
    else:
        assert got == expected


def test_graph_synth_items_placement(cv, tree1):
    o = cv["objects"]
    assert placement(tree1, o["tag"])[-2:] == ["PLAN", "Equipment tag"]
    assert placement(tree1, o["callout"])[-2:] == ["PLAN", "Callout / Reference marker"]
    assert placement(tree1, o["cut_marker"])[-1] == "Callout / Reference marker"
    assert placement(tree1, o["dv_plan"])[-2:] == ["PLAN", "View label"]
    assert placement(tree1, o["note3"]) == ["Text objects", "Note / Instruction"]
    assert placement(tree1, o["nozzle"]) == ["Text objects", "Note / Instruction"]
    assert placement(tree1, o["residual"]) == ["Residual & coverage", "Residual text"]
    assert placement(tree1, cv["regions"]["residual"]) == ["Residual & coverage", "Residual region"]
    assert placement(tree1, cv["regions"]["detail_1"])[-2:] == ["SECTION A-A", "Drawing region / View"]
    # resolved reference nested under its reference object, the unresolved one in the Reference group
    assert placement(tree1, cv["cg"]["refs"]["resolved"])[-2:] == ["SPEC-200", "Resolved reference"]
    assert placement(tree1, cv["cg"]["refs"]["unresolved"]) == ["Document metadata objects",
                                                               "Reference to another drawing"]
    # entities grouped by type (taxonomy labels), coverage and review rows in Residual & coverage
    assert placement(tree1, cv["entity"]) == ["Engineering entities", "Equipment"]
    assert placement(tree1, cv["cg"]["entities"]["pump"]) == ["Engineering entities", "Pump"]
    assert placement(tree1, cv["cg"]["entities"]["line"]) == ["Engineering entities", "Line / pipe"]
    cov = [n for n, _ in _walk(tree1["page"]) if n["kind"] == "coverage"]
    assert sorted(n["label"] for n in cov) == ["coverage: partial", "drawing_extract: partial"]
    rev = {n["subtype"] for n, _ in _walk(tree1["page"]) if n["kind"] == "review"}
    assert {"conflicting_value", "edge_applies_to"} <= rev
    ids = [n["id"] for n, _ in _walk(tree1["page"])]
    assert len(ids) == len(set(ids)), "every tree node id is unique"


def test_title_block_field_groups(cv, tree1):
    tb, _ = find(tree1, cv["cg"]["objects"]["title_block"])
    groups = {g["label"]: sorted(i["subtype"] for i in g["children"]) for g in tb["children"]}
    assert groups == {"Project / client fields": ["client", "project"],
                      "Drawing number / revision fields": ["drawing_number", "revision"],
                      "Prepared / checked / approved fields": ["approved_by", "checked_by", "drawn_by"],
                      "Other fields": ["sheet_size"]}
    f, _ = find(tree1, f"fld:{cv['cg']['objects']['title_block']}:drawing_number")
    assert f["kind"] == "field" and f["label"] == "DWG NO.: DWG-100" and f["bbox"]


# ---------------------------------------------------------------------------------------------- children
def test_table_children_rows_and_cells(cv, tree1):
    t, _ = find(tree1, cv["cg"]["objects"]["pump_table"])
    assert t["kind"] == "table" and t["ref"] == {"kind": "table", "id": str(cv["cg"]["tables"]["pump_table"])}
    groups = {g["label"]: g for g in t["children"]}
    assert list(groups) == ["Table title", "Column header", "Table row"]
    hdr = groups["Column header"]["children"]
    assert len(hdr) == 1 and hdr[0]["label"] == "Tag | Service | Flow" and hdr[0]["kind"] == "row"
    body = groups["Table row"]
    assert body["count"] == N_BODY_ROWS and len(body["children"]) == LIMIT and body["more"] == N_BODY_ROWS - LIMIT
    row = body["children"][0]
    assert row["label"] == "P-200 | Service 0 | 10"
    cells = row["children"][0]["children"]
    assert [c["label"] for c in cells] == ["P-200", "Service 0", "10"] and all(c["kind"] == "cell" for c in cells)
    assert cells[0]["ref"] == {"kind": "cell", "id": str(cv["cg"]["cells"][("pump_table", 1, 0)])}
    assert t["count"] == 1 + 1 + N_BODY_ROWS


def test_view_children(cv, tree1):
    plan, path = find(tree1, cv["regions"]["plan"])
    assert plan["kind"] == "region" and [p["label"] for p in path][-2:] == ["DRAWING AREA", "Drawing region / View"]
    groups = {g["label"]: g for g in plan["children"]}
    assert {"Drawing region / View", "View label", "Equipment tag", "Callout / Reference marker"} <= set(groups)
    tags = groups["Equipment tag"]
    assert tags["count"] == N_EXTRA_TAGS + 1 and tags["more"] == N_EXTRA_TAGS + 1 - LIMIT
    diag = groups["Drawing region / View"]["children"][0]
    assert diag["label"] == "PLAN (diagram crop)" and diag["type"] == "diagram"
    sect, _ = find(tree1, cv["regions"]["section_aa"])
    assert {g["label"] for g in sect["children"]} == {"Drawing region / View", "View label",
                                                      "Dimension / Level annotation"}


# ---------------------------------------------------------------------------------------------- provenance
def test_provenance(cv, tree1):
    x = cv["cg"]
    pump, _ = find(tree1, x["objects"]["pump"])
    p = pump["provenance"]
    assert p["method"] == "vlm" and p["model"] == "synth-vlm-1" and p["stage"] == "vlm_diagram"
    assert p["run_id"] == str(x["vlm_run"]) and p["prompt_version"] == 3 and p["confidence"] == 0.85
    head, _ = find(tree1, x["objects"]["heading"])
    assert head["provenance"]["method"] == "docling" and head["provenance"]["model"] == "docling-synth"
    para, _ = find(tree1, x["objects"]["paragraph"])
    assert para["provenance"]["method"] == "verified"
    tag, _ = find(tree1, cv["objects"]["tag"])
    assert tag["provenance"]["method"] == "rules" and tag["provenance"]["stage"] == "synth_stage"
    resid, _ = find(tree1, cv["regions"]["residual"])
    assert resid["provenance"]["method"] == "derived"
    diag, _ = find(tree1, x["regions"]["diagram"])
    assert diag["provenance"]["method"] == "vlm" and diag["provenance"]["model"] == "synth-vlm-1"
    row = find(tree1, x["rows"][("pump_table", 1)])[0]
    assert row["provenance"]["method"] == "docling"
    ent, _ = find(tree1, x["entities"]["pump"])
    assert ent["provenance"]["method"] == "vlm" and ent["provenance"]["model"] == "synth-vlm-1"
    cov = next(n for n, _ in _walk(tree1["page"]) if n["kind"] == "coverage")
    assert cov["provenance"] == {"method": "derived", "stage": cov["label"].split(":")[0]}


# ---------------------------------------------------------------------------------------------- links
def _link(tree, rel, src=None, tgt=None):
    out = [lk for lk in tree["links"] if lk["rel_type"] == rel and (src is None or lk["source"] == str(src))
           and (tgt is None or lk["target"] == str(tgt))]
    assert out, f"no {rel} link {src} -> {tgt}"
    return out[0]


def test_links_among_tree_items(cv, tree1):
    o, x = cv["objects"], cv["cg"]
    lk = _link(tree1, "IN_VIEW", o["tag"], cv["regions"]["plan"])
    assert lk["nested"] and lk["tier"] == "EXTRACTED" and lk["evidence_count"] == 1 and lk["outside_target"] is None
    amb = _link(tree1, "APPLIES_TO", o["note3"], cv["regions"]["section_aa"])
    assert amb["tier"] == "AMBIGUOUS" and not amb["nested"]
    assert _link(tree1, "REFERENCES_VIEW", o["callout"], cv["regions"]["section_aa"])["tier"] == "INFERRED"
    assert _link(tree1, "CAPTION_OF", x["objects"]["caption"], x["objects"]["pump_table"])["nested"]
    assert _link(tree1, "DEPICTED_IN", cv["entity"], cv["regions"]["plan"])["origin"] == "stored"
    assert _link(tree1, "MENTIONED_IN", cv["entity"], o["tag"])["origin"] == "structural"
    assert _link(tree1, "DEPICTED_IN", x["entities"]["pump"], x["objects"]["pump"])["origin"] == "structural"
    rel = _link(tree1, "CONNECTED_TO", x["entities"]["pump"], x["entities"]["line"])
    assert rel["evidence_count"] == 1 and rel["tier"] == "INFERRED"


def test_outside_links(cv, tree1, tree_api):
    x = cv["cg"]
    lk = _link(tree1, "REFERENCES_VIEW", x["objects"]["callout2"])
    ot = lk["outside_target"]
    assert ot["kind"] == "region" and ot["label"] == "SECTION B-B" and ot["page_number"] == 2
    assert ot["reason"] == "other_page" and not ot["on_this_page"]
    doc = _link(tree1, "REFERENCES_DOCUMENT", x["refs"]["resolved"])
    assert doc["outside_target"]["kind"] == "toc_node" and "SPEC-200" in doc["outside_target"]["label"]
    assert doc["outside_target"]["page_number"] == 4
    spec = _link(tree1, "SPECIFIED_BY", cv["entity"])
    assert spec["outside_target"]["kind"] == "object" and spec["outside_target"]["page_number"] == 4
    # API: outside endpoints with a bbox get a crop URL; page 4's table continues on page 5
    api = next(lk for lk in tree_api["links"] if lk["id"] == str(cv["edges"]["callout_to_section"]))
    assert api["target"] == str(cv["regions"]["section_aa"])
    from eidos.ui_data import classified as cg

    t4 = cg.page_tree(str(cv["pages"][4]))
    cont = _link(t4, "CONTINUES_ON")
    assert cont["source"] == str(cv["objects"]["table_0"]) and cont["outside_target"]["page_number"] == 5
    t5 = cg.page_tree(str(cv["pages"][5]))
    back = _link(t5, "CONTINUES_ON")
    assert back["outside_source"]["page_number"] == 4 and back["target"] == str(cv["objects"]["table_1"])


def test_caps_hide_items_and_point_links_at_their_group(cv, tree1):
    plan, _ = find(tree1, cv["regions"]["plan"])
    tags = next(g for g in plan["children"] if g["label"] == "Equipment tag")
    shown = {c["id"] for c in tags["children"]}
    hidden = [str(cv["cg"]["objects"][f"tag_{i}"]) for i in range(N_EXTRA_TAGS)
              if str(cv["cg"]["objects"][f"tag_{i}"]) not in shown]
    assert len(hidden) == tags["more"] == 3
    for h in hidden:
        lk = _link(tree1, "IN_VIEW", h)
        assert lk["hidden_source_in"] == tags["id"] and lk["outside_source"] is None
    from eidos.ui_data import classified as cg

    full = cg.page_tree(str(cv["pages"][1]))  # default limit (50): nothing capped
    assert all(not n.get("more") for n, _ in _walk(full["page"]))
    assert all(lk["hidden_source_in"] is None and lk["hidden_target_in"] is None for lk in full["links"])


def test_tree_api_urls_and_errors(client, cv, tree_api):
    page = tree_api["page"]
    assert page["kind"] == "page" and page["image_url"].endswith(f"/api/pages/{cv['pages'][1]}/image")
    tag = next(n for n, _ in _walk(page) if n["id"] == str(cv["objects"]["tag"]))
    assert tag["crop_url"].startswith(f"/api/pages/{cv['pages'][1]}/crop?")
    keys = {"id", "kind", "ref", "label", "subtype", "count", "provenance", "bbox", "page_id", "children"}
    assert all(keys <= set(n) for n, _ in _walk(page))
    assert all("more" in n for n, _ in _walk(page) if n["kind"] == "group")
    assert client.get("/api/graph/page/00000000-0000-0000-0000-000000000000/tree").status_code == 404
    assert client.get("/api/graph/page/nope/tree").status_code == 422


# ---------------------------------------------------------------------------------------------- node info
def _info(client, kind, nid, **params):
    r = client.get(f"/api/graph/node/{kind}/{nid}/info", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _rels(info) -> dict:
    return {(g["rel_type"], g["direction"]): g for g in info["relationships"]}


def test_info_object(client, cv):
    d = _info(client, "object", cv["objects"]["tag"])
    assert d["label"] == "P-101A" and d["type"] == "tag" and d["observed_type"] == "tag"
    assert d["provenance"]["method"] == "rules" and d["page"]["page_number"] == 1
    assert d["crop_url"] and d["image_url"]
    assert [a["label"] for a in d["ancestors"]] == ["Synthetic graph pack classified", "SYNTH PACK", "DRAWINGS",
                                                    "DWG-100 GENERAL ARRANGEMENT", "Page 1 (Sheet 1 of 3)",
                                                    "DRAWING AREA", "PLAN"]
    rels = _rels(d)
    assert rels[("IN_VIEW", "out")]["items"][0]["evidence_count"] == 1
    assert rels[("IN_VIEW", "out")]["items"][0]["target"]["label"] == "PLAN"
    assert ("MENTIONED_IN", "in") in rels and ("ON_PAGE", "out") in rels
    assert d["evidence"] and d["evidence"][0]["crop_url"]
    assert [e["label"] for e in d["entities"]] == ["P-101A"]
    # an object with children: the list and the title block
    lst = _info(client, "object", cv["cg"]["objects"]["list"])
    assert lst["children"][0]["label"] == "List item" and lst["children"][0]["total"] == 2
    tb = _info(client, "object", cv["cg"]["objects"]["title_block"])
    assert {g["label"] for g in tb["children"]} >= {"Project / client fields", "Prepared / checked / approved fields"}
    assert [r["issue_type"] for r in tb["review"]] == ["conflicting_value"]
    note3 = _info(client, "object", cv["objects"]["note3"])
    assert any(r["issue_type"] == "edge_applies_to" for r in note3["review"])  # review on an incident edge
    vlm = _info(client, "object", cv["cg"]["objects"]["pump"])
    assert vlm["provenance"]["model"] == "synth-vlm-1" and vlm["provenance"]["prompt_version"] == 3
    assert vlm["ancestors"][-1]["label"] == "PLAN (pid)"  # parent object (diagram summary)


def test_info_table_row_cell(client, cv):
    x = cv["cg"]
    t = _info(client, "table", x["tables"]["pump_table"], limit=4)
    assert t["ref"] == {"kind": "table", "id": str(x["tables"]["pump_table"])}
    assert t["table"]["header"] == ["Tag", "Service", "Flow"] and len(t["table"]["rows"]) == 4
    assert t["table"]["more_rows"] == N_BODY_ROWS + 1 - 4
    assert {g["label"] for g in t["children"]} == {"Column header", "Table row"}
    assert ("CAPTION_OF", "in") in _rels(t) and t["evidence"]
    assert t["ancestors"][-1]["kind"] == "object"
    row = _info(client, "row", x["rows"][("pump_table", 2)])
    assert row["label"] == "P-201 | Service 1 | 20" and row["ancestors"][-1]["kind"] == "table"
    assert [c["label"] for c in row["children"][0]["items"]] == ["P-201", "Service 1", "20"]
    assert next(r for r in row["table"]["rows"] if r["highlight"])["row_index"] == 2
    assert ("ROW_OF_TABLE", "out") in _rels(row) and row["evidence"][0]["crop_url"]
    cell = _info(client, "cell", x["cells"][("pump_table", 2, 1)])
    assert cell["label"] == "Service 1" and cell["structured"]["header_path"] == ["Service"]
    assert [a["kind"] for a in cell["ancestors"][-2:]] == ["table", "row"]
    assert ("CELL_OF_ROW", "out") in _rels(cell) and cell["evidence"]


def test_info_region_page_toc_entity(client, cv):
    plan = _info(client, "region", cv["regions"]["plan"])
    assert plan["type"] == "view" and plan["ancestors"][-1]["label"] == "DRAWING AREA"
    assert {"Equipment tag", "Drawing region / View"} <= {g["label"] for g in plan["children"]}
    rels = _rels(plan)
    assert rels[("IN_VIEW", "in")]["total"] == N_EXTRA_TAGS + 1  # tag P-101A + the extra tags
    assert ("DEPICTED_IN", "in") in rels and plan["evidence"][0]["evidence_type"] == "region"
    assert "P-101A" in {e["label"] for e in plan["entities"]}  # through the DEPICTED_IN edge
    page = _info(client, "page", cv["pages"][1])
    assert page["children"][0]["label"] == "Text objects" and page["ancestors"][-1]["node_type"] == "document"
    assert ("ON_PAGE", "in") in _rels(page) and {c["stage"] for c in page["coverage"]} == {"coverage", "drawing_extract"}
    assert {r["issue_type"] for r in page["review"]} >= {"conflicting_value"}
    toc = _info(client, "toc_node", cv["nodes"]["dwg"])
    assert [a["label"] for a in toc["ancestors"]][1:] == ["SYNTH PACK", "DRAWINGS"]
    kids = {g["key"]: g for g in toc["children"]}
    assert [i["label"] for i in kids["sections"]["items"]] == ["Sheet 2 details"]
    assert kids["pages"]["total"] == 3 and toc["coverage"][0]["pages"] == 3
    assert ("CHILD_SECTION_OF", "out") in _rels(toc) and ("BELONGS_TO_SECTION", "in") in _rels(toc)
    ent = _info(client, "entity", cv["entity"])
    assert ent["label"] == "P-101A" and ent["ancestors"][0]["kind"] == "document_version"
    occ = {g["key"]: g for g in ent["children"]}
    assert occ["mentions"]["total"] == 2 and occ["pages"]["total"] == 2
    assert ("SPECIFIED_BY", "out") in _rels(ent) and ent["evidence"]


def test_info_synthetic_and_misc(client, cv, tree1):
    cat = tree1["page"]["children"][2]  # Drawing objects
    d = _info(client, "category", cat["id"])
    assert d["label"] == "Drawing objects" and d["count"] == cat["count"]
    assert d["ancestors"][-1]["kind"] == "page" and d["children"][0]["label"] == "Drawing region / View"
    assert any(g["rel_type"] == "REFERENCES_VIEW" for g in d["relationships"])  # to page 2
    plan, _ = find(tree1, cv["regions"]["plan"])
    grp = next(g for g in plan["children"] if g["label"] == "Equipment tag")
    g = _info(client, "group", grp["id"], limit=LIMIT)
    assert g["children"][0]["total"] == N_EXTRA_TAGS + 1 and g["children"][0]["more"] == 3
    assert [a["label"] for a in g["ancestors"]][-6:] == ["Page 1 (Sheet 1 of 3)", "Drawing objects",
                                                         "Drawing region / View", "DRAWING AREA",
                                                         "Drawing region / View", "PLAN"]
    f = _info(client, "field", f"fld:{cv['cg']['objects']['title_block']}:drawing_number")
    assert f["label"] == "DWG NO.: DWG-100" and f["ancestors"][-1]["type"] == "title_block" and f["crop_url"]
    assert f["group"] == "fields_number"
    ref = _info(client, "reference", cv["cg"]["refs"]["resolved"])
    assert ref["fields"]["resolved_to"]["label"] == "SPEC-200 PIPING SPECIFICATION"
    assert ref["ancestors"][-1]["label"] == "SPEC-200"
    assert ("REFERENCES_DOCUMENT", "out") in _rels(ref)
    cov = next(n for n, _ in _walk(tree1["page"]) if n["kind"] == "coverage")
    c = _info(client, "coverage", cov["id"])
    assert c["structured"]["metrics"] and c["ancestors"][-1]["kind"] == "page"
    rv = _info(client, "review", cv["cg"]["review_tb"])
    assert rv["fields"]["target"]["kind"] == "object" and rv["status"] == "open"
    for kind, nid in (("object", "00000000-0000-0000-0000-000000000000"), ("category", "cat:x:y"),
                      ("group", f"grp:{cv['pages'][1]}:nope:text")):
        assert client.get(f"/api/graph/node/{kind}/{nid}/info").status_code == 404
    assert client.get(f"/api/graph/node/bogus/{cv['pages'][1]}/info").status_code == 422


# ---------------------------------------------------------------------------------------------- outline + pages
def test_outline_counts_and_lazy_children(client, cv):
    vid = cv["version_id"]
    d = client.get(f"/api/graph/{vid}/outline").json()
    m = d["meta"]
    assert d["kind"] == "document_version" and m["pages"] == 5 and m["documents"] == 2
    assert m["coverage_states"] == {"partial": 1, "complete": 3, "failed": 1}
    assert m["latest_run"]["state"] == "completed" and m["latest_run"]["pct"] == 100
    assert m["latest_extraction_run"]["model_name"] in ("synth-vlm-1", "docling-synth")
    assert m["entities"] == 3 and m["open_reviews"] >= 2
    pages = client.get(f"/api/graph/{vid}/toc/{vid}/pages").json()
    per_cat = {k: sum(p["counts_by_category"][k] for p in pages) for k in m["objects_by_category"] if k != "entities"}
    assert per_cat == {k: v for k, v in m["objects_by_category"].items() if k != "entities"}
    [pack] = d["children"]
    assert pack["label"] == "SYNTH PACK" and pack["has_children"] and pack["pages_count"] == 5
    assert pack["coverage"] == {"partial": 1, "complete": 3, "failed": 1}
    assert pack["objects_count"] == m["objects"]
    lvl1 = client.get(f"/api/graph/{vid}/outline", params={"node_id": pack["id"]}).json()
    assert lvl1["id"] == pack["id"] and [c["label"] for c in lvl1["children"]] == ["DRAWINGS"]
    lvl2 = client.get(f"/api/graph/{vid}/outline", params={"node_id": lvl1["children"][0]["id"]}).json()
    dwg, spec = lvl2["children"]
    assert (dwg["doc_number"], dwg["span"], dwg["pages_count"], dwg["has_children"]) == ("DWG-100", [1, 3], 3, True)
    assert (spec["doc_number"], spec["pages_count"], spec["has_children"]) == ("SPEC-200", 2, False)
    assert dwg["coverage"] == {"partial": 1, "complete": 2} and spec["coverage"] == {"failed": 1, "complete": 1}
    assert spec["review_open"] == 1  # low coverage on page 4
    lvl3 = client.get(f"/api/graph/{vid}/outline", params={"node_id": dwg["id"]}).json()
    assert [c["label"] for c in lvl3["children"]] == ["Sheet 2 details"] and lvl3["children"][0]["pages_count"] == 1
    assert client.get(f"/api/graph/{vid}/outline", params={"node_id": cv["pages"][1]}).status_code == 404


def test_toc_page_list(client, cv, tree1):
    vid, dwg = cv["version_id"], cv["nodes"]["dwg"]
    r = client.get(f"/api/graph/{vid}/toc/{dwg}/pages")
    assert r.status_code == 200 and r.headers["x-total-count"] == "3"
    pages = r.json()
    assert [p["page_number"] for p in pages] == [1, 2, 3]
    p1 = pages[0]
    assert set(p1) >= {"page_id", "page_number", "printed_label", "family", "counts_by_category", "coverage_state",
                       "review_open"}
    assert p1["family"] == "drawing" and p1["coverage_state"] == "partial" and p1["printed_label"] == "Sheet 1 of 3"
    assert p1["counts_by_category"] == tree1["meta"]["counts_by_category"]
    assert p1["review_open"] >= 2
    second = client.get(f"/api/graph/{vid}/toc/{dwg}/pages", params={"offset": 1, "limit": 1})
    assert [p["page_number"] for p in second.json()] == [2] and second.headers["x-total-count"] == "3"
    spec = client.get(f"/api/graph/{vid}/toc/{cv['nodes']['spec']}/pages").json()
    assert [(p["page_number"], p["coverage_state"]) for p in spec] == [(4, "failed"), (5, "complete")]
    assert spec[0]["counts_by_category"]["table"] == 1 and spec[0]["review_open"] == 1
    assert client.get(f"/api/graph/{vid}/toc/{cv['pages'][1]}/pages").status_code == 404


# ---------------------------------------------------------------------------------------------- config + queries
def test_fallback_mapping_matches_seed(cv):
    from eidos.ui_data import classified as cg

    seed, fb = cg.load_config(force=True), cg.build_config(cg.FALLBACK_RULES, "fallback")
    assert seed["source"] == "seed"
    types = [(t, s) for t in ("heading", "paragraph", "text_block", "note", "warning", "requirement", "list",
                              "list_item", "caption", "footnote", "toc_entry", "formula", "page_header",
                              "page_footer", "page_number", "table", "revision", "drawing_view", "finding", "tag",
                              "diagram_component", "connection", "legend", "legend_entry", "dimension", "grid",
                              "callout", "section_marker", "diagram_summary", "figure", "title_block",
                              "document_metadata", "datasheet", "datasheet_field", "reference_entry",
                              "stamp_or_signature", "residual_text", "mystery")
             for s in (None, "revision_table", "line", "pump", "off_page_connector")]
    for t, s in types:
        o = {"object_type": t, "object_subtype": s, "observed_type": t, "extraction_method": "rules"}
        a, b = cg.classify_object(seed, o), cg.classify_object(fb, o)
        assert (a["category"], a["group"], a["nest"], a["nested_group"]) == \
            (b["category"], b["group"], b["nest"], b["nested_group"]), (t, s)
    for rt in ("page_header", "view", "drawing_area", "diagram", "figure", "residual_ink", "title_block", "text"):
        assert cg.classify_region(seed, {"region_type": rt})["category"] == \
            cg.classify_region(fb, {"region_type": rt})["category"], rt
    assert {g: m["label"] for g, m in seed["params"]["groups"].items() if not g.startswith("entity.")} == \
        {g: m["label"] for g, m in fb["params"]["groups"].items()}


def test_fallback_config_when_unseeded(cv, monkeypatch):
    import eidos.registry as reg
    from eidos.ui_data import classified as cg

    monkeypatch.setattr(reg, "get_ruleset", lambda key, s=None: [])
    cg.reset_config()
    try:
        t = cg.page_tree(str(cv["pages"][1]), LIMIT)
        assert t["meta"]["config_source"] == "fallback"
        assert placement(t, cv["cg"]["objects"]["pump"])[-1] == "Symbol / Equipment symbol"
    finally:
        cg.reset_config()


def test_page_tree_query_count_is_constant(cv):
    """Batched per kind: the number of SQL statements does not grow with the page's content (no N+1)."""
    from sqlalchemy import event

    from eidos.db.session import get_engine
    from eidos.ui_data import classified as cg

    cg.load_config()
    stmts: list[str] = []

    def count(conn, cursor, statement, *a):
        stmts.append(statement)

    eng = get_engine()
    event.listen(eng, "before_cursor_execute", count)
    try:
        cg.page_tree(str(cv["pages"][1]))
        busy = list(stmts)
        stmts.clear()
        cg.page_tree(str(cv["pages"][3]))
        quiet = list(stmts)
    finally:
        event.remove(eng, "before_cursor_execute", count)
    from collections import Counter

    assert len(busy) <= 25 and len(quiet) <= len(busy), (len(busy), len(quiet))
    assert max(Counter(busy).values()) == 1, "a statement repeated per item = N+1"
    objs = next(s for s in busy if "FROM information_objects o WHERE o.page_id" in s)
    assert "o.page_id = " in objs
