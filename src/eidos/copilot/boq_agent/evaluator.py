"""Agent C - evaluator / optimizer: judges retrieval and answers per field and says what to do next.

    retrieval(row, plan, bundle, ...)   per-field evidence coverage -> Feedback (retry_retrieval with a targeted
                                         query and worker) for fields without usable evidence; fields that cannot
                                         improve by searching (no commercial source) are accepted as absent
    answers(row, results, checks, ...)  deterministic failures first (identity -> retry_retrieval, unit / calculation /
                                         unsupported -> recompute, conflicts -> escalate), then the independent critic
                                         (verifier_llm role) on fields the checks passed; a deterministic failure is
                                         never overturned by the critic, the critic can only add objections
    absence_proof(row, field, ...)      NOT_FOUND must carry proof: the queries asked, what the bundle held, and the
                                         absence probe over the pack's tables / text (a probe hit -> NEEDS_REVIEW,
                                         the value may exist)

Feedback.decision: accept | retry_retrieval | recompute | escalate (spec §10).
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import get_args

from eidos.copilot.boq_agent import evidence_bundle, prompts
from eidos.copilot.boq_agent.rows import BoqRow
from eidos.copilot.boq_agent.runtime import json_call
from eidos.copilot.boq_agent.state import FailureType, Feedback

log = logging.getLogger(__name__)

COMMERCIAL = ("unit_rate", "unit_rate_words", "total_amount", "contingency")
METHOD_OF = {"qty": "table", "scope_of_supply": "semantic", "remarks": "semantic", "unit_rate": "commercial",
             "unit_rate_words": "commercial", "total_amount": "commercial", "contingency": "commercial"}
FIELD_TERMS = {"qty": "schedule quantity", "scope_of_supply": "scope of supply including", "remarks": "notes",
               "unit_rate": "unit rate", "unit_rate_words": "unit rate", "total_amount": "amount",
               "contingency": "contingency"}
CHECK_FAILURE = {"identity": ("wrong_item", "retry_retrieval"), "unit": ("wrong_unit", "recompute"),
                 "qty": ("calculation_error", "recompute"), "words": ("calculation_error", "recompute"),
                 "amount": ("calculation_error", "recompute"), "number": ("incorrect_mapping", "recompute"),
                 "contingency": ("missing_field", "escalate"),
                 "commercial_source": ("no_commercial_source", "recompute"),
                 "evidence_ids": ("unsupported_answer", "recompute")}


def feedback_id(boq_item_id: str, field: str, failure: str, round_no: int) -> str:
    return "fb_" + hashlib.sha1(f"{boq_item_id}|{field}|{failure}|{round_no}".encode()).hexdigest()[:16]


def _fb(row: BoqRow, field: str, failure: str, decision: str, round_no: int, **kw) -> dict:
    return Feedback(feedback_id=feedback_id(row.boq_item_id, field, failure, round_no), failure_type=failure,
                    boq_item_id=row.boq_item_id, field=field, decision=decision, round=round_no, **kw
                    ).model_dump(mode="json")


def _query_for(plan: dict, field: str, extra: str | None = None) -> str:
    s = plan.get("slots") or {}
    return " ".join(x for x in (s.get("label"), s.get("item"), s.get("spec"), FIELD_TERMS.get(field), extra) if x)


# ---------------------------------------------------------------------------------------------- retrieval
def coverage(row: BoqRow, bundle: list[dict], fields: list[str]) -> dict:
    out = {}
    for f in fields:
        com = f in COMMERCIAL
        usable = evidence_bundle.usable(bundle, f, commercial=com)
        if f == "qty":
            usable = [b for b in usable if b.get("validation_status") != "parent_scope"]
        wrong = [b for b in bundle if b.get("validation_status") == "wrong_item"
                 and f in (b.get("applicable_fields") or [])]
        out[f] = {"usable": len(usable), "names_item": sum(1 for b in usable if b.get("validation_status")
                                                            == "names_item"),
                  "wrong_item": len(wrong), "sufficient": bool(usable)}
    return out


def retrieval(row: BoqRow, plan: dict, bundle: list[dict], fields: list[str], *, round_no: int,
              commercial_versions: list[str]) -> tuple[dict, list[dict]]:
    """(coverage per field, feedback). retry_retrieval feedback only where another search can help."""
    cov = coverage(row, bundle, fields)
    fbs: list[dict] = []
    present = [b["evidence_id"] for b in bundle if b.get("validation_status") in ("names_item", "partial")][:5]
    for f, c in cov.items():
        if c["sufficient"]:
            continue
        if f in COMMERCIAL and not commercial_versions:
            fbs.append(_fb(row, f, "no_commercial_source", "accept", round_no, priority=3,
                           missing_requirement="an approved commercial source (price schedule / priced BOQ)",
                           expected_improvement="none until a commercial source is added to the pack",
                           recommended_method="human"))
            continue
        failure = "wrong_item" if c["wrong_item"] and not c["usable"] else "missing_evidence"
        fbs.append(_fb(row, f, failure, "retry_retrieval", round_no, priority=1 if f == "qty" else 2,
                       missing_requirement=f"evidence naming this item's {f.replace('_', ' ')}",
                       evidence_already=present, recommended_method=METHOD_OF.get(f, "semantic"),
                       recommended_query=_query_for(plan, f), expected_improvement="evidence naming the item"))
    return cov, fbs


# ---------------------------------------------------------------------------------------------- answers
def _critic(row: BoqRow, results: dict[str, dict], fields: list[str], bundle_by_id: dict, client, ccfg: dict,
            vcfg: dict) -> tuple[dict[str, dict], dict]:
    from eidos.copilot.boq_agent.answer_agent import row_view

    items = []
    shown: list[str] = []
    for f in fields:
        r = results[f]
        items.append({"field": f, "value": r.get("value"), "unit": r.get("unit"), "status": r.get("status"),
                      "evidence": r.get("evidence_ids"), "calculation": r.get("calculation_details")})
        shown += [i for i in r.get("evidence_ids") or [] if i not in shown]
    max_items = int(ccfg.get("max_items") or 8)
    max_chars = int(ccfg.get("max_item_chars") or 600)
    ev_lines = []
    for i in shown[:max_items]:
        b = bundle_by_id.get(i) or {}
        text = " ".join(str(b.get("extracted_text") or b.get("visual_observation") or "").split())[:max_chars]
        ev_lines.append(f"[{i}] ({b.get('source_document_name')}, p.{b.get('page_number')}, "
                        f"{'commercial source' if b.get('commercial_source') else 'technical document'}) {text}")
    rules = (f"row unit '{row.unit_raw}'; count units are whole numbers; 'Weight' rows need kg or t stated; "
             f"prices only from commercial sources; total = qty x unit rate (tolerance "
             f"{(vcfg.get('amount') or {}).get('abs_tolerance', 0.5)}); evidence for another size / rating is wrong")
    system, user, schema, version = prompts.get(prompts.CRITIC, {
        "row": row_view(row), "fields": json.dumps(items, ensure_ascii=False, default=str),
        "evidence": "\n".join(ev_lines) or "(none)", "rules": rules})
    parsed, info = json_call(client, system, user, schema, name="boq_critic")
    if parsed is None:
        return {}, {"applied": False, "prompt_version": version, **info}
    out = {str(v.get("field")): v for v in parsed.get("verdicts") or [] if isinstance(v, dict)}
    return out, {"applied": True, "prompt_version": version, **info}


def answers(row: BoqRow, plan: dict, results: dict[str, dict], checks: dict[str, list[dict]], bundle: list[dict],
            *, round_no: int, critic_client=None, critic_info: dict | None = None, acfg: dict, vcfg: dict,
            fields: list[str] | None = None) -> tuple[list[dict], dict]:
    """(feedback per evaluated field, info). Fields not mentioned are accepted."""
    from eidos.copilot.boq_agent import validators

    by_id = {b["evidence_id"]: b for b in bundle}
    fbs: list[dict] = []
    critic_fields: list[str] = []
    info: dict = {"critic": None}
    for f in fields or list(results):
        r = results.get(f) or {}
        st = r.get("status")
        errs = validators.errors(checks.get(f) or [])
        if errs:
            e = errs[0]
            failure, decision = CHECK_FAILURE.get(e["check"], ("unsupported_answer", "recompute"))
            fbs.append(_fb(row, f, failure, decision, round_no, priority=1, source="deterministic",
                           missing_requirement=e["detail"][:300], evidence_already=list(r.get("evidence_ids") or []),
                           recommended_method=METHOD_OF.get(f) if decision == "retry_retrieval" else
                           ("recompute" if decision == "recompute" else "human"),
                           recommended_query=_query_for(plan, f) if decision == "retry_retrieval" else None,
                           expected_improvement=f"passes the {e['check']} check"))
            continue
        if st == "CONFLICTING":
            fbs.append(_fb(row, f, "conflicting_sources", "escalate", round_no, priority=1,
                           missing_requirement=r.get("reason"), evidence_already=list(r.get("evidence_ids") or []),
                           recommended_method="human"))
        elif st == "AMBIGUOUS":
            fbs.append(_fb(row, f, "ambiguous", "retry_retrieval", round_no, priority=2,
                           missing_requirement=r.get("reason"), evidence_already=list(r.get("evidence_ids") or []),
                           recommended_method=METHOD_OF.get(f, "semantic"), recommended_query=_query_for(plan, f)))
        elif st in ("FOUND", "CALCULATED") and f in ((acfg.get("critic") or {}).get("fields") or []):
            critic_fields.append(f)
    ccfg = acfg.get("critic") or {}
    if critic_fields and ccfg.get("enabled", True) and critic_client is not None:
        verdicts, cinfo = _critic(row, results, critic_fields, by_id, critic_client, ccfg, vcfg)
        info["critic"] = {**cinfo, **(critic_info or {}), "fields": critic_fields}
        for f in critic_fields:
            v = verdicts.get(f)
            if not v or v.get("decision") in (None, "accept"):
                if v and (v.get("supported") is False or v.get("right_item") is False):
                    v = {**v, "decision": "retry_retrieval" if v.get("right_item") is False else "recompute"}
                else:
                    continue
            d = str(v.get("decision"))
            failure = str(v.get("failure_type") or ("wrong_item" if v.get("right_item") is False else
                                                    "unsupported_answer"))
            if failure not in get_args(FailureType):
                failure = "unsupported_answer"
            fbs.append(_fb(row, f, failure, d, round_no, priority=2, source="critic",
                           missing_requirement=(v.get("missing_requirement") or v.get("reason") or "")[:300] or None,
                           evidence_already=list(results[f].get("evidence_ids") or []),
                           recommended_method=METHOD_OF.get(f) if d == "retry_retrieval" else d,
                           recommended_query=(v.get("recommended_query") or _query_for(plan, f))
                           if d == "retry_retrieval" else None))
    elif critic_fields:
        info["critic"] = {"applied": False, "reason": "critic disabled" if not ccfg.get("enabled", True) else
                          "no critic model configured", **(critic_info or {})}
    return fbs, info


# ---------------------------------------------------------------------------------------------- absence
def absence_proof(row: BoqRow, field: str, plan: dict, executed: list[dict], bundle: list[dict],
                  version_ids: list[str], acfg: dict, *, probe_cache: dict | None = None) -> dict:
    """What was searched and why nothing was accepted; for qty also the absence probe over the pack."""
    cov = coverage(row, bundle, [field])[field]
    asked = [q for q in executed if field in (q.get("target_fields") or []) or "*" in (q.get("target_fields") or [])]
    proof = {"kind": "searched", "queries": len(asked), "categories": sorted({q.get("category") for q in asked
                                                                              if q.get("category")}),
             "query_texts": [q.get("text") for q in asked][:10], "bundle": cov,
             "rounds": max([int(q.get("round") or 0) for q in executed] or [0]), "probe": None}
    pcfg = acfg.get("absence_probe") or {}
    if field == "qty" and pcfg.get("enabled", True) and version_ids and row.requirement("qty") is not None:
        try:
            from eidos.copilot import absence

            cfg = {**absence.settings(), **{k: v for k, v in pcfg.items() if k != "enabled"}}
            proof["probe"] = absence.probe_requirement(row.requirement("qty"), list(version_ids), cfg,
                                                       cache=probe_cache)
        except Exception as e:  # noqa: BLE001 - the proof says the probe could not run
            proof["probe"] = {"state": "error", "error": f"{type(e).__name__}: {e}"[:200]}
    probe_state = (proof.get("probe") or {}).get("state")
    # valid: the field was actually searched for and the probe found no page that may print it
    proof["valid"] = bool(asked) and probe_state != "candidate_source"
    if probe_state == "candidate_source":
        proof["review"] = (f"the absence probe found candidate pages {proof['probe'].get('pages')} "
                           f"({proof['probe'].get('via')}): the value may exist")
    return proof


__all__ = ["CHECK_FAILURE", "absence_proof", "answers", "coverage", "feedback_id", "retrieval"]
