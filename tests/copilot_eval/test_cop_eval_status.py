"""Phase 6: spec status mapping (copilot_status ruleset) and the stored confidence factors (validation.py)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

SEED = Path(__file__).resolve().parents[2] / "config" / "seed" / "copilot" / "status.yaml"


def _ruleset(key):
    doc = yaml.safe_load(SEED.read_text())
    return max((r for r in doc["rulesets"] if r["ruleset_key"] == key), key=lambda r: r["version"])


def test_seed_equals_code_defaults():
    from eidos.copilot import evaluation, status

    assert _ruleset("copilot_status")["rules"][0]["then"] == status.STATUS_DEFAULTS
    assert _ruleset("copilot_evaluation")["rules"][0]["then"] == evaluation.EVAL_DEFAULTS
    cfg = status.status_config()
    assert cfg["_version"] >= 1  # read from the seeded DB ruleset
    assert {k: v for k, v in cfg.items() if not k.startswith("_")} == status.STATUS_DEFAULTS
    ecfg = evaluation.eval_config()
    assert {k: v for k, v in ecfg.items() if not k.startswith("_")} == evaluation.EVAL_DEFAULTS
    assert set(cfg["statuses"]) == set(status.SPEC_STATUSES) and len(status.SPEC_STATUSES) == 9  # + NOT_RUN, EXISTING_KEPT


def _ans(status, value=None, **validation):
    return {"status": status, "value": {"value": value, "unit": "nos"} if value is not None else None,
            "validation": validation}


def _req(status="answered", **attrs):
    return {"status": status, "attributes": attrs, "discipline": "Piping"}


@pytest.mark.parametrize("answer,req,expected", [
    (_ans("supported", 3), _req(), "ANSWERED"),
    (_ans("calculated", 3), _req(), "ANSWERED"),
    (_ans("approved", 3), _req(), "ANSWERED"),
    (_ans("conflict"), _req(), "CONFLICTING_EVIDENCE"),
    (_ans("not_found"), _req(), "NOT_FOUND"),
    (_ans("needs_review", 3), _req(), "NEEDS_HUMAN_REVIEW"),
    (_ans("rejected", 3), _req(), "NEEDS_HUMAN_REVIEW"),
    # calculation errors are distinguishable from any other needs_review
    (_ans("needs_review", calc={"errors": [{"kind": "compute", "message": "invalid plan"}]}), _req(),
     "CALCULATION_ERROR"),
    (_ans("needs_review", 7, arithmetic_check="failed"), _req(), "CALCULATION_ERROR"),
    (_ans("needs_review", calc={"errors": [{"kind": "unit", "message": "cannot convert MT to Nos"}]}), _req(),
     "CALCULATION_ERROR"),
    (_ans("needs_review", 3, calc={"errors": [{"kind": "calc", "message": "x", "severity": "warning"}]}), _req(),
     "NEEDS_HUMAN_REVIEW"),
    (_ans("needs_review", 3, review_required=["unit doubted"]), _req(), "NEEDS_HUMAN_REVIEW"),
    (_ans("conflict", calc={"errors": [{"kind": "calc", "message": "x"}]}), _req(), "CONFLICTING_EVIDENCE"),
    # applicability (written by the applicability pass) and skipped cells
    (None, _req("not_applicable", _applicability={"action": "not_applicable", "reason": "no doors"}),
     "NOT_APPLICABLE"),
    (None, _req("skipped_existing", _applicability={"action": "keep", "reason": "existing value"}),
     "EXISTING_KEPT"),
    (None, _req("skipped_existing"), "EXISTING_KEPT"),
    (_ans("not_found"), _req(_applicability={"action": "not_applicable", "reason": "x"}), "NOT_APPLICABLE"),
    (_ans("not_found"), _req(_applicability={"action": "extract", "reason": "x"}), "NOT_FOUND"),
    # sufficiency "missing" (stored by the orchestrator) -> NEEDS_MORE_EVIDENCE, never with a value
    (_ans("not_found", sufficiency={"decision": "missing", "missing": ["length"]}), _req(), "NEEDS_MORE_EVIDENCE"),
    (_ans("needs_review", sufficiency={"decision": "missing"}), _req(), "NEEDS_MORE_EVIDENCE"),
    (_ans("supported", 4, sufficiency={"decision": "missing"}), _req(), "ANSWERED"),
    (_ans("not_found", sufficiency={"decision": "sufficient"}), _req(), "NOT_FOUND"),
    (_ans("not_found", sufficiency="garbage"), _req(), "NOT_FOUND"),
    # not run yet
    (None, _req("pending"), "NOT_RUN"),  # no answer: the cell was never executed
    (_ans("pending"), _req(), "NEEDS_MORE_EVIDENCE"),
])
def test_spec_status_mapping(answer, req, expected):
    from eidos.copilot.status import spec_status

    assert spec_status(answer, req) == expected


def test_spec_status_on_models_and_rows():
    from eidos.copilot.contracts import Applicability, EngineeringAnswerModel
    from eidos.copilot.status import describe, spec_status

    a = EngineeringAnswerModel(requirement_id="r", value=None, status="needs_review", basis="calculated",
                               validation={"calc": {"errors": [{"kind": "compute", "message": "dimension mismatch"}]}})
    req = {"status": "answered", "attributes": {}}
    assert spec_status(a, req) == "CALCULATION_ERROR"
    d = describe(a, req)
    assert d["spec_status_label"] == "Calculation error" and "dimension mismatch" in d["calculation_errors"][0]
    req2 = {"status": "answered", "attributes": {"_applicability": Applicability(action="keep", reason="existing")}}
    assert spec_status(None, req2) == "EXISTING_KEPT"
    assert describe(None, req2)["applicability"]["action"] == "keep"


def test_status_mapping_is_ruleset_driven(override_ruleset):
    from eidos.copilot.status import spec_status

    assert spec_status(_ans("needs_review", 3), _req()) == "NEEDS_HUMAN_REVIEW"
    override_ruleset("copilot_status", {"status_map": {"needs_review": "NEEDS_MORE_EVIDENCE"},
                                        "not_applicable_actions": ["not_applicable"]})
    assert spec_status(_ans("needs_review", 3), _req()) == "NEEDS_MORE_EVIDENCE"
    # keep is no longer "not applicable" under this override: the existing value is kept
    assert spec_status(None, _req(_applicability={"action": "keep", "reason": "x"})) == "EXISTING_KEPT"


# ---------------------------------------------------------------------------------------------- confidence factors
FACTORS = ("evidence_completeness", "evidence_relevance", "evidence_agreement", "source_quality",
           "retrieval_coverage", "calculation_validation", "unit_validation", "ambiguity", "conflict_severity")


def _model_req(**kw):
    from eidos.copilot.contracts import EngineeringRequirementModel

    base = {"id": "00000000-0000-0000-0000-000000000001", "workbook_id": "00000000-0000-0000-0000-000000000002",
            "sheet_name": "S", "source_row": 5, "source_cells": {}, "discipline": "Instrumentation",
            "item_code": "1.1", "description_raw": "Pressure gauges", "description_normalized": None,
            "unit_raw": "Nos", "unit_normalized": "nos", "dimension": {},
            "target": {"cell": "F5", "field": "quantity"}}
    base.update(kw)
    return EngineeringRequirementModel(**base)


def _ev(role="support", method="identifier", score=None, **kw):
    from eidos.copilot.contracts import EvidenceItem

    return EvidenceItem(ref_kind="page", ref_id=None, document_version_id="v1", page_id="p" + role, page_number=3,
                        retrieval_method=method, score=score, role=role, **kw)


def test_confidence_factors_stored_for_a_direct_answer():
    from eidos.copilot import validation
    from eidos.copilot.contracts import EngineeringAnswerModel, QueryPlan

    req = _model_req()
    ans = EngineeringAnswerModel(requirement_id=req.id, value={"value": 31, "unit": "nos"}, status="pending",
                                 basis="direct_extraction", evidence=[_ev(), _ev("rejected", "text")],
                                 validation={"calc": {"errors": [], "conflicts": []}})
    plan = QueryPlan(requirement_id=req.id, plan_key="k", intent="count", normalized_description="x",
                     sub_questions=[], expected_fields=[], strategy=["identifier", "lexical"])
    out = validation.validate(req, ans, plan)
    f = out.validation["confidence_factors"]
    assert set(f) == set(FACTORS)
    assert f["evidence_completeness"] == 1.0 and f["evidence_relevance"] == 0.5 and f["evidence_agreement"] == 1.0
    assert f["source_quality"] == 0.9 and f["retrieval_coverage"] == 0.5  # identifier yes, lexical no
    assert f["unit_validation"] == 1.0 and f["calculation_validation"] is None and f["conflict_severity"] == 0.0
    assert out.status == "supported" and out.validation["spec_status"] == "ANSWERED"
    acc = out.validation["acceptance"]  # nothing calibrated: today's threshold
    assert acc["source"] == "copilot_validation_policy.min_confidence" and acc["min_confidence"] == 0.4
    assert acc["domain"] == "instrumentation"


def test_confidence_factors_conflict_and_calculation():
    from eidos.copilot import validation
    from eidos.copilot.contracts import EngineeringAnswerModel

    req = _model_req()
    conflict = EngineeringAnswerModel(
        requirement_id=req.id, value=None, status="pending", basis="direct_extraction", evidence=[_ev(), _ev()],
        validation={"calc": {"conflicts": [{"kind": "different_values", "values": [{"value": 10}, {"value": 8}]}]}})
    out = validation.validate(req, conflict)
    f = out.validation["confidence_factors"]
    assert out.status == "conflict" and f["evidence_agreement"] == 0.0 and f["conflict_severity"] == 0.2
    assert out.validation["spec_status"] == "CONFLICTING_EVIDENCE"
    calc = EngineeringAnswerModel(
        requirement_id=req.id, value={"value": 9, "unit": "nos"}, status="pending", basis="calculated",
        evidence=[_ev("calc_input"), _ev("calc_input")],
        calculation={"operation": "sum", "inputs": [{"value": 3, "unit": "nos", "evidence_index": 0},
                                                    {"value": 4, "unit": "nos", "evidence_index": 1}],
                     "result": {"value": 9, "unit": "nos"}}, validation={"calc": {}})
    out = validation.validate(req, calc)
    f = out.validation["confidence_factors"]
    assert out.validation["arithmetic_check"] == "failed" and f["calculation_validation"] == 0.0
    assert f["evidence_completeness"] == 1.0
    assert out.status == "needs_review" and out.validation["spec_status"] == "CALCULATION_ERROR"


def test_every_factor_is_documented():
    from eidos.copilot import validation

    doc = validation.confidence_factors.__doc__
    assert all(name in doc for name in FACTORS)
    assert "confidence_factors" in validation.__doc__


def test_domain_acceptance_threshold_from_ruleset(override_ruleset):
    from eidos.copilot import validation
    from eidos.copilot.contracts import EngineeringAnswerModel

    req = _model_req()

    def run():
        ans = EngineeringAnswerModel(requirement_id=req.id, value={"value": 31, "unit": "nos"}, status="pending",
                                     basis="direct_extraction", evidence=[_ev(method="text")],
                                     validation={"calc": {}})
        return validation.validate(req, ans)
    base = run()
    assert base.status == "supported" and base.confidence == 0.65
    override_ruleset("copilot_status", {"acceptance": {"by_domain": {"piping": {"min_confidence": 0.9}}}})
    assert run().status == "supported"  # another domain's threshold does not apply
    override_ruleset("copilot_status", {"acceptance": {"by_domain": {"instrumentation": {"min_confidence": 0.7}}}},
                     version=901)
    out = run()
    assert out.status == "needs_review" and out.validation["acceptance"]["min_confidence"] == 0.7
    assert out.validation["spec_status"] == "NEEDS_HUMAN_REVIEW"
    override_ruleset("copilot_status", {"acceptance": {"by_domain": {"instrumentation": {
        "min_confidence": 0.5, "min_factors": {"evidence_relevance": 1.0}}}}}, version=902)
    ans = EngineeringAnswerModel(requirement_id=req.id, value={"value": 31, "unit": "nos"}, status="pending",
                                 basis="direct_extraction", evidence=[_ev(), _ev("rejected")], validation={"calc": {}})
    out = validation.validate(req, ans)
    assert out.status == "needs_review" and "evidence_relevance" in out.validation["issues"][-1]["message"]
