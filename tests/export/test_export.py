"""`eidos export`: required outputs exist, every JSONL line validates against its JSON Schema, edge endpoints exist
as nodes, the export is byte-for-byte deterministic, the Cypher script is idempotent, the CLI works."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eidos.export import export_version, schemas

FILES = ["document_manifest.json", "toc_hierarchy.json", "page_manifest.jsonl", "extraction_records.jsonl",
         "nodes.jsonl", "edges.jsonl", "evidence_ledger.jsonl", "coverage_report.json",
         "graph_validation_report.json", "review_queue.jsonl", "graph.cypher"]


def _jsonl(p: Path) -> list[dict]:
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


@pytest.fixture(scope="module")
def exported(gv, tmp_path_factory):
    out = tmp_path_factory.mktemp("export_a")
    res = export_version(gv["version_id"], out, cypher=True)
    return out, res


def test_schema_files_are_valid_json_schemas():
    for name in set(schemas.FILE_SCHEMAS.values()):
        assert schemas.validator(name) is not None


def test_files_exist_and_every_line_validates(exported):
    out, res = exported
    for f in FILES:
        assert (out / f).exists() and (out / f).stat().st_size > 0, f
    for fname, sname in schemas.FILE_SCHEMAS.items():
        rows = _jsonl(out / fname)
        assert rows, fname
        for i, rec in enumerate(rows):
            assert not schemas.errors(sname, rec), (fname, i, schemas.errors(sname, rec))
    assert res["schema_errors"] == 0
    rep = json.loads((out / "graph_validation_report.json").read_text())
    assert rep["ok"], rep
    assert all(v["errors"] == 0 for v in rep["schema_errors"].values())


def test_edge_endpoints_exist_in_nodes(exported, gv):
    out, _ = exported
    nodes = _jsonl(out / "nodes.jsonl")
    ids = {n["id"] for n in nodes}
    kinds = {n["kind"] for n in nodes}
    assert {"document_version", "toc_node", "page", "region", "object", "table", "table_group", "row", "cell",
            "entity", "coverage", "review"} <= kinds
    edges = _jsonl(out / "edges.jsonl")
    assert len({e["relationship_id"] for e in edges}) == len(edges)
    missing = [e for e in edges if e["source_node_id"] not in ids or e["target_node_id"] not in ids]
    assert not missing, missing[:3]
    by_type: dict[str, list] = {}
    for e in edges:
        by_type.setdefault(e["relationship_type"], []).append(e)
    assert {"IN_VIEW", "REFERENCES_VIEW", "SECTION_CUT_IN", "DEPICTED_IN", "SPECIFIED_BY", "CONTINUES_ON",
            "FRAGMENT_OF_TABLE", "CHILD_REGION_OF", "MENTIONED_IN", "PAGE_OF_DOCUMENT"} <= set(by_type)
    assert len(by_type["FRAGMENT_OF_TABLE"]) == 2 and all(e["origin"] == "structural"
                                                          for e in by_type["FRAGMENT_OF_TABLE"])
    rv = by_type["REFERENCES_VIEW"][0]
    assert (rv["status"], rv["tier"], rv["method"]) == ("candidate", "INFERRED", "vlm")
    assert rv["evidence_refs"] and rv["origin"] == "stored"
    ledger = {x["evidence_id"]: x for x in _jsonl(out / "evidence_ledger.jsonl")}
    assert all(r in ledger for r in rv["evidence_refs"])
    assert ledger[rv["evidence_refs"][0]]["target"] == {"kind": "edge", "id": rv["relationship_id"]}
    assert {x["ledger"] for x in ledger.values()} >= {"object_evidence", "graph_edge_evidence"}


def test_content_of_manifests_and_reports(exported, gv):
    out, _ = exported
    man = json.loads((out / "document_manifest.json").read_text())
    assert man["page_count"] == 5 and man["version"]["page_offset"] == 500
    assert man["printed_labels"]["first"] == {"page": 1, "label": "Sheet 1 of 3"}
    assert man["printed_labels"]["last"]["label"] == "Page 2 of 2"
    assert man["files"]["nodes.jsonl"]["records"] > 20 and man["files"]["graph.cypher"]["relationships"] > 0
    pages = _jsonl(out / "page_manifest.jsonl")
    assert [p["page_index"] for p in pages] == [1, 2, 3, 4, 5]
    assert [p["coverage_state"] for p in pages] == ["partial", "complete", "complete", "failed", "complete"]
    assert pages[0]["pack_page_number"] == 501 and pages[0]["printed_label"] == "Sheet 1 of 3"
    assert {s["role"] for s in pages[1]["sections"]} == {"primary", "ancestor", "nested"}
    toc = json.loads((out / "toc_hierarchy.json").read_text())
    by_id = {n["id"]: n for n in toc["nodes"]}
    sub = by_id[str(gv["nodes"]["sub"])]
    assert sub["parent_id"] == str(gv["nodes"]["dwg"]) and sub["page_sections"]["nested"] == 1
    assert by_id[str(gv["nodes"]["dwg"])]["page_sections"]["primary"] == 3
    assert sub["title"] == "Sheet 2 details" and sub["span"]["status"] == "resolved"
    recs = {r["object_id"]: r for r in _jsonl(out / "extraction_records.jsonl")}
    tag = recs[str(gv["objects"]["tag"])]
    assert tag["raw_text"].startswith("P-101A") and tag["bbox_normalized"] and tag["source_ref"] == "#/synth/tag"
    assert recs[str(gv["objects"]["residual"])]["status"] == "needs_review"
    cov = json.loads((out / "coverage_report.json").read_text())
    assert cov["rollup_stage"] == "coverage" and cov["page_states"]["failed"] == 1
    assert cov["page_states"]["partial"] == 1 and cov["pages_without_coverage"]["count"] == 0
    wc = cov["metrics"]["coverage"]["word_coverage"]
    assert wc["count"] == 5 and sum(wc["histogram"]) == 5 and wc["min"] == pytest.approx(0.3)
    assert [x["page"] for x in cov["low_coverage"]["pages"]] == [4, 1]
    assert cov["review"]["open_by_issue"] == {"edge_applies_to": 1, "low_coverage": 1}
    review = _jsonl(out / "review_queue.jsonl")
    assert [r["issue_type"] for r in review] == ["low_coverage", "edge_applies_to"]  # high severity first
    assert review[1]["target_kind"] == "edge" and review[1]["target_id"] == str(gv["edges"]["note3_applies"])


def test_export_is_deterministic(exported, gv, tmp_path):
    out, _ = exported
    export_version(gv["version_id"], tmp_path, cypher=True)
    for f in FILES:
        assert (out / f).read_bytes() == (tmp_path / f).read_bytes(), f


def test_without_structural_edges(gv, tmp_path):
    res = export_version(gv["version_id"], tmp_path, include_structural=False)
    edges = _jsonl(tmp_path / "edges.jsonl")
    assert edges and all(e["origin"] == "stored" for e in edges)
    assert not (tmp_path / "graph.cypher").exists() and res["include_structural"] is False


def test_cypher_is_idempotent_merge(exported):
    out, _ = exported
    cy = (out / "graph.cypher").read_text()
    assert "CREATE CONSTRAINT region_id IF NOT EXISTS FOR (n:Region) REQUIRE n.id IS UNIQUE;" in cy
    body = [ln for ln in cy.splitlines() if ln and not ln.startswith("//")]
    assert all(ln.startswith(("CREATE CONSTRAINT", "MERGE (x:", "MATCH (a:")) for ln in body)
    assert any(":REFERENCES_VIEW {id:" in ln for ln in body)


def test_dangling_edge_is_reported(gv, tmp_path):
    """A stored edge whose endpoint row is gone shows up in the validation report (and fails `ok`)."""
    import uuid

    from sqlalchemy import text

    from eidos.db.session import session_scope

    ghost = uuid.uuid4()
    eid = uuid.uuid4()
    with session_scope() as s:
        s.execute(text("""INSERT INTO graph_edges (id, document_version_id, rel_type, src_kind, src_id, tgt_kind,
                          tgt_id, method, tier, confidence, status, stage, attributes, also_seen)
                          VALUES (:id, :v, 'IN_VIEW', 'object', :g, 'region', :r, 'deterministic', 'EXTRACTED', 1.0,
                                  'confirmed', 'ghost_stage', '{}', '[]')"""),
                  {"id": eid, "v": gv["version_id"], "g": ghost, "r": gv["regions"]["plan"]})
    try:
        export_version(gv["version_id"], tmp_path)
        rep = json.loads((tmp_path / "graph_validation_report.json").read_text())
        assert not rep["ok"] and rep["dangling_edges"]["by_end"] == {"src:object": 1}
        assert str(eid) in rep["dangling_edges"]["samples"]
    finally:
        with session_scope() as s:
            s.execute(text("DELETE FROM graph_edges WHERE id = :id"), {"id": eid})


def test_cli_export(gv, tmp_path):
    from typer.testing import CliRunner

    from eidos.cli import app

    r = CliRunner().invoke(app, ["export", str(gv["version_id"]), "--out", str(tmp_path), "--no-include-structural"])
    assert r.exit_code == 0, r.output
    out = json.loads(r.output[r.output.index("{"):])
    assert out["ok"] and out["files"]["page_manifest.jsonl"] == 5
    assert all(e["origin"] == "stored" for e in _jsonl(tmp_path / "edges.jsonl"))
