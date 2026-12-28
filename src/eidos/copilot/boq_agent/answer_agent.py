"""Agent D - answer computation: one FieldResult per requested field of a row, from the row's evidence bundle only.

    qty                 the per-cell answer path on the bundle: graph nodes adjudicate -> investigate (VLM, when
                        the text is insufficient and the row's VLM budget allows) -> compute (calc) -> validate;
                        only evidence naming the item (names_item / partial) is given to it
    scope_of_supply,    one structured call over the evidence applicable to these fields (item + parent scope);
    remarks             cited handles are checked against the bundle
    unit_rate, total_amount, contingency, unit_rate_words
                        only from APPROVED commercial sources (one structured call over commercial evidence), or
                        derived deterministically: unit_rate_words = words(unit_rate), total_amount = qty x
                        unit_rate (CALCULATED, inputs cited); no commercial source -> NOT_FOUND with the reason

compute(state-like inputs) never raises: a failing field becomes NEEDS_REVIEW with the error. Recomputation passes
`only` (the pending fields and their dependents); the other fields keep their previous results.
"""

from __future__ import annotations

import json
import logging

from eidos.copilot.boq_agent import evidence_bundle, prompts
from eidos.copilot.boq_agent.rows import BoqRow
from eidos.copilot.boq_agent.runtime import json_call
from eidos.copilot.boq_agent.state import FieldResult

log = logging.getLogger(__name__)

TEXT_FIELDS = ("scope_of_supply", "remarks")
COMMERCIAL_FIELDS = ("unit_rate", "unit_rate_words", "total_amount", "contingency")
ANSWER_STATUS = {"supported": "FOUND", "calculated": "CALCULATED", "not_found": "NOT_FOUND",
                 "needs_review": "NEEDS_REVIEW", "conflict": "CONFLICTING", "approved": "FOUND"}
ORDER = ("qty", "scope_of_supply", "remarks", "unit_rate", "unit_rate_words", "total_amount", "contingency")


def ordered(fields) -> list[str]:
    fs = list(dict.fromkeys(fields))
    return [f for f in ORDER if f in fs] + [f for f in fs if f not in ORDER]


def _cell(row: BoqRow, field: str) -> tuple[str | None, str | None]:
    req = row.fields.get(field) or {}
    return (req.get("target") or {}).get("cell"), req.get("id")


def _result(row: BoqRow, field: str, **kw) -> FieldResult:
    cell, rid = _cell(row, field)
    return FieldResult(field_name=field, cell=cell, requirement_id=rid, **kw)


def _refs(entries: list[dict]) -> list[dict]:
    return [{"evidence_id": b.get("evidence_id"), "document": b.get("source_document_name"),
             "document_version_id": b.get("source_document_id"), "revision": b.get("source_revision"),
             "page": b.get("page_number"), "region": b.get("evidence_region")} for b in entries]


def _handles(entries: list[dict], max_chars: int = 700) -> tuple[str, dict[str, dict]]:
    """Evidence text with handles E1..En (the model cites handles, never free ids)."""
    lines, by = [], {}
    for i, b in enumerate(entries, start=1):
        h = f"E{i}"
        by[h] = b
        where = ", ".join(x for x in (b.get("source_document_name"), f"rev {b['source_revision']}"
                                      if b.get("source_revision") else None,
                                      f"p.{b['page_number']}" if b.get("page_number") else None) if x)
        scope = {"names_item": "names this item", "partial": "names the item without its size/rating",
                 "parent_scope": "parent section"}.get(b.get("validation_status"), b.get("validation_status"))
        text = " ".join(str(b.get("extracted_text") or b.get("visual_observation") or "").split())[:max_chars]
        lines.append(f"[{h}] ({where}; {scope}; {b.get('source_type') or '?'}) {text}")
    return "\n".join(lines), by


def row_view(row: BoqRow) -> str:
    return json.dumps({"serial": row.serial, "description": row.description, "label": row.item_label,
                       "unit": row.unit_raw, "parent_section": row.parent_section,
                       "parent_description": row.parent_description, "row_kind": row.row_kind},
                      ensure_ascii=False)


# ---------------------------------------------------------------------------------------------- qty
def _evidence_ids_of(answer, bundle: list[dict]) -> list[str]:
    from eidos.copilot.calc import as_evidence, evidence_key

    by_key = {}
    for b in bundle:
        e = as_evidence({k: v for k, v in (b.get("item") or {}).items() if k not in ("identity", "rank")})
        if e is not None:
            by_key[evidence_key(e)] = b["evidence_id"]
    out = []
    for e in answer.evidence or []:
        if e.role == "rejected":
            continue
        i = by_key.get(evidence_key(e))
        if i and i not in out:
            out.append(i)
    return out


def compute_qty(row: BoqRow, bundle: list[dict], *, client, vision_client, allow_vlm: bool,
                vcfg: dict | None = None) -> FieldResult:
    from eidos.copilot import graph
    from eidos.copilot.boq_agent import workers

    req = row.requirement("qty")
    if req is None:
        return _result(row, "qty", status="NOT_APPLICABLE", reason="the row has no quantity cell")
    amb = {str(k).lower() for k in ((vcfg or {}).get("ambiguous_units") or {})}
    if str(row.unit_raw or "").strip().rstrip(".").lower() in amb:
        # "Weight" names a quantity, not a unit: the value keeps the unit its evidence states (kg / t), which the
        # agent's unit check requires; the per-cell path must not convert to "Weight"
        req = req.model_copy(update={"unit_raw": None, "unit_normalized": None})
    usable = [b for b in evidence_bundle.usable(bundle, "qty") if b.get("validation_status") != "parent_scope"]
    if not usable:
        return _result(row, "qty", status="NOT_FOUND", reason="no evidence names this item (size / rating / type)")
    _req, plan = workers.base_plan(row)
    st: dict = {"req": req, "plan": plan, "evidence": evidence_bundle.evidence_items(usable),
                "clients": {"client": client, "vision_client": vision_client},
                "options": {"orchestrator": False, "investigate": allow_vlm}}
    st.update(graph.n_adjudicate(st))
    vlm = False
    if not st.get("error") and allow_vlm and vision_client is not None and graph._needs_investigation(
            st["adjudication"]):
        st.update(graph.n_investigate(st))
        vlm = bool(st.get("investigated"))
    if not st.get("error"):
        st.update(graph.n_compute(st))
    if not st.get("error"):
        st.update(graph.n_validate(st))
    if st.get("error"):
        err = st["error"]
        return _result(row, "qty", status="NEEDS_REVIEW", reason=f"failed at {err.get('node')}: {err.get('error')}",
                       evidence_ids=[b["evidence_id"] for b in usable[:5]])
    ans = st["answer"]
    status = ANSWER_STATUS.get(ans.status, "NEEDS_REVIEW")
    if status == "NEEDS_REVIEW" and (ans.validation or {}).get("ambiguous"):
        status = "AMBIGUOUS"
    ids = _evidence_ids_of(ans, bundle)
    cited = [b for b in bundle if b["evidence_id"] in ids]
    v = ans.value or {}
    conflicts = (ans.validation or {}).get("conflicts") or []
    if (status == "CONFLICTING" and v.get("value") is None and not ids
            and not any(c.get("values") or c.get("evidence") for c in conflicts if isinstance(c, dict))):
        # a "conflict" without two sourced values is the model's note, not a conflict between sources
        return _result(row, "qty", status="NOT_FOUND",
                       reason=("no sourced value: " + (ans.reasoning or str((conflicts[0] or {}).get("description")
                                                                           if conflicts else "") or ""))[:1000],
                       answer={**ans.model_dump(mode="json"), "investigated": vlm})
    return _result(row, "qty", value=v.get("value"), normalized_value=v.get("value"), unit=v.get("unit"),
                   evidence_ids=ids, source_references=_refs(cited), calculation_details=ans.calculation,
                   confidence=ans.confidence, status=status if v.get("value") is not None or status in (
                       "NOT_FOUND", "CONFLICTING", "NEEDS_REVIEW", "AMBIGUOUS") else "NOT_FOUND",
                   reason=(ans.reasoning or "")[:1000] or None,
                   answer={**ans.model_dump(mode="json"), "investigated": vlm})


# ---------------------------------------------------------------------------------------------- text fields
def compute_text(row: BoqRow, bundle: list[dict], fields: list[str], *, client, vcfg: dict) -> dict[str, FieldResult]:
    out: dict[str, FieldResult] = {}
    entries = []
    for f in fields:
        for b in evidence_bundle.usable(bundle, f):
            if b not in entries:
                entries.append(b)
    entries = entries[:12]
    if not entries:
        return {f: _result(row, f, status="NOT_FOUND", reason="no evidence about this item's " + f.replace("_", " "))
                for f in fields}
    if client is None:
        return {f: _result(row, f, status="NEEDS_REVIEW", reason="no reasoning model configured",
                           evidence_ids=[b["evidence_id"] for b in entries[:5]]) for f in fields}
    text, by = _handles(entries)
    system, user, schema, version = prompts.get(prompts.TEXT_FIELDS, {"row": row_view(row), "fields": ", ".join(fields),
                                                                      "evidence": text})
    parsed, info = json_call(client, system, user, schema, name="boq_text_fields")
    if parsed is None:
        return {f: _result(row, f, status="NEEDS_REVIEW", reason=f"model call failed: {info.get('error')}",
                           evidence_ids=[b["evidence_id"] for b in entries[:5]]) for f in fields}
    max_chars = int((vcfg.get("text_fields") or {}).get("max_chars") or 600)
    got = {str(x.get("field")): x for x in parsed.get("fields") or [] if isinstance(x, dict)}
    for f in fields:
        x = got.get(f)
        if x is None:
            out[f] = _result(row, f, status="NOT_FOUND", reason="the model returned nothing for this field")
            continue
        cited = [by[h] for h in x.get("evidence") or [] if h in by]
        unknown = [h for h in x.get("evidence") or [] if h not in by]
        status = str(x.get("status") or "NOT_FOUND")
        value = " ".join(str(x.get("value") or "").split())
        inc = [str(i).strip() for i in x.get("inclusions") or [] if str(i).strip()]
        exc = [str(i).strip() for i in x.get("exclusions") or [] if str(i).strip()]
        if inc:
            value = f"{value} Includes: {'; '.join(inc)}." if value else f"Includes: {'; '.join(inc)}."
        if exc:
            value = f"{value} Excludes: {'; '.join(exc)}." if value else f"Excludes: {'; '.join(exc)}."
        value = value.strip()[:max_chars] or None
        if status in ("FOUND", "AMBIGUOUS", "CONFLICTING") and (not value or not cited):
            out[f] = _result(row, f, status="NOT_FOUND" if status == "FOUND" else status,
                             reason=("a value without cited evidence is not accepted; " if value else "") +
                             str(x.get("reason") or "")[:500], evidence_ids=[b["evidence_id"] for b in cited])
            continue
        scope = x.get("source_scope") or "item"
        if status == "FOUND" and scope == "parent" and not all(b.get("validation_status") == "parent_scope"
                                                                for b in cited):
            scope = "item"
        out[f] = _result(row, f, value=value if status != "NOT_FOUND" else None,
                         normalized_value=value if status != "NOT_FOUND" else None,
                         evidence_ids=[b["evidence_id"] for b in cited], source_references=_refs(cited),
                         confidence=(0.75 if any(b.get("validation_status") == "names_item" for b in cited) else 0.55)
                         if status == "FOUND" else None,
                         status=status, reason=str(x.get("reason") or "")[:500] or None,
                         calculation_details={"source_scope": scope, "prompt_version": version,
                                              **({"unknown_handles": unknown} if unknown else {})})
    return out


# ---------------------------------------------------------------------------------------------- commercial
def _no_commercial(row: BoqRow, f: str, commercial_versions: list[str]) -> FieldResult:
    return _result(row, f, status="NOT_FOUND",
                   reason="no approved commercial source in the pack: prices are never taken from technical documents"
                   if not commercial_versions else "no approved commercial source prints a value for this item",
                   absence_proof={"kind": "no_commercial_source" if not commercial_versions else "commercial_absent",
                                  "commercial_versions": list(commercial_versions)})


def compute_commercial(row: BoqRow, bundle: list[dict], fields: list[str], results: dict[str, dict], *, client,
                       vcfg: dict, commercial_versions: list[str]) -> dict[str, FieldResult]:
    from eidos.copilot.boq_agent import validators
    from eidos.copilot.calc import parse_number

    out: dict[str, FieldResult] = {}
    read = [f for f in fields if f in ("unit_rate", "total_amount", "contingency", "unit_rate_words")]
    entries: list[dict] = []
    for f in read:
        for b in evidence_bundle.usable(bundle, f, commercial=True):
            if b not in entries and b.get("validation_status") != "parent_scope":
                entries.append(b)
    printed: dict[str, FieldResult] = {}
    if entries and client is None:
        printed = {f: _result(row, f, status="NEEDS_REVIEW", reason="commercial evidence found but no reasoning "
                              "model configured to read it", evidence_ids=[b["evidence_id"] for b in entries[:5]])
                   for f in read}
    elif entries:
        text, by = _handles(entries[:10])
        system, user, schema, version = prompts.get(prompts.COMMERCIAL_FIELDS, {
            "row": row_view(row), "fields": ", ".join(read), "evidence": text})
        parsed, info = json_call(client, system, user, schema, name="boq_commercial_fields")
        for x in (parsed or {}).get("fields") or []:
            f = str(x.get("field"))
            if f not in read:
                continue
            cited = [by[h] for h in x.get("evidence") or [] if h in by]
            status = str(x.get("status") or "NOT_FOUND")
            val = x.get("value")
            if status == "FOUND" and (val in (None, "") or not cited):
                status = "NOT_FOUND"
            num = parse_number(val) if f != "unit_rate_words" else None
            printed[f] = _result(row, f, value=val if status != "NOT_FOUND" else None,
                                 normalized_value=num if num is not None else (val if status != "NOT_FOUND" else None),
                                 evidence_ids=[b["evidence_id"] for b in cited], source_references=_refs(cited),
                                 confidence=0.8 if status == "FOUND" else None, status=status,
                                 reason=str(x.get("reason") or "")[:500] or None,
                                 calculation_details={"basis": x.get("basis"), "quote": x.get("quote"),
                                                      "prompt_version": version})
        if parsed is None:
            for f in read:
                printed[f] = _result(row, f, status="NEEDS_REVIEW", reason=f"model call failed: {info.get('error')}",
                                     evidence_ids=[b["evidence_id"] for b in entries[:5]])
    merged = {**{k: FieldResult(**v) for k, v in results.items() if k not in fields}, **printed}

    def ok(f: str) -> FieldResult | None:
        r = merged.get(f)
        return r if r is not None and r.status in ("FOUND", "CALCULATED") and r.normalized_value is not None else None

    for f in ordered(fields):
        if f in printed and printed[f].status != "NOT_FOUND":
            out[f] = printed[f]
            merged[f] = printed[f]
            continue
        derived = None
        if f == "unit_rate_words" and ok("unit_rate"):
            rate = ok("unit_rate")
            words = validators.indian_words(float(rate.normalized_value), **{
                k: (vcfg.get("words") or {}).get(k) for k in ("currency", "subunit", "suffix")
                if (vcfg.get("words") or {}).get(k) is not None})
            derived = _result(row, f, value=words, normalized_value=words, evidence_ids=list(rate.evidence_ids),
                              source_references=list(rate.source_references), confidence=rate.confidence,
                              status="CALCULATED", reason="the unit rate written in words (Indian numbering)",
                              calculation_details={"formula": "words(unit_rate)", "inputs": {
                                  "unit_rate": rate.normalized_value}})
        elif f == "total_amount" and ok("unit_rate") and ok("qty"):
            q, r = ok("qty"), ok("unit_rate")
            amount = validators.total_amount(q.normalized_value, r.normalized_value, vcfg)
            if amount is not None:
                derived = _result(row, f, value=amount, normalized_value=amount,
                                  evidence_ids=list(dict.fromkeys([*q.evidence_ids, *r.evidence_ids])),
                                  source_references=[*q.source_references, *r.source_references],
                                  confidence=min(q.confidence or 0.5, r.confidence or 0.5), status="CALCULATED",
                                  reason="total amount = quantity x unit rate",
                                  calculation_details={"formula": "qty * unit_rate", "inputs": {
                                      "qty": q.normalized_value, "unit_rate": r.normalized_value}})
        if derived is not None:
            out[f] = derived
            merged[f] = derived
        elif f in printed and printed[f].status != "NOT_FOUND":
            out[f] = printed[f]
        elif f in printed:  # read, not printed for this item: the commercial absence, with the model's reason
            out[f] = _no_commercial(row, f, commercial_versions)
            out[f].reason = f"{out[f].reason}; {printed[f].reason or ''}".strip("; ")
        else:
            out[f] = _no_commercial(row, f, commercial_versions)
            if f in ("total_amount", "unit_rate_words") and not ok("unit_rate"):
                out[f].reason = (out[f].reason or "") + "; it cannot be derived without a sourced unit rate"
    return out


# ---------------------------------------------------------------------------------------------- entry
def compute(row: BoqRow, bundle: list[dict], fields: list[str], previous: dict[str, dict] | None = None, *,
            client=None, vision_client=None, allow_vlm: bool = False, vcfg: dict,
            commercial_versions: list[str] | None = None, attempts: dict | None = None) -> dict[str, dict]:
    """field -> FieldResult dict for `fields` (in dependency order); `previous` holds the other fields' results."""
    results: dict[str, dict] = dict(previous or {})
    attempts = attempts or {}
    want = ordered(fields)
    try_text = [f for f in want if f in TEXT_FIELDS]
    try_com = [f for f in want if f in COMMERCIAL_FIELDS]
    for f in want:
        if f in TEXT_FIELDS or f in COMMERCIAL_FIELDS:
            continue
        try:
            if f == "qty":
                fr = compute_qty(row, bundle, client=client, vision_client=vision_client, allow_vlm=allow_vlm,
                                 vcfg=vcfg)
            else:
                fr = _result(row, f, status="NEEDS_REVIEW", reason=f"no answer method for field {f}")
        except Exception as e:  # noqa: BLE001 - one field never fails the row
            log.warning("field %s of row %s failed: %r", f, row.row, e)
            fr = _result(row, f, status="NEEDS_REVIEW", reason=f"{type(e).__name__}: {e}"[:300])
        results[f] = fr.model_dump(mode="json")
    if try_text:
        try:
            got = compute_text(row, bundle, try_text, client=client, vcfg=vcfg)
        except Exception as e:  # noqa: BLE001
            got = {f: _result(row, f, status="NEEDS_REVIEW", reason=f"{type(e).__name__}: {e}"[:300])
                   for f in try_text}
        results.update({f: r.model_dump(mode="json") for f, r in got.items()})
    if try_com:
        try:
            got = compute_commercial(row, bundle, try_com, results, client=client, vcfg=vcfg,
                                     commercial_versions=list(commercial_versions or []))
        except Exception as e:  # noqa: BLE001
            got = {f: _result(row, f, status="NEEDS_REVIEW", reason=f"{type(e).__name__}: {e}"[:300])
                   for f in try_com}
        results.update({f: r.model_dump(mode="json") for f, r in got.items()})
    for f in want:
        results[f]["attempts"] = int(attempts.get(f) or 0) + 1
    return results


__all__ = ["ANSWER_STATUS", "COMMERCIAL_FIELDS", "TEXT_FIELDS", "compute", "compute_commercial", "compute_qty",
           "compute_text", "ordered", "row_view"]
