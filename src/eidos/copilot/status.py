"""Spec answer statuses (copilot-evidence.md Part 10.3) mapped from the internal answer statuses (Phase 6).

The database keeps its statuses (pending / supported / calculated / needs_review / conflict / not_found / approved /
rejected); `spec_status(answer, requirement)` derives one of

    ANSWERED, NEEDS_MORE_EVIDENCE, CONFLICTING_EVIDENCE, NEEDS_HUMAN_REVIEW, NOT_APPLICABLE, NOT_FOUND,
    CALCULATION_ERROR

from the answer status, its validation details and the requirement. Everything (order, lists, labels) comes from the
ruleset `copilot_status` (config/seed/copilot/status.yaml); `STATUS_DEFAULTS` below is identical (tested), so a
missing ruleset behaves the same. Decision order (first match wins):

1. a human decision on the answer: `human_decisions` (approved -> ANSWERED, rejected -> NEEDS_HUMAN_REVIEW);
2. applicability: `requirement.attributes["_applicability"].action` in `not_applicable_actions`
   (not_applicable, keep) -> NOT_APPLICABLE; a requirement status in `requirement_status_map`
   (not_applicable / skipped_existing) -> its spec status;
3. no answer row -> `no_answer_status` (the cell was not run yet);
4. CALCULATION_ERROR: the answer status is in `calculation_error.from_statuses` and its validation shows a hard
   calculation error (`calc.errors[].kind` in `error_kinds`, severity not warning) or a failed check listed in
   `failed_checks` (the recomputed arithmetic) - distinguishable from every other needs_review;
5. NEEDS_MORE_EVIDENCE: the adjudicator's sufficiency decision (`validation.sufficiency.decision`, stored by the
   orchestrator) is in `more_evidence.decisions` (missing), the status is in `more_evidence.from_statuses` and
   (when `only_without_value`) the answer has no value;
6. `status_map` (supported / calculated -> ANSWERED, needs_review -> NEEDS_HUMAN_REVIEW, conflict ->
   CONFLICTING_EVIDENCE, not_found -> NOT_FOUND, pending -> NEEDS_MORE_EVIDENCE); else `default_status`.

A blank is never 0: NOT_FOUND / NEEDS_MORE_EVIDENCE never carry a value.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("eidos.copilot.status")

RULESET = "copilot_status"
SPEC_STATUSES = ("ANSWERED", "NEEDS_MORE_EVIDENCE", "CONFLICTING_EVIDENCE", "NEEDS_HUMAN_REVIEW", "NOT_APPLICABLE",
                 "NOT_FOUND", "CALCULATION_ERROR", "NOT_RUN", "EXISTING_KEPT")

# Identical to the `then` of config/seed/copilot/status.yaml (tests/copilot_eval asserts it).
STATUS_DEFAULTS: dict[str, Any] = {
    "statuses": list(SPEC_STATUSES),
    "labels": {"ANSWERED": "Answered", "NEEDS_MORE_EVIDENCE": "Needs more evidence",
               "CONFLICTING_EVIDENCE": "Conflicting evidence", "NEEDS_HUMAN_REVIEW": "Needs human review",
               "NOT_APPLICABLE": "Not applicable", "NOT_FOUND": "Not found",
               "CALCULATION_ERROR": "Calculation error", "NOT_RUN": "Not run yet",
               "EXISTING_KEPT": "Existing value kept"},
    "styles": {"ANSWERED": {"bg": "#E2EFDA", "fg": "#375623", "border": "#70AD47"},
               "NEEDS_MORE_EVIDENCE": {"bg": "#FFF2CC", "fg": "#7F6000", "border": "#BF9000"},
               "CONFLICTING_EVIDENCE": {"bg": "#F8CBAD", "fg": "#843C0C", "border": "#C55A11"},
               "NEEDS_HUMAN_REVIEW": {"bg": "#FFEB9C", "fg": "#7F6000", "border": "#BF9000"},
               "NOT_APPLICABLE": {"bg": "#F2F2F2", "fg": "#7F7F7F", "border": "#BFBFBF"},
               "NOT_FOUND": {"bg": "#EDEDED", "fg": "#595959", "border": "#A6A6A6"},
               "CALCULATION_ERROR": {"bg": "#FFC7CE", "fg": "#9C0006", "border": "#C00000"},
               "NOT_RUN": {"bg": "#FFFFFF", "fg": "#7F7F7F", "border": "#7F7F7F"},
               "EXISTING_KEPT": {"bg": "#DDEBF7", "fg": "#1F4E78", "border": "#5B9BD5"}},
    "human_decisions": {"approved": "ANSWERED", "rejected": "NEEDS_HUMAN_REVIEW"},
    "not_applicable_actions": ["not_applicable"],
    "existing_actions": ["keep"],  # the value already in the sheet is kept: EXISTING_KEPT
    # a value already in the sheet is kept (not judged out of scope); a cell never run is NOT_RUN (no search happened)
    "requirement_status_map": {"not_applicable": "NOT_APPLICABLE", "skipped_existing": "EXISTING_KEPT"},
    "no_answer_status": "NOT_RUN",
    "calculation_error": {"from_statuses": ["needs_review"],
                          "error_kinds": ["calc", "compute", "claimed_value_mismatch", "non_numeric", "unit"],
                          "failed_checks": ["arithmetic_check"]},
    "more_evidence": {"from_statuses": ["not_found", "needs_review"], "decisions": ["missing"],
                      "only_without_value": True},
    "status_map": {"supported": "ANSWERED", "calculated": "ANSWERED", "approved": "ANSWERED",
                   "needs_review": "NEEDS_HUMAN_REVIEW", "conflict": "CONFLICTING_EVIDENCE", "not_found": "NOT_FOUND",
                   "rejected": "NEEDS_HUMAN_REVIEW", "pending": "NEEDS_MORE_EVIDENCE"},
    "default_status": "NEEDS_HUMAN_REVIEW",
    # spec statuses that count as "human review" in the evaluation and the viewer
    "review_statuses": ["NEEDS_HUMAN_REVIEW", "CONFLICTING_EVIDENCE", "CALCULATION_ERROR"],
    # confidence factors (validation.py stores them in answer.validation["confidence_factors"])
    "confidence_factors": {
        "relevance_roles": ["support", "calc_input"],  # evidence roles the adjudicator kept as relevant
        "unit_assumed_score": 0.5,                     # unit_validation when the source stated no unit
        "ambiguity_flag_floor": 0.5,                   # ambiguity at least this when the value is inferred / doubted
    },
    # acceptance thresholds per domain (requirement.discipline, through domain_aliases). null = the
    # copilot_validation_policy min_confidence (today's behaviour) - calibrate per domain from the answer keys
    "acceptance": {"min_confidence": None, "min_factors": {}, "by_domain": {}},
    "domain_aliases": {},
    # usage stage per graph / orchestrator step (eidos.copilot.budget.stage)
    "usage_stage_of_node": {
        "plan": "query_generation", "plan_queries": "query_generation", "follow_up": "query_generation",
        "retrieve": "retrieval", "orchestrate": "retrieval", "execute_queries": "retrieval",
        "census": "llm_reasoning", "adjudicate": "llm_reasoning", "sufficiency": "llm_reasoning",
        "compute_plan": "llm_reasoning", "compute_fill": "llm_reasoning", "compute_gap": "llm_reasoning",
        "investigate": "vision", "compute": "calculation", "validate": "calculation"},
    # added after the copilot_viewer traceability columns in the export
    "traceability_columns": ["Answer status", "Confidence factors"],
}


def status_config() -> dict:
    """Effective `copilot_status` ruleset (code defaults deep-merged with the DB ruleset; cached briefly)."""
    from eidos.copilot.calc import load_policy

    return load_policy(RULESET, STATUS_DEFAULTS)


# ---------------------------------------------------------------------------------------------- accessors
def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _has_value(value: Any) -> bool:
    if isinstance(value, dict):
        value = value.get("value")
    return value is not None and str(value).strip() != ""


def applicability(requirement: Any) -> dict | None:
    """requirement.attributes["_applicability"] as a dict (written by the applicability pass), else None."""
    attrs = _get(requirement, "attributes") or {}
    app = attrs.get("_applicability") if isinstance(attrs, dict) else None
    if app is None:
        return None
    if hasattr(app, "model_dump"):
        app = app.model_dump()
    return app if isinstance(app, dict) else None


def domain_of(requirement: Any, cfg: dict | None = None) -> str | None:
    """Evaluation / acceptance domain of a requirement: its discipline (lower case) through `domain_aliases`."""
    cfg = cfg if cfg is not None else status_config()
    d = _get(requirement, "discipline")
    if not d:
        return None
    d = str(d).strip().lower()
    return str((cfg.get("domain_aliases") or {}).get(d, d))


def calculation_error(validation: dict | None, cfg: dict | None = None) -> list[str]:
    """Reasons that make an answer a CALCULATION_ERROR (empty = none): hard calc errors of the listed kinds and
    failed listed checks."""
    cfg = cfg if cfg is not None else status_config()
    ce = cfg.get("calculation_error") or {}
    kinds = set(ce.get("error_kinds") or [])
    v = validation or {}
    out = []
    for e in (v.get("calc") or {}).get("errors") or []:
        if isinstance(e, dict) and e.get("kind") in kinds and e.get("severity") != "warning":
            out.append(f"{e.get('kind')}: {e.get('message') or ''}".strip())
    for chk in ce.get("failed_checks") or []:
        if v.get(chk) in ("failed", False):
            out.append(f"{chk} failed")
    return out


def sufficiency_decision(validation: dict | None) -> str | None:
    s = (validation or {}).get("sufficiency")
    if hasattr(s, "model_dump"):
        s = s.model_dump()
    if isinstance(s, dict):
        d = s.get("decision")
        return str(d) if d else None
    return None


# ---------------------------------------------------------------------------------------------- mapping
def spec_status(answer: Any, requirement: Any = None, *, cfg: dict | None = None) -> str:
    """Spec status (Part 10.3) of one cell from its answer (EngineeringAnswer row, EngineeringAnswerModel, dict
    or None) and its requirement (row, model, dict or None). See the module docstring for the order."""
    cfg = cfg if cfg is not None else status_config()
    status = _get(answer, "status")
    validation = _get(answer, "validation") or {}
    value = _get(answer, "corrected_value") or _get(answer, "value")

    human = cfg.get("human_decisions") or {}
    if answer is not None and status in human:
        return str(human[status])

    app = applicability(requirement)
    if app and app.get("action") in set(cfg.get("not_applicable_actions") or []):
        return "NOT_APPLICABLE"
    if app and app.get("action") in set(cfg.get("existing_actions") or []) and (answer is None
                                                                                  or not _has_value(value)):
        return "EXISTING_KEPT"
    req_status = _get(requirement, "status")
    rmap = cfg.get("requirement_status_map") or {}
    if req_status in rmap and (answer is None or not _has_value(value)):
        return str(rmap[req_status])

    if answer is None:
        return str(cfg.get("no_answer_status") or "NEEDS_MORE_EVIDENCE")

    ce = cfg.get("calculation_error") or {}
    if status in set(ce.get("from_statuses") or []) and calculation_error(validation, cfg):
        return "CALCULATION_ERROR"

    me = cfg.get("more_evidence") or {}
    if (status in set(me.get("from_statuses") or []) and sufficiency_decision(validation) in set(me.get("decisions")
                                                                                              or [])
            and not (me.get("only_without_value", True) and _has_value(value))):
        return "NEEDS_MORE_EVIDENCE"

    return str((cfg.get("status_map") or {}).get(status) or cfg.get("default_status") or "NEEDS_HUMAN_REVIEW")


def label(spec: str | None, cfg: dict | None = None) -> str | None:
    if not spec:
        return None
    cfg = cfg if cfg is not None else status_config()
    return str((cfg.get("labels") or {}).get(spec) or spec)


def describe(answer: Any, requirement: Any = None, *, cfg: dict | None = None) -> dict:
    """{spec_status, spec_status_label, calculation_errors, sufficiency} for diagnosis / provenance payloads."""
    cfg = cfg if cfg is not None else status_config()
    st = spec_status(answer, requirement, cfg=cfg)
    v = _get(answer, "validation") or {}
    out = {"spec_status": st, "spec_status_label": label(st, cfg)}
    errs = calculation_error(v, cfg)
    if errs:
        out["calculation_errors"] = errs
    dec = sufficiency_decision(v)
    if dec:
        s = v.get("sufficiency") or {}
        out["sufficiency"] = {"decision": dec, "reason": s.get("reason") if isinstance(s, dict) else None,
                              "missing": list(s.get("missing") or []) if isinstance(s, dict) else []}
    app = applicability(requirement)
    if app:
        out["applicability"] = {k: app.get(k) for k in ("action", "reason", "source", "rule") if app.get(k)}
    return out


__all__ = ["RULESET", "SPEC_STATUSES", "STATUS_DEFAULTS", "applicability", "calculation_error", "describe",
           "domain_of", "label", "spec_status", "status_config", "sufficiency_decision"]
