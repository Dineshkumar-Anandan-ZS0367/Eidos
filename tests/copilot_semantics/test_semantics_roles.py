"""Column semantics (eidos.copilot.semantics): attribute roles computed from the sheet's own rows (identity greedy,
two-way consistency, specification, context), engineer semantics kept, roles stored by normalisation and used by the
planner (strictness), the adjudication prepass (specification never rejects) and retrieval (query text)."""

from __future__ import annotations

import uuid
from pathlib import Path

import yaml
from cop_sem_env import approve, stored

from eidos.copilot import planner, semantics
from eidos.copilot.adjudication import DEFAULTS as ADJ
from eidos.copilot.adjudication import prepass
from eidos.copilot.contracts import ColumnSemantics, EngineeringRequirementModel, EvidenceItem
from eidos.copilot.retrieval import _query_text, _terms

ROOT = Path(__file__).resolve().parents[2]
MM = {"1": "25", "2": "50", "3": "80", "4": "100"}


def piping_rows(*, twins: bool = True, error: bool = True):
    """48 synthetic MTO rows: 2 classes x 4 sizes x (pipe, elbow, WN / blind flange in 150# and 300#). Material is
    fixed by item + class (correlated, not a re-encoding), face by the item, size in mm re-encodes size in inch (one
    data error), one project column (constant)."""
    rows, descs = [], []
    for cls, pm, em, fm in (("A1A", "A 106 GR.B", "A 234 WPB", "A 105"), ("B1A", "A 333 GR.6", "A 420 WPL6", "A 350 LF2")):
        for inch, mm in MM.items():
            items = [("PIPE", "SCH 40", pm, "BE"), ("ELBOW 90 LR", "SCH 40", em, "BW")]
            for it in ("WN FLANGE", "BLIND FLANGE"):
                items += [(it, "150#", fm, "RF")] + ([(it, "300#", fm, "RF")] if twins else [])
            for desc, rating, mat, face in items:
                rows.append({"pipe_class": cls, "size_inch": inch, "size_mm": mm, "rating": rating, "material": mat,
                             "face_finish": face, "project": "COT"})
                descs.append(desc)
    if error:
        rows[5]["size_mm"] = "100"  # a 1" row that says 100 mm (a typing error in the sheet)
    return rows, descs


def _roles(out):
    return {k: v["role"] for k, v in out.items() if not k.startswith("_")}


# ---------------------------------------------------------------------------------------------- pure analysis
def test_identity_is_greedy_and_rating_separates_150_300_twins():
    rows, descs = piping_rows()
    out = semantics.attribute_roles(rows, descs)
    assert _roles(out) == {"size_inch": "identity", "pipe_class": "identity", "rating": "identity",
                           "size_mm": "consistency", "material": "specification", "face_finish": "specification",
                           "project": "context"}
    # size and class identify an item only together (no single column makes rows unique): size first, then class,
    # then the rating that tells the 150# / 300# twins apart
    assert [a for a, v in sorted(out.items(), key=lambda x: x[1].get("order") or 99) if v.get("order")] == \
        ["size_inch", "pipe_class", "rating"]
    assert out["rating"]["separates_rows"] == 32  # 2 classes x 4 sizes x 2 flange items x 2 ratings
    assert out["_remaining_identical_rows"]["rows"] == 0


def test_rating_without_twins_is_not_identity():
    rows, descs = piping_rows(twins=False)
    out = semantics.attribute_roles(rows, descs)
    assert out["rating"]["role"] == "specification"  # nothing left to tell apart: the identity stays minimal
    assert {a for a, r in _roles(out).items() if r == "identity"} == {"size_inch", "pipe_class"}


def test_min_separated_threshold_from_config():
    rows, descs = piping_rows()
    out = semantics.attribute_roles(rows, descs, {"min_separated_rows": 40})
    assert "identity" not in _roles(out).values()  # nothing separates 40 rows: every attribute is a specification


def test_two_way_consistency_tolerates_data_errors():
    rows, descs = piping_rows(error=True)
    out = semantics.attribute_roles(rows, descs)
    assert out["size_mm"]["role"] == "consistency" and out["size_mm"]["derived_from"] == ["size_inch"]
    strict = semantics.attribute_roles(rows, descs, {"consistency_share": 1.0})  # no error allowed: not a re-encoding
    assert strict["size_mm"]["role"] != "consistency"


def test_correlated_but_not_reencoding_is_specification():
    # face is fixed by the rating (one way) but the rating is not fixed by the face: a specification, not consistency
    rows, descs = [], []
    for i in range(12):
        rating = ["150#", "300#", "600#"][i % 3]
        rows.append({"rating": rating, "face_finish": "RTJ" if rating == "600#" else "RF", "size_inch": str(i)})
        descs.append("WN FLANGE")
    out = semantics.attribute_roles(rows, descs)
    assert out["face_finish"]["role"] == "specification" and out["face_finish"]["derived_from"] == []
    assert out["size_inch"]["role"] == "identity"


def test_constant_column_is_context():
    out = semantics.attribute_roles([{"standard": "B 16.5", "size_inch": str(i % 4)} for i in range(8)], ["ELBOW"] * 8)
    assert out["standard"]["role"] == "context" and out["standard"]["distinct_values"] == 1


def test_computed_unit_kinds_from_config():
    assert semantics.unit_kind("Cub.m") == "volume" and semantics.unit_kind("MT") == "mass"
    assert all(semantics.is_computed_unit(u) for u in ("Cub.m", "Sq.m", "MT", "Mtr", "kg"))
    assert not any(semantics.is_computed_unit(u) for u in ("Nos.", "Set", "LS", None, "xyz"))
    assert not semantics.is_computed_unit("Mtr", {"computed_dimensions": ["volume"]})


# ---------------------------------------------------------------------------------------------- workbook level
def test_enrich_proposal_computes_semantics_and_keeps_engineer_ones():
    from eidos.copilot.workbook import schema_agent as sa
    from eidos.copilot.workbook.parser import load_snapshot

    wb = stored("piping")
    prop = sa.propose_schema(wb.id, use_llm=False)
    cot = next(s for s in prop.sheets if s.sheet_name == "COT")
    cols = {c.attribute or c.role: c for c in cot.columns}
    assert cols["size_inch"].semantics.attribute_role == "identity"  # computed by with_semantics at propose
    assert cols["revision_quantity"].semantics.attribute_role == "target"
    assert cols["revision_quantity"].semantics.evidence_required
    assert cols["remarks"].semantics.attribute_role == "scope"
    assert cols["total"].semantics.attribute_role == "derived"
    # an engineer's role wins over the computed one; a model's free-text meaning is kept, its role is recomputed
    edited = prop.model_copy(deep=True)
    for c in next(s for s in edited.sheets if s.sheet_name == "COT").columns:
        if c.attribute == "material":
            c.semantics = ColumnSemantics(attribute_role="identity", meaning="material grade", source="engineer")
        if c.attribute == "size_inch":
            c.semantics = ColumnSemantics(attribute_role="context", meaning="nominal pipe size", source="model")
    out = semantics.enrich_proposal(edited, load_snapshot(wb))
    cot2 = {c.attribute: c.semantics for c in next(s for s in out.sheets if s.sheet_name == "COT").columns if c.attribute}
    assert cot2["material"].attribute_role == "identity" and cot2["material"].source == "engineer"
    assert cot2["size_inch"].attribute_role == "identity" and cot2["size_inch"].meaning == "nominal pipe size"
    # saved as an engineer edit, the semantics survive (HITL #1)
    sa.save_proposal(wb.id, edited, actor="eng")
    saved = sa.latest_proposal(wb.id)
    body = saved.get("proposal") or saved.get("body") or saved
    cot3 = next(s for s in body["sheets"] if s["sheet_name"] == "COT")
    assert next(c for c in cot3["columns"] if c.get("attribute") == "material")["semantics"]["source"] == "engineer"


def test_normalisation_stores_roles_engineer_role_wins():
    from eidos.copilot.requirements import normalize

    wb = stored("piping")

    def edit(p):
        for c in next(s for s in p.sheets if s.sheet_name == "COT").columns:
            if c.attribute == "material":
                c.semantics = ColumnSemantics(attribute_role="identity", source="engineer")
        return p

    approve(wb, edit)
    reqs = [r for r in normalize(wb.id) if r.sheet_name == "COT"]
    assert reqs and all("_roles" in r.attributes for r in reqs if any(not k.startswith("_") and k not in
                                                                       ("notes", "identifiers", "flags")
                                                                       for k in r.attributes))
    roles = reqs[0].attributes["_roles"]
    assert roles["material"] == "identity" and roles["size_inch"] == "identity"
    assert set(roles) <= {k for k in reqs[0].attributes if not k.startswith("_")}


# ---------------------------------------------------------------------------------------------- consumers
def _req(attrs: dict, roles: dict | None = None) -> EngineeringRequirementModel:
    a = dict(attrs)
    if roles is not None:
        a["_roles"] = roles
    return EngineeringRequirementModel(
        id=str(uuid.uuid4()), workbook_id=str(uuid.uuid4()), sheet_name="COT", source_row=12,
        source_cells={"target": "AT12"}, discipline="piping", item_code="1.4", description_raw="WN FLANGE",
        description_normalized="WN FLANGE", unit_raw="NOS", unit_normalized="nos",
        dimension={"kind": "revision", "label": "R-1", "column": "AT"}, attributes=a,
        target={"field": "revision_quantity", "cell": "AT12", "writable": True})


ATTRS = {"pipe_class": "A1A", "size_inch": "2", "size_mm": "50", "rating": "150#", "material": "A 105",
         "face_finish": "RF", "project": "COT"}
ROLES = {"pipe_class": "identity", "size_inch": "identity", "rating": "identity", "size_mm": "consistency",
         "material": "specification", "face_finish": "specification", "project": "context"}


def test_planner_strictness_by_role_and_legacy():
    c = planner.attribute_constraints(_req(ATTRS, ROLES), planner.DEFAULTS)
    assert {k for k, v in c.items() if v["strict"]} == {"pipe_class", "size_inch", "rating"}
    assert c["material"] == {"value": "A 105", "source": "schema", "strict": False, "role": "specification"}
    assert c["face_finish"]["role"] == "specification" and not c["face_finish"]["strict"]
    assert "size_mm" not in c and "project" not in c  # consistency / context are never constraints
    legacy = planner.attribute_constraints(_req(ATTRS), planner.DEFAULTS)  # no roles: every attribute strict
    assert {k for k, v in legacy.items() if v.get("source") == "schema"} == set(ATTRS)
    assert all(v["strict"] for k, v in legacy.items() if v.get("source") == "schema")


def _ev(text):
    return EvidenceItem(ref_kind="row", ref_id=str(uuid.uuid4()), document_version_id=str(uuid.uuid4()),
                        doc_number="ISO-1", page_id=str(uuid.uuid4()), page_number=3, source_type="table_row",
                        source_text=text, retrieval_method="lexical", score=0.5,
                        extracted={"meta": {"title": "BILL OF MATERIAL", "table_row_id": str(uuid.uuid4())}})


def test_prepass_keeps_specification_mismatch_and_records_it():
    req = _req(ATTRS, ROLES)
    plan = planner.deterministic_plan(req, planner.DEFAULTS, plan_key="t-sem")
    good = _ev('WN FLANGE CLASS A1A 2" 150# A 350 LF2 RTJ QTY 4')  # identity matches, material / face differ
    no_spec = _ev('WN FLANGE CLASS A1A 2" 150# QTY 6')  # specification not printed at all
    wrong_size = _ev('WN FLANGE CLASS A1A 3" 150# A 105 RF QTY 9')
    accepted, rejected, _dups = prepass(req, plan, [good, no_spec, wrong_size], ADJ)
    acc = {i.ref_id: i for i in accepted}
    assert set(acc) == {good.ref_id, no_spec.ref_id}  # material / face absent or different: never a rejection
    assert [i.ref_id for i in rejected] == [wrong_size.ref_id]
    assert any("size_inch" in r for r in rejected[0].extracted["rejection_reasons"])
    # a specification value the evidence states differently is recorded (numeric matcher: rating as specification)
    spec_rating = _req(ATTRS, {**ROLES, "rating": "specification"})
    other_rating = _ev('WN FLANGE CLASS A1A 2" 300# QTY 2')
    acc2, rej2, _ = prepass(spec_rating, planner.deterministic_plan(spec_rating, planner.DEFAULTS, plan_key="t-sr"),
                            [other_rating], ADJ)
    assert [i.ref_id for i in acc2] == [other_rating.ref_id] and not rej2
    assert any("rating" in m for m in acc2[0].extracted["prepass"]["specification_mismatch"])
    assert "specification_mismatch" not in acc[no_spec.ref_id].extracted["prepass"]
    # legacy (no roles): the same evidence is rejected, as before (material / face not stated; rating differs)
    legacy = _req(ATTRS)
    _acc, rej, _ = prepass(legacy, planner.deterministic_plan(legacy, planner.DEFAULTS, plan_key="t-leg"),
                           [good, other_rating], ADJ)
    assert {i.ref_id for i in rej} == {good.ref_id, other_rating.ref_id}


def test_retrieval_query_text_excludes_specification_values():
    req = _req(ATTRS, ROLES)
    plan = planner.deterministic_plan(req, planner.DEFAULTS, plan_key="t-q")
    text = _query_text(plan, {"query_attribute_values": True})
    assert "A1A" in text and "150#" in text
    assert "A 105" not in text and " RF" not in f" {text}"
    terms = _terms(plan)
    assert "A1A" in terms and "105" not in terms
    legacy = _query_text(planner.deterministic_plan(_req(ATTRS), planner.DEFAULTS, plan_key="t-q2"),
                         {"query_attribute_values": True})
    assert "A 105" in legacy


def test_semantics_seed_matches_code_defaults():
    doc = yaml.safe_load((ROOT / "config" / "seed" / "copilot" / "semantics.yaml").read_text())
    rs = next(r for r in doc["rulesets"] if r["ruleset_key"] == semantics.RULESET_KEY)
    assert rs["rules"][0]["then"] == semantics.DEFAULTS
    cfg = semantics.settings()  # seeded into the test database by the conftest
    assert cfg["_version"] == rs["version"] and {k: v for k, v in cfg.items() if k != "_version"} == semantics.DEFAULTS
