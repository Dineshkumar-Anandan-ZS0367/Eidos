"""Knowledge base: concepts with sources, conflicts, candidate references across versions, CLI."""

from __future__ import annotations

import json

import typer
from sqlalchemy import select
from typer.testing import CliRunner

from eidos.db.models import DocumentVersion, KbConcept, KbSource
from eidos.db.session import session_scope
from eidos.kb.lookup import kb_lookup
from eidos.pipeline.runner import run_pipeline
from eidos.pipeline.stages import StageContext


def build_kb(vid, **options):
    from eidos.kb.stage import run

    return run(StageContext(vid, "kb_build", options=options))


def concepts(vid) -> dict:
    with session_scope() as s:
        out = {(c.kind, c.normalized_label): (c.id, c.status) for c in
               s.scalars(select(KbConcept).where(KbConcept.scope_id == vid))}
        return out


def test_entry_resolves_to_source_page_and_bbox(synth):
    ids = synth("kb")
    vid = ids["version_id"]
    res = build_kb(vid)
    assert res.ok and res.counts["concepts"] >= 4
    got = kb_lookup("FT", [vid])
    assert got and got[0]["concept"] == "FT" and got[0]["kind"] == "legend_symbol"
    assert got[0]["candidate_reference"] is False and got[0]["status"] == "candidate"
    d = got[0]["definitions"][0]
    assert d["text"] == "FLOW TRANSMITTER" and d["exact_text"] == "FT - FLOW TRANSMITTER"
    assert d["source"]["page_number"] == 1 and d["source"]["object_id"] == str(ids["objects"]["leg_ft"])
    assert d["source"]["bbox"] == {"x0": 0.7, "y0": 0.1, "x1": 0.9, "y1": 0.12}
    app = got[0]["applicability"]
    assert app["document_version_id"] == str(vid) and app["revision"] == "B" and app["doc_number"] == "DWG-PID-001"
    # lookup by definition text and by abbreviation; same meaning twice is not a conflict
    assert kb_lookup("flow transmitter", [vid])[0]["concept"] == "FT"
    psv = kb_lookup("psv", [vid])[0]
    assert psv["kind"] == "abbreviation" and psv["status"] == "candidate" and len(psv["definitions"]) == 2
    # legend table rows
    cbl = kb_lookup("CBL", [vid])[0]
    assert cbl["kind"] == "legend_symbol" and cbl["definitions"][0]["text"] == "CABLE TAG"
    assert cbl["definitions"][0]["source"]["page_number"] == 2


def test_planted_conflict_is_surfaced_not_merged(synth):
    ids = synth("conflict")
    vid = ids["version_id"]
    build_kb(vid)
    lt = kb_lookup("LT", [vid])[0]
    assert lt["status"] == "conflicting"
    assert sorted(d["text"] for d in lt["definitions"]) == ["LEVEL TRANSMITTER", "LIGHTING TRANSFORMER"]
    assert {d["source"]["page_number"] for d in lt["definitions"]} == {1, 2}


def test_other_version_only_candidate_reference(synth):
    a = synth("va")["version_id"]
    b = synth("vb", legend_variant="FT - FIRE TRUCK ACCESS")["version_id"]
    build_kb(a)
    build_kb(b)
    only_a = kb_lookup("FT", [a])
    assert len(only_a) == 1 and only_a[0]["candidate_reference"] is False
    both = kb_lookup("FT", [a], include_other_versions=True)
    mine = [e for e in both if e["scope_id"] == str(a)]
    others = [e for e in both if e["scope_id"] != str(a)]
    assert mine and both[0]["scope_id"] == str(a)  # own version first
    other_b = [e for e in others if e["scope_id"] == str(b)]
    assert other_b and all(e["candidate_reference"] for e in others)
    assert other_b[0]["applicability"]["document_version_id"] == str(b)
    assert other_b[0]["definitions"][0]["text"] == "FIRE TRUCK ACCESS"
    # a version's own conflict detection never mixes versions
    assert kb_lookup("FT", [b])[0]["status"] == "candidate"


def test_kb_rerun_idempotent_background_and_domains(synth, inactive_classifier):
    ids = synth("kbidem")
    vid = ids["version_id"]
    run_pipeline(vid, stages=["domain_classify", "kb_build"])
    first = concepts(vid)
    with session_scope() as s:
        n_src = len(list(s.scalars(select(KbSource.id).where(KbSource.document_version_id == vid))))
    run_pipeline(vid, stages=["kb_build"])
    assert concepts(vid) == first
    with session_scope() as s:
        assert len(list(s.scalars(select(KbSource.id).where(KbSource.document_version_id == vid)))) == n_src
        assert s.get(DocumentVersion, vid).status == "ready"
    ft = kb_lookup("FT", [vid])[0]
    assert ft["domains"] == ["instrumentation", "piping"]  # inherited from page 1 via domain lookup


def test_kb_disabled(synth):
    vid = synth("kboff")["version_id"]
    res = build_kb(vid, kb={"enabled": False})
    assert res.counts.get("skipped") == 1 and concepts(vid) == {}


def test_cli_kb_list_and_domain_status(synth, inactive_classifier):
    from eidos.domain import commands as dcmd
    from eidos.kb import commands as kcmd

    ids = synth("cli")
    vid = str(ids["version_id"])
    run_pipeline(ids["version_id"], stages=["domain_classify", "kb_build"])
    app = typer.Typer()
    dcmd.register(app)
    kcmd.register(app)
    r = CliRunner().invoke(app, ["kb-list", vid, "--conflicts", "--json"])
    assert r.exit_code == 0, r.output
    out = json.loads(r.output)
    assert [x["label"] for x in out] == ["LT"]
    r = CliRunner().invoke(app, ["domain-status", vid, "--json"])
    assert r.exit_code == 0, r.output
    st = json.loads(r.output)
    assert st["by_domain"]["electrical"] >= 2 and st["by_status"]["multi_domain"] >= 4
    r = CliRunner().invoke(app, ["kb-lookup", "FT", "--version", vid])
    assert r.exit_code == 0 and "FLOW TRANSMITTER" in r.output
