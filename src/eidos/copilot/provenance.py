"""Cell-level provenance, diagnosis and review (package P). Contract: docs/COPILOT_VIEWER_CONTRACTS.md.

- **Fill time.** `answers.persist` calls `upsert(s, req, answer, evidence_rows)` in the same transaction: one
  `CellProvenance` row per target cell (`stable_id("cell_provenance", workbook_id, sheet, cell)`) with the value,
  the original AI value, the fill method (ruleset mapping), status, the frozen `AnswerEvidence` ids, the normalized
  calculation / validation / model and a history entry `ai_fill`. A re-run bumps `version` and appends history.
  `evidence_details(s, evidence)` builds `AnswerEvidence.details` (document, page / crop links, locator,
  extracted, rejection reasons, raw ids) at persist time.
- **Review.** `review(...)` checks the decision against the ruleset (`review_decisions` per status; else 409) and
  delegates to `answers.approve / correct / flag / reject`; those call `sync_review` in their own transaction, so
  every entry point (the cell review endpoint, the answer endpoints, bulk approval) keeps the provenance row in
  step: history, version bump, review block. An edit keeps `original_ai_value` and flags the formula cells that
  depend on the cell (transitively, across sheets - `eidos.copilot.dependents`).
- **Diagnosis.** `diagnosis(workbook_id, sheet, address)` returns the display-ready explanation of one cell. The
  part that only changes with the row is cached by (provenance_id, version) in an LRU sized by the ruleset
  (`diagnosis_cache_size`); the dependents' recheck flags are read live.

All labels, colours, the fill-method mapping and the allowed decisions come from ruleset `copilot_viewer`
(config/seed/copilot/viewer.yaml); `VIEWER_DEFAULTS` below is identical, so a missing ruleset behaves the same.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from eidos.copilot.answers import AnswerConflict, AnswerInvalid, AnswerNotFound
from eidos.db.models import (
    AnswerEvidence,
    CellProvenance,
    Document,
    DocumentVersion,
    EngineeringAnswer,
    EngineeringRequirement,
    Page,
    Workbook,
)
from eidos.db.session import session_scope
from eidos.ids import stable_id

log = logging.getLogger("eidos.copilot.provenance")

RULESET = "copilot_viewer"

# Identical to config/seed/copilot/viewer.yaml (tests/copilot_viewer asserts it).
VIEWER_DEFAULTS: dict[str, Any] = {
    "status_groups": {
        "needs_review": ["needs_review", "conflict"],
        "filled": ["supported", "calculated"],
        "approved": ["approved"],
        "unresolved": ["not_found", "rejected", "pending"],
    },
    "status_group_labels": {"needs_review": "Needs review", "filled": "Filled by Copilot", "approved": "Approved",
                            "unresolved": "Unresolved"},
    "needs_review_statuses": ["needs_review", "conflict"],
    "status_styles": {
        "supported": {"label": "Evidence supported", "bg": "#DDEBF7", "fg": "#1F3864", "border": "#5B9BD5"},
        "calculated": {"label": "Calculated", "bg": "#E2EFDA", "fg": "#375623", "border": "#70AD47"},
        "needs_review": {"label": "Needs review", "bg": "#FFEB9C", "fg": "#7F6000", "border": "#BF9000"},
        "conflict": {"label": "Conflict", "bg": "#F8CBAD", "fg": "#843C0C", "border": "#C55A11"},
        "not_found": {"label": "Not found", "bg": "#EDEDED", "fg": "#595959", "border": "#A6A6A6"},
        "approved": {"label": "Approved", "bg": "#C6EFCE", "fg": "#006100", "border": "#00B050"},
        "rejected": {"label": "Rejected", "bg": "#D9D9D9", "fg": "#404040", "border": "#7F7F7F"},
        "pending": {"label": "Pending", "bg": "#FFFFFF", "fg": "#404040", "border": "#BFBFBF"},
    },
    "fill_methods": {
        "extracted": {"label": "Extracted", "marker": "E", "description": "The value is stated directly in the cited source."},
        "aggregated": {"label": "Aggregated", "marker": "Σ", "description": "The sum of distinct records found in the sources "
                                                             "(duplicates counted once)."},
        "calculated": {"label": "Calculated", "marker": "ƒ", "description": "Computed deterministically from evidenced inputs "
                                                             "(the model never does the arithmetic)."},
        "inferred": {"label": "Inferred", "marker": "I", "description": "Read by a vision model from a drawing image; needs an "
                                                         "engineer check."},
        "manual": {"label": "Manual", "marker": "M", "description": "Entered by an engineer during review; the Copilot value is "
                                                     "kept as the original."},
        "not_found": {"label": "Not found", "marker": "∅", "description": "No usable source states this value; the cell is left "
                                                           "blank (never 0)."},
    },
    "fill_method_rules": [
        {"when": {"has_value": False}, "method": "not_found"},
        {"when": {"inferred": True}, "method": "inferred"},
        {"when": {"vision_evidence": True, "basis": "direct_extraction"}, "method": "inferred"},
        {"when": {"basis": "direct_extraction"}, "method": "extracted"},
        {"when": {"basis": "aggregated"}, "method": "aggregated"},
        {"when": {"basis": "calculated"}, "method": "calculated"},
    ],
    "default_fill_method": "not_found",
    "edit_fill_method": "manual",
    "review_decisions": {
        "supported": ["approve", "edit", "flag", "reject"],
        "calculated": ["approve", "edit", "flag", "reject"],
        "needs_review": ["approve", "edit", "reject"],
        "conflict": ["edit", "reject"],
        "not_found": ["edit", "reject"],
        "approved": ["edit", "flag", "reject"],
        "rejected": ["approve", "edit"],
        "pending": [],
    },
    "decision_labels": {"approve": "Approve", "edit": "Edit value", "flag": "Flag for review", "reject": "Reject"},
    "check_labels": {
        "unit_check": "Unit",
        "source_support": "Source support",
        "arithmetic_check": "Arithmetic",
        "location_check": "Location",
        "revision_check": "Revision",
        "quantity_check": "Quantity",
        "conflict_check": "Conflicts",
        "attribute_check": "Size attributes",
    },
    "check_value_labels": {"passed": "Passed", "failed": "Failed", "not_applicable": "Not applicable"},
    "dependent_style": {"label": "Precedent changed - recheck", "marker": "#C00000", "border": "#C00000",
                        "bg": None},
    "edited_style": {"label": "Edited by engineer", "marker": "#7030A0"},
    "traceability_default": True,
    "traceability_sheet_name": "Traceability",
    "traceability_columns": ["Sheet", "Cell", "Field", "Value", "Unit", "Fill method", "Status", "Sources",
                             "Calculation", "Validation", "Reviewer", "Decision", "Comment", "Version"],
    "page_size": {"rows": 200, "cols": 80},
    "max_window_cells": 20000,
    "excerpt_chars": 600,
    "diagnosis_cache_size": 512,
    "workbook_cache_size": 3,
}

# answer validation key -> normalized check name
CHECK_MAP = {"unit_valid": "unit_check", "evidence_sufficient": "source_support", "location_valid": "location_check",
             "revision_valid": "revision_check", "quantity_valid": "quantity_check",
             "attributes_consistent": "attribute_check"}
CHECK_ORDER = ("unit_check", "source_support", "arithmetic_check", "location_check", "revision_check",
               "quantity_check", "conflict_check", "attribute_check")
DECISION_ACTION = {"approve": "approve", "correct": "edit", "reject": "reject", "flag": "flag"}


# ---------------------------------------------------------------------------------------------- errors
class CellNotFilled(AnswerNotFound):
    """The cell has no provenance (not filled by Copilot). `payload` = {cell, original_cell_value}."""

    def __init__(self, message: str, payload: dict):
        super().__init__(message)
        self.payload = payload


class DecisionNotAllowed(AnswerConflict):
    def __init__(self, message: str, allowed: list[str]):
        super().__init__(message)
        self.allowed = allowed


# ---------------------------------------------------------------------------------------------- config
def viewer_config() -> dict:
    """Effective `copilot_viewer` ruleset (code defaults deep-merged with the DB ruleset)."""
    from eidos.copilot.calc import load_policy

    return load_policy(RULESET, VIEWER_DEFAULTS)


def public_config() -> dict:
    """GET /viewer/config: the resolved ruleset (internal `_hash` dropped, `version` kept)."""
    cfg = viewer_config()
    out = {k: v for k, v in cfg.items() if not k.startswith("_")}
    out["version"] = cfg.get("_version", 0)
    return out


def allowed_decisions(status: str | None, cfg: dict | None = None) -> list[str]:
    cfg = cfg or viewer_config()
    return list((cfg.get("review_decisions") or {}).get(status or "", []) or [])


# ---------------------------------------------------------------------------------------------- helpers
def _now() -> str:
    return datetime.now(UTC).isoformat()


def _jsonable(v):
    return json.loads(json.dumps(v, default=str))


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


_ADDR = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d{1,7})$")


def norm_address(cell: str | None) -> str | None:
    """'$j$63' -> 'J63'; None when it is not a single A1 reference."""
    m = _ADDR.match(str(cell or "").strip())
    return f"{m.group(1).upper()}{int(m.group(2))}" if m else None


def provenance_id(workbook_id, sheet: str, cell: str) -> uuid.UUID:
    return stable_id("cell_provenance", str(workbook_id), sheet, norm_address(cell) or cell)


def _has_value(v: dict | None) -> bool:
    return isinstance(v, dict) and v.get("value") is not None and str(v.get("value")).strip() != ""


# ---------------------------------------------------------------------------------------------- normalization
def fill_method(*, basis: str | None, status: str | None, has_value: bool, inferred: bool = False,
                investigated: bool = False, vision_evidence: bool = False, cfg: dict | None = None) -> str:
    """Ruleset mapping (first matching rule wins). investigated = the targeted VLM step ran; vision_evidence = a
    supporting evidence item was actually read by the vision model."""
    cfg = cfg or viewer_config()
    facts = {"basis": basis, "status": status, "has_value": has_value, "inferred": inferred,
             "investigated": investigated, "vision_evidence": vision_evidence}
    for rule in cfg.get("fill_method_rules") or []:
        when = (rule or {}).get("when") or {}
        ok = True
        for k, want in when.items():
            got = facts.get(k)
            if isinstance(want, list):
                ok = got in want
            else:
                ok = got == want
            if not ok:
                break
        if ok and rule.get("method"):
            return str(rule["method"])
    return str(cfg.get("default_fill_method") or "not_found")


def _check_value(v) -> str:
    if v is True or v == "passed":
        return "passed"
    if v is False or v == "failed":
        return "failed"
    return "not_applicable"


def normalize_validation(validation: dict | None, *, has_value: bool, calculation: dict | None = None) -> dict:
    """Answer validation -> {unit_check, source_support, arithmetic_check, location_check, revision_check,
    quantity_check, conflict_check, attribute_check: passed|failed|not_applicable, issues: [...]}."""
    v = validation or {}
    out: dict[str, Any] = {name: "not_applicable" for name in CHECK_ORDER}
    for src, dst in CHECK_MAP.items():
        out[dst] = _check_value(v.get(src))
    arith = v.get("arithmetic_check")
    if arith is None and calculation:
        from eidos.copilot.calc import arithmetic_check

        arith = arithmetic_check(calculation)["status"]
    out["arithmetic_check"] = _check_value(arith)
    if v.get("conflict") or v.get("conflicts"):
        out["conflict_check"] = "failed"
    elif has_value:
        out["conflict_check"] = "passed"
    issues = [i for i in v.get("issues") or [] if isinstance(i, dict)]
    if isinstance(v.get("error"), dict):
        issues = issues or [{"check": "pipeline", "message": str(v["error"].get("error")), "severity": "error"}]
    out["issues"] = _jsonable(issues)
    return out


def normalize_calculation(calc: dict | None, evidence_ids: list[str | None]) -> dict | None:
    """{operation, formula, inputs:[{value, unit, label, evidence_index, converted_value?}], result} ->
    {expression, operation, inputs:[{name, label, value, unit, converted_value, converted_unit, evidence_id,
    evidence_ids}], result, display}."""
    if not isinstance(calc, dict) or not calc:
        return None

    def ev_id(i):
        return evidence_ids[i] if isinstance(i, int) and 0 <= i < len(evidence_ids) else None

    inputs = []
    for k, x in enumerate(calc.get("inputs") or []):
        if not isinstance(x, dict):
            continue
        idxs = x.get("evidence_indexes") or ([x["evidence_index"]] if isinstance(x.get("evidence_index"), int)
                                             else [])
        ids = [i for i in (ev_id(j) for j in idxs) if i]
        entry = {"name": str(x.get("name") or f"x{k + 1}"), "label": x.get("label"), "value": x.get("value"),
                 "unit": x.get("unit"), "converted_value": x.get("converted_value"),
                 "converted_unit": x.get("converted_unit"),
                 "evidence_id": ev_id(x.get("evidence_index")) or (ids[0] if ids else None), "evidence_ids": ids}
        for key in ("source", "constant", "reference", "attribute", "cell", "citation", "assumption"):
            if x.get(key) not in (None, ""):  # computed inputs (eidos.copilot.compute) cite config / workbook cells
                entry[key] = x[key]
        inputs.append(entry)
    result = calc.get("result") if isinstance(calc.get("result"), dict) else None
    expr = calc.get("formula") or calc.get("expression")
    display = None
    if expr:
        by_name = {x["name"]: x for x in inputs}

        def sub(m):
            x = by_name.get(m.group(0))
            if x is None:
                return m.group(0)
            return f"{x['value']}{(' ' + str(x['unit'])) if x.get('unit') else ''}"
        names = sorted(by_name, key=len, reverse=True)
        display = re.sub(r"\b(?:" + "|".join(re.escape(n) for n in names) + r")\b", sub, str(expr)) if names \
            else str(expr)
        if result and result.get("value") is not None:
            display += f" = {result.get('value')}{(' ' + str(result['unit'])) if result.get('unit') else ''}"
    out = {"expression": expr, "operation": calc.get("operation"), "inputs": inputs, "result": result,
           "display": display}
    for k in ("duplicates_dropped", "claimed_value", "output_unit", "conversions", "dimension_check", "assumptions",
              "rationale", "declared_units"):
        if calc.get(k) is not None:
            out[k] = calc[k]
    return _jsonable(out)


def normalize_model(models: dict | None, run_id=None) -> dict:
    m = models or {}
    pv = m.get("plan_versions") or {}
    adj = m.get("adjudication") or {}
    prompt_versions = {"planner": pv.get("prompt"), **(m.get("prompt_versions") or {})}
    return _jsonable({
        "provider": m.get("provider"),
        "model_name": adj.get("model") or pv.get("llm_model") or pv.get("model") or m.get("model"),
        "run_id": str(run_id) if run_id else None,
        "prompt_versions": {k: v for k, v in prompt_versions.items() if v is not None},
        "cached": bool(m.get("cached")), "investigated": bool(m.get("investigated"))})


# ---------------------------------------------------------------------------------------------- evidence details
def _doc_index(s: Session, version_ids: set[uuid.UUID]) -> dict[uuid.UUID, dict]:
    if not version_ids:
        return {}
    rows = s.execute(select(DocumentVersion.id, DocumentVersion.revision, Document.filename, Document.title,
                            Document.metadata_)
                     .join(Document, Document.id == DocumentVersion.document_id)
                     .where(DocumentVersion.id.in_(version_ids)))
    out = {}
    for vid, rev, filename, title, meta in rows:
        meta = meta or {}
        out[vid] = {"filename": filename, "title": title, "revision": rev,
                    "doc_number": meta.get("doc_number") or meta.get("document_number")}
    return out


def _page_index(s: Session, page_ids: set[uuid.UUID]) -> dict[uuid.UUID, dict]:
    if not page_ids:
        return {}
    rows = s.execute(select(Page.id, Page.printed_label, Page.page_number).where(Page.id.in_(page_ids)))
    return {pid: {"printed_label": lab, "page_number": num} for pid, lab, num in rows}


def _get(e, k):
    return e.get(k) if isinstance(e, dict) else getattr(e, k, None)


def evidence_details(s: Session, evidence: list) -> list[dict]:
    """Per evidence item (EvidenceItem or dict, in order): the `AnswerEvidence.details` block."""
    from eidos.api.common import crop_url, image_url

    vids = {u for u in (_maybe_uuid(_get(e, "document_version_id")) for e in evidence or []) if u}
    pids = {u for u in (_maybe_uuid(_get(e, "page_id")) for e in evidence or []) if u}
    try:
        docs = _doc_index(s, vids)
        pages = _page_index(s, pids)
    except Exception as e:  # noqa: BLE001 - a lookup problem must never block persisting an answer
        log.warning("evidence document lookup failed: %s", e)
        docs, pages = {}, {}
    out = []
    for e in evidence or []:
        extracted = dict(_get(e, "extracted") or {})
        vid = _maybe_uuid(_get(e, "document_version_id"))
        pid = _maybe_uuid(_get(e, "page_id"))
        rid = _maybe_uuid(_get(e, "region_id"))
        doc = docs.get(vid) if vid else None
        page = pages.get(pid) if pid else None
        bbox = _get(e, "bbox")
        raw = {k: str(_get(e, k)) for k in ("ref_id", "document_version_id", "page_id", "region_id")
               if _get(e, k) not in (None, "") and _maybe_uuid(_get(e, k)) is None}
        locator = {"page_number": _get(e, "page_number") or (page or {}).get("page_number"),
                   "printed_label": (page or {}).get("printed_label"),
                   "region_id": str(rid) if rid else _get(e, "region_id"), "bbox": bbox}
        sheet = extracted.get("sheet") or extracted.get("sheet_name")
        row = extracted.get("row") if extracted.get("row") is not None else extracted.get("source_row")
        if sheet is not None or row is not None:
            locator.update({"sheet": sheet, "row": row})
        out.append(_jsonable({
            "extracted": extracted,
            "document": {"version_id": str(vid) if vid else _get(e, "document_version_id"),
                         "filename": (doc or {}).get("filename"), "title": (doc or {}).get("title"),
                         "doc_number": _get(e, "doc_number") or (doc or {}).get("doc_number")},
            "revision": _get(e, "revision") or (doc or {}).get("revision"),
            "page_url": image_url(str(pid)) if pid else None,
            "crop_url": crop_url(str(pid), bbox) if pid else None,
            "locator": locator,
            "rejection_reasons": list(extracted.get("rejection_reasons") or []),
            "raw_ids": raw,
        }))
    return out


# ---------------------------------------------------------------------------------------------- fill time
def _vision_evidence(ev_rows) -> bool:
    for e in ev_rows or []:
        if getattr(e, "role", None) == "rejected":
            continue
        methods = str(getattr(e, "retrieval_method", "") or "").split("+")
        extracted = (getattr(e, "details", None) or {}).get("extracted") or {}
        if "vlm" in methods or extracted.get("status") == "inferred":
            return True
    return False


def spec_statuses(s: Session, rows: list[CellProvenance]) -> dict[str, str]:
    """{cell address or "sheet!address": spec status} of provenance rows, computed live from their answers and
    requirements (two bulk reads; the DB keeps its own statuses). Keyed by "sheet!address"."""
    try:
        from eidos.copilot.status import spec_status, status_config

        cfg = status_config()
        aids = [r.answer_id for r in rows if r.answer_id]
        rids = [r.requirement_id for r in rows if r.requirement_id]
        answers = {a.id: a for a in s.scalars(select(EngineeringAnswer).where(EngineeringAnswer.id.in_(aids)))} \
            if aids else {}
        reqs = {q.id: q for q in s.scalars(select(EngineeringRequirement).where(
            EngineeringRequirement.id.in_(rids)))} if rids else {}
        return {f"{r.sheet_name}!{r.cell_address}": spec_status(answers.get(r.answer_id),
                                                               reqs.get(r.requirement_id), cfg=cfg)
                for r in rows if r.answer_id in answers}
    except Exception as e:  # noqa: BLE001 - a view only; never fails the viewer
        log.debug("spec statuses unavailable: %s", e)
        return {}


def _status_view(ans, req) -> dict:
    """{spec_status, spec_status_label, confidence_factors, acceptance, calculation_errors?, sufficiency?,
    applicability?} for the diagnosis payload (additive keys)."""
    try:
        from eidos.copilot.status import describe

        out = describe(ans, req)
    except Exception as e:  # noqa: BLE001
        log.debug("spec status unavailable: %s", e)
        out = {"spec_status": None, "spec_status_label": None}
    v = (ans.validation or {}) if ans is not None else {}
    out["confidence_factors"] = v.get("confidence_factors")
    out["acceptance"] = v.get("acceptance")
    return out


def _ai_fill_method(ans: EngineeringAnswer, cfg: dict, ev_rows=None) -> str:
    v = ans.validation or {}
    calc_info = v.get("calc") or {}
    return fill_method(basis=ans.basis, status=ans.status, has_value=_has_value(ans.value),
                       inferred=bool(calc_info.get("inferred")), investigated=bool(v.get("investigated")),
                       vision_evidence=_vision_evidence(ev_rows), cfg=cfg)


def upsert(s: Session, req: EngineeringRequirement, ans: EngineeringAnswer, ev_rows: list[AnswerEvidence], *,
           run_id=None, actor: str = "copilot", cfg: dict | None = None) -> CellProvenance | None:
    """Write (or re-write on a re-run) the provenance row of the requirement's target cell from a persisted
    answer and its evidence rows (in evidence order). None when the requirement has no target cell."""
    cell = norm_address((req.target or {}).get("cell"))
    if not cell:
        return None
    cfg = cfg or viewer_config()
    pid = provenance_id(req.workbook_id, req.sheet_name, cell)
    ev_ids = [str(r.id) for r in ev_rows]
    used = [str(r.id) for r in ev_rows if (r.role or "support") != "rejected"]
    value = _jsonable(ans.value) if _has_value(ans.value) else None
    run = run_id or (ans.validation or {}).get("run_id")
    method = _ai_fill_method(ans, cfg, ev_rows)
    entry_base = {"at": _now(), "actor": actor, "action": "ai_fill", "value": value, "status": ans.status,
                  "fill_method": method, "answer_id": str(ans.id), "run_id": str(run) if run else None,
                  "comment": None}
    fields = {"requirement_id": req.id, "answer_id": ans.id, "field_name": (req.target or {}).get("field"),
              "value": value, "original_ai_value": copy.deepcopy(value), "fill_method": method,
              "status": ans.status, "evidence_ids": used,
              "calculation": normalize_calculation(ans.calculation, ev_ids),
              "validation": normalize_validation(ans.validation, has_value=value is not None,
                                                 calculation=ans.calculation),
              "model": normalize_model(ans.models, run), "review": {}, "needs_recheck": False}
    row = s.get(CellProvenance, pid, with_for_update=True)
    if row is None:
        row = CellProvenance(id=pid, workbook_id=req.workbook_id, sheet_name=req.sheet_name, cell_address=cell,
                             version=1, history=[{"version": 1, **entry_base}], dependents=[], **fields)
        s.add(row)
    else:
        for k, v in fields.items():
            setattr(row, k, v)
        row.version = int(row.version or 0) + 1
        row.history = [*(row.history or []), {"version": row.version, **entry_base}]
    s.flush()
    return row


def backfill(workbook_id) -> int:
    """Provenance rows for current answers persisted before provenance existed. Returns the number written."""
    from eidos.copilot.answers import current_answers

    n = 0
    with session_scope() as s:
        cfg = viewer_config()
        for a, r in current_answers(s, workbook_id):
            cell = norm_address((r.target or {}).get("cell"))
            if not cell or s.get(CellProvenance, provenance_id(r.workbook_id, r.sheet_name, cell)) is not None:
                continue
            evs = list(s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == a.id)
                                 .order_by(AnswerEvidence.created_at, AnswerEvidence.id)))
            upsert(s, r, a, evs, cfg=cfg)
            if a.status in ("approved", "rejected"):
                sync_review(s, a, r, "approve" if a.status == "approved" else "reject",
                            a.reviewed_by or "engineer", a.review_note, cfg=cfg, mark=False)
            n += 1
    return n


# ---------------------------------------------------------------------------------------------- review sync
def sync_review(s: Session, a: EngineeringAnswer, req: EngineeringRequirement, action: str, actor: str,
                note: str | None, *, cfg: dict | None = None, mark: bool = True) -> CellProvenance | None:
    """Mirror one HITL action on the answer (approve | correct | reject | flag) into the provenance row:
    current value (the correction wins), status, review block, version + 1, history. A correction keeps
    `original_ai_value`, switches the fill method to the ruleset's `edit_fill_method` and flags dependents."""
    cell = norm_address((req.target or {}).get("cell"))
    if not cell:
        return None
    cfg = cfg or viewer_config()
    row = s.get(CellProvenance, provenance_id(req.workbook_id, req.sheet_name, cell), with_for_update=True)
    if row is None:  # answered before provenance existed
        evs = list(s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == a.id)
                             .order_by(AnswerEvidence.created_at, AnswerEvidence.id)))
        row = upsert(s, req, a, evs, cfg=cfg)
        if row is None:
            return None
    decision = DECISION_ACTION.get(action, action)
    eff = a.corrected_value if a.corrected_value else a.value
    row.answer_id = a.id
    row.status = a.status
    row.value = _jsonable(eff) if _has_value(eff) else None
    if action == "correct":
        row.fill_method = str(cfg.get("edit_fill_method") or "manual")
    if action in ("approve", "correct"):
        row.needs_recheck = False
    at = _now()
    row.review = {"decision": decision, "reviewer": actor, "comment": note, "at": at}
    row.version = int(row.version or 0) + 1
    row.history = [*(row.history or []), _jsonable({
        "version": row.version, "at": at, "actor": actor, "action": decision, "value": row.value,
        "status": row.status, "fill_method": row.fill_method, "answer_id": str(a.id), "comment": note})]
    s.flush()
    if action == "correct" and mark:
        mark_dependents(s, row, actor=actor)
    return row


def mark_dependents(s: Session, row: CellProvenance, *, actor: str = "engineer") -> list[dict]:
    """Formula cells that reference `row`'s cell (transitive, cross-sheet; parsed from the original workbook's
    formulas). Those with a provenance row get needs_recheck = true (+ version, history). Stored on the row."""
    from eidos.copilot import dependents as deps_mod

    wb = s.get(Workbook, row.workbook_id)
    if wb is None:
        return []
    try:
        deps = deps_mod.dependents_of(wb, row.sheet_name, row.cell_address, transitive=True)
    except Exception as e:  # noqa: BLE001 - the original may be unreadable; the edit itself must stand
        log.warning("dependents of %s!%s unavailable: %s", row.sheet_name, row.cell_address, e)
        return []
    out = []
    at = _now()
    for d in deps:
        dep = s.get(CellProvenance, provenance_id(row.workbook_id, d["sheet"], d["cell"]), with_for_update=True)
        if dep is not None and dep.id != row.id:
            dep.needs_recheck = True
            dep.version = int(dep.version or 0) + 1
            dep.history = [*(dep.history or []), {
                "version": dep.version, "at": at, "actor": actor, "action": "precedent_changed",
                "value": dep.value, "status": dep.status,
                "comment": f"{row.sheet_name}!{row.cell_address} was edited"}]
        out.append({"sheet": d["sheet"], "cell": d["cell"], "formula": d.get("formula"), "depth": d.get("depth"),
                    "needs_recheck": True, "provenance_id": str(dep.id) if dep is not None else None,
                    "reason": f"references {d.get('via') or row.sheet_name + '!' + row.cell_address}"})
    row.dependents = _jsonable(out)
    s.flush()
    return out


# ---------------------------------------------------------------------------------------------- lookup
def _workbook(s: Session, workbook_id) -> Workbook:
    wb = s.get(Workbook, _uuid(workbook_id, "workbook id"))
    if wb is None:
        raise AnswerNotFound("workbook not found")
    return wb


def _not_filled(wb: Workbook, sheet: str, address: str, why: str = "not filled by Copilot") -> CellNotFilled:
    original = {"value": None, "formula": None, "text": ""}
    try:
        from eidos.copilot import viewer

        original = viewer.original_cell(wb, sheet, address) or original
    except Exception as e:  # noqa: BLE001
        log.debug("original cell %s!%s unavailable: %s", sheet, address, e)
    cell = {"sheet": sheet, "address": address, "original_cell_value": original.get("value"),
            "original_formula": original.get("formula"), "original_text": original.get("text")}
    return CellNotFilled(why, {"error": why, "not_filled": True, "cell": cell,
                               "original_cell_value": original.get("value")})


def get_row(s: Session, workbook_id, sheet: str, address: str) -> CellProvenance | None:
    addr = norm_address(address)
    if not addr:
        return None
    return s.get(CellProvenance, provenance_id(_uuid(workbook_id, "workbook id"), sheet, addr))


def rows_for(s: Session, workbook_id, sheet: str | None = None) -> list[CellProvenance]:
    q = select(CellProvenance).where(CellProvenance.workbook_id == _uuid(workbook_id, "workbook id"))
    if sheet is not None:
        q = q.where(CellProvenance.sheet_name == sheet)
    return list(s.scalars(q))


def is_edited(row: CellProvenance) -> bool:
    return any((h or {}).get("action") == "edit" for h in row.history or [])


def overlay_entry(row: CellProvenance) -> dict:
    return {"a": row.cell_address, "status": row.status, "fill_method": row.fill_method, "value": row.value,
            "original_ai_value": row.original_ai_value, "edited": is_edited(row),
            "needs_recheck": bool(row.needs_recheck), "provenance_id": str(row.id), "version": int(row.version or 1)}


# ---------------------------------------------------------------------------------------------- diagnosis
class _LRU:
    def __init__(self) -> None:
        self._d: OrderedDict = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            if key in self._d:
                self._d.move_to_end(key)
                return copy.deepcopy(self._d[key])
        return None

    def put(self, key, value, size: int) -> None:
        with self._lock:
            self._d[key] = copy.deepcopy(value)
            self._d.move_to_end(key)
            while len(self._d) > max(1, int(size or 1)):
                self._d.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._d.clear()

    def __len__(self) -> int:
        return len(self._d)


DIAGNOSIS_CACHE = _LRU()


def _usable(row: AnswerEvidence, keys: list[str]) -> bool:
    return any(getattr(row, k, None) for k in keys)


def evidence_card(row: AnswerEvidence, details: dict | None, cfg: dict) -> dict:
    """Display-ready evidence (details from persist time; derived from the row for older rows)."""
    from eidos.api.common import crop_url, image_url

    d = details or {}
    pid = str(row.page_id) if row.page_id else None
    doc = d.get("document") or {}
    loc = d.get("locator") or {}
    text = row.source_text or ""
    n = int(cfg.get("excerpt_chars") or 600)
    card = {"evidence_id": str(row.id), "role": row.role or "support", "page_id": pid,
            "document": {"filename": doc.get("filename"), "title": doc.get("title"),
                         "doc_number": doc.get("doc_number") or row.doc_number,
                         "version_id": doc.get("version_id") or (str(row.document_version_id)
                                                                 if row.document_version_id else None)},
            "revision": row.revision or d.get("revision"), "page_number": row.page_number,
            "printed_label": loc.get("printed_label"),
            "region_id": str(row.region_id) if row.region_id else loc.get("region_id"), "bbox": row.bbox,
            "source_type": row.source_type, "excerpt": text[:n] + ("…" if len(text) > n else ""),
            "retrieval_method": row.retrieval_method, "score": row.score,
            "page_url": d.get("page_url") or image_url(pid), "crop_url": d.get("crop_url") or crop_url(pid, row.bbox),
            "extracted": d.get("extracted") or {}, "locator": loc or None, "raw_ids": d.get("raw_ids") or {}}
    if (row.role or "") == "rejected":
        card["rejection_reasons"] = list(d.get("rejection_reasons") or
                                      (d.get("extracted") or {}).get("rejection_reasons") or [])
    return card


def _core(s: Session, wb: Workbook, row: CellProvenance, cfg: dict) -> dict:
    from eidos.copilot.calc import load_policy

    req = s.get(EngineeringRequirement, row.requirement_id) if row.requirement_id else None
    ans = s.get(EngineeringAnswer, row.answer_id) if row.answer_id else None
    ev_rows = list(s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == ans.id)
                             .order_by(AnswerEvidence.created_at, AnswerEvidence.id))) if ans is not None else []
    checks = (ans.validation or {}).get("evidence_checks") or [] if ans is not None else []
    by_id = {str(r.id): (i, r) for i, r in enumerate(ev_rows)}
    used_ids = [i for i in row.evidence_ids or [] if i in by_id]
    if not used_ids:
        used_ids = [str(r.id) for r in ev_rows if (r.role or "support") != "rejected"]

    def details(i: int, r: AnswerEvidence) -> dict:
        d = dict(r.details or {})
        if not d.get("extracted") and i < len(checks) and isinstance(checks[i], dict):
            d["extracted"] = checks[i].get("extracted") or {}
        if not d.get("document"):  # rows persisted before details existed
            d = {**evidence_details(s, [{"document_version_id": r.document_version_id, "page_id": r.page_id,
                                         "doc_number": r.doc_number, "bbox": r.bbox,
                                         "extracted": d.get("extracted") or {}}])[0], **d}
        return d

    evidence = [evidence_card(by_id[i][1], details(*by_id[i]), cfg) for i in used_ids]
    rejected = [evidence_card(r, details(i, r), cfg) for i, r in enumerate(ev_rows) if (r.role or "") == "rejected"]
    usable_keys = load_policy("copilot_validation_policy").get("usable_evidence_requires") or \
        ["page_id", "ref_id", "document_version_id"]
    usable = [by_id[i][1] for i in used_ids if _usable(by_id[i][1], usable_keys)]

    original = {"value": None, "formula": None, "text": ""}
    header = None
    try:
        from eidos.copilot import viewer

        original = viewer.original_cell(wb, row.sheet_name, row.cell_address) or original
        hdr_cell = norm_address(((req.source_cells or {}) if req is not None else {}).get("dimension_header"))
        if hdr_cell:
            header = (viewer.original_cell(wb, row.sheet_name, hdr_cell) or {}).get("text") or None
    except Exception as e:  # noqa: BLE001
        log.debug("original workbook unavailable for diagnosis: %s", e)
    dim = dict(req.dimension or {}) if req is not None else {}
    styles = cfg.get("status_styles") or {}
    methods = cfg.get("fill_methods") or {}
    v = row.validation or {}
    ai_method = next((h.get("fill_method") for h in reversed(row.history or [])
                      if (h or {}).get("action") == "ai_fill" and h.get("fill_method")), row.fill_method)
    return _jsonable({
        "cell": {"sheet": row.sheet_name, "address": row.cell_address, "field_name": row.field_name,
                 "header": header or dim.get("label"),
                 "row_label": (req.description_raw or "").strip().splitlines()[0] if req is not None and
                 (req.description_raw or "").strip() else None,
                 "description": req.description_raw if req is not None else None,
                 "item_code": req.item_code if req is not None else None,
                 "parent_context": list(req.parent_context or []) if req is not None else [],
                 "dimension": dim,
                 "unit_expected": (req.unit_normalized or req.unit_raw) if req is not None else None,
                 "original_cell_value": original.get("value"), "original_formula": original.get("formula"),
                 "source_row": req.source_row if req is not None else None},
        "value": row.value, "original_ai_value": row.original_ai_value,
        "fill_method": row.fill_method, "fill_method_label": (methods.get(row.fill_method) or {}).get("label")
        or row.fill_method, "fill_method_description": (methods.get(row.fill_method) or {}).get("description"),
        "ai_fill_method": ai_method,
        "status": row.status, "status_label": (styles.get(row.status) or {}).get("label") or row.status,
        "edited": is_edited(row),
        "confidence": ans.confidence if ans is not None else None,
        "reasoning": ans.reasoning if ans is not None else None,
        "evidence": evidence, "rejected_evidence": rejected, "no_usable_evidence": not usable,
        "calculation": row.calculation,
        "validation": {"checks": {k: v.get(k, "not_applicable") for k in CHECK_ORDER},
                       "issues": list(v.get("issues") or [])},
        "model": row.model or {},
        "review": {"decision": None, "reviewer": None, "comment": None, "at": None, **(row.review or {})},
        "allowed_decisions": allowed_decisions(row.status, cfg),
        "history": list(row.history or []),
        "precedents_changed": bool(row.needs_recheck),
        "provenance_id": str(row.id), "version": int(row.version or 1),
        "answer_id": str(row.answer_id) if row.answer_id else None,
        "requirement_id": str(row.requirement_id) if row.requirement_id else None,
        **_status_view(ans, req),
    })


def _dependents_live(s: Session, wb: Workbook, row: CellProvenance) -> list[dict]:
    from eidos.copilot import dependents as deps_mod

    try:
        deps = deps_mod.dependents_of(wb, row.sheet_name, row.cell_address, transitive=True)
    except Exception as e:  # noqa: BLE001
        log.debug("dependents unavailable: %s", e)
        deps = [{"sheet": d.get("sheet"), "cell": d.get("cell"), "formula": d.get("formula")}
                for d in row.dependents or []]
    if not deps:
        return []
    ids = {provenance_id(row.workbook_id, d["sheet"], d["cell"]): d for d in deps}
    provs = {p.id: p for p in s.scalars(select(CellProvenance).where(CellProvenance.id.in_(list(ids))))}
    edited = is_edited(row)
    out = []
    for pid, d in ids.items():
        p = provs.get(pid)
        out.append({"sheet": d["sheet"], "cell": d["cell"], "formula": d.get("formula"), "depth": d.get("depth"),
                    "needs_recheck": bool(p.needs_recheck) if p is not None else edited,
                    "provenance_id": str(p.id) if p is not None else None})
    return out


def diagnosis(workbook_id, sheet: str, address: str) -> dict:
    """Display-ready provenance of one cell. Raises CellNotFilled (404, with the original cell) when the cell has
    no provenance."""
    addr = norm_address(address)
    cfg = viewer_config()
    with session_scope() as s:
        wb = _workbook(s, workbook_id)
        row = get_row(s, wb.id, sheet, addr) if addr else None
        if row is None:
            raise _not_filled(wb, sheet, addr or str(address))
        key = (str(row.id), int(row.version or 1), cfg.get("_hash"))
        core = DIAGNOSIS_CACHE.get(key)
        if core is None:
            core = _core(s, wb, row, cfg)
            DIAGNOSIS_CACHE.put(key, core, int(cfg.get("diagnosis_cache_size") or 512))
        core["dependents"] = _dependents_live(s, wb, row)
        return core


# ---------------------------------------------------------------------------------------------- review
def review(workbook_id, sheet: str, address: str, decision: str, *, value: Any = None, unit: str | None = None,
           comment: str | None = None, actor: str = "engineer", request=None) -> dict:
    """approve | edit | flag | reject one Copilot cell (409 when the decision is not allowed for its status).
    Returns the new diagnosis (+ `dependents_flagged` for an edit)."""
    from eidos.copilot import answers

    decision = (decision or "").strip().lower()
    addr = norm_address(address)
    cfg = viewer_config()
    with session_scope() as s:
        wb = _workbook(s, workbook_id)
        row = get_row(s, wb.id, sheet, addr) if addr else None
        if row is None:
            raise _not_filled(wb, sheet, addr or str(address))
        status, answer_id = row.status, row.answer_id
    if decision not in ("approve", "edit", "flag", "reject"):
        raise AnswerInvalid(f"unknown decision {decision!r} (approve | edit | flag | reject)")
    allowed = allowed_decisions(status, cfg)
    if decision not in allowed:
        raise DecisionNotAllowed(f"decision {decision!r} is not allowed for a {status} cell "
                                 f"(allowed: {', '.join(allowed) or 'none'})", allowed)
    if answer_id is None:
        raise AnswerConflict("the cell's answer no longer exists; re-run the requirement")
    if decision == "approve":
        answers.approve(answer_id, actor=actor, note=comment, request=request)
    elif decision == "reject":
        answers.reject(answer_id, actor=actor, note=comment, request=request)
    elif decision == "flag":
        answers.flag(answer_id, actor=actor, note=comment, request=request)
    else:
        if value is None or (isinstance(value, str) and not value.strip()):
            raise AnswerInvalid("an edit needs a value (a blank is never 0)")
        answers.correct(answer_id, {"value": value, "unit": unit}, actor=actor, note=comment, request=request)
    out = diagnosis(workbook_id, sheet, addr)
    if decision == "edit":
        out["dependents_flagged"] = [d for d in out.get("dependents") or [] if d.get("needs_recheck")]
    return out


# ---------------------------------------------------------------------------------------------- traceability
def _sources_text(cards: list[dict]) -> str:
    parts = []
    for c in cards:
        doc = c.get("document") or {}
        name = doc.get("filename") or doc.get("doc_number") or (doc.get("version_id") or "?")[:8]
        bits = [str(name)]
        if c.get("page_number") is not None:
            bits.append(f"p.{c['page_number']}")
        loc = c.get("locator") or {}
        if loc.get("sheet") is not None:
            bits.append(f"{loc['sheet']}!{loc.get('row') or ''}")
        if c.get("region_id"):
            bits.append(f"region {str(c['region_id'])[:8]}")
        parts.append(" ".join(bits))
    return "; ".join(dict.fromkeys(parts))


def _validation_text(v: dict, cfg: dict) -> str:
    labels = cfg.get("check_labels") or {}
    failed = [labels.get(k, k) for k in CHECK_ORDER if v.get(k) == "failed"]
    passed = [labels.get(k, k) for k in CHECK_ORDER if v.get(k) == "passed"]
    if failed:
        return "failed: " + ", ".join(failed) + (f"; passed: {', '.join(passed)}" if passed else "")
    return ("passed: " + ", ".join(passed)) if passed else "no checks applicable"


def traceability_rows(workbook_id, sheet_order: list[str] | None = None) -> list[list]:
    """One row per Copilot cell (columns of `traceability_columns`), in sheet order then row / column."""
    from openpyxl.utils.cell import column_index_from_string, coordinate_from_string

    cfg = viewer_config()
    methods = cfg.get("fill_methods") or {}
    styles = cfg.get("status_styles") or {}
    order = {n: i for i, n in enumerate(sheet_order or [])}
    out = []
    with session_scope() as s:
        rows = rows_for(s, workbook_id)
        ev_ids = [uuid.UUID(i) for r in rows for i in r.evidence_ids or [] if _maybe_uuid(i)]
        evs = {str(e.id): e for e in s.scalars(select(AnswerEvidence).where(AnswerEvidence.id.in_(ev_ids)))} \
            if ev_ids else {}

        def sort_key(r):
            col, rn = coordinate_from_string(r.cell_address)
            return (order.get(r.sheet_name, len(order)), r.sheet_name, rn, column_index_from_string(col))

        docs = _doc_index(s, {e.document_version_id for e in evs.values() if e.document_version_id})
        extra_cols = _status_columns()
        ans_by = {a.id: a for a in s.scalars(select(EngineeringAnswer).where(
            EngineeringAnswer.id.in_([r.answer_id for r in rows if r.answer_id])))} if extra_cols else {}
        req_by = {q.id: q for q in s.scalars(select(EngineeringRequirement).where(
            EngineeringRequirement.id.in_([r.requirement_id for r in rows if r.requirement_id])))} \
            if extra_cols else {}

        def _card(e):  # evidence persisted before details existed: fill the document from the version
            c = evidence_card(e, e.details, cfg)
            d = docs.get(e.document_version_id) or {}
            c["document"] = {**d, **{k: v for k, v in (c.get("document") or {}).items() if v}}
            return c

        for r in sorted(rows, key=sort_key):
            cards = [_card(evs[i]) for i in r.evidence_ids or [] if i in evs]
            v = r.value or {}
            calc = r.calculation or {}
            rv = r.review or {}
            out.append([r.sheet_name, r.cell_address, r.field_name, v.get("value"), v.get("unit"),
                        (methods.get(r.fill_method) or {}).get("label") or r.fill_method,
                        (styles.get(r.status) or {}).get("label") or r.status, _sources_text(cards),
                        calc.get("display") or calc.get("expression"), _validation_text(r.validation or {}, cfg),
                        rv.get("reviewer"), rv.get("decision"), rv.get("comment"), int(r.version or 1),
                        *_status_cells(extra_cols, ans_by.get(r.answer_id), req_by.get(r.requirement_id), r)])
    return out


def _status_columns() -> list[str]:
    """Extra traceability columns (ruleset copilot_status `traceability_columns`), appended after the viewer's."""
    try:
        from eidos.copilot.status import status_config

        return [str(c) for c in status_config().get("traceability_columns") or []]
    except Exception as e:  # noqa: BLE001
        log.debug("copilot_status unavailable: %s", e)
        return []


_FACTOR_ABBR = {"evidence_completeness": "completeness", "evidence_relevance": "relevance",
                "evidence_agreement": "agreement", "source_quality": "source", "retrieval_coverage": "coverage",
                "calculation_validation": "calculation", "unit_validation": "unit", "ambiguity": "ambiguity",
                "conflict_severity": "conflict"}


def _status_cells(cols: list[str], ans, req, prow: CellProvenance) -> list:
    """Values of the extra columns: 'Answer status' (spec status label) and 'Confidence factors' (compact)."""
    if not cols:
        return []
    from eidos.copilot.status import label, spec_status

    st = spec_status(ans, req) if ans is not None else None
    factors = ((ans.validation or {}).get("confidence_factors") if ans is not None else None) or {}
    order = [*_FACTOR_ABBR, *sorted(k for k in factors if k not in _FACTOR_ABBR)]  # stable (JSONB reorders keys)
    ftxt = "; ".join(f"{_FACTOR_ABBR.get(k, k)} {factors[k]}" for k in order if factors.get(k) is not None)
    vals = {"answer status": label(st) if st else None, "spec status": st, "confidence factors": ftxt or None}
    return [vals.get(c.strip().lower()) for c in cols]


# ---------------------------------------------------------------------------------------------- sheet stats
def sheet_stats(workbook_id) -> dict[str, dict]:
    """{sheet: {filled_cells, needs_review, by_status}} over the provenance rows."""
    cfg = viewer_config()
    review_statuses = set(cfg.get("needs_review_statuses") or [])
    out: dict[str, dict] = {}
    with session_scope() as s:
        for r in rows_for(s, workbook_id):
            st = out.setdefault(r.sheet_name, {"filled_cells": 0, "needs_review": 0, "by_status": {}})
            if _has_value(r.value):
                st["filled_cells"] += 1
            if r.status in review_statuses or r.needs_recheck:
                st["needs_review"] += 1
            st["by_status"][r.status] = st["by_status"].get(r.status, 0) + 1
    return out
