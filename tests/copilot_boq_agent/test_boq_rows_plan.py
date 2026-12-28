"""Header mapping (boq_agent schema), row classification and parent resolution on the synthetic electrical BOQ, and
Agent A: 5-10 description-specific queries per row with N/A reasons, spec tokens kept, model refinement validated,
targeted feedback queries."""

from __future__ import annotations

from boq_synth import row_of

from eidos.copilot.boq_agent import query_plan
from eidos.copilot.boq_agent.config import AGENT_DEFAULTS, ELECTRICAL_QUERY_DEFAULTS


# ---------------------------------------------------------------------------------------------- schema / rows
def test_apply_workflow_maps_every_boq_column():
    import boq_synth

    from eidos.copilot.boq_agent.schema import apply_workflow
    from eidos.copilot.workbook import parser, profiler, schema_agent

    prof = profiler.build_profile(parser.parse_workbook(boq_synth.electrical_boq("hdr")), workbook_name="el")
    prop, changes = apply_workflow(schema_agent.deterministic_proposal(prof), AGENT_DEFAULTS)
    sh = prop.sheets[0]
    cols = {c.column: c for c in sh.columns}
    assert {k: (cols[k].field, cols[k].target) for k in "DEGHIJK"} == {
        "D": ("qty", True), "E": ("scope_of_supply", True), "G": ("unit_rate", True),
        "H": ("unit_rate_words", True), "I": ("total_amount", True), "J": ("contingency", True),
        "K": ("remarks", True)}
    assert cols["E"].role == "attribute" and cols["E"].attribute == "scope_of_supply"
    assert cols["A"].role == "serial" and cols["B"].role == "description" and cols["C"].role == "unit"
    assert sh.workflow == "boq_agent" and sh.hierarchy["section_label_scope"] == "first_group"
    assert schema_agent.validate_proposal(prop, prof) == []
    assert len(changes) == 7
    # without the workflow, commercial columns cannot be targets
    plain = prop.model_copy(update={"sheets": [sh.model_copy(update={"workflow": None})]})
    assert any("cannot be a target" in e for e in schema_agent.validate_proposal(plain, prof))


def test_rows_group_every_field_of_a_row(el):
    _wb, rows = el
    r = rows[row_of("3.1")]
    assert sorted(r.fields) == sorted(["qty", "scope_of_supply", "unit_rate", "unit_rate_words", "total_amount",
                                       "contingency", "remarks"])
    assert r.requirement("qty").source_cells["description"] == f"B{r.row}"
    assert r.boq_item_id and r.discipline


def test_parent_resolution(el):
    _wb, rows = el
    lcs = rows[row_of("A")]
    assert lcs.parent_section == "LCS" and lcs.parent_description.startswith("Local control stations")
    assert rows[row_of("3.1")].parent_section == "HV POWER CABLE"
    assert rows[row_of("5.2")].parent_section == "LV POWER CABLE"
    # a new numbered group closes the unnumbered section label (glands are not LV POWER CABLE)
    gland = rows[row_of("6.1")]
    assert "LV POWER CABLE" not in (gland.parent_context or []) and "Cable Glands" in gland.parent_description
    # a row with a unit and children is a parent item; its child names it as parent
    tre = rows[row_of("10")]
    assert tre.row_kind == "parent_item" and "has_children" in tre.flags
    assert "Trefoil" in rows[row_of("10.1")].parent_description
    assert rows[row_of("11")].parent_section.strip() == "FIRE BLOCKS"
    # a numbered row heading its numbered siblings is context, not an item
    assert row_of("12.9") not in rows
    assert "HORIZONTAL BEND" in rows[row_of("12.10")].parent_description
    # "12..51" is 12.51, flagged; it sits under the tray cover label, not under 12.9
    typo = rows[row_of("12..51")]
    assert typo.serial == "12.51" and "serial_typo" in typo.flags
    assert "Tray Cover" in typo.parent_description
    assert rows[row_of("12.52")].unit_raw.strip() == "Weight"
    # an inverted label row ("13.1 LED-3:") labels the description below it
    led = rows[row_of("Surface mounted")]
    assert led.item_label == "LED-3" and led.serial is None
    assert row_of("13.1") not in rows
    # items after the last section label do not inherit it
    assert rows[row_of("14")].parent_section is None
    unitless = rows[row_of("23")]
    assert "no_unit" in unitless.flags and unitless.unit_raw is None
    assert "hand gloves" in rows[row_of("24.1")].parent_description
    # headings are not rows
    for key in ("LCS", "1", "1.1", "Earthing", "HV POWER CABLE", "12", "24"):
        assert row_of(key) not in rows


# ---------------------------------------------------------------------------------------------- Agent A
def _plan(row, **kw):
    return query_plan.plan_row(row, use_model=False, qcfg=ELECTRICAL_QUERY_DEFAULTS, acfg=AGENT_DEFAULTS, **kw)


def test_plan_has_5_to_10_distinct_queries_per_row(el):
    _wb, rows = el
    for r in rows.values():
        p = _plan(r)
        assert 5 <= len(p.queries) <= 10, (r.row, len(p.queries))
        texts = [frozenset(q.text.upper().split()) for q in p.queries]
        assert len(set(texts)) == len(texts), r.row
        assert len({q.query_id for q in p.queries}) == len(p.queries)
        assert all(q.workers and q.target_fields for q in p.queries)
        cats = {q.category for q in p.queries} | {n["category"] for n in p.not_applicable}
        assert {f"Q{i}" for i in range(1, 11)} <= cats


def test_plan_keeps_size_and_rating_tokens(el):
    _wb, rows = el
    p = _plan(rows[row_of("3.1")])
    assert p.section == "power_cable"
    assert "1C X 630 SQ.MM" in p.slots["spec_tokens"] and "33 KV" in p.slots["spec_tokens"]
    q1 = next(q for q in p.queries if q.category == "Q1")
    assert "1C X 630" in q1.text.upper() and "33 KV" in q1.text.upper()
    assert "CABLE" in p.slots["item"]          # named by its parent: the row itself is only a size
    assert "XFY" not in p.slots["item"].split()  # no spec fragments in the item words


def test_section_profiles(el):
    _wb, rows = el
    want = {"A": "lcs", "2.1": "earthing", "3.1": "power_cable", "6.1": "cable_gland", "10.1": "trefoil",
            "11": "fire_block", "12.1": "cable_tray", "12.52": "cable_tray", "Surface mounted": "lighting_fixture",
            "14": "junction_box", "24.1": "safety_statutory"}
    got = {k: _plan(rows[row_of(k)]).section for k in want}
    assert got == want


def test_categories_not_serving_requested_fields_are_not_applicable(el):
    _wb, rows = el
    p = _plan(rows[row_of("3.1")], target_fields=["unit_rate", "unit_rate_words"])
    na = {n["category"] for n in p.not_applicable}
    assert {"Q2", "Q3", "Q4", "Q5", "Q6", "Q9", "Q10"} <= na
    assert all(n["reason"] for n in p.not_applicable)
    assert any(q.category == "Q8" and q.workers == ["commercial"] for q in p.queries)
    assert all(set(q.target_fields) <= {"unit_rate", "unit_rate_words"} for q in p.queries)


def test_model_refinement_is_validated(el, fake_chat):
    _wb, rows = el
    r = rows[row_of("3.1")]
    chat = fake_chat(boq_query_plan={
        "rewrites": [{"category": "Q3", "text": "HV cable schedule 1C X 630 sq.mm 33 kV A2XFY route length"},
                     {"category": "Q2", "text": "cable 3C X 240 datasheet"}],          # drops the row's tokens
        "additions": [{"category": "Q5", "text": "33 kV 1C X 630 sq.mm A2XFY XLPE cable trench section", "reason": "r"},
                      {"category": "Q1", "text": "transformer list", "reason": "r"}]})  # names nothing of the row
    p = query_plan.plan_row(r, ["qty"], client=chat, use_model=True, qcfg=ELECTRICAL_QUERY_DEFAULTS,
                            acfg=AGENT_DEFAULTS)
    assert p.refined["applied"] and p.refined["rewritten"] == 1 and p.refined["added"] == 1
    assert p.refined["rejected"] == 2
    assert any(q.source == "model" and "route length" in q.text for q in p.queries)
    assert chat.count("boq_query_plan") == 1
    # a full plan (10 queries) takes no additions
    full = query_plan.plan_row(r, client=fake_chat(boq_query_plan={"rewrites": [], "additions": [
        {"category": "Q5", "text": "33 kV 1C X 630 sq.mm A2XFY XLPE cable trench section", "reason": "r"}]}),
        use_model=True, qcfg=ELECTRICAL_QUERY_DEFAULTS, acfg=AGENT_DEFAULTS)
    assert len(full.queries) == 10 and full.refined["added"] == 0


def test_model_failure_keeps_deterministic_plan(el, fake_chat):
    _wb, rows = el
    r = rows[row_of("3.1")]
    p = query_plan.plan_row(r, client=fake_chat(), use_model=True, qcfg=ELECTRICAL_QUERY_DEFAULTS,
                            acfg=AGENT_DEFAULTS)
    assert p.refined["applied"] is False and "error" in p.refined
    assert [q.text for q in p.queries] == [q.text for q in _plan(r).queries]


def test_targeted_queries_from_feedback(el):
    _wb, rows = el
    r = rows[row_of("3.1")]
    p = _plan(r)
    fb = [{"decision": "retry_retrieval", "field": "qty", "failure_type": "missing_evidence", "priority": 1,
           "recommended_query": "HV cable schedule route length", "recommended_method": "table",
           "feedback_id": "f1"},
          {"decision": "accept", "field": "remarks"},
          {"decision": "retry_retrieval", "field": "scope_of_supply", "failure_type": "missing_field",
           "recommended_method": "nonexistent_worker", "missing_requirement": "termination kit included"}]
    out = query_plan.targeted_queries(r, p, fb, [q.model_dump() for q in p.queries], 1,
                                      qcfg=ELECTRICAL_QUERY_DEFAULTS, limit=4)
    assert len(out) == 2
    q = out[0]
    assert q.category == "Q3" and q.workers == ["table"] and q.target_fields == ["qty"] and q.source == "feedback"
    assert "1C X 630 SQ.MM" in q.text and q.round == 1 and q.feedback_id == "f1"
    assert out[1].workers == ["semantic"] and "termination kit" in out[1].text
    # asked already -> never repeated
    again = query_plan.targeted_queries(r, p, fb, [*[q.model_dump() for q in p.queries],
                                                   *[x.model_dump() for x in out]], 2,
                                        qcfg=ELECTRICAL_QUERY_DEFAULTS, limit=4)
    assert again == []
