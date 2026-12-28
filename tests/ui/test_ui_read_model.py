from __future__ import annotations

from eidos.ui_data import graph, read


def test_versions_and_counts(data_db):
    vs = read.list_versions()
    # newest first: the multi-view sheet version (graph tests) was created after the main synthetic pack
    assert [v["version_id"] for v in vs] == [data_db["graph"]["version_id"], data_db["version_id"]]
    v = vs[1]
    assert v["n_pages"] == 4 and v["page_offset"] == 1000 and v["profile_key"] == "generic"
    c = read.version_counts(data_db["version_id"])
    assert c["pages"] == 4 and c["rendered"] == 4
    assert c["toc_documents"] == 4 and c["toc_sections"] == 2
    assert c["objects"] == 5 and c["tables"] == 1 and c["entities"] == 3 and c["relationships"] == 2
    assert c["references"] == 2
    fam = {r["page_family"]: r["pages"] for r in read.page_family_counts(data_db["version_id"])}
    assert fam == {"drawing": 2, "datasheet": 2}


def test_job_counts_use_latest_attempt(data_db):
    jc = {(r["stage"], r["status"]): r["n"] for r in read.job_counts(data_db["version_id"])}
    assert jc[("docling_extract", "done")] == 3  # page 2 retried successfully
    assert jc[("docling_extract", "failed")] == 1
    fj = read.failed_jobs(data_db["version_id"])
    assert [j["page_number"] for j in fj] == [3]
    assert "docling HTTP 500" in fj[0]["error_details"]["error"]


def test_toc_tree_order_and_sections(data_db):
    df = read.toc_nodes(data_db["version_id"])
    assert list(df["node_type"])[:3] == ["pack", "section", "document"]
    docs = df[df["node_type"] == "document"]
    assert list(docs["section_title"]) == ["Process", "Process", "Process", "Civil"]
    assert list(docs["doc_number"])[:2] == ["B224-020-81-41-34213", "B224-020-81-41-DS-8210"]
    mix = read.toc_family_mix(data_db["version_id"])
    assert mix[data_db["doc_a"]] == {"drawing": 2}
    issues = read.toc_issues(data_db["version_id"])
    assert data_db["doc_b"] in {n["node_id"] for n in issues}
    # in-file document without a page range is an issue too
    assert "7-75-0097" in {n["doc_number"] for n in issues}
    assert "6-52-0014" not in {n["doc_number"] for n in issues}  # not in this file -> not an issue


def test_empty_toc_frame_has_columns(empty_db):
    import uuid

    df = read.toc_nodes(str(uuid.uuid4()))
    assert df.empty and "node_type" in df.columns and "section_title" in df.columns


def test_pages_and_pack_jump(data_db):
    vid = data_db["version_id"]
    bounds = read.page_bounds(vid)
    assert (bounds["first"], bounds["last"], bounds["pack_first"]) == (1, 4, 1001)
    assert read.page(vid, 2)["page_id"] == data_db["page2"]
    assert read.page_number_for_pack_page(vid, 1003) == 3
    assert read.page_number_for_pack_page(vid, 1099) == 99  # falls back to offset arithmetic
    assert [p["page_number"] for p in read.list_pages(vid, 1, 2)] == [2, 3]
    assert "P-101" in read.page_full_text(data_db["page1"])


def test_page_information(data_db):
    objs = read.page_objects(data_db["page1"])
    assert len(objs) == 4
    assert objs[0]["object_type"] == "page_stamp" and objs[0]["is_boilerplate"]  # sorted top->bottom
    regs = read.page_regions(data_db["page1"])
    assert {r["region_type"] for r in regs} == {"title_block", "page_stamp", "diagram"}
    det = read.object_detail(data_db["obj_pump"])
    assert det["page_number"] == 1 and len(det["evidence"]) == 1
    assert det["entities"][0]["canonical_name"] == "P-101"


def test_tables_to_frame(data_db):
    tables = read.page_tables(data_db["page2"])
    assert len(tables) == 1
    df = tables[0]["frame"]
    assert list(df.columns) == ["Nozzle", "Size [mm]", "Service"]
    assert df.iloc[1].tolist() == ["N2", "100", "OUTLET"]
    assert tables[0]["units"] == {"Size [mm]": "mm"}


def test_cells_to_frame_header_cells_fallback():
    cells = [
        {"row_index": 0, "column_index": 0, "cell_type": "header", "value_raw": "Tag", "header_path": []},
        {"row_index": 0, "column_index": 1, "cell_type": "header", "value_raw": "Tag", "header_path": []},
        {"row_index": 1, "column_index": 0, "cell_type": "data", "value_raw": "P-1", "header_path": []},
        {"row_index": 1, "column_index": 1, "cell_type": "data", "value_raw": None, "value_normalized": "x",
         "header_path": []},
    ]
    df, units = read.cells_to_frame(cells)
    assert len(set(df.columns)) == 2 and df.iloc[0].tolist() == ["P-1", "x"] and units == {}


def test_entities_relationships_references(data_db):
    vid = data_db["version_id"]
    ents = read.page_entities(data_db["page1"])
    assert {e["canonical_name"] for e in ents} == {"P-101", "V-201"}
    rels = read.page_relationships(data_db["page1"])
    assert {r["relationship_type"] for r in rels} == {"CONNECTED_TO", "PART_OF"}
    conn = next(r for r in rels if r["relationship_type"] == "CONNECTED_TO")
    assert conn["evidence"][0]["page_number"] == 1
    refs = read.page_references(data_db["page1"])
    resolved = next(r for r in refs if r["resolution_status"] == "resolved")
    assert resolved["target_start_page"] == 3 and resolved["target_doc_number"].endswith("DS-8210")
    assert read.incoming_references(data_db["doc_b"])[0]["page_number"] == 1
    assert [e["canonical_name"] for e in read.entities(vid, entity_type=["valve"])] == ["V-201"]
    assert [e["canonical_name"] for e in read.entities(vid, search="p-10")] == ["P-101"]
    assert read.entities(vid, resolution=["resolved"])[0]["entity_id"] == data_db["ent_pump"]
    f = read.entity_facets(vid)
    assert f["relationship_type"] == ["CONNECTED_TO", "PART_OF"]
    occ = read.entity_occurrences(data_db["ent_pump"])
    assert occ[0]["page_number"] == 1 and occ[0]["doc_number"] == "B224-020-81-41-34213"


def test_neighbourhood_depth_and_dot(data_db):
    nb1 = graph.neighbourhood(data_db["ent_pump"], depth=1)
    assert set(nb1["nodes"]) == {data_db["ent_pump"], data_db["ent_valve"]}
    nb2 = graph.neighbourhood(data_db["ent_pump"], depth=2)
    assert data_db["ent_line"] in nb2["nodes"] and len(nb2["edges"]) == 2
    nbf = graph.neighbourhood(data_db["ent_pump"], depth=2, rel_types=["PART_OF"])
    assert nbf["edges"] == []
    capped = graph.neighbourhood(data_db["ent_pump"], depth=2, max_nodes=2)
    assert capped["truncated"] and len(capped["nodes"]) == 2
    dot = graph.to_dot(nb2)
    assert dot.startswith("digraph") and "CONNECTED_TO" in dot and '6\\"-FL-1001' in dot


def test_coverage_and_stage_counts(data_db):
    cov = read.coverage(data_db["version_id"])
    assert cov == {"pages": 4, "rendered": 4, "classified": 4, "in_toc_document": 4, "scanned": 0,
                   "with_information": 2}
    sc = {(r["stage"], r["status"]): r["pages"] for r in read.page_stage_status_counts(data_db["version_id"])}
    assert sc[("docling_extract", "failed")] == 1 and sc[("render", "done")] == 4


def test_query_logs_and_admin_reads(data_db):
    logs = read.query_logs(data_db["version_id"])
    assert logs[0]["plan"]["intent"] == "lookup"
    assert {p["provider_key"] for p in read.providers()} >= {"default_vlm", "docling"}
    assert any(p["profile_key"] == "generic" for p in read.profiles())
    assert any(r["ruleset_key"] == "ui_test_rules" for r in read.rulesets())
    assert any(t["taxonomy"] == "page_family" for t in read.taxonomies())
    assert any(p["prompt_key"] == "ui_test_prompt" for p in read.prompts())
    assert read.config_audit(10)
    assert read.db_ok() == (True, "")
