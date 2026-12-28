"""Answer persistence, answer cache and HITL #2 (package R).

- `persist(answer, ...)` stores an EngineeringAnswer + one AnswerEvidence row per source. The previous current
  answer of the requirement is marked `superseded` (kept for history; nothing is deleted).
- Answer cache (`answer_key`, `cached_answer`): an answer is reused only when ALL of these are equal - the
  requirement content (description, unit, dimension, parent context, attributes, remarks, discipline, item code),
  the plan key, the retrieval key, the retrieved evidence (ids + content hashes), the target unit, the calc and
  validation policy versions/hashes and the copilot config. Never by description alone. A reused answer gets its
  computed (pre-approval) status back; approvals never carry over.
- HITL #2: approve / correct (corrected_value + note) / flag (back to needs_review) / reject one answer, bulk
  approve by status. Every action writes a HitlApproval row and an audit_log entry and is mirrored into the cell's
  provenance row (eidos.copilot.provenance.sync_review: history, version, review; a correction flags dependents).
- Every persist also writes `AnswerEvidence.details` and upserts the target cell's `CellProvenance` row in the
  same transaction (eidos.copilot.provenance).

Per-evidence details that AnswerEvidence has no column for (the raw ref id when it is not a UUID, the extracted
{value, unit, location ...}) are kept in `validation.evidence_checks[i]` of the answer, in evidence order.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from eidos.copilot.calc import load_policy, parse_number
from eidos.copilot.contracts import (
    EngineeringAnswerModel,
    EngineeringRequirementModel,
    EvidenceItem,
    ExistingValue,
)
from eidos.db.models import AnswerEvidence, EngineeringAnswer, EngineeringRequirement, HitlApproval, Workbook
from eidos.db.session import session_scope

log = logging.getLogger("eidos.copilot.answers")

REVIEW_GROUPS = {"supported": "Evidence supported", "calculated": "Calculated", "needs_review": "Needs review",
                 "conflict": "Conflict", "not_found": "Unresolved", "approved": "Approved",
                 "rejected": "Rejected", "pending": "Pending"}


# ---------------------------------------------------------------------------------------------- errors
class AnswerError(Exception):
    status = 400


class AnswerNotFound(AnswerError):
    status = 404


class AnswerConflict(AnswerError):
    status = 409


class AnswerInvalid(AnswerError):
    status = 422


def _uuid(v, what: str = "id") -> uuid.UUID:
    try:
        return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))
    except (ValueError, TypeError, AttributeError):
        raise AnswerInvalid(f"invalid {what}: {v!r}") from None


def _maybe_uuid(v) -> uuid.UUID | None:
    if v in (None, ""):
        return None
    try:
        return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))
    except (ValueError, TypeError, AttributeError):
        return None


def _jsonable(v):
    return json.loads(json.dumps(v, default=str))


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


# ---------------------------------------------------------------------------------------------- requirements
def requirement_model(row: EngineeringRequirement) -> EngineeringRequirementModel:
    existing = None
    if isinstance(row.existing, dict) and row.existing:
        try:
            existing = ExistingValue(**{"kind": "value", **row.existing})
        except Exception:  # noqa: BLE001
            existing = None
    return EngineeringRequirementModel(
        id=str(row.id), workbook_id=str(row.workbook_id), sheet_name=row.sheet_name, source_row=row.source_row,
        source_cells={str(k): str(v) for k, v in (row.source_cells or {}).items()}, discipline=row.discipline,
        item_code=row.item_code, description_raw=row.description_raw or "",
        description_normalized=row.description_normalized, unit_raw=row.unit_raw,
        unit_normalized=row.unit_normalized, dimension=dict(row.dimension or {}),
        parent_context=list(row.parent_context or []), attributes=dict(row.attributes or {}),
        remarks=row.remarks, existing=existing, target=dict(row.target or {}), status=row.status or "pending")


def load_requirement(req_id) -> EngineeringRequirementModel:
    with session_scope() as s:
        row = s.get(EngineeringRequirement, _uuid(req_id, "requirement id"))
        if row is None:
            raise AnswerNotFound("requirement not found")
        return requirement_model(row)


# ---------------------------------------------------------------------------------------------- cache key
def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


def requirement_content(req: EngineeringRequirementModel) -> dict:
    """What the requirement asks - not where it sits (two rows asking the same thing may share an answer only
    when everything else in the key matches too)."""
    return {"description": req.description_normalized or req.description_raw, "description_raw": req.description_raw,
            "unit": req.unit_normalized or req.unit_raw, "dimension": {k: (req.dimension or {}).get(k)
                                                                         for k in ("kind", "label")},
            "parent_context": req.parent_context,
            "attributes": {k: v for k, v in (req.attributes or {}).items() if k != "_evidence_probe"},  # bookkeeping
            "remarks": req.remarks,
            "discipline": req.discipline, "item_code": req.item_code}


def evidence_fingerprint(evidence: list) -> list[str]:
    out = []
    for e in evidence or []:
        e = e if isinstance(e, EvidenceItem) else EvidenceItem(**{**{k: None for k in (
            "ref_kind", "ref_id", "document_version_id", "page_id", "page_number")}, **dict(e)})
        out.append(_h({"ref": [e.ref_kind, e.ref_id], "doc": [e.document_version_id, e.doc_number, e.revision],
                       "page": [e.page_id, e.page_number, e.region_id], "bbox": e.bbox,
                       "text": e.source_text, "extracted": e.extracted, "method": e.retrieval_method}))
    return sorted(out)


def _config_fingerprint() -> dict:
    out = {}
    for key in ("copilot_calc_policy", "copilot_validation_policy"):
        p = load_policy(key)
        out[key] = [p.get("_version"), p.get("_hash")]
    try:
        from eidos.registry import get_profile

        prof = (get_profile("generic") or {}).get("copilot") or {}
        out["copilot"] = _h({k: v for k, v in prof.items() if k not in ("concurrency",)})
    except Exception:  # noqa: BLE001
        out["copilot"] = None
    return out


def answer_key(req: EngineeringRequirementModel, plan_key: str | None, retrieval_key: str | None,
               evidence: list | None) -> str:
    return _h({"req": requirement_content(req), "plan": plan_key, "retrieval": retrieval_key,
               "evidence": evidence_fingerprint(evidence or []), "unit": req.unit_normalized or req.unit_raw,
               "config": _config_fingerprint()})[:64]


# ---------------------------------------------------------------------------------------------- model <-> rows
def _evidence_rows(answer_id: uuid.UUID, answer: EngineeringAnswerModel) -> list[AnswerEvidence]:
    base = datetime.now(UTC)
    rows = []
    for i, e in enumerate(answer.evidence):
        rows.append(AnswerEvidence(
            answer_id=answer_id, ref_kind=(e.ref_kind or None) and str(e.ref_kind)[:16],
            ref_id=_maybe_uuid(e.ref_id), document_version_id=_maybe_uuid(e.document_version_id),
            doc_number=(e.doc_number or None) and str(e.doc_number)[:128],
            revision=(e.revision or None) and str(e.revision)[:32], page_id=_maybe_uuid(e.page_id),
            page_number=e.page_number, region_id=_maybe_uuid(e.region_id), bbox=e.bbox,
            source_type=(e.source_type or None) and str(e.source_type)[:32], source_text=e.source_text,
            graph_node_ids=[str(x) for x in e.graph_node_ids], graph_edge_ids=[str(x) for x in e.graph_edge_ids],
            retrieval_method=(e.retrieval_method or None) and str(e.retrieval_method)[:32], score=e.score,
            role=(e.role or "support")[:16], created_at=base + timedelta(microseconds=i)))  # keeps the order
    return rows


def _evidence_items(rows: list[AnswerEvidence], checks: list[dict]) -> list[EvidenceItem]:
    out = []
    for i, r in enumerate(rows):
        c = checks[i] if i < len(checks) and isinstance(checks[i], dict) else {}
        out.append(EvidenceItem(
            ref_kind=r.ref_kind, ref_id=str(r.ref_id) if r.ref_id else c.get("ref"),
            document_version_id=str(r.document_version_id) if r.document_version_id else None,
            doc_number=r.doc_number, revision=r.revision, page_id=str(r.page_id) if r.page_id else None,
            page_number=r.page_number, region_id=str(r.region_id) if r.region_id else None, bbox=r.bbox,
            source_type=r.source_type, source_text=r.source_text, graph_node_ids=list(r.graph_node_ids or []),
            graph_edge_ids=list(r.graph_edge_ids or []), retrieval_method=r.retrieval_method, score=r.score,
            role=r.role or "support", extracted=dict(c.get("extracted") or {})))
    return out


def _ev_rows(s: Session, answer_id) -> list[AnswerEvidence]:
    return list(s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == answer_id)
                          .order_by(AnswerEvidence.created_at, AnswerEvidence.id)))


def to_model(s: Session, row: EngineeringAnswer) -> EngineeringAnswerModel:
    ev = _evidence_items(_ev_rows(s, row.id), (row.validation or {}).get("evidence_checks") or [])
    return EngineeringAnswerModel(requirement_id=str(row.requirement_id), value=row.value, status=row.status,
                                  basis=row.basis, evidence=ev, calculation=row.calculation,
                                  validation=dict(row.validation or {}), confidence=row.confidence,
                                  reasoning=row.reasoning)


def effective_value(row: EngineeringAnswer) -> dict | None:
    """What an approval writes: the engineer's correction, else the computed value."""
    return row.corrected_value if row.corrected_value else row.value


# ---------------------------------------------------------------------------------------------- persist
def persist(answer: EngineeringAnswerModel, *, plan_key: str | None = None, retrieval_key: str | None = None,
            answer_key: str | None = None, models: dict | None = None, run_id=None,
            s: Session | None = None) -> str:
    """Store the answer as the requirement's current one (the previous one is superseded). Returns its id."""
    def _do(sess: Session) -> str:
        rid = _uuid(answer.requirement_id, "requirement id")
        req = sess.scalar(select(EngineeringRequirement).where(EngineeringRequirement.id == rid).with_for_update())
        if req is None:
            raise AnswerNotFound("requirement not found")
        sess.execute(update(EngineeringAnswer).where(EngineeringAnswer.requirement_id == rid,
                                                     EngineeringAnswer.superseded.is_(False))
                     .values(superseded=True))
        validation = _jsonable(answer.validation or {})
        if run_id:
            validation["run_id"] = str(run_id)
        row = EngineeringAnswer(requirement_id=rid, value=_jsonable(answer.value) if answer.value else None,
                                status=answer.status, basis=answer.basis, confidence=answer.confidence,
                                validation=validation, calculation=_jsonable(answer.calculation)
                                if answer.calculation else None, reasoning=answer.reasoning,
                                plan_key=plan_key, retrieval_key=retrieval_key, answer_key=answer_key,
                                models=_jsonable(models or {}), superseded=False)
        sess.add(row)
        sess.flush()
        from eidos.copilot import provenance

        ev_rows = _evidence_rows(row.id, answer)
        for ev, details in zip(ev_rows, provenance.evidence_details(sess, answer.evidence), strict=True):
            ev.details = details
            sess.add(ev)
        req.status = "failed" if validation.get("error") else "answered"
        sess.flush()
        provenance.upsert(sess, req, row, ev_rows, run_id=run_id)  # same transaction as the answer
        return str(row.id)
    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


def _retrieved_evidence(retrieval_key: str) -> list | None:
    """The evidence list Q stored under this retrieval-cache key (None when unknown)."""
    try:
        from eidos.copilot import caches

        hit = caches.get_retrieval(retrieval_key)
        return list(hit) if hit is not None else None
    except Exception as e:  # noqa: BLE001
        log.debug("retrieval cache unavailable: %s", e)
        return None


def cached_answer(req: EngineeringRequirementModel, plan_key: str | None, retrieval_key: str | None,
                  evidence: list | None = None) -> EngineeringAnswerModel | None:
    """An earlier answer with the same full cache key (requirement content, plan key, retrieval key, retrieved
    evidence ids + hashes, unit, calc / validation policy, copilot config), or None. Without `evidence` the list Q
    stored under `retrieval_key` is used; when that is unknown too, nothing is reused."""
    if not plan_key or not retrieval_key:
        return None
    if evidence is None:
        evidence = _retrieved_evidence(retrieval_key)
        if evidence is None:
            return None
    key = answer_key(req, plan_key, retrieval_key, evidence)
    with session_scope() as s:
        rows = list(s.scalars(select(EngineeringAnswer).where(EngineeringAnswer.answer_key == key)
                              .order_by(EngineeringAnswer.created_at.desc()).limit(20)))
        rows.sort(key=lambda r: (str(r.requirement_id) != str(req.id),))  # same requirement first
        for row in rows:
            v = row.validation or {}
            if v.get("error"):
                continue
            m = to_model(s, row)
            status = v.get("computed_status") or (row.status if row.status not in ("approved", "rejected")
                                                  else None)
            if not status:
                continue
            validation = {k: x for k, x in v.items() if k != "run_id"}
            validation["cache"] = {"hit": True, "from_answer": str(row.id)}
            return m.model_copy(update={"requirement_id": str(req.id), "status": status, "value": row.value,
                                        "validation": validation})
    return None


# ---------------------------------------------------------------------------------------------- read model
def evidence_out(r: AnswerEvidence, check: dict | None = None) -> dict:
    from eidos.api.common import crop_url, image_url

    pid = str(r.page_id) if r.page_id else None
    check = check or {}
    return {"id": str(r.id), "ref_kind": r.ref_kind, "ref_id": str(r.ref_id) if r.ref_id else check.get("ref"),
            "document_version_id": str(r.document_version_id) if r.document_version_id else None,
            "doc_number": r.doc_number, "revision": r.revision, "page_id": pid, "page_number": r.page_number,
            "region_id": str(r.region_id) if r.region_id else None, "bbox": r.bbox, "source_type": r.source_type,
            "source_text": r.source_text, "graph_node_ids": r.graph_node_ids, "graph_edge_ids": r.graph_edge_ids,
            "retrieval_method": r.retrieval_method, "score": r.score, "role": r.role,
            "extracted": check.get("extracted") or {}, "location": check.get("location"),
            "image_url": image_url(pid), "crop_url": crop_url(pid, r.bbox)}


def requirement_out(r: EngineeringRequirement) -> dict:
    return {"id": str(r.id), "workbook_id": str(r.workbook_id), "sheet_name": r.sheet_name,
            "source_row": r.source_row, "source_cells": r.source_cells, "discipline": r.discipline,
            "item_code": r.item_code, "description_raw": r.description_raw,
            "description_normalized": r.description_normalized, "unit_raw": r.unit_raw,
            "unit_normalized": r.unit_normalized, "dimension": r.dimension, "parent_context": r.parent_context,
            "attributes": r.attributes, "remarks": r.remarks, "existing": r.existing, "target": r.target,
            "status": r.status}


def answer_out(row: EngineeringAnswer, req: EngineeringRequirement | None = None,
               evidence: list[AnswerEvidence] | None = None) -> dict:
    v = row.validation or {}
    out = {"id": str(row.id), "requirement_id": str(row.requirement_id), "value": row.value,
           "corrected_value": row.corrected_value, "effective_value": effective_value(row), "status": row.status,
           "computed_status": v.get("computed_status"), "group": REVIEW_GROUPS.get(row.status, row.status),
           "basis": row.basis, "confidence": row.confidence, "reasoning": row.reasoning,
           "calculation": row.calculation, "validation": {k: x for k, x in v.items() if k != "evidence_checks"},
           "plan_key": row.plan_key, "retrieval_key": row.retrieval_key, "answer_key": row.answer_key,
           "models": row.models, "reviewed_by": row.reviewed_by, "review_note": row.review_note,
           "superseded": row.superseded, "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at)}
    if req is not None:
        out.update({"sheet_name": req.sheet_name, "source_row": req.source_row,
                    "cell": (req.target or {}).get("cell"), "description": req.description_raw,
                    "unit": req.unit_normalized or req.unit_raw, "dimension": req.dimension,
                    "item_code": req.item_code, "parent_context": req.parent_context,
                    "requirement_status": req.status})
    if evidence is not None:
        checks = v.get("evidence_checks") or []
        out["evidence"] = [evidence_out(r, checks[i] if i < len(checks) else None) for i, r in enumerate(evidence)]
    return out


def current_answers(s: Session, workbook_id) -> list[tuple[EngineeringAnswer, EngineeringRequirement]]:
    q = (select(EngineeringAnswer, EngineeringRequirement)
         .join(EngineeringRequirement, EngineeringRequirement.id == EngineeringAnswer.requirement_id)
         .where(EngineeringRequirement.workbook_id == _uuid(workbook_id, "workbook id"),
                EngineeringAnswer.superseded.is_(False))
         .order_by(EngineeringRequirement.sheet_name, EngineeringRequirement.source_row,
                   EngineeringRequirement.id))
    return [(a, r) for a, r in s.execute(q).all()]


def list_answers(workbook_id, *, status: str | list[str] | None = None, sheet: str | None = None,
                 limit: int = 5000, offset: int = 0) -> list[dict]:
    statuses = [x.strip() for x in (status.split(",") if isinstance(status, str) else status or []) if x.strip()]
    with session_scope() as s:
        if s.get(Workbook, _uuid(workbook_id, "workbook id")) is None:
            raise AnswerNotFound("workbook not found")
        rows = current_answers(s, workbook_id)
        out = []
        for a, r in rows:
            if statuses and a.status not in statuses:
                continue
            if sheet and r.sheet_name != sheet:
                continue
            out.append(answer_out(a, r))
        return out[offset:offset + limit]


def get_answer(answer_id) -> dict:
    with session_scope() as s:
        a = s.get(EngineeringAnswer, _uuid(answer_id, "answer id"))
        if a is None:
            raise AnswerNotFound("answer not found")
        r = s.get(EngineeringRequirement, a.requirement_id)
        out = answer_out(a, r, _ev_rows(s, a.id))
        out["requirement"] = requirement_out(r) if r else None
        hist = s.scalars(select(EngineeringAnswer).where(EngineeringAnswer.requirement_id == a.requirement_id)
                         .order_by(EngineeringAnswer.created_at.desc()).limit(20))
        out["history"] = [{"id": str(h.id), "status": h.status, "value": h.value, "superseded": h.superseded,
                           "created_at": _iso(h.created_at)} for h in hist]
        apps = s.scalars(select(HitlApproval).where(HitlApproval.target_kind == "answer",
                                                    HitlApproval.target_id == a.id)
                         .order_by(HitlApproval.created_at.desc()))
        out["approvals"] = [{"id": str(x.id), "action": x.action, "actor": x.actor, "note": x.note,
                             "before": x.before, "after": x.after, "created_at": _iso(x.created_at)} for x in apps]
        return out


# ---------------------------------------------------------------------------------------------- HITL #2
def _snap(a: EngineeringAnswer) -> dict:
    return _jsonable({"status": a.status, "value": a.value, "corrected_value": a.corrected_value,
                      "review_note": a.review_note, "reviewed_by": a.reviewed_by})


def _hitl(s: Session, a: EngineeringAnswer, req: EngineeringRequirement, action: str, before: dict, actor: str,
          note: str | None, request=None) -> None:
    from eidos.audit import record
    from eidos.copilot import provenance

    s.add(HitlApproval(workbook_id=req.workbook_id, stage="results", target_kind="answer", target_id=a.id,
                       action=action, before=before, after=_snap(a), actor=actor or "engineer", note=note))
    s.flush()
    provenance.sync_review(s, a, req, action, actor or "engineer", note)
    cell = f"{req.sheet_name}!{(req.target or {}).get('cell')}"
    record(s, f"copilot.answer_{action}", "copilot_answer", a.id,
           f"{action.capitalize()} {cell}: {effective_value(a)} ({a.status})",
           {"workbook_id": str(req.workbook_id), "requirement_id": str(req.id), "cell": cell, "before": before,
            "after": _snap(a), "note": note}, request=request, actor=actor or "engineer")


def _lock_answer(s: Session, answer_id) -> tuple[EngineeringAnswer, EngineeringRequirement]:
    a = s.scalar(select(EngineeringAnswer).where(EngineeringAnswer.id == _uuid(answer_id, "answer id"))
                 .with_for_update())
    if a is None:
        raise AnswerNotFound("answer not found")
    if a.superseded:
        raise AnswerConflict("this answer was superseded by a newer one; review the current answer")
    return a, s.get(EngineeringRequirement, a.requirement_id)


def approve(answer_id, *, actor: str = "engineer", note: str | None = None, request=None) -> dict:
    with session_scope() as s:
        a, req = _lock_answer(s, answer_id)
        if not effective_value(a) or (effective_value(a) or {}).get("value") is None:
            raise AnswerConflict("there is no value to approve; correct it (with the right value) or reject it")
        before = _snap(a)
        a.status, a.reviewed_by, a.review_note = "approved", actor, note if note is not None else a.review_note
        _hitl(s, a, req, "approve", before, actor, note, request)
        s.flush()
        return answer_out(a, req)


def correct(answer_id, corrected_value: dict | Any, *, actor: str = "engineer", note: str | None = None,
            request=None) -> dict:
    """The engineer's value replaces the computed one in the export (status approved); both are kept."""
    if not isinstance(corrected_value, dict):
        corrected_value = {"value": corrected_value}
    num = parse_number(corrected_value.get("value"))
    if corrected_value.get("value") in (None, ""):
        raise AnswerInvalid("corrected_value.value is required (a blank is never 0)")
    if num is not None and num < 0:
        raise AnswerInvalid("a quantity cannot be negative")
    with session_scope() as s:
        a, req = _lock_answer(s, answer_id)
        before = _snap(a)
        unit = corrected_value.get("unit") or (a.value or {}).get("unit") or req.unit_normalized or req.unit_raw
        val = corrected_value.get("value")
        if num is not None and isinstance(val, str):
            val = int(num) if num == int(num) else num
        a.corrected_value = {"value": val, "unit": unit}
        a.status, a.reviewed_by, a.review_note = "approved", actor, note
        _hitl(s, a, req, "correct", before, actor, note, request)
        s.flush()
        out = answer_out(a, req)
    _learn(answer_id, "correct", actor, note)
    return out


def reject(answer_id, *, actor: str = "engineer", note: str | None = None, request=None) -> dict:
    with session_scope() as s:
        a, req = _lock_answer(s, answer_id)
        before = _snap(a)
        a.status, a.reviewed_by, a.review_note = "rejected", actor, note
        _hitl(s, a, req, "reject", before, actor, note, request)
        s.flush()
        out = answer_out(a, req)
    _learn(answer_id, "reject", actor, note)
    return out


def _learn(answer_id, action: str, actor: str, note: str | None) -> None:
    """Copilot memory (eidos.copilot.learning) after the HITL #2 decision committed: a reason-coded note on how to
    read this kind of item, never the value. Never fails or rolls back the decision."""
    try:
        from eidos.copilot import learning

        learning.on_answer_reviewed(answer_id, action, actor=actor or "engineer", comment=note)
    except Exception as e:  # noqa: BLE001
        log.warning("copilot memory learning after %s failed: %s", action, e)


def flag(answer_id, *, actor: str = "engineer", note: str | None = None, request=None) -> dict:
    """Send the answer back to review (status needs_review) with the engineer's comment; HitlApproval "flag"."""
    with session_scope() as s:
        a, req = _lock_answer(s, answer_id)
        before = _snap(a)
        a.status, a.reviewed_by = "needs_review", actor
        a.review_note = note if note is not None else a.review_note
        _hitl(s, a, req, "flag", before, actor, note, request)
        s.flush()
        return answer_out(a, req)


def bulk_approve(workbook_id, *, statuses: list[str] | None = None, sheet: str | None = None,
                 min_confidence: float | None = None, actor: str = "engineer", note: str | None = None,
                 request=None) -> dict:
    """Approve every current answer in `statuses` (default: the policy's bulk-approvable ones - supported,
    calculated) that has a value. needs_review / conflict / not_found are never bulk-approved."""
    policy = load_policy("copilot_validation_policy")
    allowed = set(policy.get("bulk_approvable_statuses") or ["supported", "calculated"])
    statuses = list(statuses or sorted(allowed))
    bad = sorted(set(statuses) - allowed)
    if bad:
        raise AnswerInvalid(f"status(es) {bad} need individual review; bulk approval allows {sorted(allowed)}")
    approved, skipped = [], 0
    with session_scope() as s:
        if s.get(Workbook, _uuid(workbook_id, "workbook id")) is None:
            raise AnswerNotFound("workbook not found")
        for a, req in current_answers(s, workbook_id):
            if a.status not in statuses or (sheet and req.sheet_name != sheet):
                continue
            if not a.value or a.value.get("value") is None or (
                    min_confidence is not None and (a.confidence or 0.0) < float(min_confidence)):
                skipped += 1
                continue
            before = _snap(a)
            a.status, a.reviewed_by, a.review_note = "approved", actor, note
            s.add(HitlApproval(workbook_id=req.workbook_id, stage="results", target_kind="answer", target_id=a.id,
                               action="approve", before=before, after=_snap(a), actor=actor, note=note or "bulk"))
            from eidos.copilot import provenance

            provenance.sync_review(s, a, req, "approve", actor, note or "bulk")
            approved.append(str(a.id))
        from eidos.audit import record

        record(s, "copilot.answer_bulk_approve", "copilot_workbook", workbook_id,
               f"Bulk approved {len(approved)} answer(s) ({', '.join(statuses)})",
               {"statuses": statuses, "sheet": sheet, "min_confidence": min_confidence, "count": len(approved),
                "skipped": skipped}, request=request, actor=actor)
    return {"approved": len(approved), "skipped": skipped, "answer_ids": approved, "statuses": statuses}


def status_counts(workbook_id) -> dict:
    """{total, answered, by_status (answer status, else requirement status), answers_by_status (current answers
    only), requirements_by_sheet, by_sheet: {sheet: {status: n}}}."""
    from collections import Counter

    with session_scope() as s:
        reqs = list(s.execute(select(EngineeringRequirement.id, EngineeringRequirement.sheet_name,
                                     EngineeringRequirement.status)
                              .where(EngineeringRequirement.workbook_id == _uuid(workbook_id, "workbook id"))))
        cur = {str(a.requirement_id): a.status for a, _r in current_answers(s, workbook_id)}
    by_status: Counter = Counter()
    by_sheet: dict[str, Counter] = {}
    req_by_sheet: Counter = Counter()
    for rid, sheet, rstatus in reqs:
        st = cur.get(str(rid)) or rstatus or "pending"
        by_status[st] += 1
        by_sheet.setdefault(sheet, Counter())[st] += 1
        req_by_sheet[sheet] += 1
    return {"total": len(reqs), "answered": len(cur), "by_status": dict(by_status),
            "answers_by_status": dict(Counter(cur.values())), "requirements_by_sheet": dict(req_by_sheet),
            "by_sheet": {k: dict(v) for k, v in by_sheet.items()}}
