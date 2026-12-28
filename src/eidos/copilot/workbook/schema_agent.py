"""Schema proposal (LLM on the compact profile, validated) and HITL #1 approval.

    proposal = propose_schema(workbook_id)                    # kind=proposal (template > model > deterministic)
    save_proposal(workbook_id, edited, actor="ana")           # engineer edits (kind=proposal, HITL "change")
    approved = approve_schema(workbook_id, proposal, "ana", "checked units")   # kind=approved + SheetProfiles

Order of sources:
1. an APPROVED schema of a workbook with the same header signature (template reuse; row extents re-taken from
   this workbook's own profile);
2. the reasoning model (`copilot.reasoning_provider`, prompt `copilot_schema_proposal`, JSON schema =
   WorkbookSchemaProposal) given ONLY the compact profile; the answer is validated against the profile and gets
   one repair round with the list of problems;
3. the deterministic proposal built from the profiler's own column guesses (always available).
The LLM is never the source of truth: every proposal is validated, and nothing is used before an engineer
approves it.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import get_args

from pydantic import ValidationError

from eidos.copilot.contracts import (
    ColumnRole,
    ColumnRoleName,
    SheetSchema,
    TableType,
    WorkbookSchemaProposal,
    target_roles,
)
from eidos.copilot.workbook import copilot_settings
from eidos.copilot.workbook.profiler import col_index, llm_view

log = logging.getLogger("eidos.copilot.schema")
PROMPT_KEY = "copilot_schema_proposal"
TARGET_ROLES = ("dimension", "quantity", "revision_quantity")


class SchemaError(ValueError):
    """A proposal that does not fit the workbook (unknown sheet, column out of range, bad role...)."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:10]))
        self.errors = errors


# ---------------------------------------------------------------------------------------------- deterministic

def _reply_cap(msgs: list[dict]) -> int:
    """Reply tokens for the schema proposal: setting schema_max_reply_tokens (default 12000), reduced so that the
    prompt (about 3.5 characters per token) plus the reply fit setting context_window_tokens (default 49152)."""
    from eidos.copilot.workbook import copilot_settings

    s = copilot_settings()
    want = int(s.get("schema_max_reply_tokens") or 12000)
    window = int(s.get("context_window_tokens") or 49152)
    prompt = sum(len(str(m.get("content") or "")) for m in msgs) // 3.5
    return max(1024, min(want, int(window - prompt - 512)))

def _sheet_from_profile(sp: dict, discipline: str | None) -> SheetSchema:
    cols = []
    for c in sp.get("columns") or []:
        if c["role"] == "ignore" and not c.get("header"):
            continue
        cols.append(ColumnRole(column=c["column"], role=c["role"], header=c.get("header"),
                               header_cells=c.get("header_cells") or [], attribute=c.get("attribute"),
                               dimension_kind=c.get("dimension_kind"), dimension_label=c.get("dimension_label"),
                               target=bool(c.get("target")), reason=c.get("reason")))
    hier = {"mode": (sp.get("hierarchy") or {}).get("mode", "both"),
            "include_unitless_items": (sp.get("hierarchy") or {}).get("include_unitless_items")}
    notes = []
    if sp.get("unit_from_header"):
        u = sp["unit_from_header"]
        hier["unit_from_header"] = u["unit"]
        notes.append(f"no unit column; unit '{u['unit']}' taken from the header of column {u['column']}")
    if sp.get("error_cells"):
        notes.append("error cells kept as they are: " + ", ".join(f"{e['cell']} {e['error']}"
                                                                for e in sp["error_cells"][:10]))
    if sp.get("existing_values", {}).get("count"):
        notes.append(f"{sp['existing_values']['count']} target cells already hold values or formulas; they are "
                     f"preserved and never overwritten")
    amb = list(sp.get("ambiguities") or [])
    conf = 0.85 - 0.05 * min(len(amb), 4)
    if sp.get("table_type") in ("notes", "other"):
        conf = 0.6 if sp.get("table_type") == "other" else 0.8
    return SheetSchema(
        sheet_name=sp["sheet_name"], table_type=sp.get("table_type") or "other",
        header_rows=list(sp.get("header_rows") or []), data_start_row=int(sp.get("data_start_row") or 1),
        data_end_row=sp.get("data_end_row"), repeated_header_rows=list(sp.get("repeated_header_rows") or []),
        columns=cols, hierarchy=hier, discipline=sp.get("discipline") or discipline,
        unit_source=sp.get("unit_source"), notes=notes, ambiguities=amb, confidence=round(conf, 2))


def deterministic_proposal(profile: dict, *, reason: str | None = None) -> WorkbookSchemaProposal:
    """A complete proposal from the profiler's own evidence (no model)."""
    disc = profile.get("discipline")
    sheets = [_sheet_from_profile(sp, disc) for sp in profile.get("sheets") or []]
    work = [s for s in sheets if s.table_type not in ("notes", "ignore")]
    summary = (f"Deterministic proposal: {len(sheets)} sheets, {len(work)} with targets ("
               + ", ".join(f"{s.sheet_name}: {s.table_type}" for s in work) + ")")
    if reason:
        summary += f". {reason}"
    return WorkbookSchemaProposal(discipline=disc, sheets=sheets, summary=summary, model="deterministic")


# ---------------------------------------------------------------------------------------------- validation
_COL = re.compile(r"^[A-Z]{1,3}$")


def validate_proposal(proposal: WorkbookSchemaProposal, profile: dict) -> list[str]:
    """Problems that make a proposal unusable for this workbook (empty list = valid)."""
    errs: list[str] = []
    by_name = {s["sheet_name"]: s for s in profile.get("sheets") or []}
    seen = set()
    for sh in proposal.sheets:
        sp = by_name.get(sh.sheet_name)
        if sp is None:
            errs.append(f"unknown sheet {sh.sheet_name!r} (sheets: {sorted(by_name)})")
            continue
        if sh.sheet_name in seen:
            errs.append(f"sheet {sh.sheet_name!r} listed twice")
        seen.add(sh.sheet_name)
        mr, mc = int(sp.get("max_row") or 0), int(sp.get("max_col") or 0)
        for r in sh.header_rows + sh.repeated_header_rows:
            if not 1 <= r <= max(mr, 1):
                errs.append(f"{sh.sheet_name}: header row {r} outside 1..{mr}")
        if not 1 <= sh.data_start_row <= max(mr, 1):
            errs.append(f"{sh.sheet_name}: data_start_row {sh.data_start_row} outside 1..{mr}")
        if sh.data_end_row is not None and sh.data_end_row < sh.data_start_row:
            errs.append(f"{sh.sheet_name}: data_end_row {sh.data_end_row} before data_start_row")
        cols_seen = set()
        for c in sh.columns:
            if not _COL.match(c.column or ""):
                errs.append(f"{sh.sheet_name}: bad column {c.column!r}")
                continue
            if col_index(c.column) > max(mc, 1):
                errs.append(f"{sh.sheet_name}: column {c.column} beyond the last column")
            if c.column in cols_seen:
                errs.append(f"{sh.sheet_name}: column {c.column} listed twice")
            cols_seen.add(c.column)
            if c.target and c.role not in target_roles(sh):
                errs.append(f"{sh.sheet_name}!{c.column}: role {c.role} cannot be a target")
            if c.role in ("dimension", "revision_quantity") and not c.dimension_kind:
                errs.append(f"{sh.sheet_name}!{c.column}: {c.role} needs dimension_kind")
            if c.role == "attribute" and not c.attribute:
                errs.append(f"{sh.sheet_name}!{c.column}: attribute role needs an attribute name")
        if sh.unit_source and (not _COL.match(sh.unit_source) or col_index(sh.unit_source) > max(mc, 1)):
            errs.append(f"{sh.sheet_name}: unit_source {sh.unit_source!r} is not a column of the sheet")
        if any(c.target for c in sh.columns) and not any(c.role == "description" for c in sh.columns):
            errs.append(f"{sh.sheet_name}: has target columns but no description column")
        if sh.confidence is not None and not 0 <= sh.confidence <= 1:
            errs.append(f"{sh.sheet_name}: confidence must be in 0..1")
    return errs


def _complete(proposal: WorkbookSchemaProposal, profile: dict) -> WorkbookSchemaProposal:
    """Sheets the model left out are added from the deterministic proposal (flagged as such)."""
    have = {s.sheet_name for s in proposal.sheets}
    det = deterministic_proposal(profile)
    order = [s["sheet_name"] for s in profile.get("sheets") or []]
    sheets = list(proposal.sheets)
    for s in det.sheets:
        if s.sheet_name not in have:
            s.ambiguities.append("not covered by the model proposal; deterministic interpretation used")
            sheets.append(s)
    sheets.sort(key=lambda s: order.index(s.sheet_name) if s.sheet_name in order else 999)
    return proposal.model_copy(update={"sheets": sheets})


# ---------------------------------------------------------------------------------------------- model
def _parse(res) -> dict | None:
    data = getattr(res, "parsed", None)
    if isinstance(data, dict):
        return data
    text = (getattr(res, "content", None) or (res if isinstance(res, str) else "") or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        out = json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        try:
            out = json.loads(m.group(0)) if m else None
        except ValueError:
            out = None
    return out if isinstance(out, dict) else None


def _check(data: dict | None, profile: dict) -> tuple[WorkbookSchemaProposal | None, list[str]]:
    if data is None:
        return None, ["the answer is not a JSON object"]
    try:
        prop = WorkbookSchemaProposal.model_validate(data)
    except ValidationError as e:
        return None, [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:20]]
    return prop, validate_proposal(prop, profile)


def model_proposal(profile: dict, client) -> tuple[WorkbookSchemaProposal | None, dict]:
    """(proposal or None, meta). One model call plus at most one repair call; never raises for model problems."""
    # a wide workbook (dozens of location columns) needs a long JSON answer: ask for room beyond the provider's
    # default reply cap (radon: 2048) while the prompt + reply stay inside the context window
    from eidos.registry import get_prompt

    meta: dict = {"source": "llm", "repaired": False}
    p = get_prompt(PROMPT_KEY, {
        "workbook_name": profile.get("workbook_name") or "",
        "profile": json.dumps(llm_view(profile), ensure_ascii=False, default=str),
        "allowed_roles": ", ".join(get_args(ColumnRoleName)),
        "allowed_table_types": ", ".join(get_args(TableType))})
    if p is None:
        meta["error"] = f"prompt {PROMPT_KEY} not configured"
        return None, meta
    meta["prompt_version"] = p.version
    schema = p.output_schema or WorkbookSchemaProposal.model_json_schema()
    msgs = [{"role": "system", "content": p.system_prompt}, {"role": "user", "content": p.user_prompt}]
    try:
        res = client.chat(msgs, json_schema=schema, schema_name="workbook_schema_proposal",
                              max_tokens=_reply_cap(msgs))
        meta["model"] = getattr(res, "model", None)
        prop, errs = _check(_parse(res), profile)
        if errs:
            meta["first_errors"] = errs[:20]
            msgs += [{"role": "assistant", "content": getattr(res, "content", None) or json.dumps(_parse(res))},
                     {"role": "user", "content": "Your JSON does not fit the workbook profile:\n- "
                      + "\n- ".join(errs[:20]) + "\nReturn the corrected, complete JSON object only."}]
            res = client.chat(msgs, json_schema=schema, schema_name="workbook_schema_proposal",
                              max_tokens=_reply_cap(msgs))
            meta["repaired"] = True
            prop, errs = _check(_parse(res), profile)
            if errs:
                meta["error"] = "invalid after repair: " + "; ".join(errs[:5])
                return None, meta
        return prop, meta
    except Exception as e:  # noqa: BLE001 - any provider failure falls back to the deterministic proposal
        log.warning("schema proposal model call failed: %s", e)
        meta["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        return None, meta


# ---------------------------------------------------------------------------------------------- templates
def find_template(sess, header_signature: str | None):
    """Latest approved schema with the same header signature (any workbook)."""
    from sqlalchemy import select

    from eidos.db.models import WorkbookProfile

    if not header_signature:
        return None
    return sess.scalar(select(WorkbookProfile).where(
        WorkbookProfile.kind == "approved", WorkbookProfile.status == "approved",
        WorkbookProfile.header_signature == header_signature).order_by(WorkbookProfile.created_at.desc()).limit(1))


def adapt_template(template_body: dict, profile: dict) -> WorkbookSchemaProposal:
    """Column roles / table types / hierarchy from the template; row extents from this workbook's profile."""
    tpl = WorkbookSchemaProposal.model_validate(template_body)
    by_name = {s["sheet_name"]: s for s in profile.get("sheets") or []}
    sheets = []
    for s in tpl.sheets:
        sp = by_name.get(s.sheet_name)
        if sp is None:
            continue
        sheets.append(s.model_copy(update={
            "header_rows": list(sp.get("header_rows") or s.header_rows),
            "data_start_row": int(sp.get("data_start_row") or s.data_start_row),
            "data_end_row": sp.get("data_end_row"),
            "repeated_header_rows": list(sp.get("repeated_header_rows") or [])}))
    return _complete(tpl.model_copy(update={"sheets": sheets}), profile)


# ---------------------------------------------------------------------------------------------- DB operations
def latest_row(sess, workbook_id, kind: str, status: str | None = None):
    """Newest WorkbookProfile of a kind (profile | proposal | approved), optionally with a status."""
    from sqlalchemy import select

    from eidos.db.models import WorkbookProfile

    q = select(WorkbookProfile).where(WorkbookProfile.workbook_id == workbook_id, WorkbookProfile.kind == kind)
    if status:
        q = q.where(WorkbookProfile.status == status)
    return sess.scalar(q.order_by(WorkbookProfile.version.desc(), WorkbookProfile.created_at.desc()).limit(1))


def _next_version(sess, workbook_id, kind: str) -> int:
    from sqlalchemy import func, select

    from eidos.db.models import WorkbookProfile

    return (sess.scalar(select(func.max(WorkbookProfile.version)).where(
        WorkbookProfile.workbook_id == workbook_id, WorkbookProfile.kind == kind)) or 0) + 1


def _profile_body(sess, workbook_id) -> tuple[dict, object]:
    from eidos.copilot.workbook.profiler import profile_workbook

    prof = latest_row(sess, workbook_id, "profile")
    if prof is None:
        prof = profile_workbook(workbook_id, s=sess)
    return prof.body, prof


def with_semantics(proposal: WorkbookSchemaProposal, wb) -> WorkbookSchemaProposal:
    """Column semantics (eidos.copilot.semantics) for every analysable sheet: computed from the workbook's own rows;
    an engineer's semantics are kept. A failure leaves the proposal as it was (semantics are an addition)."""
    try:
        from eidos.copilot import semantics
        from eidos.copilot.workbook.parser import load_snapshot

        return semantics.enrich_proposal(proposal, load_snapshot(wb))
    except Exception as e:  # noqa: BLE001
        log.warning("column semantics unavailable for workbook %s: %s", getattr(wb, "id", "?"), e)
        return proposal


def _mean_conf(p: WorkbookSchemaProposal) -> float | None:
    vals = [s.confidence for s in p.sheets if s.confidence is not None]
    return round(sum(vals) / len(vals), 3) if vals else None


def _store_proposal(sess, wb, proposal: WorkbookSchemaProposal, meta: dict, signature: str | None):
    from eidos.db.models import WorkbookProfile

    body = proposal.model_dump(mode="json")
    body["meta"] = meta
    row = WorkbookProfile(workbook_id=wb.id, version=_next_version(sess, wb.id, "proposal"), kind="proposal",
                          status="proposed", body=body, header_signature=signature, model_name=proposal.model,
                          prompt_version=proposal.prompt_version, confidence=_mean_conf(proposal))
    sess.add(row)
    if wb.status in ("uploaded", "profiled", "proposed"):
        wb.status = "proposed"
    sess.flush()
    return row


def propose_schema(workbook_id, *, client=None, use_llm: bool | None = None, s=None, actor: str = "system",
                   request=None) -> WorkbookSchemaProposal:
    """Propose the workbook schema (kind=proposal). Template reuse first, then the model, then deterministic."""
    from eidos.audit import record
    from eidos.db.models import Workbook
    from eidos.db.session import session_scope

    def _do(sess):
        wb = sess.get(Workbook, workbook_id)
        if wb is None:
            raise LookupError(f"workbook not found: {workbook_id}")
        profile, prof_row = _profile_body(sess, wb.id)
        sig = profile.get("header_signature")
        meta: dict = {"profile_id": str(prof_row.id)}
        proposal = None
        tpl = find_template(sess, sig)
        if tpl is not None:
            proposal = adapt_template(tpl.body, profile)
            proposal = proposal.model_copy(update={
                "model": "template", "summary": f"Reused approved schema {tpl.id} (same header signature). "
                                               + (proposal.summary or "")})
            meta.update(source="template", template_profile_id=str(tpl.id), template_workbook_id=str(
                tpl.workbook_id))
        if proposal is None:
            want_llm = use_llm if use_llm is not None else bool(copilot_settings().get("schema_llm", True))
            reason = None
            if want_llm:
                cl = client
                if cl is None:
                    try:
                        from eidos.providers import get_chat_client

                        cl = get_chat_client(copilot_settings().get("reasoning_provider", "default_llm"))
                    except Exception as e:  # noqa: BLE001 - no model configured -> deterministic
                        reason = f"model unavailable ({type(e).__name__}: {str(e)[:120]})"
                if cl is not None:
                    prop, m = model_proposal(profile, cl)
                    meta.update(m)
                    if prop is not None:
                        proposal = _complete(prop, profile).model_copy(update={
                            "model": prop.model or m.get("model") or "llm",
                            "prompt_version": m.get("prompt_version")})
                    else:
                        reason = f"model proposal rejected ({m.get('error')})"
            if proposal is None:
                proposal = deterministic_proposal(profile, reason=(f"Fallback: {reason}" if reason else None))
                meta.update(source="deterministic", fallback_reason=reason)
        proposal = with_semantics(proposal, wb)
        row = _store_proposal(sess, wb, proposal, meta, sig)
        record(sess, "copilot.schema.propose", "copilot_workbook", wb.id,
               f"Proposed schema for “{wb.filename}” ({meta.get('source')})",
               {"proposal_id": str(row.id), "version": row.version, "source": meta.get("source"),
                "model": proposal.model, "repaired": meta.get("repaired"),
                "fallback_reason": meta.get("fallback_reason")}, request=request, actor=actor)
        return proposal

    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


def latest_proposal(workbook_id, *, s=None) -> dict | None:
    """{id, version, status, body, meta, created_at} of the newest proposal (None when there is none)."""
    from eidos.db.session import session_scope

    def _do(sess):
        row = latest_row(sess, workbook_id, "proposal")
        if row is None:
            return None
        return {"id": str(row.id), "version": row.version, "status": row.status, "proposal": row.body,
                "meta": (row.body or {}).get("meta"), "model": row.model_name, "confidence": row.confidence,
                "created_at": row.created_at.isoformat() if row.created_at else None}

    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


def save_proposal(workbook_id, proposal: WorkbookSchemaProposal, *, actor: str = "engineer",
                  note: str | None = None, s=None, request=None):
    """Store an engineer-edited proposal as a new version (HITL action "change"). Raises SchemaError."""
    from eidos.audit import record
    from eidos.db.models import HitlApproval, Workbook
    from eidos.db.session import session_scope

    def _do(sess):
        wb = sess.get(Workbook, workbook_id)
        if wb is None:
            raise LookupError(f"workbook not found: {workbook_id}")
        profile, _ = _profile_body(sess, wb.id)
        errs = validate_proposal(proposal, profile)
        if errs:
            raise SchemaError(errs)
        prev = latest_row(sess, wb.id, "proposal")
        row = _store_proposal(sess, wb, with_semantics(proposal, wb), {"source": "edited", "edited_by": actor,
                                                  "previous_id": str(prev.id) if prev else None},
                              profile.get("header_signature"))
        sess.add(HitlApproval(workbook_id=wb.id, stage="schema", target_kind="workbook_profile", target_id=row.id,
                              action="change", before=prev.body if prev else None, after=row.body, actor=actor,
                              note=note))
        record(sess, "copilot.schema.edit", "copilot_workbook", wb.id, f"Edited schema proposal for “{wb.filename}”",
               {"proposal_id": str(row.id), "version": row.version}, request=request, actor=actor)
        return row

    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


def approve_schema(workbook_id, proposal: WorkbookSchemaProposal | None = None, actor: str = "engineer",
                   note: str | None = None, *, s=None, request=None):
    """HITL #1: store the approved schema (kind=approved; becomes a template), one SheetProfile per sheet with
    the processing scope, a HitlApproval and an audit record. `proposal` None approves the latest proposal.
    Raises SchemaError when the schema does not fit the workbook."""
    from sqlalchemy import update

    from eidos.audit import record
    from eidos.db.models import HitlApproval, SheetProfile, Workbook, WorkbookProfile
    from eidos.db.session import session_scope

    def _do(sess):
        wb = sess.get(Workbook, workbook_id)
        if wb is None:
            raise LookupError(f"workbook not found: {workbook_id}")
        profile, _ = _profile_body(sess, wb.id)
        latest = latest_row(sess, wb.id, "proposal")
        prop = proposal
        if prop is None:
            if latest is None:
                raise SchemaError(["no proposal to approve; propose or send one"])
            prop = WorkbookSchemaProposal.model_validate(latest.body)
        errs = validate_proposal(prop, profile)
        if errs:
            raise SchemaError(errs)
        prop = with_semantics(prop, wb)
        sess.execute(update(WorkbookProfile).where(
            WorkbookProfile.workbook_id == wb.id, WorkbookProfile.kind == "approved",
            WorkbookProfile.status == "approved").values(status="superseded"))
        body = prop.model_dump(mode="json")
        body["meta"] = {"approved_by": actor, "from_proposal_id": str(latest.id) if latest else None}
        row = WorkbookProfile(workbook_id=wb.id, version=_next_version(sess, wb.id, "approved"), kind="approved",
                              status="approved", body=body, header_signature=profile.get("header_signature"),
                              model_name=prop.model, prompt_version=prop.prompt_version, confidence=_mean_conf(prop),
                              approved_at=datetime.now(UTC))
        sess.add(row)
        sess.flush()
        for sh in prop.sheets:
            enabled = sh.table_type not in ("notes", "ignore")
            sess.add(SheetProfile(workbook_profile_id=row.id, sheet_name=sh.sheet_name, table_type=sh.table_type,
                                  mapping=sh.model_dump(mode="json"), status="approved",
                                  scope={"enabled": enabled,
                                         "target_columns": [c.column for c in sh.columns if c.target] if enabled
                                         else [],
                                         "data_start_row": sh.data_start_row, "data_end_row": sh.data_end_row}))
        before = latest.body if latest is not None else None
        sess.add(HitlApproval(workbook_id=wb.id, stage="schema", target_kind="workbook_profile", target_id=row.id,
                              action="approve", before=before, after=body, actor=actor, note=note))
        if latest is not None:
            latest.status = "approved"
        wb.status = "approved"
        sess.flush()
        record(sess, "copilot.schema.approve", "copilot_workbook", wb.id,
               f"Approved schema v{row.version} for “{wb.filename}”",
               {"profile_id": str(row.id), "sheets": {sh.sheet_name: sh.table_type for sh in prop.sheets},
                "targets": sum(1 for sh in prop.sheets for c in sh.columns if c.target), "note": note},
               request=request, actor=actor)
        return row

    from eidos.copilot import learning

    if s is not None:  # the caller commits: memory goes into a savepoint of its transaction (never fails it)
        row = _do(s)
        learning.on_schema_approved(workbook_id, actor=actor, s=s)
        return row
    with session_scope() as sess:
        row = _do(sess)
    learning.on_schema_approved(workbook_id, actor=actor)  # after the commit; never raises
    return row


def record_alias(workbook_id, label: str, *, aliases: list[str] | None = None, action: str = "confirm",
                 sheet: str | None = None, column: str | None = None, header: str | None = None,
                 actor: str = "engineer", note: str | None = None, s=None, request=None) -> dict:
    """HITL #1 alias decision: the engineer confirms other names of a location label (`confirm`, aliases) or says
    a workbook header is called `label` in the drawings (`edit`, header). Writes a HitlApproval (target_kind alias)
    and an audit record; after the commit the copilot memory learns a template-scope note (never fails this)."""
    from eidos.audit import record
    from eidos.db.models import HitlApproval, Workbook
    from eidos.db.session import session_scope

    label = str(label or "").strip()
    names = [str(a).strip() for a in aliases or [] if str(a or "").strip()]
    if action not in ("confirm", "edit"):
        raise ValueError(f"unknown alias action {action!r} (confirm | edit)")
    if not label:
        raise ValueError("label is required")
    if action == "confirm" and not names:
        raise ValueError("confirm needs at least one alias")
    if action == "edit" and not str(header or "").strip():
        raise ValueError("edit needs the workbook header the label replaces")
    after = {"label": label, "aliases": names, "sheet": sheet, "column": column, "header": header}

    def _do(sess):
        wb = sess.get(Workbook, workbook_id)
        if wb is None:
            raise LookupError(f"workbook not found: {workbook_id}")
        sess.add(HitlApproval(workbook_id=wb.id, stage="schema", target_kind="alias", target_id=None,
                              action="confirm" if action == "confirm" else "change", before=None, after=after,
                              actor=actor, note=note))
        record(sess, f"copilot.alias.{action}", "copilot_workbook", wb.id,
               f"Alias {action} for “{wb.filename}”: {label}", after, request=request, actor=actor)
        sess.flush()

    from eidos.copilot import learning

    if s is not None:
        _do(s)
        notes = learning.on_alias_decision(workbook_id, label, aliases=names, action=action, sheet=sheet,
                                           column=column, header=header, actor=actor, s=s)
    else:
        with session_scope() as sess:
            _do(sess)
        notes = learning.on_alias_decision(workbook_id, label, aliases=names, action=action, sheet=sheet,
                                           column=column, header=header, actor=actor)
    return {**after, "action": action, "memory_ids": [n["id"] for n in notes]}


def approved_schema(workbook_id, *, s=None):
    """(WorkbookProfile row, WorkbookSchemaProposal) of the current approved schema, or (None, None)."""
    from eidos.db.session import session_scope

    def _do(sess):
        row = latest_row(sess, workbook_id, "approved", "approved")
        return (row, WorkbookSchemaProposal.model_validate(row.body)) if row is not None else (None, None)

    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


__all__ = [
    "PROMPT_KEY",
    "SchemaError",
    "adapt_template",
    "approve_schema",
    "approved_schema",
    "deterministic_proposal",
    "find_template",
    "latest_proposal",
    "latest_row",
    "model_proposal",
    "propose_schema",
    "record_alias",
    "save_proposal",
    "validate_proposal",
]
