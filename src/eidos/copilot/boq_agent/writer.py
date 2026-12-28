"""Agent E (writer): a row's FieldResults -> one EngineeringAnswerModel per cell, persisted atomically per row through
eidos.copilot.answers.persist (provenance, evidence rows, requirement status). The workbook export is the existing
format-preserving path (eidos.copilot.writeback / xlsx_patch): nothing here touches the xlsx.

Status mapping (the UI / export / evaluation keep their vocabulary; the agent status stays in validation.boq_agent):
    FOUND -> supported, CALCULATED -> calculated, NOT_FOUND -> not_found (+ absence_proof), CONFLICTING -> conflict,
    AMBIGUOUS / NEEDS_REVIEW -> needs_review, NOT_APPLICABLE -> no answer; the requirement's applicability becomes
    not_applicable with the reason (the cell is skipped from then on).
"""

from __future__ import annotations

import logging

from eidos.copilot.boq_agent import evidence_bundle
from eidos.copilot.contracts import EngineeringAnswerModel

log = logging.getLogger(__name__)

STATUS = {"FOUND": "supported", "CALCULATED": "calculated", "NOT_FOUND": "not_found", "CONFLICTING": "conflict",
          "AMBIGUOUS": "needs_review", "NEEDS_REVIEW": "needs_review"}
BASIS = {"FOUND": "direct_extraction", "CALCULATED": "calculated", "NOT_FOUND": "not_found"}


def answer_model(fr: dict, bundle_by_id: dict[str, dict], *, row: dict, feedback: list[dict], plan_key: str | None,
                 extra: dict | None = None) -> EngineeringAnswerModel | None:
    status = fr.get("status")
    if status == "NOT_APPLICABLE" or not fr.get("requirement_id"):
        return None
    cited = [bundle_by_id[i] for i in fr.get("evidence_ids") or [] if i in bundle_by_id]
    block = {"status": status, "field": fr.get("field_name"), "reason": fr.get("reason"),
             "checks": fr.get("checks") or [], "absence_proof": fr.get("absence_proof"),
             "attempts": fr.get("attempts"), "evidence_ids": fr.get("evidence_ids") or [],
             "source_references": fr.get("source_references") or [],
             "feedback": list({f.get("feedback_id") or id(f): f for f in feedback
                               if f.get("field") == fr.get("field_name")}.values())[-5:],
             "cited": [{"evidence_id": b.get("evidence_id"), "workers": b.get("workers") or [],
                        "query_ids": b.get("retrieval_query_ids") or [], "validation_status": b.get("validation_status"),
                        "document": b.get("source_document_name"), "page": b.get("page_number"),
                        "commercial_source": b.get("commercial_source")} for b in cited],
             "boq_item_id": row.get("boq_item_id"), "plan_key": plan_key, **(extra or {})}
    issues = [{"check": c.get("check"), "message": c.get("detail"), "severity": c.get("severity")}
              for c in fr.get("checks") or [] if not c.get("ok")]
    mapped = STATUS.get(status, "needs_review")
    base = fr.get("answer")
    if base:  # quantity: the per-cell answer (evidence, calculation, validation) with the agent's verdict on top
        ans = EngineeringAnswerModel(**base)
        v = dict(ans.validation or {})
        v["boq_agent"] = block
        v["issues"] = [*(v.get("issues") or []), *issues]
        if mapped != ans.status:
            v["computed_status"] = ans.status
        value = ans.value if status in ("FOUND", "CALCULATED", "AMBIGUOUS", "NEEDS_REVIEW", "CONFLICTING") else None
        return ans.model_copy(update={"status": mapped, "validation": v, "value": value,
                                      "basis": ans.basis if value is not None else "not_found",
                                      "reasoning": fr.get("reason") or ans.reasoning})
    value = fr.get("normalized_value") if fr.get("normalized_value") is not None else fr.get("value")
    return EngineeringAnswerModel(
        requirement_id=str(fr["requirement_id"]),
        value={"value": value, "unit": fr.get("unit")} if value is not None and status != "NOT_FOUND" else None,
        status=mapped, basis=BASIS.get(status),
        evidence=evidence_bundle.evidence_items(cited),
        calculation=fr.get("calculation_details") if status == "CALCULATED" else None,
        validation={"boq_agent": block, "issues": issues, "computed_status": mapped},
        confidence=fr.get("confidence"), reasoning=(fr.get("reason") or "")[:1000] or None)


def _extra(state: dict) -> dict:
    plan = state.get("query_plan") or {}
    executed = list(state.get("executed_queries") or [])
    return {"row_status": state.get("final_status"), "retrieval": state.get("retrieval_metrics") or {},
            "coverage": state.get("evidence_coverage") or {},
            "queries": {"planned": len([q for q in executed if q.get("source") != "feedback"]),
                        "targeted": len([q for q in executed if q.get("source") == "feedback"]),
                        "categories": sorted({q.get("category") for q in executed if q.get("category")}),
                        "not_applicable": [n.get("category") for n in plan.get("not_applicable") or []],
                        "section": plan.get("section"), "refined": (plan.get("refined") or {}).get("applied"),
                        "rounds": int((state.get("retry_count") or {}).get("retrieval") or 0)},
            "usage": state.get("token_usage") or {}, "execution_time_s": state.get("execution_time")}


def dry_answers(state: dict) -> dict[str, dict]:
    """The answers persist_row would store, without storing them (offline benchmark):
    {requirement_id: {"field", "answer": EngineeringAnswerModel | None, "not_applicable": reason | None}}."""
    row = state.get("row") or {}
    bundle_by_id = {b["evidence_id"]: b for b in state.get("evidence_bundle") or []}
    plan_key = (state.get("query_plan") or {}).get("plan_key")
    feedback = list(state.get("evaluator_feedback") or [])
    extra = _extra(state)
    out: dict[str, dict] = {}
    for f, fr in (state.get("computed_fields") or {}).items():
        rid = fr.get("requirement_id")
        if not rid:
            continue
        if fr.get("status") == "NOT_APPLICABLE":
            out[str(rid)] = {"field": f, "answer": None, "not_applicable": fr.get("reason") or "not applicable"}
            continue
        out[str(rid)] = {"field": f, "not_applicable": None,
                         "answer": answer_model(fr, bundle_by_id, row=row, feedback=feedback, plan_key=plan_key,
                                                extra=extra)}
    return out


def persist_row(state: dict) -> dict:
    """Persist every field of the row in one transaction -> {field: answer_id | None, "_not_applicable": [...]}."""
    from sqlalchemy import select

    from eidos.copilot import answers, applicability
    from eidos.db.models import EngineeringRequirement
    from eidos.db.session import session_scope

    row = state.get("row") or {}
    bundle_by_id = {b["evidence_id"]: b for b in state.get("evidence_bundle") or []}
    plan_key = (state.get("query_plan") or {}).get("plan_key")
    feedback = list(state.get("evaluator_feedback") or [])
    models = {"workflow": "boq_agent", "usage": state.get("token_usage") or {},
              "plan_versions": (state.get("query_plan") or {}).get("versions") or {}}
    extra = _extra(state)
    out: dict = {}
    na: list[str] = []
    with session_scope() as s:
        for f, fr in (state.get("computed_fields") or {}).items():
            if fr.get("status") == "NOT_APPLICABLE" and fr.get("requirement_id"):
                import uuid

                req = s.scalar(select(EngineeringRequirement).where(
                    EngineeringRequirement.id == uuid.UUID(str(fr["requirement_id"]))))
                if req is not None:
                    attrs = dict(req.attributes or {})
                    attrs["_applicability"] = applicability._app("not_applicable", fr.get("reason") or "not applicable",
                                                                 "boq_agent", source="agent")
                    req.attributes = attrs
                na.append(f)
                out[f] = None
                continue
            ans = answer_model(fr, bundle_by_id, row=row, feedback=feedback, plan_key=plan_key, extra=extra)
            if ans is None:
                out[f] = None
                continue
            out[f] = answers.persist(ans, plan_key=plan_key, answer_key=None, models=models,
                                     run_id=state.get("run_id"), s=s)
    if na:
        out["_not_applicable"] = na
    return out


__all__ = ["BASIS", "STATUS", "answer_model", "dry_answers", "persist_row"]
