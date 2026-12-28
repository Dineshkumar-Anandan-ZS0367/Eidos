"""Adjudication (attribute rejection, same-row dedupe, handle-constrained candidates, conflicts, missing != zero,
LLM fallback) and targeted VLM investigation (bounded calls, inferred evidence, policy gating)."""

from __future__ import annotations

import uuid

import pytest

from eidos.copilot import planner
from eidos.copilot.adjudication import DEFAULTS as ADJ
from eidos.copilot.adjudication import adjudicate, adjudicate_detailed, match_attribute
from eidos.copilot.contracts import AdjudicationResult, EvidenceItem
from eidos.copilot.investigate import investigate, investigate_detailed
from eidos.copilot.retrieval import retrieve_detailed

PNG = b"\x89PNG\r\n\x1a\nfake"


def ev(text, *, kind="row", row_data=None, method="lexical", score=0.5, row_id=None, page=None, region=None,
       doc="ISO-7001", title=None, loc=None):
    rid = row_id or str(uuid.uuid4())
    meta = {"title": title or "BILL OF MATERIAL"}
    if kind == "row":
        meta["table_row_id"] = rid
    if row_data:
        meta["row_data"] = row_data
    return EvidenceItem(ref_kind=kind, ref_id=rid, document_version_id=str(uuid.uuid4()), doc_number=doc,
                        page_id=page or str(uuid.uuid4()), page_number=6, region_id=region,
                        bbox={"x0": .1, "y0": .1, "x1": .5, "y1": .3}, source_type="table_row", source_text=text,
                        retrieval_method=method, score=score,
                        extracted={"meta": meta, **({"location": loc} if loc else {})})


def piping_req(req_factory):
    return req_factory(description_raw="ELBOW 90 LR BW", unit_raw="Nos", discipline="piping",
                       attributes={"pipe_class": "A1A", "size_inch": "2", "rating": "150"},
                       dimension={"kind": "revision", "label": "R0"})


def _plan(req):
    return planner.deterministic_plan(req, planner.DEFAULTS, plan_key="t")


# ---------------------------------------------------------------------------------------------- pre-pass
def test_attribute_matchers():
    assert match_attribute("size_inch", "2", 'ELBOW 2" 150#', ADJ)[0] == "match"
    assert match_attribute("size_inch", "2", "ELBOW DN 50 150#", ADJ)[0] == "match"  # inch <-> mm equivalent
    assert match_attribute("size_inch", "2", 'ELBOW 3" 150#', ADJ)[0] == "mismatch"
    assert match_attribute("size_inch", "20", "PIPE 450 MM", ADJ)[0] == "mismatch"  # the 20" vs 450 mm case
    assert match_attribute("size_inch", "1 1/2", 'TEE 1 1/2" ', ADJ)[0] == "match"
    assert match_attribute("rating", "150", "CLASS 300 FLANGE", ADJ)[0] == "mismatch"
    assert match_attribute("rating", "150", "FLANGE", ADJ)[0] == "absent"
    assert match_attribute("pipe_class", "A1A", "SPEC A1A ELBOW", ADJ)[0] == "match"
    assert match_attribute("pipe_class", "A1A", "SPEC B1A ELBOW", ADJ)[0] == "absent"


def test_attribute_mismatch_rejection_piping(db, req_factory, fake_chat):
    req = piping_req(req_factory)
    good = ev('ELBOW 90 LR BW, CLASS A1A; SIZE: 2"; RATING: 150#; QTY: 4')
    wrong_size = ev('ELBOW 90 LR BW, CLASS A1A; SIZE: 3"; RATING: 150#; QTY: 6')
    wrong_class = ev('ELBOW 90 LR BW, CLASS B1A; SIZE: 2"; RATING: 300#; QTY: 2')
    no_rating = ev("ELBOW 90 LR BW, CLASS A1A; SIZE: 2\"; QTY: 9")
    page = ev("ISOMETRIC FOR CRUDE LINE", kind="page")  # context: kept unless it contradicts
    client = fake_chat([{"candidates": [{"value": 4, "unit": "Nos", "evidence_handles": ["E1"], "basis": "direct"}],
                         "insufficient": False}])
    adj = adjudicate_detailed(req, _plan(req), [good, wrong_size, wrong_class, no_rating, page], client=client)
    rej = {i.ref_id: i.extracted["rejection_reasons"] for i in adj.rejected}
    assert set(rej) == {wrong_size.ref_id, wrong_class.ref_id, no_rating.ref_id}
    assert any("size_inch" in r and "mismatch" in r for r in rej[wrong_size.ref_id])
    assert any("pipe_class" in r for r in rej[wrong_class.ref_id]) and any("rating" in r for r in rej[wrong_class.ref_id])
    assert any("attribute_absent" in r for r in rej[no_rating.ref_id])
    assert all(i.role == "rejected" for i in adj.rejected)
    assert [i.ref_id for i in adj.handles.values()] == [good.ref_id, page.ref_id]
    # only admissible evidence reaches the model
    prompt = client.calls[0]["messages"][1]["content"]
    assert 'SIZE: 3"' not in prompt and "B1A" not in prompt
    res = adj.result
    assert not res.insufficient and res.candidates[0]["value"] == 4
    assert res.candidates[0]["basis"] == "direct_extraction"
    assert res.candidates[0]["evidence"][0]["ref_id"] == good.ref_id


def test_same_row_dedupe_one_handle(db, req_factory, fake_chat):
    req = req_factory(description_raw="PVC door", unit_raw="Nos")
    rid = str(uuid.uuid4())
    a = ev("PVC DOOR; QTY: 12", row_id=rid, method="lexical", score=0.4)
    b = ev("PVC DOOR; QTY: 12", row_id=rid, method="visual", score=0.6)
    c = ev("PVC DOOR; QTY: 12", row_id=rid, method="graph", score=0.1)
    client = fake_chat([{"candidates": [{"value": 24, "evidence_handles": ["E1", "E2"], "basis": "aggregated",
                                         "components": [{"value": 12, "handle": "E1"}, {"value": 12, "handle": "E1"}]}],
                         "insufficient": False}])
    adj = adjudicate_detailed(req, _plan(req), [a, b, c], client=client)
    assert len(adj.handles) == 1 and set(adj.handles["E1"].retrieval_method.split("+")) == {"visual", "lexical",
                                                                                              "graph"}
    assert len(adj.duplicates["E1"]) == 2
    # the model cannot double count: E2 does not exist and E1 twice is rejected
    assert adj.result.insufficient and not adj.result.candidates
    assert adj.rejected_candidates[0]["reason"] == "unknown_or_missing_handle"


def test_candidate_validation(db, req_factory, fake_chat):
    req = req_factory(description_raw="PVC door", unit_raw="Nos")
    e1, e2, e3 = ev("PVC DOOR D1; QTY: 12"), ev("PVC DOOR D3; QTY: 5"), ev("PVC DOOR D9; QTY: -")
    reply = {"candidates": [
        {"value": 12, "unit": "Nos", "evidence_handles": ["E7"], "basis": "direct"},  # unknown handle
        {"value": None, "evidence_handles": ["E1"], "basis": "direct"},  # no value
        {"value": 0, "evidence_handles": ["E1"], "basis": "direct"},  # zero not stated
        {"value": 99, "evidence_handles": ["E1"], "basis": "direct"},  # not in the cited evidence
        {"value": 12, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct"},  # wrong dimension
        {"value": 17, "unit": "Nos", "evidence_handles": ["E1", "E2"], "basis": "aggregated",
         "components": [{"value": 12, "handle": "E1"}, {"value": 5, "handle": "E2"}]},  # valid sum
        {"value": 20, "evidence_handles": ["E1", "E2"], "basis": "aggregated",
         "components": [{"value": 12, "handle": "E1"}, {"value": 5, "handle": "E2"}]},  # wrong sum
    ], "insufficient": False}
    adj = adjudicate_detailed(req, _plan(req), [e1, e2, e3], client=fake_chat([reply]))
    reasons = [r["reason"] for r in adj.rejected_candidates]
    assert reasons[0] == "unknown_or_missing_handle"
    assert reasons[1].startswith("no_value") and reasons[2].startswith("zero_without_evidence")
    assert reasons[3].startswith("value_not_in_cited_evidence") and reasons[4].startswith("unit_dimension_mismatch")
    assert "components sum" in reasons[5]
    (c,) = adj.result.candidates
    assert c["value"] == 17 and c["basis"] == "aggregated" and [x["handle"] for x in c["components"]] == ["E1", "E2"]
    assert {e["role"] for e in c["evidence"]} == {"calc_input"} and c["evidence"][1]["extracted"]["value"] == 5


def test_conflicts_are_surfaced(db, req_factory, fake_chat):
    req = req_factory(description_raw="Shell plates", unit_raw="kg")
    t1 = ev("WEIGHT SUMMARY - ITEM: SHELL PLATES; WEIGHT (kg): 48250", doc="4118-020-T-1001")
    t2 = ev("WEIGHT SUMMARY - ITEM: SHELL PLATES; WEIGHT (kg): 47900", doc="4118-020-T-1001", method="visual")
    reply = {"candidates": [{"value": 48250, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct"},
                            {"value": 47900, "unit": "kg", "evidence_handles": ["E2"], "basis": "direct"}],
             "conflicts": [{"description": "two weights for the shell plates", "evidence_handles": ["E1", "E2"]}],
             "insufficient": False}
    res = adjudicate(req, _plan(req), [t1, t2], client=fake_chat([reply]))
    assert len(res.candidates) == 2  # never a silent pick
    vm = next(c for c in res.conflicts if c["kind"] == "value_mismatch")
    assert {v["value"] for v in vm["values"]} == {48250, 47900}
    assert any(c["kind"] == "reported" and c["handles"] == ["E1", "E2"] for c in res.conflicts)
    # same value twice (two channels / two sheets) is not a conflict
    res2 = adjudicate(req, _plan(req), [t1, ev("SHELL PLATES 48,250 kg")], client=fake_chat([{
        "candidates": [{"value": 48250, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct"},
                       {"value": "48,250", "unit": "KG", "evidence_handles": ["E2"], "basis": "direct"}],
        "insufficient": False}]))
    assert len(res2.candidates) == 2 and not res2.conflicts


def test_llm_failure_fallbacks(db, req_factory, fake_chat):
    req = req_factory(description_raw="Shell plates", unit_raw="kg")
    row = ev("ITEM: SHELL PLATES; WEIGHT (kg): 48250", row_data={"ITEM": "SHELL PLATES", "WEIGHT (kg)": "48250"})
    adj = adjudicate_detailed(req, _plan(req), [row], client=fake_chat([RuntimeError("down")]))
    assert adj.llm["mode"] == "deterministic_fallback"
    (c,) = adj.result.candidates
    assert c["value"] == 48250 and c["unit"] == "kg" and not adj.result.insufficient
    # nothing extractable -> insufficient with the expected fields missing, never zero
    note = ev("Shell plates shall be rolled", kind="object")
    res = adjudicate(req, _plan(req), [note], client=fake_chat(["garbage"]))
    assert res.insufficient and not res.candidates and res.missing_fields == ["weight", "unit"]
    # no evidence at all: no model call
    client = fake_chat()
    res = adjudicate(req, _plan(req), [], client=client)
    assert res.insufficient and not client.calls


# ---------------------------------------------------------------------------------------------- investigation
def _insufficient(req):
    return AdjudicationResult(requirement_id=req.id, candidates=[], insufficient=True, missing_fields=["count"])


def test_investigate_bounded_and_inferred(db, req_factory, fake_chat):
    req = req_factory(description_raw="PVC door", unit_raw="Nos", dimension={"kind": "location", "label": "ADMIN"})
    plan = _plan(req)
    targets = [ev(f"view {n}", kind="region", region=str(uuid.uuid4()), score=1 - n / 10) for n in range(5)]
    targets[3].extracted["location"] = {"label": "ADMIN", "match": True}
    loads = []

    def loader(page_id, bbox, max_side):
        loads.append((page_id, bbox, max_side))
        return PNG

    vision = fake_chat(default={"found": True, "observation": "door schedule shows D1 x 12",
                                "values": [{"field": "count", "value": 12, "unit": "Nos", "text_seen": "D1 ... 12"}],
                                "confidence": 0.8}, model_name="fake-vlm")
    inv = investigate_detailed(req, plan, _insufficient(req), evidence=targets, vision_client=vision,
                               image_loader=loader)
    assert inv.calls == 2 == len(vision.calls)  # profile copilot.max_vlm_calls_per_requirement
    assert loads[0][0] == targets[3].page_id and loads[0][2] == 2048  # location match first, high resolution
    img = vision.calls[0]["messages"][1]["content"][1]
    assert img["type"] == "image_url"
    assert "Missing fields: count" in vision.calls[0]["messages"][1]["content"][0]["text"]
    assert all(o.retrieval_method == "vlm" and o.extracted["status"] == "inferred" for o in inv.observations)
    res = inv.result
    assert not res.insufficient and res.candidates[0]["status"] == "inferred"
    assert res.candidates[0]["evidence"][0]["retrieval_method"] == "vlm"
    assert not res.conflicts  # both crops read 12


def test_investigate_gating_and_conflicts(db, req_factory, fake_chat):
    req = req_factory(description_raw="PVC door", unit_raw="Nos")
    plan = _plan(req)
    targets = [ev("view", kind="region", region=str(uuid.uuid4())) for _ in range(2)]
    vision = fake_chat()
    # sufficient adjudication -> nothing to do
    ok = AdjudicationResult(requirement_id=req.id, candidates=[{"value": 1}], insufficient=False)
    assert investigate(req, plan, ok, vision_client=vision, evidence=targets) is ok and not vision.calls
    # policy: no vlm in the strategy -> skipped
    p2 = plan.model_copy(update={"strategy": [s for s in plan.strategy if s != "vlm"]})
    inv = investigate_detailed(req, p2, _insufficient(req), evidence=targets, vision_client=vision,
                               image_loader=lambda *a: PNG)
    assert inv.skipped.startswith("policy") and not vision.calls
    # nothing to look at -> skipped
    inv = investigate_detailed(req, plan, _insufficient(req), evidence=[], vision_client=vision,
                               image_loader=lambda *a: PNG)
    assert inv.skipped and not vision.calls
    # two crops disagree -> conflict, both inferred candidates kept; a failing call still counts
    vision = fake_chat([{"found": True, "observation": "a",
                         "values": [{"field": "count", "value": 12, "text_seen": "QTY 12 NOS"}]},
                        {"found": True, "observation": "b",
                         "values": [{"field": "count", "value": 14, "text_seen": "QTY 14 NOS"}]}])
    inv = investigate_detailed(req, plan, _insufficient(req), evidence=targets, vision_client=vision,
                               image_loader=lambda *a: PNG)
    assert len(inv.result.candidates) == 2 and inv.result.conflicts[0]["kind"] == "value_mismatch"
    vision = fake_chat([RuntimeError("vlm down"), {"found": False, "observation": "not legible", "values": []}])
    inv = investigate_detailed(req, plan, _insufficient(req), evidence=targets, vision_client=vision,
                               image_loader=lambda *a: PNG)
    assert inv.calls == 2 and inv.result.insufficient and inv.errors and len(inv.observations) == 1


@pytest.mark.parametrize("label", ["ADMIN BLDG"])
def test_end_to_end_retrieve_adjudicate(corpus, svc, req_factory, fake_chat, label):
    """plan -> retrieve -> adjudicate on the synthetic corpus with a fake model that picks the door row."""
    req = req_factory(description_raw="PVC DOOR SINGLE LEAF", unit_raw="Nos",
                      dimension={"kind": "location", "label": label})
    plan = planner.plan(req, client=fake_chat([RuntimeError("planner down")]))
    r = retrieve_detailed(req, plan, version_ids=[corpus["version_id"]], service=svc, use_cache=False)

    def pick(messages, schema):
        text = messages[1]["content"]
        handle = next(line.split("]")[0].lstrip("[") for line in text.splitlines()
                      if line.startswith("[E") and "DOOR SCHEDULE" in line and "location matches" in line
                      and "QTY: 12" in text.split(line)[1].splitlines()[1])
        return {"candidates": [{"value": 12, "unit": "Nos", "evidence_handles": [handle], "basis": "direct"}],
                "insufficient": False}

    res = adjudicate(req, plan, r.items, client=fake_chat([pick]))
    (c,) = res.candidates
    assert c["value"] == 12 and c["evidence"][0]["ref_id"] == str(corpus["rows"]["admin_1"])
    assert c["evidence"][0]["doc_number"] == "ARC-101" and c["evidence"][0]["page_number"] == 4


def test_scope_guard_rejects_whole_part_other_and_reviews_unit_doubt(db, req_factory, fake_chat):
    """A value that measures a larger whole (a whole tank's weight for one of its components), only a part, or another
    item never answers the row; a value whose unit the model itself doubts is kept but flagged for review."""
    req = req_factory(description_raw="PIPE DAVIT DRAWING (T-2001)", unit_raw="kg")
    e1 = ev("TANK LIST: T-2001 CONE ROOF UNIT WEIGHT 123", title="TANK LIST")
    e2 = ev("PIPE DAVIT ASSEMBLY WEIGHT 410 KG", title="PIPE DAVIT")
    e3 = ev("DAVIT ARM WEIGHT 95 KG", title="PIPE DAVIT")
    reply = {"candidates": [
        {"value": 123, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct",
         "measures": "unit weight of tank T-2001", "scope": "whole", "unit_plausible": False},
        {"value": 95, "unit": "kg", "evidence_handles": ["E3"], "basis": "direct",
         "measures": "davit arm weight", "scope": "part"},
        {"value": 410, "unit": "kg", "evidence_handles": ["E2"], "basis": "direct",
         "measures": "pipe davit assembly weight", "scope": "same", "unit_stated": "KG", "unit_plausible": True},
    ], "insufficient": False}
    adj = adjudicate_detailed(req, _plan(req), [e1, e2, e3], client=fake_chat([reply]))
    reasons = [r["reason"] for r in adj.rejected_candidates]
    assert reasons[0].startswith("scope_mismatch (whole)") and "unit weight of tank" in reasons[0]
    assert reasons[1].startswith("scope_mismatch (part)")
    (c,) = adj.result.candidates
    assert c["value"] == 410 and c["measures"] == "pipe davit assembly weight" and "review" not in c

    doubt = {"candidates": [{"value": 410, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct",
                             "measures": "pipe davit assembly weight", "scope": "same", "unit_plausible": False}],
             "insufficient": False}
    (c,) = adjudicate_detailed(req, _plan(req), [e2], client=fake_chat([doubt])).result.candidates
    assert c["review"] and c["review"][0].startswith("unit_doubt")
    legacy = {"candidates": [{"value": 410, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct"}],
              "insufficient": False}  # an older prompt without scope: unchanged behaviour
    (c,) = adjudicate_detailed(req, _plan(req), [e2], client=fake_chat([legacy])).result.candidates
    assert c["value"] == 410 and "review" not in c
    off = {**ADJ, "scope_guard": {"enabled": False}}
    adj = adjudicate_detailed(req, _plan(req), [e1], client=fake_chat([{"candidates": [reply["candidates"][0]],
                                                                         "insufficient": False}]), cfg=off)
    assert [c["value"] for c in adj.result.candidates] == [123]


def test_scope_guard_subject_check_reviews_a_value_that_names_another_item(db, req_factory, fake_chat):
    """A model may call a whole tank's weight "same" when the row names the tank in brackets: what the value measures
    must name the row's own subject (description before a context marker, minus identifiers / generic words)."""
    from eidos.copilot.adjudication import subject_words

    g = ADJ["scope_guard"]
    assert subject_words("PIPE DAVIT DRAWING (020-T-2001 )", g) == ["PIPE", "DAVIT"]
    assert subject_words("LEG SUPPORT LAYOUT AND DETAILS FOR CRUDE STORAGE TANK (66.0M DIA)", g) == ["LEG", "SUPPORT"]
    req = req_factory(description_raw="PIPE DAVIT DRAWING (T-2001)", description_normalized="PIPE DAVIT DRAWING (T-2001)",
                      unit_raw="kg")
    e1 = ev("T-2001 CR KCS 1 20 13.3 123000", title="TANK LIST")
    wrong = {"candidates": [{"value": 123000, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct",
                             "measures": "Weight of tank T-2001 (crude water drain tank)", "scope": "same"}],
             "insufficient": False}
    (c,) = adjudicate_detailed(req, _plan(req), [e1], client=fake_chat([wrong])).result.candidates
    assert c["review"] and c["review"][0].startswith("subject_unclear")
    right = {"candidates": [{"value": 123000, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct",
                             "measures": "pipe davits weight", "scope": "same"}], "insufficient": False}
    (c,) = adjudicate_detailed(req, _plan(req), [e1], client=fake_chat([right])).result.candidates
    assert "review" not in c  # prefix match: DAVITS names DAVIT


def test_vision_values_pass_the_same_gate_as_text(db, req_factory, fake_chat):
    """Known failures: "ASTM A106" read as 106 m of pipe, "SA 2 1/2" read as 2 m2 - a material grade or a surface
    preparation standard is not the quantity asked for."""
    targets = [ev("spec page", kind="region", region=str(uuid.uuid4()))]
    for desc, unit, field, value, seen in (("1/2 inch SCH 160 pipe", "MTR", "material_spec", 106, "ASTM A106 GR. B"),
                                           ("Painting of steel", "Sq.m", "preparation_standard", 2, "SA 2 1/2")):
        req = req_factory(description_raw=desc, unit_raw=unit)
        plan = _plan(req)
        vision = fake_chat([{"found": True, "observation": "x",
                             "values": [{"field": field, "value": value, "text_seen": seen}]}])
        inv = investigate_detailed(req, plan, _insufficient(req), evidence=targets, vision_client=vision,
                                   image_loader=lambda *a: PNG)
        assert inv.result.insufficient and not inv.result.candidates and inv.rejected
    # a real reading: the field is the quantity and the number stands alone in what was seen
    req = req_factory(description_raw="PVC door", unit_raw="Nos")
    vision = fake_chat([{"found": True, "observation": "x",
                         "values": [{"field": "A106 quantity", "value": 106, "text_seen": "ASTM A106"}]}])
    inv = investigate_detailed(req, _plan(req), _insufficient(req), evidence=targets, vision_client=vision,
                               image_loader=lambda *a: PNG)
    assert not inv.result.candidates and "standalone" in inv.rejected[0]["reason"]


def test_a_whole_object_total_never_answers_a_component_row(db, req_factory):
    """Known failure: a tank's "APPROX ERECTION WEIGHT PER ITEM 123000 kg" written into its pipe-davit row."""
    from eidos.copilot.adjudication import validate_candidates

    req = req_factory(description_raw="PIPE DAVIT", unit_raw="kg")
    plan = _plan(req)
    whole = ev("TANK T-2001 APPROX ERECTION WEIGHT PER ITEM 123000 kg", kind="page")
    own = ev("PIPE DAVIT TOTAL WEIGHT 420 kg", kind="page")
    valid, bad = validate_candidates(
        [{"value": 123000, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct"},
         {"value": 420, "unit": "kg", "evidence_handles": ["E2"], "basis": "direct"}],
        {"E1": whole, "E2": own}, req, plan, ADJ)
    assert [c["value"] for c in valid] == [420]
    assert bad and bad[0]["reason"].startswith("aggregate_of_a_larger_whole")


def test_a_specification_rule_is_not_a_boq_quantity(db, req_factory):
    """Known failure: "a minimum of two (2) earth pits ... in each control room" (a PLC spec rule) taken as the
    Electrical BOQ quantity of earth pits."""
    from eidos.copilot.adjudication import validate_candidates

    req = req_factory(description_raw="Electronic Earth Pits", unit_raw="Nos")
    plan = _plan(req)
    rule = ev("System earth: a minimum of two (2) dedicated earth pits shall be provided in each Control room.",
              kind="page")
    valid, bad = validate_candidates([{"value": 2, "unit": "Nos", "evidence_handles": ["E1"], "basis": "direct"}],
                                     {"E1": rule}, req, plan, ADJ)
    assert not valid and bad[0]["reason"].startswith("rule_statement_not_a_quantity")


def test_a_tank_weight_per_item_row_does_not_answer_a_component_named_only_in_part(db, req_factory):
    """Seen on the pack: an ET table row "TYPE OF TANK: CONE ROOF TANK; ... APPROX ELECTION WEIGHT PER ITEM. (Kg.)
    (SEE NOTE 5): 200000" written into the ROOF MANWAY row (ROOF is named, MANWAY is not)."""
    from eidos.copilot.adjudication import validate_candidates

    req = req_factory(description_raw="ROOF MANWAY DETAIL DRAWING (020-T-4001/4002)", unit_raw="kg")
    row = ev("DESCRIPTION: FIRE WATER STORAGE TANKS; TYPE OF TANK: CONE ROOF TANK; ID X HEIGHT (MM X MM): 22000 X "
             "20000; APPROX ELECTION WEIGHT PER ITEM. (Kg.) (SEE NOTE 5): 200000", kind="row")
    valid, bad = validate_candidates([{"value": 200000, "unit": "kg", "evidence_handles": ["E1"], "basis": "direct"}],
                                     {"E1": row}, req, _plan(req), ADJ)
    assert not valid and bad[0]["reason"].startswith("aggregate_of_a_larger_whole")


def test_a_specification_minimum_number_is_not_a_quantity(db, req_factory):
    """Seen on the pack: "minimum 1 No. RGB 8+8X2 MCT frame ... for cables from field" written as the RT quantity."""
    from eidos.copilot.adjudication import validate_candidates

    req = req_factory(description_raw="RGB-8+8X2 MCT frame", unit_raw="Nos")
    spec = ev("Multi cable transit: minimum 1 No. RGB 8+8X2 frame shall be provided for cables from field / "
              "sub-station.", kind="page")
    valid, bad = validate_candidates([{"value": 1, "unit": "Nos", "evidence_handles": ["E1"], "basis": "direct"}],
                                     {"E1": spec}, req, _plan(req), ADJ)
    assert not valid and bad[0]["reason"].startswith("rule_statement_not_a_quantity")
