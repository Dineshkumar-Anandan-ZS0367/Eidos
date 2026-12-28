"""Agent B workers over a fake retriever and the evidence bundle: dedupe across queries / workers, query-id
tracking, applicable fields, identity classification (a sibling's evidence is wrong_item), commercial gating."""

from __future__ import annotations

from boq_synth import FakeRetriever, ev, row_of, worker_result

from eidos.copilot.boq_agent import evidence_bundle, query_plan, workers
from eidos.copilot.boq_agent.config import (
    AGENT_DEFAULTS,
    ELECTRICAL_QUERY_DEFAULTS,
    ELECTRICAL_SPEC_TOKENS,
    VALIDATION_DEFAULTS,
)


def _plan(row):
    return query_plan.plan_row(row, use_model=False, qcfg=ELECTRICAL_QUERY_DEFAULTS, acfg=AGENT_DEFAULTS)


def test_bundle_dedupes_and_tracks_queries(el):
    _wb, rows = el
    r = rows[row_of("3.1")]
    p = _plan(r)
    q1 = next(q.query_id for q in p.queries if q.category == "Q1")
    q3 = next(q.query_id for q in p.queries if q.category == "Q3")
    q4 = next(q.query_id for q in p.queries if q.category == "Q4")
    own = ev("HV cable schedule: 1C X 630 sq.mm 33 kV A2XFY XLPE cable, length 1200 m", value=1200, unit="m")
    sibling = ev("MV cable schedule: 3C X 240 sq.mm 6.6 kV A2XFY XLPE cable, length 800 m", value=800, unit="m")
    scope = ev("Scope: supply of XLPE cables including termination kits", page=4)
    res = [worker_result("table", [(q3, own), (q3, sibling)]),
           worker_result("semantic", [(q1, own), (q4, scope)]),
           worker_result("exact", [(q1, own)])]
    bundle, m = evidence_bundle.build(r, p, res, vcfg=VALIDATION_DEFAULTS, acfg=AGENT_DEFAULTS,
                                      patterns=ELECTRICAL_SPEC_TOKENS)
    assert m["raw_hits"] == 5 and m["unique"] == 3
    by = {b["extracted_text"][:6]: b for b in bundle}
    hv = by["HV cab"]
    assert hv["validation_status"] == "names_item"
    assert set(hv["retrieval_query_ids"]) == {q3, q1} and set(hv["workers"]) == {"table", "semantic", "exact"}
    assert set(hv["applicable_fields"]) == set(r.target_fields)    # Q1 serves every field
    assert by["MV cab"]["validation_status"] == "wrong_item"
    assert bundle[-1]["validation_status"] == "wrong_item"          # rejected evidence last
    assert by["Scope:"]["applicable_fields"] == ["scope_of_supply", "remarks"]
    assert hv["evidence_id"].startswith("ev_") and hv["source_revision"] == "R0" and hv["page_number"] == 1
    assert hv["applicable_boq_items"] == [r.boq_item_id]
    # stable ids
    again, _ = evidence_bundle.build(r, p, res, vcfg=VALIDATION_DEFAULTS, acfg=AGENT_DEFAULTS,
                                     patterns=ELECTRICAL_SPEC_TOKENS)
    assert [b["evidence_id"] for b in again] == [b["evidence_id"] for b in bundle]
    # usable evidence per field; commercial fields only take commercial sources
    assert [b["evidence_id"] for b in evidence_bundle.usable(bundle, "qty")] == [hv["evidence_id"]]
    assert evidence_bundle.usable(bundle, "unit_rate", commercial=True) == []
    assert len(evidence_bundle.evidence_items(bundle)) == 3


def test_bundle_merge_and_cap(el):
    _wb, rows = el
    r = rows[row_of("3.1")]
    p = _plan(r)
    q1 = p.queries[0].query_id
    items = [ev(f"XLPE cable 1C X 630 sq.mm 33 kV note {i}", page=i) for i in range(10)]
    b1, _ = evidence_bundle.build(r, p, [worker_result("semantic", [(q1, e) for e in items[:6]])],
                                  vcfg=VALIDATION_DEFAULTS, acfg=AGENT_DEFAULTS, patterns=ELECTRICAL_SPEC_TOKENS)
    b2, _ = evidence_bundle.build(r, p, [worker_result("table", [("x:Q3.1.1", e) for e in items[4:]])],
                                  vcfg=VALIDATION_DEFAULTS, acfg=AGENT_DEFAULTS, patterns=ELECTRICAL_SPEC_TOKENS)
    merged = evidence_bundle.merge(b1, b2, cap=20)
    assert len(merged) == 10
    both = [b for b in merged if set(b["workers"]) == {"semantic", "table"}]
    assert len(both) == 2 and all(len(b["retrieval_query_ids"]) == 2 for b in both)
    assert len(evidence_bundle.merge(b1, b2, cap=8)) == 8


def test_parent_worker_hits_are_parent_scope(el):
    _wb, rows = el
    r = rows[row_of("6.1")]
    p = _plan(r)
    q6 = next(q.query_id for q in p.queries if q.category == "Q6")
    e = ev("Cable glands shall be single compression nickel plated brass, as per specification", page=9)
    bundle, _ = evidence_bundle.build(r, p, [worker_result("parent", [(q6, e)], scope="parent")],
                                      vcfg=VALIDATION_DEFAULTS, acfg=AGENT_DEFAULTS, patterns=ELECTRICAL_SPEC_TOKENS)
    assert bundle[0]["validation_status"] in ("parent_scope", "partial")


def test_workers_run_queries_through_the_orchestrator(el):
    from eidos.copilot import graph

    _wb, rows = el
    r = rows[row_of("3.1")]
    p = _plan(r)
    corpus = [ev("HV cable schedule 1C X 630 sq.mm 33 kV A2XFY XLPE cable 1200 m", value=1200, unit="m"),
              ev("Earthing layout earth pit", page=3)]
    fake = FakeRetriever(corpus)
    graph.OVERRIDES["retrieve"] = fake
    graph.OVERRIDES["retrieve_visual"] = FakeRetriever([])
    by_worker = workers.tasks([q.model_dump() for q in p.queries])
    assert {"exact", "semantic", "table", "visual", "parent", "tag_ref", "commercial"} <= set(by_worker)
    out = workers.run_worker("table", by_worker["table"], r, ["00000000-0000-0000-0000-000000000007"],
                             acfg=AGENT_DEFAULTS, qcfg=ELECTRICAL_QUERY_DEFAULTS, use_cache=False)
    assert out.get("error") is None and out["skipped"] is None
    assert len(fake.calls) == len(by_worker["table"])
    assert out["items"] and all(i["worker"] == "table" for i in out["items"])
    assert {i["query_id"] for i in out["items"]} <= {q["query_id"] for q in by_worker["table"]}
    # no approved commercial source -> the commercial worker does not retrieve (absence recorded)
    com = workers.run_worker("commercial", by_worker["commercial"], r, ["00000000-0000-0000-0000-000000000007"],
                             acfg=AGENT_DEFAULTS, qcfg=ELECTRICAL_QUERY_DEFAULTS, commercial_vids=[])
    assert com["items"] == [] and "commercial source" in com["skipped"]
    # listed commercial source
    vids = workers.commercial_versions(["00000000-0000-0000-0000-000000000007", "00000000-0000-0000-0000-000000000009"],
                                       {"version_ids": ["00000000-0000-0000-0000-000000000009"]})
    assert vids == ["00000000-0000-0000-0000-000000000009"]
