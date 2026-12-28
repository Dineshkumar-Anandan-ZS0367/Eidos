"""Knowledge-graph explorer read model: lazy, paged expansion (never the whole graph)."""

from __future__ import annotations

from eidos.ui_data import kg


def test_start_nodes_is_toc_backbone(data_db):
    g = data_db["graph"]
    res = kg.start_nodes(str(g["version_id"]))
    groups = [n["group"] for n in res["nodes"]]
    assert groups[0] == "Pack" and "Section" in groups
    assert all(e["rel_type"] == "CHILD_SECTION_OF" for e in res["edges"])


def test_expand_pages_and_more_stub(data_db):
    g = data_db["graph"]
    vid, view = str(g["version_id"]), str(g["regions"]["section_aa"])
    summary = {(r["rel_type"], r["dir"]): r["total"] for r in kg.relation_summary(vid, view)}
    assert summary and all(v >= 1 for v in summary.values())
    (rel, d), total = max(summary.items(), key=lambda kv: kv[1])
    first = kg.expand(vid, view, groups=[(rel, d)], limit=1)
    assert len([e for e in first["edges"] if e["rel_type"] == rel]) == 1
    if total > 1:
        m = first["more"][0]
        assert (m["rel_type"], m["dir"], m["remaining"], m["offset"]) == (rel, d, total - 1, 1)
        stub = kg.more_stub(view, m)
        assert kg.parse_stub(stub["node"]["id"]) == {"parent": view, "rel_type": rel, "dir": d, "offset": 1}
        nxt = kg.expand(vid, view, groups=[(rel, d)], limit=50, offsets={f"{rel}|{d}": 1})
        got = {e["id"] for e in nxt["edges"]} | {e["id"] for e in first["edges"]}
        assert len(got) == total and not nxt["more"]


def test_primary_groups_skip_fan_out(data_db):
    g = data_db["graph"]
    vid = str(g["version_id"])
    page = str(g["pages"][1])
    groups = kg.primary_groups(vid, "page", page)
    assert ("ON_PAGE", "in") not in groups and ("REGION_OF_PAGE", "in") in groups
    card = kg.node_card(vid, "page", page)
    assert card["group"] == "Page" and card["relations"]
    assert any(r["rel_type"] == "ON_PAGE" for r in card["relations"])  # still offered in the side panel


def test_node_card_view_and_elements(data_db):
    g = data_db["graph"]
    vid, view = str(g["version_id"]), str(g["regions"]["section_aa"])
    card = kg.node_card(vid, "region", view)
    assert card["group"] == "View" and card["fields"]["label"] == "SECTION A-A" and card["page_number"] == 1
    res = kg.expand(vid, view, limit=5)
    nodes = {n["id"]: n for n in res["nodes"]}
    nodes[view] = card
    els = kg.to_elements(nodes, {e["id"]: e for e in res["edges"]})
    assert els["nodes"] and all(e["data"]["source"] in nodes and e["data"]["target"] in nodes for e in els["edges"])
    assert {e["data"]["tier"] for e in els["edges"]} <= {"EXTRACTED", "INFERRED", "AMBIGUOUS", "MORE"}
    assert all(n["data"]["group"] and n["data"]["name"] for n in els["nodes"])
    dangling = kg.to_elements({view: card}, {e["id"]: e for e in res["edges"]})
    assert dangling["edges"] == []


def test_tidy_edges_dedupes_pairs_and_shortcuts():
    e = [
        {"id": "1", "source": "sheet", "target": "view", "rel_type": "HAS_VIEW", "origin": "stored"},
        {"id": "2", "source": "view", "target": "sheet", "rel_type": "CHILD_REGION_OF", "origin": "structural"},
        {"id": "3", "source": "sheet", "target": "page", "rel_type": "REGION_OF_PAGE", "origin": "structural"},
        {"id": "4", "source": "view", "target": "page", "rel_type": "REGION_OF_PAGE", "origin": "structural"},
        {"id": "5", "source": "view", "target": "detail", "rel_type": "REFERENCES_VIEW", "origin": "stored"},
    ]
    kept = {x["id"] for x in kg.tidy_edges(e)}
    assert kept == {"1", "3", "5"}  # mirror CHILD_REGION_OF and the view->page shortcut are not drawn
