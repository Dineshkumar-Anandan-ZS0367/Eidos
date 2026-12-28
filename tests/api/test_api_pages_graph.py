"""Page list / detail / PNG image + crop, and the graph wrappers (tests/export graph_synth version)."""

from __future__ import annotations

import io
from urllib.parse import parse_qs, urlparse

from PIL import Image

NODE_KEYS = {"id", "kind", "group", "name", "full_name", "detail", "page_number", "page_id", "bbox", "image_url",
             "crop_url"}
EDGE_KEYS = {"id", "source", "target", "rel_type", "tier", "status", "confidence", "origin", "family"}


def _png(r) -> Image.Image:
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/png"
    return Image.open(io.BytesIO(r.content))


# ---------------------------------------------------------------------------------------------- pages
def test_pages_list_and_detail(client, rendered):
    vid = rendered["version_id"]
    lst = client.get(f"/api/documents/{vid}/pages", params={"offset": 0, "limit": 60}).json()
    assert [p["page_number"] for p in lst] == [1, 2]
    assert set(lst[0]) == {"page_id", "page_number", "printed_label", "family", "toc_title", "thumb_url"}
    assert lst[0]["thumb_url"].startswith(f"/api/pages/{lst[0]['page_id']}/image")
    assert client.get(f"/api/documents/{vid}/pages", params={"offset": 1}).json()[0]["page_number"] == 2
    d = client.get(f"/api/pages/{lst[0]['page_id']}").json()
    assert d["version_id"] == vid and d["page_number"] == 1 and d["width"] and d["height"]
    assert d["toc_path"] == [] and d["regions"] == []
    assert client.get("/api/pages/00000000-0000-0000-0000-000000000000").status_code == 404


def test_page_image_and_crop(client, rendered):
    pid = rendered["pages"][0]["id"]
    big = _png(client.get(f"/api/pages/{pid}/image"))
    small = _png(client.get(f"/api/pages/{pid}/image", params={"max_side": 200}))
    assert max(small.size) <= 200 < max(big.size)
    r = client.get(f"/api/pages/{pid}/image", params={"max_side": 400})
    assert "max-age" in r.headers["cache-control"] and max(_png(r).size) <= 400
    crop = _png(client.get(f"/api/pages/{pid}/crop", params={"x0": .1, "y0": .2, "x1": .5, "y1": .4}))
    W, H = big.size  # the crop keeps the bbox aspect (+ padding)
    assert 0 < crop.size[0] <= 700 and crop.size[0] > crop.size[1] * (0.4 * W) / (0.2 * H) * 0.8
    assert client.get(f"/api/pages/{pid}/crop", params={"x0": .5, "y0": .2, "x1": .1, "y1": .4}).status_code == 422
    assert client.get(f"/api/pages/{pid}/crop", params={"x0": .1, "y0": .2, "x1": 1.5, "y1": .4}).status_code == 422


def test_page_image_placeholder(client, graph_version):
    pid = str(graph_version["pages"][2])  # no render and no source PDF
    r = client.get(f"/api/pages/{pid}/image")
    assert r.headers.get("x-eidos-placeholder") == "1" and _png(r)
    assert client.get(f"/api/pages/{pid}/crop", params={"x0": 0, "y0": 0, "x1": .5, "y1": .5}).status_code == 404


def test_graph_page_detail_regions(client, graph_version):
    d = client.get(f"/api/pages/{graph_version['pages'][1]}").json()
    assert [t["title"] for t in d["toc_path"]] == ["SYNTH PACK", "DRAWINGS", "GENERAL ARRANGEMENT"]
    assert d["printed_label"] == "Sheet 1 of 3"
    labels = {r["label"]: r for r in d["regions"]}
    assert labels["PLAN"]["parent_id"] == str(graph_version["regions"]["sheet"])
    assert labels["PLAN"]["bbox"] == {"x0": .05, "y0": .05, "x1": .4, "y1": .5}


# ---------------------------------------------------------------------------------------------- graph
def test_graph_start_and_families(client, graph_version):
    vid = str(graph_version["version_id"])
    d = client.get(f"/api/graph/{vid}/start").json()
    assert set(d) == {"nodes", "edges", "more"}
    names = {n["name"] for n in d["nodes"]}
    assert "SYNTH PACK" in names and "DRAWINGS" in names
    assert all(set(n) >= NODE_KEYS for n in d["nodes"]) and all(set(e) == EDGE_KEYS for e in d["edges"])
    fams = client.get("/api/graph/families").json()
    assert isinstance(fams, dict) and any("IN_VIEW" in v for v in fams.values())


def test_graph_search(client, graph_version):
    vid = str(graph_version["version_id"])
    hits = client.get(f"/api/graph/{vid}/search", params={"q": "P-101A"}).json()
    assert hits and set(hits[0]) == {"kind", "id", "label", "detail", "page_number"}
    assert any(h["kind"] == "entity" and h["id"] == str(graph_version["entity"]) for h in hits)
    assert client.get(f"/api/graph/{vid}/search", params={"q": ""}).json() == []


def test_graph_expand_primary_and_group_offset(client, graph_version):
    vid = str(graph_version["version_id"])
    sect = str(graph_version["regions"]["section_aa"])
    d = client.post(f"/api/graph/{vid}/expand", json={"node_id": sect, "kind": "region", "mode": "primary"}).json()
    rels = {e["rel_type"] for e in d["edges"]}
    assert {"IN_VIEW", "REFERENCES_VIEW", "APPLIES_TO"} <= rels
    on_canvas = {n["id"] for n in d["nodes"]}
    assert str(graph_version["objects"]["nozzle"]) in on_canvas
    nozzle = next(n for n in d["nodes"] if n["id"] == str(graph_version["objects"]["nozzle"]))
    assert nozzle["crop_url"].startswith(f"/api/pages/{graph_version['pages'][1]}/crop?")
    # a group, one row per page: the first page leaves a "more" entry, offset 1 returns the next row
    page1 = str(graph_version["pages"][1])
    g = {"node_id": page1, "kind": "page", "mode": "group", "rel_type": "ON_PAGE", "dir": "in", "limit": 1}
    first = client.post(f"/api/graph/{vid}/expand", json=g).json()
    assert len(first["nodes"]) == 1 and first["more"]
    m = first["more"][0]
    assert m["rel_type"] == "ON_PAGE" and m["dir"] == "in" and m["offset"] == 1 and m["remaining"] >= 1
    assert set(m) == {"rel_type", "dir", "remaining", "offset", "other_kind"}
    second = client.post(f"/api/graph/{vid}/expand", json={**g, "offset": 1}).json()
    assert len(second["nodes"]) == 1 and second["nodes"][0]["id"] != first["nodes"][0]["id"]
    assert second["more"][0]["offset"] == 2
    bad = client.post(f"/api/graph/{vid}/expand", json={**g, "rel_type": None})
    assert bad.status_code == 422


def test_graph_node_card(client, graph_version):
    vid = str(graph_version["version_id"])
    oid = str(graph_version["objects"]["tag"])
    c = client.get(f"/api/graph/{vid}/node/object/{oid}").json()
    assert c["id"] == oid and c["fields"]["object_type"] == "tag" and c["relations"]
    assert c["page_id"] == str(graph_version["pages"][1]) and "image_uri" not in c
    assert c["image_url"] == f"/api/pages/{c['page_id']}/image"
    q = parse_qs(urlparse(c["crop_url"]).query)
    assert float(q["x0"][0]) == 0.1 and float(q["y1"][0]) == 0.13
    assert client.get(c["crop_url"]).status_code == 200  # the crop really renders
    assert client.get(f"/api/graph/{vid}/node/bogus/{oid}").status_code == 422


def test_graph_edge_detail(client, graph_version):
    eid = str(graph_version["edges"]["callout_to_section"])
    d = client.get(f"/api/graph/edge/{eid}").json()
    assert d["rel_type"] == "REFERENCES_VIEW" and d["src"]["kind"] == "object"
    ev = d["evidence"][0]
    assert ev["crop_url"] and ev["image_url"] and "image_uri" not in ev
    assert client.get(ev["crop_url"]).status_code == 200
    assert client.get("/api/graph/edge/00000000-0000-0000-0000-000000000000").status_code == 404
